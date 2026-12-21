"""Inbound queue consumption and per-session dispatch helpers."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from contextvars import ContextVar
from typing import TYPE_CHECKING

from loguru import logger

from hahobot.agent.hook_bridge import ExternalHookBridgeBlocked
from hahobot.agent.i18n import text
from hahobot.agent.memory_models import is_group_memory_turn
from hahobot.bus.events import OutboundMessage

if TYPE_CHECKING:
    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.events import InboundMessage
    from hahobot.bus.queue import InboundDelivery

_RESTART_ACK_TIMEOUT_S = 5.0


class DispatchRuntimeManager:
    """Own queue consumption, per-session locking, and streamed dispatch plumbing."""

    def __init__(self, loop: AgentLoop) -> None:
        self.loop = loop
        self.compact_target: ContextVar[str | None] = ContextVar("compact_target", default=None)

    @asynccontextmanager
    async def turn_guard(self, msg: InboundMessage, key: str) -> AsyncIterator[None]:
        """Lock live transcripts in key order, including a slash command's explicit target."""
        keys = {key}
        command, _, args = msg.content.strip().partition(" ")
        target = None
        if msg.channel != "system" and command.lower() == "/compact":
            requested = self.loop._workspace_commands.compact_target(msg, key, args)
            if requested == key or not is_group_memory_turn(msg):
                target = requested
                keys.add(target)
        async with AsyncExitStack() as stack:
            for session_key in sorted(keys):
                await stack.enter_async_context(self.loop.sessions.get_turn_lock(session_key))
            await stack.enter_async_context(self.loop._concurrency_gate or nullcontext())
            token = self.compact_target.set(target)
            try:
                yield
            except asyncio.CancelledError:
                logger.info("Task cancelled for session {}", key)
                session = self.loop.sessions.get_or_create(key)
                restored = self.loop._restore_runtime_checkpoint(session)
                restored = self.loop._restore_pending_user_turn(session) or restored
                if restored:
                    self.loop.sessions.save(session)
                raise
            finally:
                self.compact_target.reset(token)

    def turn_key(self, msg: InboundMessage, key: str) -> str:
        if msg.channel == "system":
            return self.loop._turn_runtime._system_session_key(msg)
        return key

    def admission_key(self, msg: InboundMessage) -> str:
        """Charge the same logical session the dispatcher would select at publication."""
        routed = self.loop._normalize_session_message(msg)
        return self.turn_key(routed, routed.session_key)

    async def run(self) -> None:
        """Run the agent loop, dispatching messages as tasks to stay responsive to /stop."""
        self.loop._running = True
        # Connect MCP servers in the background so a slow/hung server cannot block
        # the consume loop from starting (or stall Ctrl+C shutdown). connect() is
        # idempotent and the per-message path reconnects lazily if needed.
        self.loop._schedule_instance_background(self.loop._connect_mcp())
        logger.info("Agent loop started")

        while self.loop._running:
            if not self.loop.workspace_gate.switching:
                self.loop.auto_compact.schedule_scan_if_due(
                    self.loop._schedule_background, self.active_session_keys
                )
            try:
                async with asyncio.timeout(1.0):
                    admission = await self.loop.bus.inbound.claim()
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                if not self.loop._running or asyncio.current_task().cancelling():
                    raise
                continue
            except Exception as exc:
                logger.warning("Error consuming inbound message: {}, continuing...", exc)
                continue

            msg = admission.message
            try:
                if msg.is_stop:
                    # Earlier FIFO entries are already tracked. Cancel them before
                    # dispatching later messages from the same session.
                    await self._dispatch_priority(msg)
                else:
                    routed = self.loop._normalize_session_message(msg)
                    key = self.turn_key(routed, routed.session_key)
                    task = asyncio.create_task(self._dispatch_queued(admission, key))
                    # Cancellation before the first coroutine step must also return its slot.
                    task.add_done_callback(lambda _, item=admission: self._finish_inbound(item))
                    self._track_inbound(key, task)
                    continue
            except asyncio.CancelledError:
                self._finish_inbound(admission)
                raise
            except Exception:
                logger.exception("Could not dispatch inbound message for {}", msg.session_key)
            self._finish_inbound(admission)

    def _finish_inbound(self, admission: InboundDelivery) -> None:
        admission.release()
        self.loop.bus.inbound.task_done()

    async def _dispatch_priority(self, msg: InboundMessage) -> None:
        async with self.loop.workspace_operation(interrupt=msg.is_stop):
            msg = self.loop._normalize_session_message(msg)
            ctx = self.loop._command_context(
                msg, session=self.loop.sessions.get_or_create(msg.session_key)
            )
            result = await self.loop._command_router.dispatch_priority(ctx)
            if result is not None:
                await self.loop.bus.publish_outbound(result)

    def _track_inbound(self, key: str, task: asyncio.Task) -> None:
        self.loop._active_tasks.setdefault(key, []).append(task)
        task.add_done_callback(lambda done: self.discard_active_task(key, done))

    async def _dispatch_queued(self, admission: InboundDelivery, tracked_key: str) -> None:
        msg = admission.message
        async with self.loop.workspace_operation():
            routed = self.loop._normalize_session_message(msg)
            key = self.turn_key(routed, routed.session_key)
            if key != tracked_key:
                # A workspace cutover can drop a /session use override while queued.
                task = asyncio.current_task()
                self.discard_active_task(tracked_key, task)
                self._track_inbound(key, task)
            if msg.channel != "system" and self.loop._command_router.is_priority(msg.content):
                # Other priority commands bypass model locks but remain bounded
                # until they finish, even when their outbound transport is busy.
                await self._dispatch_priority(routed)
            else:
                await self.loop._dispatch(routed, admission=admission)

    async def handle_stop(self, msg: InboundMessage) -> OutboundMessage | None:
        """Cancel all active tasks and subagents for the session."""
        if msg.session_key_override is None:
            msg = self.loop._normalize_session_message(msg)
        self.loop.exec_approval_store.clear_session(msg.session_key)
        tasks = self.loop._active_tasks.pop(msg.session_key, [])
        cancelled = sum(1 for task in tasks if not task.done() and task.cancel())
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        sub_cancelled = await self.loop.subagents.cancel_by_session(msg.session_key)
        # A cancelled producer may have raced the first clear. Bump the session
        # generation again only after every owned task/subagent has stopped.
        self.loop.exec_approval_store.clear_session(msg.session_key)
        total = cancelled + sub_cancelled
        session = self.loop.sessions.get_or_create(msg.session_key)
        language = self.loop._get_session_language(session)
        content = (
            text(language, "stopped_tasks", count=total)
            if total
            else text(language, "no_active_task")
        )
        reply = OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=content,
            metadata={**msg.metadata, "render_as": "text"},
        )
        if self.loop.bus.queues_outbound:
            if not self.loop.bus.try_queue_outbound(reply):
                logger.warning("Could not queue /stop acknowledgement for {}", msg.channel)
            return None
        return reply

    async def handle_restart(
        self, msg: InboundMessage, *, acknowledgement: str | None = None
    ) -> OutboundMessage | None:
        """Acknowledge the request and hand process replacement to its host."""
        session = self.loop.sessions.get_or_create(msg.session_key)
        language = self.loop._get_session_language(session)
        handler = self.loop.restart_handler
        if handler is None:
            return OutboundMessage(
                msg.channel,
                msg.chat_id,
                text(language, "restart_requires_host"),
                metadata={**msg.metadata, "render_as": "text"},
            )
        reply = OutboundMessage(
            msg.channel,
            msg.chat_id,
            acknowledgement or text(language, "restarting"),
            metadata={**msg.metadata, "render_as": "text"},
        )
        try:
            if self.loop.bus.queues_outbound:
                async with asyncio.timeout(_RESTART_ACK_TIMEOUT_S):
                    await self.loop.bus.publish_outbound(reply)
        except Exception as exc:
            logger.warning(
                "Restart acknowledgement failed for {}: {}", msg.channel, type(exc).__name__
            )
        finally:
            await handler(msg)
        return None if self.loop.bus.queues_outbound else reply

    def discard_active_task(self, session_key: str, task: asyncio.Task) -> None:
        """Remove a finished task from active-task tracking."""
        tasks = self.loop._active_tasks.get(session_key)
        if not tasks:
            return
        if task in tasks:
            tasks.remove(task)
        if not tasks:
            self.loop._active_tasks.pop(session_key, None)

    def active_session_keys(self) -> set[str]:
        """Return session keys that still have an in-flight agent task."""
        active: set[str] = set()
        for key, tasks in list(self.loop._active_tasks.items()):
            live = [task for task in tasks if not task.done()]
            if live:
                if len(live) != len(tasks):
                    self.loop._active_tasks[key] = live
                active.add(key)
                continue
            self.loop._active_tasks.pop(key, None)
        return active

    async def dispatch(
        self, msg: InboundMessage, *, admission: InboundDelivery | None = None
    ) -> None:
        """Process a message: per-session serial, cross-session concurrent."""
        async with self.loop.workspace_operation():
            if (
                msg.channel == "system"
                and msg.metadata.get("_workspace_generation", self.loop.workspace_gate.generation)
                != self.loop.workspace_gate.generation
            ):
                # The old workspace already holds this durable subagent result.
                return
            msg = self.loop._normalize_session_message(msg)
            key = self.turn_key(msg, msg.session_key)
            async with self.turn_guard(msg, key):
                if admission is not None:
                    admission.release()
                try:
                    on_stream, on_stream_end = self._stream_callbacks(msg)
                    response = await self.loop._process_message(
                        msg,
                        session_key=key,
                        on_stream=on_stream,
                        on_stream_end=on_stream_end,
                    )
                    if response is not None:
                        await self.loop.bus.publish_outbound(response)
                    elif msg.channel == "cli":
                        await self.loop.bus.publish_outbound(
                            OutboundMessage(
                                channel=msg.channel,
                                chat_id=msg.chat_id,
                                content="",
                                metadata=msg.metadata or {},
                            )
                        )
                except ExternalHookBridgeBlocked as exc:
                    logger.info("External hook blocked session {}: {}", msg.session_key, exc)
                    await self.loop.bus.publish_outbound(
                        OutboundMessage(
                            channel=msg.channel,
                            chat_id=msg.chat_id,
                            content=str(exc)
                            or text(
                                self.loop._get_session_language(
                                    self.loop.sessions.get_or_create(msg.session_key)
                                ),
                                "generic_error",
                            ),
                        )
                    )
                except Exception:
                    logger.exception("Error processing message for session {}", msg.session_key)
                    await self.loop.bus.publish_outbound(
                        OutboundMessage(
                            channel=msg.channel,
                            chat_id=msg.chat_id,
                            content=text(
                                self.loop._get_session_language(
                                    self.loop.sessions.get_or_create(msg.session_key)
                                ),
                                "generic_error",
                            ),
                        )
                    )

    def track_background_task(self, task: asyncio.Task) -> asyncio.Task:
        """Track a background task until completion."""
        self.loop._background_tasks.add(task)
        task.add_done_callback(self.loop._background_tasks.discard)
        return task

    def schedule_background(self, coro) -> asyncio.Task:
        """Schedule a coroutine as a tracked background task."""
        task = self.loop.workspace_gate.spawn(coro)
        return self.track_background_task(task)

    def _stream_callbacks(self, msg: InboundMessage):
        """Build optional streamed delta/end callbacks for one inbound message."""
        if not msg.metadata.get("_wants_stream"):
            return None, None

        stream_base_id = f"{msg.session_key}:{time.time_ns()}"
        stream_segment = 0

        def _current_stream_id() -> str:
            return f"{stream_base_id}:{stream_segment}"

        async def on_stream(delta: str) -> None:
            meta = dict(msg.metadata or {})
            meta["_stream_delta"] = True
            meta["_stream_id"] = _current_stream_id()
            await self.loop.bus.publish_outbound(
                OutboundMessage(
                    channel=msg.channel,
                    chat_id=msg.chat_id,
                    content=delta,
                    metadata=meta,
                )
            )

        async def on_stream_end(
            *,
            resuming: bool = False,
            merge_next: bool = False,
        ) -> None:
            nonlocal stream_segment
            meta = dict(msg.metadata or {})
            meta["_stream_end"] = True
            meta["_resuming"] = resuming
            if merge_next:
                meta["_merge_next"] = True
            meta["_stream_id"] = _current_stream_id()
            await self.loop.bus.publish_outbound(
                OutboundMessage(
                    channel=msg.channel,
                    chat_id=msg.chat_id,
                    content="",
                    metadata=meta,
                )
            )
            if not merge_next:
                stream_segment += 1

        return on_stream, on_stream_end
