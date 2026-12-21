"""Agent runner orchestration helpers for AgentLoop."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from loguru import logger

from hahobot.agent.hook import AgentHook
from hahobot.agent.loop_hooks import LoopHookChain, LoopRunHook
from hahobot.agent.runner import AgentRunSpec
from hahobot.agent.tools.context import group_memory_session
from hahobot.bus.events import InboundMessage, OutboundMessage
from hahobot.session.origin import TurnOrigin

if TYPE_CHECKING:
    from hahobot.agent.loop import AgentLoop
    from hahobot.session.manager import Session


@dataclass(slots=True)
class DirectTurnDetails:
    """Runner output for this invocation, excluding previous history and system prompts."""

    tools_used: list[str] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)


_direct_turn: ContextVar[DirectTurnDetails | None] = ContextVar("direct_turn", default=None)


async def capture_direct_result(
    invocation: Awaitable[OutboundMessage | None],
) -> tuple[OutboundMessage | None, DirectTurnDetails]:
    """Capture this task's runner result even if the message tool suppresses its reply."""
    empty = DirectTurnDetails()
    token = _direct_turn.set(empty)
    try:
        response = await invocation
        return response, _direct_turn.get() or empty
    finally:
        _direct_turn.reset(token)


class RunRuntimeManager:
    """Own runner/hook wiring and direct-process entrypoints for one AgentLoop."""

    def __init__(self, loop: AgentLoop) -> None:
        self.loop = loop

    async def run_agent_loop(
        self,
        initial_messages: list[dict[str, Any]],
        on_progress: Callable[..., Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
        *,
        session: Session | None = None,
        channel: str = "cli",
        chat_id: str = "direct",
        message_id: str | None = None,
        persona: str | None = None,
        sender_id: str | None = None,
        record_model_request: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> tuple[str | None, list[str], list[dict[str, Any]], str]:
        """Run the main agent iteration loop and normalize result bookkeeping."""
        result = await self.loop.runner.run(
            self._build_run_spec(
                initial_messages=initial_messages,
                on_progress=on_progress,
                on_stream=on_stream,
                on_stream_end=on_stream_end,
                session=session,
                channel=channel,
                chat_id=chat_id,
                message_id=message_id,
                persona=persona,
                sender_id=sender_id,
                record_model_request=record_model_request,
            )
        )
        if _direct_turn.get() is not None:
            # Replace the task-local value so child tasks cannot mutate their parent's result.
            _direct_turn.set(
                DirectTurnDetails(
                    tools_used=result.tools_used,
                    messages=result.messages[len(initial_messages) :],
                    usage=result.usage,
                )
            )
        self._record_usage_and_logs(result)
        return result.final_content, result.tools_used, result.messages, result.stop_reason

    async def process_direct(
        self,
        content: str,
        *,
        session_key: str = "cli:direct",
        channel: str = "cli",
        chat_id: str = "direct",
        origin: TurnOrigin | None = None,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
    ) -> OutboundMessage | None:
        """Process a message directly and return the outbound payload."""
        async with self.loop.workspace_operation(interrupt=content.strip().lower() == "/stop"):
            await self.loop._connect_mcp()
            if origin is not None:
                if session_key == origin.session_key or not (
                    session_key.startswith(("cron:", "heartbeat:")) or session_key == "heartbeat"
                ):
                    raise ValueError("Proactive execution requires an isolated session key")
                if self.loop.context.find_persona(origin.persona) != origin.persona:
                    raise ValueError(f"Scheduled persona unavailable: {origin.persona}")
                channel, chat_id = origin.channel, origin.chat_id
            msg = InboundMessage(
                channel=channel,
                sender_id="user",
                chat_id=chat_id,
                content=content,
                metadata=origin.route_metadata() if origin else {},
                proactive_origin=origin,
            )
            # A call addressed to a physical chat participates in the same routing as
            # channel admission, including audience-separated and named sessions.
            # Hosts may instead explicitly address a logical SDK, cron or WebUI session.
            if session_key == msg.session_key:
                msg = self.loop._normalize_session_message(msg)
            else:
                msg = replace(msg, session_key_override=session_key)
            dispatch = self.loop._dispatch_runtime_manager()
            key = dispatch.turn_key(msg, msg.session_key)
            if channel != "system" and self.loop._command_router.is_priority(content):
                ctx = self.loop._command_context(
                    replace(msg, session_key_override=key),
                    session=self.loop.sessions.get_or_create(key),
                    key=key,
                )
                return await self.loop._command_router.dispatch_priority(ctx)
            async with dispatch.turn_guard(msg, key):
                if origin is not None:
                    session = self.loop.sessions.get_or_create(key)
                    previous = session.metadata.get("execution_origin")
                    if session.messages and previous != origin.to_dict():
                        session.clear()
                        session.metadata.clear()
                    self.loop._set_session_persona(session, origin.persona)
                    self.loop._set_session_language(session, origin.language)
                    session.metadata.update(
                        audience=origin.audience, execution_origin=origin.to_dict()
                    )
                return await self.loop._process_message(
                    msg,
                    session_key=key,
                    on_progress=on_progress,
                    on_stream=on_stream,
                    on_stream_end=on_stream_end,
                )

    def _build_run_spec(
        self,
        *,
        initial_messages: list[dict[str, Any]],
        on_progress: Callable[..., Awaitable[None]] | None,
        on_stream: Callable[[str], Awaitable[None]] | None,
        on_stream_end: Callable[..., Awaitable[None]] | None,
        session: Session | None,
        channel: str,
        chat_id: str,
        message_id: str | None,
        persona: str | None,
        sender_id: str | None,
        record_model_request: Callable[[list[dict[str, Any]]], None] | None,
    ) -> AgentRunSpec:
        """Build the AgentRunSpec used for one main-loop turn."""
        return AgentRunSpec(
            initial_messages=initial_messages,
            tools=self.loop.tools.for_group_chat()
            if group_memory_session.get()
            else self.loop.tools,
            model=self.loop.model,
            max_iterations=self.loop.max_iterations,
            max_tool_result_chars=self.loop.max_tool_result_chars,
            hook=self._build_hook(
                on_progress=on_progress,
                on_stream=on_stream,
                on_stream_end=on_stream_end,
                session=session,
                channel=channel,
                chat_id=chat_id,
                message_id=message_id,
                persona=persona,
                sender_id=sender_id,
            ),
            error_message="Sorry, I encountered an error calling the AI model.",
            max_iterations_message=(
                f"I reached the maximum number of tool call iterations ({self.loop.max_iterations}) "
                "without completing the task. You can try breaking the task into smaller steps."
            ),
            concurrent_tools=True,
            workspace=self.loop.workspace,
            session_key=session.key if session else None,
            persona=persona,
            context_window_tokens=self.loop.context_window_tokens,
            context_block_limit=self.loop.context_block_limit,
            provider_retry_mode=self.loop.provider_retry_mode,
            progress_callback=on_progress,
            checkpoint_callback=self._checkpoint_callback(session),
            on_model_request=record_model_request,
            language=self.loop._get_session_language(session) if session is not None else None,
        )

    def _build_hook(
        self,
        *,
        on_progress: Callable[..., Awaitable[None]] | None,
        on_stream: Callable[[str], Awaitable[None]] | None,
        on_stream_end: Callable[..., Awaitable[None]] | None,
        session: Session | None,
        channel: str,
        chat_id: str,
        message_id: str | None,
        persona: str | None,
        sender_id: str | None,
    ) -> AgentHook:
        """Build the core loop hook chain for one runner invocation."""
        loop_hook = LoopRunHook(
            prepare_request_messages=self.loop._prepare_request_messages,
            visible_response_text=self.loop._visible_response_text,
            strip_think=self.loop._strip_think,
            tool_hint=self.loop._tool_hint,
            set_tool_context=self.loop._set_tool_context,
            filter_persona_response=self.loop._filter_persona_response,
            update_working_checkpoint=self._working_checkpoint_callback(session),
            on_progress=on_progress,
            on_stream=on_stream,
            on_stream_end=on_stream_end,
            channel=channel,
            chat_id=chat_id,
            message_id=message_id,
            persona=persona,
            session_key=session.key if session else None,
            sender_id=sender_id,
        )
        if self.loop._extra_hooks:
            return LoopHookChain(loop_hook, self.loop._extra_hooks)
        return loop_hook

    def _checkpoint_callback(self, session: Session | None):
        """Build the runner checkpoint callback for one invocation."""

        async def _checkpoint(payload: dict[str, Any]) -> None:
            if session is None:
                return
            self.loop._set_runtime_checkpoint(session, payload)

        return _checkpoint

    def _working_checkpoint_callback(self, session: Session | None):
        """Build the post-iteration working-checkpoint updater."""

        def _update(context) -> None:
            if session is None:
                return
            self.loop._update_working_checkpoint(session, context)

        return _update

    def _record_usage_and_logs(self, result) -> None:
        """Persist last usage counters and emit stable stop-reason logs."""
        self.loop._last_usage = result.usage
        self.loop._usage_turn_count += 1
        normalized_usage = dict(result.usage)
        if not normalized_usage.get("total_tokens"):
            normalized_usage["total_tokens"] = normalized_usage.get(
                "prompt_tokens", 0
            ) + normalized_usage.get("completion_tokens", 0)
        for key, value in normalized_usage.items():
            self.loop._usage_totals[key] = self.loop._usage_totals.get(key, 0) + value
        if result.stop_reason == "max_iterations":
            logger.warning("Max iterations ({}) reached", self.loop.max_iterations)
        elif result.stop_reason in {"error", "content_filter"}:
            logger.error(
                "LLM returned error: {}",
                ((result.error or result.final_content) or "")[:200],
            )
