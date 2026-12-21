"""Base LLM provider interface."""

import asyncio
import json
import math
import os
import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from loguru import logger

from hahobot.utils.helpers import image_placeholder_text, sanitize_surrogates_deep


@dataclass
class ToolCallRequest:
    """A tool call request from the LLM."""

    id: str
    name: str
    arguments: dict[str, Any]
    extra_content: dict[str, Any] | None = None
    provider_specific_fields: dict[str, Any] | None = None
    function_provider_specific_fields: dict[str, Any] | None = None

    def has_valid_name(self) -> bool:
        """Whether this call carries a usable (non-empty string) tool name.

        ``name`` is typed ``str`` but not enforced at runtime: a model or relaying
        gateway can emit a degenerate call with ``name=None`` or ``""``. Such a call
        cannot be executed and, if persisted and replayed, makes upstream APIs reject
        the whole request (e.g. Anthropic ``tool_use.name: Input should be a valid
        string``), permanently wedging the session. Ported from nanobot 8248d075.
        """
        return isinstance(self.name, str) and bool(self.name)

    def to_openai_tool_call(self) -> dict[str, Any]:
        """Serialize to an OpenAI-style tool_call payload."""
        tool_call = {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": json.dumps(self.arguments, ensure_ascii=False),
            },
        }
        if self.extra_content:
            tool_call["extra_content"] = self.extra_content
        if self.provider_specific_fields:
            tool_call["provider_specific_fields"] = self.provider_specific_fields
        if self.function_provider_specific_fields:
            tool_call["function"]["provider_specific_fields"] = (
                self.function_provider_specific_fields
            )
        return tool_call


@dataclass
class LLMResponse:
    """Response from an LLM provider."""

    content: str | None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    finish_reason: str = "stop"
    usage: dict[str, int] = field(default_factory=dict)
    retry_after: float | None = None  # Provider supplied retry wait in seconds.
    error_should_retry: bool | None = None
    error_status_code: int | None = None
    error_kind: str | None = None
    error_type: str | None = None
    error_code: str | None = None
    error_retry_after_s: float | None = None
    reasoning_content: str | None = None  # Kimi, DeepSeek-R1, MiMo etc.
    thinking_blocks: list[dict] | None = None  # Anthropic extended thinking

    @property
    def has_tool_calls(self) -> bool:
        """Check if response contains tool calls."""
        return len(self.tool_calls) > 0


class StreamDelivery:
    """Remember when a stream has exposed output and can no longer be replayed."""

    def __init__(self, callback: Callable[[str], Awaitable[None]]):
        self.callback = callback
        self.started = False
        self.callback_failed = False

    @classmethod
    def track(cls, callback: Callable[[str], Awaitable[None]] | None) -> "StreamDelivery | None":
        if callback is None or isinstance(callback, cls):
            return callback
        return cls(callback)

    async def __call__(self, delta: str) -> None:
        if delta:
            self.started = True
        try:
            await self.callback(delta)
        except Exception:
            self.started = True
            self.callback_failed = True
            raise


async def iter_stream_with_idle_timeout(
    stream: AsyncIterable[Any], timeout: float
) -> AsyncIterator[Any]:
    iterator = aiter(stream)
    while True:
        try:
            async with asyncio.timeout(timeout):
                event = await anext(iterator)
        except StopAsyncIteration:
            return
        yield event


@dataclass(frozen=True)
class GenerationSettings:
    """Default generation settings."""

    temperature: float = 0.7
    max_tokens: int = 4096
    reasoning_effort: str | None = None


class LLMProvider(ABC):
    """Base class for LLM providers."""

    _CHAT_RETRY_DELAYS = (1, 2, 4)
    _MAX_RETRY_AFTER = 60.0
    _PERSISTENT_MAX_DELAY = _MAX_RETRY_AFTER
    _PERSISTENT_IDENTICAL_ERROR_LIMIT = 10
    _RETRY_HEARTBEAT_CHUNK = 30
    _TRANSIENT_ERROR_MARKERS = (
        "429",
        "rate limit",
        "500",
        "502",
        "503",
        "504",
        "overloaded",
        "访问量过大",
        "timeout",
        "timed out",
        "connection",
        "server error",
        "temporarily unavailable",
        # Relay/aggregator (new-api, one-api) wrap a transient upstream
        # connectivity failure as a generic 400 "invalid_request_error" whose
        # body reads "Error from provider (X): Upstream request failed". That is
        # a retryable upstream blip, not a client-side bad request, so match the
        # phrase explicitly — the status code and error type give no signal.
        "upstream request failed",
        "upstream error",
    )
    _RETRYABLE_STATUS_CODES = frozenset({408, 409, 429})
    _TRANSIENT_ERROR_KINDS = frozenset({"timeout", "connection"})
    _NON_RETRYABLE_429_ERROR_TOKENS = frozenset(
        {
            "insufficient_quota",
            "quota_exceeded",
            "quota_exhausted",
            "billing_hard_limit_reached",
            "insufficient_balance",
            "insufficient_credits",
            "credit_balance_too_low",
            "billing_not_active",
            "payment_required",
        }
    )
    _RETRYABLE_429_ERROR_TOKENS = frozenset(
        {
            "rate_limit_exceeded",
            "rate_limit_error",
            "too_many_requests",
            "request_limit_exceeded",
            "requests_limit_exceeded",
            "overloaded_error",
        }
    )
    _NON_RETRYABLE_429_TEXT_MARKERS = (
        "insufficient_quota",
        "insufficient quota",
        "quota exceeded",
        "quota exhausted",
        "billing hard limit",
        "billing_hard_limit_reached",
        "billing not active",
        "insufficient balance",
        "insufficient_balance",
        "insufficient credits",
        "insufficient_credits",
        "credit balance too low",
        "payment required",
        "out of credits",
        "out of quota",
        "exceeded your current quota",
    )
    _RETRYABLE_429_TEXT_MARKERS = (
        "rate limit",
        "rate_limit",
        "速率限制",
        "too many requests",
        "retry after",
        "try again in",
        "temporarily unavailable",
        "overloaded",
        "concurrency limit",
    )

    _SENTINEL = object()
    # finish_reason values that represent a *deliberate* empty completion the
    # provider does not intend to fill — retrying these only burns tokens.
    _DELIBERATE_EMPTY_FINISH_REASONS = frozenset({"content_filter", "length", "tool_calls"})

    def __init__(self, api_key: str | None = None, api_base: str | None = None):
        self.api_key = api_key
        self.api_base = api_base
        self.generation: GenerationSettings = GenerationSettings()
        self._usage_observers: list[Callable[[dict[str, int]], None]] = []
        self._pool_retry_mode: ContextVar[Callable[[], str] | None] = ContextVar(
            "pool_retry_mode", default=None
        )

    def add_usage_observer(self, observer: Callable[[dict[str, int]], None]) -> None:
        """Register a best-effort observer for every completed retry-layer request."""
        if observer not in self._usage_observers:
            self._usage_observers.append(observer)

    def remove_usage_observer(self, observer: Callable[[dict[str, int]], None]) -> None:
        """Remove a previously registered usage observer."""
        try:
            self._usage_observers.remove(observer)
        except ValueError:
            pass

    def _notify_usage_observers(self, usage: dict[str, int] | None) -> None:
        """Report one provider attempt without letting diagnostics break inference."""
        payload = dict(usage or {})
        for observer in tuple(self._usage_observers):
            try:
                observer(payload)
            except Exception as exc:
                logger.debug("Provider usage observer failed: {}", exc)

    @staticmethod
    def _stream_idle_timeout_s(default: float = 90.0, maximum: float = 3600.0) -> float:
        """Resolve the streaming-idle httpx timeout from ``HAHOBOT_STREAM_IDLE_TIMEOUT_S``.

        Reject garbage and out-of-range overrides instead of trusting them: a
        non-positive value (e.g. ``0``) would make httpx time out the stream
        immediately, and an absurdly large one defeats the idle guard entirely.
        Non-numeric / non-positive input falls back to ``default`` and anything
        above ``maximum`` is clamped, warning once. Hardened per nanobot
        ``846410f9``.
        """
        raw = os.environ.get("HAHOBOT_STREAM_IDLE_TIMEOUT_S")
        if raw is None or not raw.strip():
            return default
        try:
            value = float(raw)
        except (TypeError, ValueError):
            logger.warning(
                "Ignoring invalid HAHOBOT_STREAM_IDLE_TIMEOUT_S={!r}; using {}", raw, default
            )
            return default
        if value <= 0:
            logger.warning(
                "Ignoring non-positive HAHOBOT_STREAM_IDLE_TIMEOUT_S={!r}; using {}", raw, default
            )
            return default
        if value > maximum:
            logger.warning("Clamping HAHOBOT_STREAM_IDLE_TIMEOUT_S={!r} to {}", raw, maximum)
            return maximum
        return value

    @staticmethod
    def _sanitize_empty_content(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Sanitize message content: fix empty blocks, strip internal _meta fields."""
        result: list[dict[str, Any]] = []
        for msg in messages:
            content = msg.get("content")

            if isinstance(content, str) and not content:
                clean = dict(msg)
                clean["content"] = (
                    None
                    if (msg.get("role") == "assistant" and msg.get("tool_calls"))
                    else "(empty)"
                )
                result.append(clean)
                continue

            if isinstance(content, list):
                new_items: list[Any] = []
                changed = False
                for item in content:
                    if (
                        isinstance(item, dict)
                        and item.get("type") in ("text", "input_text", "output_text")
                        and (
                            not isinstance(item.get("text"), str)
                            or not item.get("text", "").strip()
                        )
                    ):
                        changed = True
                        continue
                    if isinstance(item, dict) and "_meta" in item:
                        new_items.append({k: v for k, v in item.items() if k != "_meta"})
                        changed = True
                    else:
                        new_items.append(item)
                if changed:
                    clean = dict(msg)
                    if new_items:
                        clean["content"] = new_items
                    elif msg.get("role") == "assistant" and msg.get("tool_calls"):
                        clean["content"] = None
                    else:
                        clean["content"] = "(empty)"
                    result.append(clean)
                    continue

            if isinstance(content, dict):
                clean = dict(msg)
                clean["content"] = [content]
                result.append(clean)
                continue

            result.append(msg)
        sanitized = sanitize_surrogates_deep(result)
        return sanitized if isinstance(sanitized, list) else result

    @staticmethod
    def _tool_name(tool: dict[str, Any]) -> str:
        """Extract tool name from either OpenAI or Anthropic-style tool schemas."""
        name = tool.get("name")
        if isinstance(name, str):
            return name
        fn = tool.get("function")
        if isinstance(fn, dict):
            fname = fn.get("name")
            if isinstance(fname, str):
                return fname
        return ""

    @classmethod
    def _tool_cache_marker_indices(cls, tools: list[dict[str, Any]]) -> list[int]:
        """Return cache marker indices: builtin/MCP boundary and tail index."""
        if not tools:
            return []

        tail_idx = len(tools) - 1
        last_builtin_idx: int | None = None
        for i in range(tail_idx, -1, -1):
            if not cls._tool_name(tools[i]).startswith("mcp_"):
                last_builtin_idx = i
                break

        ordered_unique: list[int] = []
        for idx in (last_builtin_idx, tail_idx):
            if idx is not None and idx not in ordered_unique:
                ordered_unique.append(idx)
        return ordered_unique

    @staticmethod
    def _sanitize_request_messages(
        messages: list[dict[str, Any]],
        allowed_keys: frozenset[str],
    ) -> list[dict[str, Any]]:
        """Keep only provider-safe message keys and normalize assistant content."""
        sanitized = []
        for msg in messages:
            clean = {k: v for k, v in msg.items() if k in allowed_keys}
            if clean.get("role") == "assistant" and "content" not in clean:
                clean["content"] = None
            sanitized.append(clean)
        return sanitized

    @staticmethod
    def _stringify_error_detail(value: Any) -> str | None:
        """Return a compact error string for exception payloads and nested causes."""
        if value is None:
            return None
        if isinstance(value, bytes):
            text = value.decode("utf-8", errors="replace")
        elif isinstance(value, (dict, list, tuple)):
            try:
                text = json.dumps(value, ensure_ascii=False)
            except TypeError:
                text = str(value)
        else:
            text = str(value)
        compact = re.sub(r"\s+", " ", text).strip()
        return compact or None

    @classmethod
    def _extract_error_detail(cls, exc: BaseException) -> str | None:
        """Prefer provider/server payloads over generic SDK exception strings."""
        response = getattr(exc, "response", None)
        for candidate in (
            getattr(exc, "doc", None),
            getattr(exc, "body", None),
            getattr(response, "text", None),
            getattr(response, "content", None),
        ):
            detail = cls._stringify_error_detail(candidate)
            if detail:
                return detail[:500]
        return None

    @classmethod
    def _format_exception_summary(cls, exc: BaseException) -> str:
        detail = cls._stringify_error_detail(exc)
        name = exc.__class__.__name__
        if not detail:
            return name
        lowered = detail.lower()
        if lowered == name.lower() or lowered.startswith(f"{name.lower()}:"):
            return detail
        return f"{name}: {detail}"

    @classmethod
    def _format_exception_chain(cls, exc: BaseException, *, max_depth: int = 3) -> str:
        parts: list[str] = []
        seen: set[int] = set()
        current: BaseException | None = exc
        while current is not None and id(current) not in seen and len(parts) < max_depth:
            seen.add(id(current))
            summary = cls._format_exception_summary(current)
            if summary and summary not in parts:
                parts.append(summary)
            current = current.__cause__ or current.__context__
        if not parts:
            return exc.__class__.__name__
        if len(parts) == 1:
            return parts[0]
        return f"{parts[0]}; caused by " + "; caused by ".join(parts[1:])

    @classmethod
    def _error_response(
        cls,
        exc: Exception,
        *,
        prefix: str = "Error calling LLM",
    ) -> LLMResponse:
        """Build an LLM error response without hiding the actionable root cause."""
        detail = cls._extract_error_detail(exc)
        if detail:
            return LLMResponse(content=f"Error: {detail}", finish_reason="error")
        return LLMResponse(
            content=f"{prefix}: {cls._format_exception_chain(exc)}",
            finish_reason="error",
        )

    @abstractmethod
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
        """
        Send a chat completion request.

        Args:
            messages: List of message dicts with 'role' and 'content'.
            tools: Optional list of tool definitions.
            model: Model identifier (provider-specific).
            max_tokens: Maximum tokens in response.
            temperature: Sampling temperature.
            tool_choice: Tool selection strategy ("auto", "required", or specific tool dict).

        Returns:
            LLMResponse with content and/or tool calls.
        """

    @classmethod
    def _is_transient_error(cls, content: str | None) -> bool:
        err = (content or "").lower()
        return any(marker in err for marker in cls._TRANSIENT_ERROR_MARKERS)

    @classmethod
    def _is_transient_response(cls, response: LLMResponse) -> bool:
        """Prefer structured error metadata, fallback to text markers for legacy providers."""
        if response.error_should_retry is not None:
            return bool(response.error_should_retry)

        if response.error_status_code is not None:
            status = int(response.error_status_code)
            if status == 429:
                return cls._is_retryable_429_response(response)
            if status in cls._RETRYABLE_STATUS_CODES or status >= 500:
                return True
            if 400 <= status < 500:
                # Relays sometimes wrap a transient upstream failure in a 400.
                detail = (response.content or "").lower()
                return status == 400 and any(
                    marker in detail for marker in ("upstream request failed", "upstream error")
                )

        kind = (response.error_kind or "").strip().lower()
        if kind in cls._TRANSIENT_ERROR_KINDS:
            return True

        return cls._is_transient_error(response.content)

    @classmethod
    def _is_blank_retryable_response(cls, response: LLMResponse) -> bool:
        """True when a non-error response carries no usable output and is safe to retry.

        Some providers transiently return an empty body (overload, a dropped
        stream that yields zero deltas) with an otherwise-normal finish_reason —
        indistinguishable from a connection blip and worth one bounded retry /
        failover. Deliberate empty completions (content filter, length cutoff,
        tool-call-only turns) are excluded so a deterministic empty is not
        re-requested.
        """
        if response.finish_reason == "error":
            return False  # handled by the existing transient-error path
        if (response.finish_reason or "").strip().lower() in cls._DELIBERATE_EMPTY_FINISH_REASONS:
            return False
        if response.tool_calls:
            return False
        if response.content is not None and response.content.strip():
            return False
        if response.reasoning_content and response.reasoning_content.strip():
            return False
        if response.thinking_blocks:
            return False
        return True

    @staticmethod
    def _normalize_error_token(value: Any) -> str | None:
        if value is None:
            return None
        token = str(value).strip().lower()
        return token or None

    @classmethod
    def _extract_error_type_code(cls, payload: Any) -> tuple[str | None, str | None]:
        data: dict[str, Any] | None = None
        if isinstance(payload, dict):
            data = payload
        elif isinstance(payload, str):
            text = payload.strip()
            if text:
                try:
                    parsed = json.loads(text)
                except Exception:
                    parsed = None
                if isinstance(parsed, dict):
                    data = parsed
        if not isinstance(data, dict):
            return None, None

        error_obj = data.get("error")
        type_value = data.get("type")
        code_value = data.get("code")
        if isinstance(error_obj, dict):
            type_value = error_obj.get("type") or type_value
            code_value = error_obj.get("code") or code_value

        return cls._normalize_error_token(type_value), cls._normalize_error_token(code_value)

    @classmethod
    def _is_retryable_429_response(cls, response: LLMResponse) -> bool:
        type_token = cls._normalize_error_token(response.error_type)
        code_token = cls._normalize_error_token(response.error_code)
        semantic_tokens = {token for token in (type_token, code_token) if token is not None}
        if any(token in cls._NON_RETRYABLE_429_ERROR_TOKENS for token in semantic_tokens):
            return False

        content = (response.content or "").lower()
        if any(marker in content for marker in cls._NON_RETRYABLE_429_TEXT_MARKERS):
            return False

        if any(token in cls._RETRYABLE_429_ERROR_TOKENS for token in semantic_tokens):
            return True
        if any(marker in content for marker in cls._RETRYABLE_429_TEXT_MARKERS):
            return True
        # Unknown 429 defaults to WAIT+retry.
        return True

    @staticmethod
    def _enforce_role_alternation(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Merge consecutive user/assistant turns and drop trailing assistant prefill."""
        if not messages:
            return messages

        merged: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role")
            if (
                merged
                and role not in ("system", "tool")
                and merged[-1].get("role") == role
                and role in ("user", "assistant")
            ):
                prev = merged[-1]
                prev_content = prev.get("content") or ""
                curr_content = msg.get("content") or ""
                if isinstance(prev_content, str) and isinstance(curr_content, str):
                    prev["content"] = "\n\n".join(filter(None, (prev_content, curr_content)))
                elif isinstance(prev_content, list) and isinstance(curr_content, list):
                    # Both are multimodal content lists — concatenate them.
                    prev["content"] = list(prev_content) + list(curr_content)
                elif isinstance(prev_content, list):
                    # prev is list, curr is string — append as text block.
                    prev["content"] = list(prev_content) + [{"type": "text", "text": curr_content}]
                elif isinstance(curr_content, list):
                    # prev is string, curr is list — prepend as text block.
                    prev["content"] = [{"type": "text", "text": prev_content}] + list(curr_content)
                else:
                    merged[-1] = dict(msg)
            else:
                merged.append(dict(msg))

        last_popped: dict[str, Any] | None = None
        while merged and merged[-1].get("role") == "assistant":
            last_popped = merged.pop()

        if (
            merged
            and last_popped is not None
            and not any(message.get("role") in ("user", "tool") for message in merged)
        ):
            recovered = dict(last_popped)
            recovered["role"] = "user"
            merged.append(recovered)

        return merged

    @staticmethod
    def _strip_image_content(messages: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        """Replace image_url blocks with text placeholder. Returns None if no images found."""
        found = False
        result = []
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, list):
                new_content = []
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "image_url":
                        path = (b.get("_meta") or {}).get("path", "")
                        placeholder = image_placeholder_text(path, empty="[image omitted]")
                        new_content.append({"type": "text", "text": placeholder})
                        found = True
                    else:
                        new_content.append(b)
                result.append({**msg, "content": new_content})
            else:
                result.append(msg)
        return result if found else None

    async def _safe_chat(self, **kwargs: Any) -> LLMResponse:
        """Call chat() and convert unexpected exceptions to error responses."""
        try:
            return await self.chat(**kwargs)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return self._error_response(exc)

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
        """Stream a chat completion, calling *on_content_delta* for each text chunk.

        Returns the same ``LLMResponse`` as :meth:`chat`.  The default
        implementation falls back to a non-streaming call and delivers the
        full content as a single delta.  Providers that support native
        streaming should override this method.
        """
        response = await self.chat(
            messages=messages,
            tools=tools,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            tool_choice=tool_choice,
        )
        if on_content_delta and response.content and response.finish_reason != "error":
            await on_content_delta(response.content)
        return response

    async def _safe_chat_stream(self, **kwargs: Any) -> LLMResponse:
        """Call chat_stream() and convert unexpected exceptions to error responses."""
        try:
            return await self.chat_stream(**kwargs)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return self._error_response(exc)

    async def chat_stream_with_retry(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: object = _SENTINEL,
        temperature: object = _SENTINEL,
        reasoning_effort: object = _SENTINEL,
        tool_choice: str | dict[str, Any] | None = None,
        on_content_delta: Callable[[str], Awaitable[None]] | None = None,
        retry_mode: str = "standard",
        on_retry_wait: Callable[[str], Awaitable[None]] | None = None,
    ) -> LLMResponse:
        """Call chat_stream() with retry on transient provider failures."""
        if max_tokens is self._SENTINEL:
            max_tokens = self.generation.max_tokens
        if temperature is self._SENTINEL:
            temperature = self.generation.temperature
        if reasoning_effort is self._SENTINEL:
            reasoning_effort = self.generation.reasoning_effort

        kw: dict[str, Any] = {
            "messages": messages,
            "tools": tools,
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "reasoning_effort": reasoning_effort,
            "tool_choice": tool_choice,
            "on_content_delta": on_content_delta,
        }
        return await self._run_with_retry(
            self._safe_chat_stream,
            kw,
            messages,
            retry_mode=retry_mode,
            on_retry_wait=on_retry_wait,
        )

    async def chat_with_retry(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: object = _SENTINEL,
        temperature: object = _SENTINEL,
        reasoning_effort: object = _SENTINEL,
        tool_choice: str | dict[str, Any] | None = None,
        retry_mode: str = "standard",
        on_retry_wait: Callable[[str], Awaitable[None]] | None = None,
    ) -> LLMResponse:
        """Call chat() with retry on transient provider failures.

        Parameters default to ``self.generation`` when not explicitly passed,
        so callers no longer need to thread temperature / max_tokens /
        reasoning_effort through every layer.
        """
        if max_tokens is self._SENTINEL:
            max_tokens = self.generation.max_tokens
        if temperature is self._SENTINEL:
            temperature = self.generation.temperature
        if reasoning_effort is self._SENTINEL:
            reasoning_effort = self.generation.reasoning_effort

        kw: dict[str, Any] = {
            "messages": messages,
            "tools": tools,
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "reasoning_effort": reasoning_effort,
            "tool_choice": tool_choice,
        }
        return await self._run_with_retry(
            self._safe_chat,
            kw,
            messages,
            retry_mode=retry_mode,
            on_retry_wait=on_retry_wait,
        )

    @classmethod
    def _extract_retry_after(cls, content: str | None) -> float | None:
        text = (content or "").lower()
        patterns = (
            r"retry after\s+(\d+(?:\.\d+)?)\s*(ms|milliseconds|s|sec|secs|seconds|m|min|minutes)?",
            r"try again in\s+(?P<duration>(?:\d+(?:\.\d+)?(?:ms|s|m|h))+)(?!\w)",
            r"try again in\s+(\d+(?:\.\d+)?)\s*(ms|milliseconds|s|sec|secs|seconds|m|min|minutes)",
            r"wait\s+(\d+(?:\.\d+)?)\s*(ms|milliseconds|s|sec|secs|seconds|m|min|minutes)\s*before retry",
            r"retry[_-]?after[\"'\s:=]+(\d+(?:\.\d+)?)",
        )
        for pattern in patterns:
            match = re.search(pattern, text)
            if not match:
                continue
            if duration := match.groupdict().get("duration"):
                seconds = {"h": 3600, "m": 60, "s": 1, "ms": 0.001}
                parts = re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", duration)
                return max(0.1, sum(float(amount) * seconds[unit] for amount, unit in parts))
            value = float(match.group(1))
            unit = match.group(2) if match.re.groups == 2 else None
            # Last pattern has no unit group.  Heuristic: values > 300 are
            # almost certainly milliseconds (e.g. "retry_after": 5000).
            if unit is None:
                unit = "ms" if value > 300 else "s"
            return cls._to_retry_seconds(value, unit)
        return None

    @classmethod
    def _to_retry_seconds(cls, value: float, unit: str | None = None) -> float:
        normalized_unit = (unit or "s").lower()
        if normalized_unit in {"ms", "milliseconds"}:
            return max(0.1, value / 1000.0)
        if normalized_unit in {"m", "min", "minutes"}:
            return max(0.1, value * 60.0)
        return max(0.1, value)

    @classmethod
    def _extract_retry_after_from_headers(cls, headers: Any) -> float | None:
        if not headers:
            return None

        def _header_value(name: str) -> Any:
            if hasattr(headers, "get"):
                value = headers.get(name) or headers.get(name.title())
                if value is not None:
                    return value
            if isinstance(headers, dict):
                for key, value in headers.items():
                    if isinstance(key, str) and key.lower() == name.lower():
                        return value
            return None

        try:
            retry_ms = _header_value("retry-after-ms")
            if retry_ms is not None:
                value = float(retry_ms) / 1000.0
                if value > 0:
                    return value
        except (TypeError, ValueError):
            pass

        retry_after = _header_value("retry-after")
        if retry_after is None:
            return None
        retry_after_text = str(retry_after).strip()
        if not retry_after_text:
            return None
        if re.fullmatch(r"\d+(?:\.\d+)?", retry_after_text):
            return cls._to_retry_seconds(float(retry_after_text), "s")
        try:
            retry_at = parsedate_to_datetime(retry_after_text)
        except Exception:
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        remaining = (retry_at - datetime.now(retry_at.tzinfo)).total_seconds()
        return max(0.1, remaining)

    @classmethod
    def _extract_retry_after_from_response(cls, response: LLMResponse) -> float | None:
        if response.error_retry_after_s is not None and response.error_retry_after_s > 0:
            return response.error_retry_after_s
        if response.retry_after is not None and response.retry_after > 0:
            return response.retry_after
        return cls._extract_retry_after(response.content)

    async def _sleep_with_heartbeat(
        self,
        delay: float,
        *,
        attempt: int,
        persistent: bool,
        on_retry_wait: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        remaining = max(0.0, delay)
        while remaining > 0:
            if on_retry_wait:
                kind = "persistent retry" if persistent else "retry"
                await on_retry_wait(
                    f"Model request failed, {kind} in {max(1, int(round(remaining)))}s "
                    f"(attempt {attempt})."
                )
            chunk = min(remaining, self._RETRY_HEARTBEAT_CHUNK)
            await asyncio.sleep(chunk)
            remaining -= chunk

    async def _run_with_retry(
        self,
        call: Callable[..., Awaitable[LLMResponse]],
        kw: dict[str, Any],
        original_messages: list[dict[str, Any]],
        *,
        retry_mode: str,
        on_retry_wait: Callable[[str], Awaitable[None]] | None,
    ) -> LLMResponse:
        attempt = 0
        select_mode = self._pool_retry_mode.get() if retry_mode == "single_attempt" else None
        if select_mode is not None:
            # The pool resets its token on exit. Consume it here so nested transport calls
            # and concurrent work spawned below cannot claim this invocation's budget.
            self._pool_retry_mode.set(None)
        last_response: LLMResponse | None = None
        last_error_key: str | None = None
        identical_error_count = 0
        delivery = StreamDelivery.track(kw.get("on_content_delta"))
        if delivery is not None:
            kw["on_content_delta"] = delivery
        while True:
            attempt += 1
            response = await call(**kw)
            self._notify_usage_observers(response.usage)
            if delivery is not None and delivery.started:
                return response
            if attempt == 1 and select_mode is not None:
                # Availability may have changed during transport. Select the mode once,
                # retaining the first attempt's response, usage and retry counters.
                retry_mode = select_mode()
            delays = () if retry_mode == "single_attempt" else self._CHAT_RETRY_DELAYS
            persistent = retry_mode == "persistent"
            if response.finish_reason != "error":
                if self._is_blank_retryable_response(response) and attempt <= len(delays):
                    last_response = response
                    delay = delays[min(attempt - 1, len(delays) - 1)]
                    logger.warning(
                        "LLM returned an empty response (attempt {}/{}), retrying in {}s",
                        attempt,
                        len(delays),
                        int(round(delay)),
                    )
                    await self._sleep_with_heartbeat(
                        delay,
                        attempt=attempt,
                        persistent=persistent,
                        on_retry_wait=on_retry_wait,
                    )
                    continue
                return response
            last_response = response
            error_key = (response.content or "").strip().lower() or None
            if error_key and error_key == last_error_key:
                identical_error_count += 1
            else:
                last_error_key = error_key
                identical_error_count = 1 if error_key else 0

            if not self._is_transient_response(response):
                stripped = self._strip_image_content(original_messages)
                if stripped is not None and stripped != kw["messages"]:
                    logger.warning(
                        "Non-transient LLM error with image content, retrying without images"
                    )
                    retry_kw = dict(kw)
                    retry_kw["messages"] = stripped
                    retry_response = await call(**retry_kw)
                    self._notify_usage_observers(retry_response.usage)
                    return retry_response
                return response

            if persistent and identical_error_count >= self._PERSISTENT_IDENTICAL_ERROR_LIMIT:
                logger.warning(
                    "Stopping persistent retry after {} identical transient errors: {}",
                    identical_error_count,
                    (response.content or "")[:120].lower(),
                )
                return response

            if not persistent and attempt > len(delays):
                break

            base_delay = delays[min(attempt - 1, len(delays) - 1)]
            retry_after = self._extract_retry_after_from_response(response)
            if retry_after is None:
                delay = base_delay
            elif not math.isfinite(retry_after) or retry_after > self._MAX_RETRY_AFTER:
                if not persistent:
                    logger.warning(
                        "LLM transient error requested an oversized retry delay; "
                        "stopping standard retries (attempt {}, max {}s): {}",
                        attempt,
                        int(self._MAX_RETRY_AFTER),
                        (response.content or "")[:120].lower(),
                    )
                    return response
                delay = self._PERSISTENT_MAX_DELAY
            else:
                delay = retry_after

            if persistent:
                delay = min(delay, self._PERSISTENT_MAX_DELAY)

            logger.warning(
                "LLM transient error (attempt {}{}), retrying in {}s: {}",
                attempt,
                "+" if persistent and attempt > len(delays) else f"/{len(delays)}",
                int(round(delay)),
                (response.content or "")[:120].lower(),
            )
            await self._sleep_with_heartbeat(
                delay,
                attempt=attempt,
                persistent=persistent,
                on_retry_wait=on_retry_wait,
            )

        if last_response is not None:
            return last_response
        response = await call(**kw)
        self._notify_usage_observers(response.usage)
        return response

    @abstractmethod
    def get_default_model(self) -> str:
        """Get the default model for this provider."""
