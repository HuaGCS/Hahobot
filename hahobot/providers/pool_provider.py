"""Provider-pool wrapper for failover and round-robin routing."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from time import monotonic
from typing import Any

from loguru import logger

from hahobot.providers.base import GenerationSettings, LLMProvider, LLMResponse, StreamDelivery


@dataclass(slots=True)
class ProviderPoolEntry:
    """Concrete provider instance plus optional model override."""

    name: str
    provider: LLMProvider
    model: str | None = None


class ProviderPoolProvider(LLMProvider):
    """Route requests across multiple providers."""

    _TARGET_COOLDOWN_S = 30.0

    def __init__(
        self,
        entries: list[ProviderPoolEntry],
        *,
        strategy: str = "failover",
        default_model: str | None = None,
    ) -> None:
        if not entries:
            raise ValueError("provider pool requires at least one target")
        self.entries = entries
        self.strategy = strategy
        self._default_model = default_model or entries[0].provider.get_default_model()
        self._selection_lock = asyncio.Lock()
        self._cooldown_until: dict[int, float] = {}
        self._round_robin_index = 0
        self._generation = GenerationSettings()
        self._last_successful_entry = entries[0]
        super().__init__(api_key=entries[0].provider.api_key, api_base=entries[0].provider.api_base)
        self.default_model = self._default_model
        self.generation = entries[0].provider.generation

    def add_usage_observer(self, observer: Callable[[dict[str, int]], None]) -> None:
        """Observe each concrete pool attempt, including failed failover targets."""
        super().add_usage_observer(observer)
        added: list[LLMProvider] = []
        try:
            for entry in self.entries:
                entry.provider.add_usage_observer(observer)
                added.append(entry.provider)
        except Exception:
            for provider in reversed(added):
                try:
                    provider.remove_usage_observer(observer)
                except Exception:
                    pass
            super().remove_usage_observer(observer)
            raise

    def remove_usage_observer(self, observer: Callable[[dict[str, int]], None]) -> None:
        """Remove an observer from this pool and every concrete target."""
        super().remove_usage_observer(observer)
        for entry in self.entries:
            try:
                entry.provider.remove_usage_observer(observer)
            except Exception as exc:
                logger.debug(
                    "Could not remove usage observer from pool entry {}: {}", entry.name, exc
                )

    @property
    def generation(self) -> GenerationSettings:
        return self._generation

    @generation.setter
    def generation(self, value: GenerationSettings) -> None:
        self._generation = value
        for entry in getattr(self, "entries", []):
            entry.provider.generation = value

    @property
    def default_model(self) -> str:
        return self._default_model

    @default_model.setter
    def default_model(self, value: str) -> None:
        self._default_model = value
        for entry in getattr(self, "entries", []):
            if entry.model is None and hasattr(entry.provider, "default_model"):
                entry.provider.default_model = value

    async def _ordered_entries(self) -> tuple[list[ProviderPoolEntry], float]:
        async with self._selection_lock:
            now = monotonic()
            ready = [e for e in self.entries if self._cooldown_until.get(id(e), 0) <= now]
            if not ready:
                return [], min(self._cooldown_until.values()) - now
            if self.strategy == "round_robin":
                start = self._round_robin_index % len(ready)
                self._round_robin_index = (start + 1) % len(ready)
                ready = ready[start:] + ready[:start]
            return ready, 0.0

    async def _mark_success(self, entry: ProviderPoolEntry) -> None:
        async with self._selection_lock:
            self._cooldown_until.pop(id(entry), None)
            self._last_successful_entry = entry
            self.api_key = entry.provider.api_key
            self.api_base = entry.provider.api_base

    @classmethod
    def _can_fail_over(cls, response: LLMResponse) -> bool:
        if response.error_status_code is not None or response.error_should_retry is not None:
            return cls._is_transient_response(response)
        # Older adapters sometimes return an HTTP status only in the error text.
        status = re.search(r"(?:^|\bHTTP\s+|\bError:\s*)(4\d\d)\b", response.content or "", re.I)
        if status:
            return cls._is_transient_response(replace(response, error_status_code=int(status[1])))
        return True

    async def _dispatch(
        self,
        *,
        streaming: bool,
        use_retry: bool,
        on_content_delta: Callable[[str], Awaitable[None]] | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        requested_mode = kwargs.get("retry_mode", "standard")
        while True:
            ordered, retry_after = await self._ordered_entries()
            if ordered:
                break
            if not use_retry or requested_mode != "persistent":
                return LLMResponse(
                    content="All provider pool targets are cooling down.",
                    finish_reason="error",
                    error_status_code=503,
                    retry_after=retry_after,
                )
            await self._sleep_with_heartbeat(
                retry_after, attempt=1, persistent=True, on_retry_wait=kwargs.get("on_retry_wait")
            )
        delivery = StreamDelivery.track(on_content_delta)
        if streaming:
            kwargs["on_content_delta"] = delivery
        method_name = "chat_stream" if streaming else "chat"
        if use_retry:
            method_name += "_with_retry"

        budget_claimed = False

        def select_retry_mode() -> str:
            nonlocal budget_claimed
            now = monotonic()
            if any(self._cooldown_until.get(id(target), 0) <= now for target in remaining):
                return "single_attempt"
            budget_claimed = True
            return requested_mode

        for index, entry in enumerate(ordered, start=1):
            # Another request can trip a fallback while our primary is in flight.
            if index > 1 and self._cooldown_until.get(id(entry), 0) > monotonic():
                continue
            resolved_model = entry.model or kwargs.get("model") or self.default_model
            call_kwargs = {**kwargs, "model": resolved_model}
            # Let healthy alternatives run immediately. Only the final target
            # spends the caller's retry budget; each attempt still reports usage.
            remaining = ordered[index:]
            token = None
            if use_retry and remaining:
                call_kwargs["retry_mode"] = "single_attempt"
                token = entry.provider._pool_retry_mode.set(select_retry_mode)
            try:
                response = await getattr(entry.provider, method_name)(**call_kwargs)
            except Exception as exc:
                response = self._error_response(exc)
            finally:
                if token is not None:
                    entry.provider._pool_retry_mode.reset(token)

            if delivery is not None and delivery.callback_failed:
                return response
            if response.finish_reason == "error":
                if not self._can_fail_over(response):
                    return response
            elif not self._is_blank_retryable_response(response):
                await self._mark_success(entry)
                return response

            hint = self._extract_retry_after_from_response(response) or 0.0
            cooldown = min(self._MAX_RETRY_AFTER, max(self._TARGET_COOLDOWN_S, hint))
            async with self._selection_lock:
                self._cooldown_until[id(entry)] = max(
                    self._cooldown_until.get(id(entry), 0), monotonic() + cooldown
                )

            if budget_claimed or (delivery is not None and delivery.started):
                return response
            if index < len(ordered):
                logger.warning(
                    "Provider pool {} failed on {} (model: {}), trying next target: {}",
                    self.strategy,
                    entry.name,
                    resolved_model,
                    (response.content or "")[:160],
                )
        return response

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LLMResponse:
        return await self._dispatch(
            streaming=False,
            use_retry=False,
            messages=messages,
            tools=tools,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            tool_choice=tool_choice,
        )

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        on_content_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> LLMResponse:
        return await self._dispatch(
            streaming=True,
            use_retry=False,
            messages=messages,
            tools=tools,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            tool_choice=tool_choice,
            on_content_delta=on_content_delta,
        )

    async def chat_with_retry(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: object = LLMProvider._SENTINEL,
        temperature: object = LLMProvider._SENTINEL,
        reasoning_effort: object = LLMProvider._SENTINEL,
        tool_choice: str | dict[str, Any] | None = None,
        retry_mode: str = "standard",
        on_retry_wait: Callable[[str], Awaitable[None]] | None = None,
    ) -> LLMResponse:
        if max_tokens is self._SENTINEL:
            max_tokens = self.generation.max_tokens
        if temperature is self._SENTINEL:
            temperature = self.generation.temperature
        if reasoning_effort is self._SENTINEL:
            reasoning_effort = self.generation.reasoning_effort
        return await self._dispatch(
            streaming=False,
            use_retry=True,
            messages=messages,
            tools=tools,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            tool_choice=tool_choice,
            retry_mode=retry_mode,
            on_retry_wait=on_retry_wait,
        )

    async def chat_stream_with_retry(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: object = LLMProvider._SENTINEL,
        temperature: object = LLMProvider._SENTINEL,
        reasoning_effort: object = LLMProvider._SENTINEL,
        tool_choice: str | dict[str, Any] | None = None,
        on_content_delta: Callable[[str], Awaitable[None]] | None = None,
        retry_mode: str = "standard",
        on_retry_wait: Callable[[str], Awaitable[None]] | None = None,
    ) -> LLMResponse:
        if max_tokens is self._SENTINEL:
            max_tokens = self.generation.max_tokens
        if temperature is self._SENTINEL:
            temperature = self.generation.temperature
        if reasoning_effort is self._SENTINEL:
            reasoning_effort = self.generation.reasoning_effort
        return await self._dispatch(
            streaming=True,
            use_retry=True,
            messages=messages,
            tools=tools,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            tool_choice=tool_choice,
            on_content_delta=on_content_delta,
            retry_mode=retry_mode,
            on_retry_wait=on_retry_wait,
        )

    def get_default_model(self) -> str:
        return self.default_model
