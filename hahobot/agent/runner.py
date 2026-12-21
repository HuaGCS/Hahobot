"""Shared execution loop for tool-using agents."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from hahobot.agent.hook import AgentHook, AgentHookContext
from hahobot.agent.i18n import text
from hahobot.agent.tools.registry import ToolRegistry
from hahobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from hahobot.utils.helpers import (
    build_assistant_message,
    estimate_message_tokens,
    estimate_prompt_tokens_chain,
    find_legal_message_start,
    maybe_persist_tool_result,
    truncate_text,
)
from hahobot.utils.prompt_templates import render_template
from hahobot.utils.runtime import (
    EMPTY_FINAL_RESPONSE_MESSAGE,
    build_finalization_retry_message,
    build_length_recovery_message,
    ensure_nonempty_tool_result,
    is_blank_text,
    repeated_external_lookup_error,
)

_DEFAULT_ERROR_MESSAGE = "Sorry, I encountered an error calling the AI model."
_MAX_EMPTY_RETRIES = 2
_MAX_LENGTH_RECOVERIES = 3
_SNIP_SAFETY_BUFFER = 1024
_MICROCOMPACT_KEEP_RECENT = 10
_MICROCOMPACT_MIN_CHARS = 500
_COMPACTABLE_TOOLS = frozenset(
    {
        "read_file",
        "exec",
        "grep",
        "glob",
        "web_search",
        "web_fetch",
        "list_dir",
    }
)
_BACKFILL_CONTENT = "[Tool result unavailable — call was interrupted or lost]"


def _restore_outer_whitespace(content: str, original: str | None) -> str:
    """Restore boundary whitespace removed while cleaning a recovered segment."""
    if not content or not original:
        return content
    leading_size = len(original) - len(original.lstrip())
    trailing_size = len(original) - len(original.rstrip())
    leading = original[:leading_size] if leading_size and not content[0].isspace() else ""
    trailing = original[-trailing_size:] if trailing_size and not content[-1].isspace() else ""
    return f"{leading}{content}{trailing}"


@dataclass(slots=True)
class AgentRunSpec:
    """Configuration for a single agent execution."""

    initial_messages: list[dict[str, Any]]
    tools: ToolRegistry
    model: str
    max_iterations: int
    max_tool_result_chars: int = 16_000
    temperature: float | None = None
    max_tokens: int | None = None
    reasoning_effort: str | None = None
    hook: AgentHook | None = None
    error_message: str | None = _DEFAULT_ERROR_MESSAGE
    max_iterations_message: str | None = None
    concurrent_tools: bool = False
    fail_on_tool_error: bool = False
    workspace: Path | None = None
    session_key: str | None = None
    persona: str | None = None
    context_window_tokens: int | None = None
    context_block_limit: int | None = None
    provider_retry_mode: str = "standard"
    progress_callback: Any | None = None
    checkpoint_callback: Any | None = None
    llm_timeout_s: float | None = None
    language: str | None = None
    on_model_request: Callable[[list[dict[str, Any]]], None] | None = None


@dataclass(slots=True)
class AgentRunResult:
    """Outcome of a shared agent execution."""

    final_content: str | None
    messages: list[dict[str, Any]]
    tools_used: list[str] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    stop_reason: str = "completed"
    error: str | None = None
    tool_events: list[dict[str, str]] = field(default_factory=list)


class AgentRunner:
    """Run a tool-capable LLM loop without product-layer concerns."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    async def run(self, spec: AgentRunSpec) -> AgentRunResult:
        hook = spec.hook or AgentHook()
        messages = list(spec.initial_messages)
        final_content: str | None = None
        tools_used: list[str] = []
        usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0}
        error: str | None = None
        stop_reason = "completed"
        tool_events: list[dict[str, str]] = []
        external_lookup_counts: dict[str, int] = {}
        empty_content_retries = 0
        # Segments from one uninterrupted length-recovery chain. Tool work
        # starts a new logical answer and clears the chain.
        length_recovery_parts: list[str] = []

        for iteration in range(spec.max_iterations):
            context = AgentHookContext(
                iteration=iteration,
                messages=messages,
                workspace=spec.workspace,
                session_key=spec.session_key,
                model=spec.model,
                persona=spec.persona,
            )
            # Hooks may append instructions that must survive subsequent iterations.
            await hook.before_iteration(context)
            try:
                model_view = self._backfill_missing_tool_results(context.messages)
                model_view = self._microcompact(model_view)
                model_view = self._apply_tool_result_budget(spec, model_view)
                context.messages = self._snip_history(spec, model_view)
            except Exception as exc:
                logger.warning(
                    "Context governance failed on turn {} for {}: {}; using raw messages",
                    iteration,
                    spec.session_key or "default",
                    exc,
                )
            tool_definitions = spec.tools.get_definitions()
            request_messages = hook.prepare_messages(context, tool_definitions)
            context.messages = messages
            context.request_messages = list(request_messages)
            response = await self._request_model(spec, request_messages, hook, context)

            raw_usage = response.usage or {}
            original_content = response.content
            context.response = response
            context.usage = dict(raw_usage)
            # Drop degenerate tool calls (name=None/"") before they are persisted or
            # executed. A nameless tool_use block cannot run and, once saved, bricks
            # the session on replay (Anthropic 400 "tool_use.name: Input should be a
            # valid string"). Ported from nanobot 8248d075.
            if response.tool_calls and response.finish_reason != "length":
                valid_tool_calls = [tc for tc in response.tool_calls if tc.has_valid_name()]
                if len(valid_tool_calls) != len(response.tool_calls):
                    logger.warning(
                        "Dropped {} tool call(s) with empty/invalid name",
                        len(response.tool_calls) - len(valid_tool_calls),
                    )
                    response.tool_calls = valid_tool_calls
            context.tool_calls = (
                [] if response.finish_reason == "length" else list(response.tool_calls)
            )
            self._accumulate_usage(usage, raw_usage)

            if context.tool_calls and response.finish_reason != "content_filter":
                if hook.wants_streaming():
                    await hook.on_stream_end(context, resuming=True)

                assistant_message = build_assistant_message(
                    response.content or "",
                    tool_calls=[tc.to_openai_tool_call() for tc in response.tool_calls],
                    reasoning_content=response.reasoning_content,
                    thinking_blocks=response.thinking_blocks,
                )
                messages.append(assistant_message)
                tools_used.extend(tc.name for tc in response.tool_calls)
                await self._emit_checkpoint(
                    spec,
                    {
                        "phase": "awaiting_tools",
                        "iteration": iteration,
                        "model": spec.model,
                        "assistant_message": assistant_message,
                        "completed_tool_results": [],
                        "pending_tool_calls": [
                            tc.to_openai_tool_call() for tc in response.tool_calls
                        ],
                    },
                )

                await hook.before_execute_tools(context)

                results, new_events, fatal_error = await self._execute_tools(
                    spec,
                    response.tool_calls,
                    external_lookup_counts,
                )
                tool_events.extend(new_events)
                context.tool_results = list(results)
                context.tool_events = list(new_events)
                if fatal_error is not None:
                    error = f"Error: {type(fatal_error).__name__}: {fatal_error}"
                    final_content = error
                    stop_reason = "tool_error"
                    self._append_final_message(messages, final_content)
                    context.final_content = final_content
                    context.error = error
                    context.stop_reason = stop_reason
                    await hook.after_iteration(context)
                    break
                completed_tool_results: list[dict[str, Any]] = []
                for tool_call, result in zip(response.tool_calls, results, strict=True):
                    tool_message = {
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "name": tool_call.name,
                        "content": self._normalize_tool_result(
                            spec,
                            tool_call.id,
                            tool_call.name,
                            result,
                        ),
                    }
                    messages.append(tool_message)
                    completed_tool_results.append(tool_message)
                await self._emit_checkpoint(
                    spec,
                    {
                        "phase": "tools_completed",
                        "iteration": iteration,
                        "model": spec.model,
                        "assistant_message": assistant_message,
                        "completed_tool_results": completed_tool_results,
                        "pending_tool_calls": [],
                    },
                )
                empty_content_retries = 0
                length_recovery_parts.clear()
                await hook.after_iteration(context)
                continue

            normalized = hook.normalize_content(context, response.content)
            clean = hook.finalize_content(context, normalized)
            stream_closed = False
            if response.finish_reason not in {
                "error",
                "length",
                "content_filter",
            } and is_blank_text(clean):
                empty_content_retries += 1
                if empty_content_retries < _MAX_EMPTY_RETRIES:
                    logger.warning(
                        "Empty response on turn {} for {} ({}/{}); retrying",
                        iteration,
                        spec.session_key or "default",
                        empty_content_retries,
                        _MAX_EMPTY_RETRIES,
                    )
                    if hook.wants_streaming():
                        if length_recovery_parts:
                            context.stream_continues_current_message = True
                            await hook.on_stream_end(context, resuming=True)
                        else:
                            await hook.on_stream_end(context, resuming=False)
                    await hook.after_iteration(context)
                    continue
                logger.warning(
                    "Empty response on turn {} for {} after {} retries; attempting finalization",
                    iteration,
                    spec.session_key or "default",
                    empty_content_retries,
                )
                if hook.wants_streaming():
                    if length_recovery_parts:
                        context.stream_continues_current_message = True
                        await hook.on_stream_end(context, resuming=True)
                    else:
                        await hook.on_stream_end(context, resuming=False)
                        stream_closed = True
                response = await self._request_finalization_retry(spec, request_messages)
                retry_usage = self._usage_dict(response.usage)
                self._accumulate_usage(usage, retry_usage)
                raw_usage = self._merge_usage(raw_usage, retry_usage)
                context.response = response
                context.usage = dict(raw_usage)
                context.tool_calls = list(response.tool_calls)
                original_content = response.content
                normalized = hook.normalize_content(context, response.content)
                clean = hook.finalize_content(context, normalized)

            if response.finish_reason == "content_filter":
                context.tool_calls = []
                stop_reason = "content_filter"
                error = text(spec.language, "response_content_filtered")
                # A tool-free finalization retry can report the filter after
                # the previous empty stream was closed. Deliver its final text.
                stream_closed = False
                if is_blank_text(clean):
                    clean = ("\n\n" if any(length_recovery_parts) else "") + error
                    normalized = original_content = clean

            if not is_blank_text(clean):
                empty_content_retries = 0

            if response.finish_reason == "length":
                # Even syntactically valid arguments may be missing a later field or call.
                # The entire batch must be reissued before any of its tools can run.
                truncated_tools = response.has_tool_calls
                context.tool_calls = []
                if len(length_recovery_parts) < _MAX_LENGTH_RECOVERIES:
                    recovered_segment = _restore_outer_whitespace(clean or "", original_content)
                    length_recovery_parts.append(recovered_segment)
                    logger.info(
                        "Output truncated on turn {} for {} ({}/{}); continuing",
                        iteration,
                        spec.session_key or "default",
                        len(length_recovery_parts),
                        _MAX_LENGTH_RECOVERIES,
                    )
                    if hook.wants_streaming() and not stream_closed:
                        await self._supplement_stream(hook, context, recovered_segment)
                        context.stream_continues_current_message = True
                        await hook.on_stream_end(context, resuming=True)
                    if recovered_segment or not truncated_tools:
                        messages.append(
                            build_assistant_message(
                                normalized,
                                reasoning_content=response.reasoning_content,
                                thinking_blocks=response.thinking_blocks,
                            )
                        )
                    messages.append(
                        build_length_recovery_message(clean or "", truncated_tools=truncated_tools)
                    )
                    context.final_content = clean
                    context.stop_reason = "length_recovery"
                    await hook.after_iteration(context)
                    continue
                if truncated_tools:
                    stop_reason = "length"
                    error = text(spec.language, "response_tool_calls_truncated")
                    tail = "\n\n" if clean or any(length_recovery_parts) else ""
                    clean = normalized = original_content = f"{clean or ''}{tail}{error}"

            terminal_segment = (
                _restore_outer_whitespace(clean, original_content)
                if not is_blank_text(clean)
                else ""
            )
            if (
                hook.wants_streaming()
                and not stream_closed
                and response.finish_reason != "error"
                and terminal_segment
            ):
                # Providers may omit all deltas, emit only hidden reasoning, or
                # stop their delta stream before the returned response is complete.
                # Add only the user-visible suffix that has not already arrived.
                await self._supplement_stream(hook, context, terminal_segment)

            if hook.wants_streaming() and not stream_closed:
                await hook.on_stream_end(context, resuming=False)
            if response.finish_reason == "error":
                final_content = clean or spec.error_message or _DEFAULT_ERROR_MESSAGE
                stop_reason = "error"
                error = final_content
                context.final_content = final_content
                context.error = error
                context.stop_reason = stop_reason
                await hook.after_iteration(context)
                break
            if is_blank_text(clean):
                final_content = EMPTY_FINAL_RESPONSE_MESSAGE
                stop_reason = "empty_final_response"
                error = final_content
                self._append_final_message(messages, final_content)
                context.final_content = final_content
                context.error = error
                context.stop_reason = stop_reason
                await hook.after_iteration(context)
                break

            messages.append(
                build_assistant_message(
                    normalized,
                    reasoning_content=response.reasoning_content,
                    thinking_blocks=response.thinking_blocks,
                )
            )
            await self._emit_checkpoint(
                spec,
                {
                    "phase": "final_response",
                    "iteration": iteration,
                    "model": spec.model,
                    "assistant_message": messages[-1],
                    "completed_tool_results": [],
                    "pending_tool_calls": [],
                },
            )
            if length_recovery_parts:
                final_content = ("".join(length_recovery_parts) + terminal_segment).strip()
            else:
                final_content = clean
            context.final_content = final_content
            context.stop_reason = stop_reason
            context.error = error
            await hook.after_iteration(context)
            break
        else:
            stop_reason = "max_iterations"
            if spec.max_iterations_message:
                terminal_content = spec.max_iterations_message.format(
                    max_iterations=spec.max_iterations,
                )
            else:
                terminal_content = render_template(
                    "agent/max_iterations_message.md",
                    strip=True,
                    max_iterations=spec.max_iterations,
                )
            terminal_tail = ""
            if length_recovery_parts:
                terminal_tail = f"\n\n{terminal_content.lstrip()}"
                final_content = ("".join(length_recovery_parts).rstrip() + terminal_tail).strip()
            else:
                final_content = terminal_content
            self._append_final_message(messages, terminal_content)
            context = AgentHookContext(
                iteration=spec.max_iterations,
                messages=messages,
                workspace=spec.workspace,
                session_key=spec.session_key,
                model=spec.model,
                persona=spec.persona,
            )
            if length_recovery_parts and hook.wants_streaming():
                await self._supplement_stream(hook, context, terminal_tail)
                await hook.on_stream_end(context, resuming=False)
            context.final_content = final_content
            context.stop_reason = stop_reason
            await hook.after_iteration(context)

        return AgentRunResult(
            final_content=final_content,
            messages=messages,
            tools_used=tools_used,
            usage=usage,
            stop_reason=stop_reason,
            error=error,
            tool_events=tool_events,
        )

    def _build_request_kwargs(
        self,
        spec: AgentRunSpec,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "messages": messages,
            "tools": tools,
            "model": spec.model,
            "retry_mode": spec.provider_retry_mode,
            "on_retry_wait": spec.progress_callback,
        }
        if spec.temperature is not None:
            kwargs["temperature"] = spec.temperature
        if spec.max_tokens is not None:
            kwargs["max_tokens"] = spec.max_tokens
        if spec.reasoning_effort is not None:
            kwargs["reasoning_effort"] = spec.reasoning_effort
        return kwargs

    async def _request_model(
        self,
        spec: AgentRunSpec,
        messages: list[dict[str, Any]],
        hook: AgentHook,
        context: AgentHookContext,
    ):
        kwargs = self._build_request_kwargs(
            spec,
            messages,
            tools=spec.tools.get_definitions(),
        )
        wants_streaming = hook.wants_streaming()
        if wants_streaming:

            async def _stream(delta: str) -> None:
                await hook.on_stream(context, delta)
                if delta and not hook.manages_stream_output():
                    context.streamed_content = True
                    context.streamed_text += delta

            coro = self.provider.chat_stream_with_retry(
                **kwargs,
                on_content_delta=_stream,
            )
        else:
            coro = self.provider.chat_with_retry(**kwargs)
        if spec.on_model_request is not None:
            spec.on_model_request(messages)
        return await self._await_provider_response(
            coro,
            self._request_timeout_s(spec, streaming=wants_streaming),
        )

    @staticmethod
    async def _supplement_stream(
        hook: AgentHook,
        context: AgentHookContext,
        expected: str,
    ) -> None:
        """Stream the expected visible suffix that provider deltas did not deliver."""
        delivered = context.streamed_text
        if delivered and not expected.startswith(delivered):
            return
        missing = expected[len(delivered) :]
        if not missing:
            return
        await hook.on_stream_supplement(context, missing)
        if not hook.manages_stream_output():
            context.streamed_content = True
            context.streamed_text += missing

    async def _request_finalization_retry(
        self,
        spec: AgentRunSpec,
        messages: list[dict[str, Any]],
    ):
        retry_messages = list(messages)
        retry_messages.append(build_finalization_retry_message())
        kwargs = self._build_request_kwargs(spec, retry_messages, tools=None)
        coro = self.provider.chat_with_retry(**kwargs)
        return await self._await_provider_response(coro, self._llm_timeout_s(spec))

    @staticmethod
    def _llm_timeout_s(spec: AgentRunSpec) -> float | None:
        timeout_s = spec.llm_timeout_s
        if timeout_s is None:
            raw = (
                os.environ.get("HAHOBOT_LLM_TIMEOUT_S")
                or os.environ.get("NANOBOT_LLM_TIMEOUT_S")
                or "300"
            ).strip()
            try:
                timeout_s = float(raw)
            except (TypeError, ValueError):
                timeout_s = 300.0
        if timeout_s <= 0:
            return None
        return timeout_s

    @classmethod
    def _request_timeout_s(cls, spec: AgentRunSpec, *, streaming: bool) -> float | None:
        """Return the wall-clock timeout for one provider request.

        Streaming clients already enforce an idle timeout, but a stream that emits
        tiny deltas forever still needs an overall bound. Give healthy long-running
        reasoning streams a wider wall-clock budget than non-streaming calls while
        preserving ``HAHOBOT_LLM_TIMEOUT_S=0`` as the global opt-out.
        """
        timeout_s = cls._llm_timeout_s(spec)
        if streaming and timeout_s is not None:
            return max(300.0, timeout_s * 2)
        return timeout_s

    @staticmethod
    async def _await_provider_response(coro, timeout_s: float | None):
        if timeout_s is None:
            return await coro
        try:
            return await asyncio.wait_for(coro, timeout=timeout_s)
        except TimeoutError:
            return LLMResponse(
                content=f"Error calling LLM: timed out after {timeout_s:g}s",
                finish_reason="error",
                error_kind="timeout",
            )

    @staticmethod
    def _usage_dict(usage: dict[str, Any] | None) -> dict[str, int]:
        if not usage:
            return {}
        result: dict[str, int] = {}
        for key, value in usage.items():
            try:
                result[key] = int(value or 0)
            except (TypeError, ValueError):
                continue
        return result

    @staticmethod
    def _accumulate_usage(target: dict[str, int], addition: dict[str, int]) -> None:
        for key, value in addition.items():
            target[key] = target.get(key, 0) + value

    @staticmethod
    def _merge_usage(left: dict[str, int], right: dict[str, int]) -> dict[str, int]:
        merged = dict(left)
        for key, value in right.items():
            merged[key] = merged.get(key, 0) + value
        return merged

    async def _execute_tools(
        self,
        spec: AgentRunSpec,
        tool_calls: list[ToolCallRequest],
        external_lookup_counts: dict[str, int],
    ) -> tuple[list[Any], list[dict[str, str]], BaseException | None]:
        batches = self._partition_tool_batches(spec, tool_calls)
        tool_results: list[tuple[Any, dict[str, str], BaseException | None]] = []
        for batch in batches:
            if spec.concurrent_tools and len(batch) > 1:
                tool_results.extend(
                    await asyncio.gather(
                        *(
                            self._run_tool(spec, tool_call, external_lookup_counts)
                            for tool_call in batch
                        )
                    )
                )
            else:
                for tool_call in batch:
                    tool_results.append(
                        await self._run_tool(spec, tool_call, external_lookup_counts)
                    )

        results: list[Any] = []
        events: list[dict[str, str]] = []
        fatal_error: BaseException | None = None
        for result, event, error in tool_results:
            results.append(result)
            events.append(event)
            if error is not None and fatal_error is None:
                fatal_error = error
        return results, events, fatal_error

    async def _run_tool(
        self,
        spec: AgentRunSpec,
        tool_call: ToolCallRequest,
        external_lookup_counts: dict[str, int],
    ) -> tuple[Any, dict[str, str], BaseException | None]:
        hint = "\n\n[Analyze the error above and try a different approach.]"
        lookup_error = repeated_external_lookup_error(
            tool_call.name,
            tool_call.arguments,
            external_lookup_counts,
        )
        if lookup_error:
            event = {
                "name": tool_call.name,
                "status": "error",
                "detail": "repeated external lookup blocked",
            }
            if spec.fail_on_tool_error:
                return lookup_error + hint, event, RuntimeError(lookup_error)
            return lookup_error + hint, event, None
        try:
            result = await spec.tools.execute(tool_call.name, tool_call.arguments)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            event = {
                "name": tool_call.name,
                "status": "error",
                "detail": str(exc),
            }
            if spec.fail_on_tool_error:
                return f"Error: {type(exc).__name__}: {exc}", event, exc
            return f"Error: {type(exc).__name__}: {exc}", event, None

        if isinstance(result, str) and result.startswith("Error"):
            event = {
                "name": tool_call.name,
                "status": "error",
                "detail": result.replace("\n", " ").strip()[:120],
            }
            if spec.fail_on_tool_error:
                return result + hint, event, RuntimeError(result)
            return result + hint, event, None

        detail = "" if result is None else str(result)
        detail = detail.replace("\n", " ").strip()
        if not detail:
            detail = "(empty)"
        elif len(detail) > 120:
            detail = detail[:120] + "..."
        return result, {"name": tool_call.name, "status": "ok", "detail": detail}, None

    async def _emit_checkpoint(
        self,
        spec: AgentRunSpec,
        payload: dict[str, Any],
    ) -> None:
        callback = spec.checkpoint_callback
        if callback is not None:
            await callback(payload)

    @staticmethod
    def _append_final_message(messages: list[dict[str, Any]], content: str | None) -> None:
        if not content:
            return
        if (
            messages
            and messages[-1].get("role") == "assistant"
            and not messages[-1].get("tool_calls")
        ):
            if messages[-1].get("content") == content:
                return
            messages[-1] = build_assistant_message(content)
            return
        messages.append(build_assistant_message(content))

    def _normalize_tool_result(
        self,
        spec: AgentRunSpec,
        tool_call_id: str,
        tool_name: str,
        result: Any,
    ) -> Any:
        result = ensure_nonempty_tool_result(tool_name, result)
        try:
            content = maybe_persist_tool_result(
                spec.workspace,
                spec.session_key,
                tool_call_id,
                result,
                max_chars=spec.max_tool_result_chars,
            )
        except Exception as exc:
            logger.warning(
                "Tool result persist failed for {} in {}: {}; using raw result",
                tool_call_id,
                spec.session_key or "default",
                exc,
            )
            content = result
        if isinstance(content, str) and len(content) > spec.max_tool_result_chars:
            return truncate_text(content, spec.max_tool_result_chars)
        return content

    @staticmethod
    def _backfill_missing_tool_results(
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Insert synthetic error results for orphaned tool_use blocks."""
        declared: list[tuple[int, str, str]] = []  # (assistant_idx, call_id, name)
        fulfilled: set[str] = set()
        for idx, msg in enumerate(messages):
            role = msg.get("role")
            if role == "assistant":
                for tc in msg.get("tool_calls") or []:
                    if isinstance(tc, dict) and tc.get("id"):
                        name = ""
                        func = tc.get("function")
                        if isinstance(func, dict):
                            name = func.get("name", "")
                        declared.append((idx, str(tc["id"]), name))
            elif role == "tool":
                tid = msg.get("tool_call_id")
                if tid:
                    fulfilled.add(str(tid))

        missing = [(ai, cid, name) for ai, cid, name in declared if cid not in fulfilled]
        if not missing:
            return messages

        updated = list(messages)
        offset = 0
        for assistant_idx, call_id, name in missing:
            insert_at = assistant_idx + 1 + offset
            while insert_at < len(updated) and updated[insert_at].get("role") == "tool":
                insert_at += 1
            updated.insert(
                insert_at,
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": _BACKFILL_CONTENT,
                },
            )
            offset += 1
        return updated

    @staticmethod
    def _microcompact(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Replace old compactable tool results with one-line summaries."""
        compactable_indices: list[int] = []
        for idx, msg in enumerate(messages):
            if msg.get("role") == "tool" and msg.get("name") in _COMPACTABLE_TOOLS:
                compactable_indices.append(idx)

        if len(compactable_indices) <= _MICROCOMPACT_KEEP_RECENT:
            return messages

        stale = compactable_indices[: len(compactable_indices) - _MICROCOMPACT_KEEP_RECENT]
        updated: list[dict[str, Any]] | None = None
        for idx in stale:
            msg = messages[idx]
            content = msg.get("content")
            if not isinstance(content, str) or len(content) < _MICROCOMPACT_MIN_CHARS:
                continue
            name = msg.get("name", "tool")
            summary = f"[{name} result omitted from context]"
            if updated is None:
                updated = [dict(m) for m in messages]
            updated[idx]["content"] = summary

        return updated if updated is not None else messages

    def _apply_tool_result_budget(
        self,
        spec: AgentRunSpec,
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        updated = messages
        for idx, message in enumerate(messages):
            if message.get("role") != "tool":
                continue
            normalized = self._normalize_tool_result(
                spec,
                str(message.get("tool_call_id") or f"tool_{idx}"),
                str(message.get("name") or "tool"),
                message.get("content"),
            )
            if normalized != message.get("content"):
                if updated is messages:
                    updated = [dict(m) for m in messages]
                updated[idx]["content"] = normalized
        return updated

    def _snip_history(
        self,
        spec: AgentRunSpec,
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if not messages or not spec.context_window_tokens:
            return messages

        provider_max_tokens = getattr(
            getattr(self.provider, "generation", None), "max_tokens", 4096
        )
        max_output = (
            spec.max_tokens
            if isinstance(spec.max_tokens, int)
            else (provider_max_tokens if isinstance(provider_max_tokens, int) else 4096)
        )
        budget = spec.context_block_limit or (
            spec.context_window_tokens - max_output - _SNIP_SAFETY_BUFFER
        )
        if budget <= 0:
            return messages

        estimate, _ = estimate_prompt_tokens_chain(
            self.provider,
            spec.model,
            messages,
            spec.tools.get_definitions(),
        )
        if estimate <= budget:
            return messages

        system_messages = [dict(msg) for msg in messages if msg.get("role") == "system"]
        non_system = [dict(msg) for msg in messages if msg.get("role") != "system"]
        if not non_system:
            return messages

        system_tokens = sum(estimate_message_tokens(msg) for msg in system_messages)
        remaining_budget = max(128, budget - system_tokens)
        kept: list[dict[str, Any]] = []
        kept_tokens = 0
        for message in reversed(non_system):
            msg_tokens = estimate_message_tokens(message)
            if kept and kept_tokens + msg_tokens > remaining_budget:
                break
            kept.append(message)
            kept_tokens += msg_tokens
        kept.reverse()

        if kept:
            for i, message in enumerate(kept):
                if message.get("role") == "user":
                    kept = kept[i:]
                    break
            start = find_legal_message_start(kept)
            if start:
                kept = kept[start:]
        # A large final tool batch may exceed the budget by itself. Replaying orphan
        # results (or just the system prompt) would lose the action the model just took.
        if non_system[-1].get("role") == "tool" and not any(m.get("role") == "user" for m in kept):
            user_idx = next(
                (
                    i
                    for i in reversed(range(len(non_system)))
                    if non_system[i].get("role") == "user"
                ),
                None,
            )
            if not kept:
                batch_idx = len(non_system) - 1
                while batch_idx and non_system[batch_idx].get("role") == "tool":
                    batch_idx -= 1
                recent_batch = non_system[batch_idx:]
                if recent_batch[0].get("tool_calls") and not find_legal_message_start(recent_batch):
                    kept = recent_batch
            if user_idx is not None:
                kept = [non_system[user_idx], *kept]
        return system_messages + kept

    def _partition_tool_batches(
        self,
        spec: AgentRunSpec,
        tool_calls: list[ToolCallRequest],
    ) -> list[list[ToolCallRequest]]:
        if not spec.concurrent_tools:
            return [[tool_call] for tool_call in tool_calls]

        batches: list[list[ToolCallRequest]] = []
        current: list[ToolCallRequest] = []
        for tool_call in tool_calls:
            get_tool = getattr(spec.tools, "get", None)
            tool = get_tool(tool_call.name) if callable(get_tool) else None
            can_batch = bool(tool and tool.concurrency_safe)
            if can_batch:
                current.append(tool_call)
                continue
            if current:
                batches.append(current)
                current = []
            batches.append([tool_call])
        if current:
            batches.append(current)
        return batches
