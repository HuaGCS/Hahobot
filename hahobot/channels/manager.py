"""Channel manager for coordinating chat channels."""

from __future__ import annotations

import asyncio
import inspect
import uuid
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from loguru import logger

from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus, OutboundDelivery
from hahobot.channels.base import (
    BaseChannel,
    NonRetriableSendError,
    RateLimitedSendError,
    channel_allow_from,
)
from hahobot.config.schema import Config
from hahobot.session.origin import TurnOrigin
from hahobot.utils.restart import (
    RestartNotice,
    consume_restart_notice_from_env,
    format_restart_completed_message,
)

# Retry delays for message sending (exponential backoff: 1s, 2s, 4s)
_SEND_RETRY_DELAYS = (1, 2, 4)
_RESTART_NOTICE_START_TIMEOUT_S = 30.0
_RESTART_NOTICE_START_POLL_S = 0.25


def _runtime_command_capabilities(config: Config) -> set[str]:
    """Return optional chat-command capabilities for the current runtime config."""
    from hahobot.agent.commands.memory import shared_memory_backfill_available
    from hahobot.command.catalog import SHARED_MEMORY_BACKFILL_CAPABILITY

    if shared_memory_backfill_available(config.memory.shared):
        return {SHARED_MEMORY_BACKFILL_CAPABILITY}
    return set()


class ChannelManager:
    """
    Manages chat channels and coordinates message routing.

    Responsibilities:
    - Initialize enabled channels (Telegram, WhatsApp, etc.)
    - Start/stop channels
    - Route outbound messages
    """

    def __init__(self, config: Config, bus: MessageBus):
        self.config = config
        self.bus = bus
        self.channels: dict[str, BaseChannel] = {}
        self._dispatch_task: asyncio.Task | None = None
        self._outbound_queues: dict[str, asyncio.Queue[OutboundDelivery]] = {}
        self._outbound_heads: dict[str, OutboundMessage] = {}

        self._init_channels()

    def _init_channels(self) -> None:
        """Initialize channels discovered via pkgutil scan + entry_points plugins."""
        from hahobot.channels.registry import discover_all

        transcription_provider = self.config.channels.transcription_provider
        transcription_key = self._resolve_transcription_key(transcription_provider)
        transcription_language = self.config.channels.transcription_language

        enabled_names = {
            name
            for name, section in self.config.channels
            if name != "voice_reply" and self._config_field(section, "enabled", False)
        }
        for name, cls in discover_all(enabled_names).items():
            section = getattr(self.config.channels, name, None)
            try:
                instances = self._config_field(section, "instances")
                if instances is not None:
                    if not instances:
                        logger.warning(
                            "{} channel enabled but no instances configured",
                            cls.display_name,
                        )
                        continue

                    for inst in instances:
                        inst_name = self._config_field(inst, "name")
                        if not inst_name:
                            raise ValueError(f'{name}.instances item missing required field "name"')

                        # Session keys use "channel:chat_id", so instance names cannot use ":".
                        channel_name = f"{name}/{inst_name}"
                        if channel_name in self.channels:
                            raise ValueError(f"Duplicate channel instance name: {channel_name}")

                        channel = self._instantiate_channel(cls, inst)
                        channel.name = channel_name
                        self._configure_transcription(
                            channel,
                            provider=transcription_provider,
                            api_key=transcription_key,
                            language=transcription_language,
                        )
                        self.channels[channel_name] = channel
                        logger.info(
                            "{} channel instance enabled: {}",
                            cls.display_name,
                            channel_name,
                        )
                    continue

                channel = self._instantiate_channel(cls, section)
                channel.name = name
                self._configure_transcription(
                    channel,
                    provider=transcription_provider,
                    api_key=transcription_key,
                    language=transcription_language,
                )
                self.channels[name] = channel
                logger.info("{} channel enabled", cls.display_name)
            except Exception as e:
                logger.warning("{} channel not available: {}", name, e)

        self._validate_allow_from()

    @staticmethod
    def _config_field(config: Any, field: str, default: Any = None) -> Any:
        """Read one config field from either a plugin dict or a typed config object."""
        if isinstance(config, Mapping):
            return config.get(field, default)
        return getattr(config, field, default)

    def _configure_transcription(
        self,
        channel: BaseChannel,
        *,
        provider: str,
        api_key: str,
        language: str | None = None,
    ) -> None:
        """Apply shared voice transcription settings to one channel instance."""
        channel.transcription_provider = provider
        channel.transcription_api_key = api_key
        channel.transcription_language = language or None

    def _resolve_transcription_key(self, provider: str) -> str:
        """Pick the API key for the configured transcription provider."""
        providers = getattr(self.config, "providers", None)
        if provider == "openai":
            return getattr(getattr(providers, "openai", None), "api_key", "") or ""
        return getattr(getattr(providers, "groq", None), "api_key", "") or ""

    def _instantiate_channel(self, cls: type[BaseChannel], section: Any) -> BaseChannel:
        """Instantiate a channel, passing optional supported kwargs when available."""
        kwargs: dict[str, Any] = {}
        try:
            params = inspect.signature(cls.__init__).parameters
        except (TypeError, ValueError):
            params = {}

        tools = getattr(self.config, "tools", None)
        if "restrict_to_workspace" in params:
            kwargs["restrict_to_workspace"] = bool(getattr(tools, "restrict_to_workspace", False))
        if "workspace" in params:
            kwargs["workspace"] = getattr(self.config, "workspace_path", None)
        if "command_capabilities" in params:
            kwargs["command_capabilities"] = _runtime_command_capabilities(self.config)

        channel = cls(section, self.bus, **kwargs)
        channel._workspace = getattr(self.config, "workspace_path", None)
        return channel

    def _validate_allow_from(self) -> None:
        for name, ch in self.channels.items():
            if channel_allow_from(ch.config) == []:
                raise SystemExit(
                    f'Error: "{name}" has empty allowFrom (denies all). '
                    f'Set ["*"] to allow everyone, or add specific user IDs.'
                )

    async def drain_outbound_for_workspace_switch(self) -> None:
        """Finish old deliveries before replacing the workspace used to resolve media."""
        if not self.channels:
            return
        dispatcher = self._dispatch_task
        if dispatcher is None or dispatcher.done():
            if (
                not self.bus.outbound.empty()
                or self._outbound_heads
                or any(not queue.empty() for queue in self._outbound_queues.values())
            ):
                raise RuntimeError("Cannot switch workspace with undelivered channel messages")
            return

        drained = asyncio.create_task(self.bus.outbound.join())
        try:
            await asyncio.wait((drained, dispatcher), return_when=asyncio.FIRST_COMPLETED)
            if dispatcher.done():
                raise RuntimeError("Outbound dispatcher stopped during workspace switch")
            await drained
        finally:
            drained.cancel()
            await asyncio.gather(drained, return_exceptions=True)

    def apply_runtime_config(self, config: Config) -> None:
        """Update runtime-configurable manager/channel state in place."""
        self.config = config
        workspace = config.workspace_path
        restrict = bool(getattr(config.tools, "restrict_to_workspace", False))
        transcription_provider = config.channels.transcription_provider
        transcription_key = self._resolve_transcription_key(transcription_provider)
        transcription_language = config.channels.transcription_language
        command_capabilities = _runtime_command_capabilities(config)
        for channel in self.channels.values():
            if hasattr(channel, "_workspace"):
                channel._workspace = Path(workspace).expanduser()
            if hasattr(channel, "_restrict_to_workspace"):
                channel._restrict_to_workspace = restrict
            self._configure_transcription(
                channel,
                provider=transcription_provider,
                api_key=transcription_key,
                language=transcription_language,
            )
            if update_capabilities := getattr(channel, "set_command_capabilities", None):
                update_capabilities(command_capabilities)

    async def _start_channel(self, name: str, channel: BaseChannel) -> None:
        """Start a channel and log any exceptions."""
        try:
            await channel.start()
        except Exception as e:
            logger.error("Failed to start channel {}: {}", name, e)

    async def start_all(self) -> None:
        """Start all channels and the outbound dispatcher."""
        if not self.channels:
            logger.warning("No channels enabled")
            return

        # Start outbound dispatcher
        self._dispatch_task = asyncio.create_task(self._dispatch_outbound())

        # Start channels
        tasks = []
        for name, channel in self.channels.items():
            logger.info("Starting {} channel...", name)
            tasks.append(asyncio.create_task(self._start_channel(name, channel)))

        self._notify_restart_done_if_needed()

        # Wait for all to complete (they should run forever)
        await asyncio.gather(*tasks, return_exceptions=True)

    def _notify_restart_done_if_needed(self) -> asyncio.Task[None] | None:
        """Schedule restart completion after the target channel starts."""
        notice = consume_restart_notice_from_env()
        if not notice:
            return None
        return asyncio.create_task(self._send_restart_notice_when_started(notice))

    async def _send_restart_notice_when_started(
        self,
        notice: RestartNotice,
        *,
        timeout_s: float = _RESTART_NOTICE_START_TIMEOUT_S,
        poll_s: float = _RESTART_NOTICE_START_POLL_S,
    ) -> None:
        """Deliver a restart notice only after the target channel reconnects."""
        target = self.channels.get(notice.channel)
        if target is None:
            logger.warning("Restart notice target channel is not enabled: {}", notice.channel)
            return

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while not target.is_running:
            remaining = deadline - loop.time()
            if remaining <= 0:
                logger.warning(
                    "Restart notice target did not start: {}:{}",
                    notice.channel,
                    notice.chat_id,
                )
                return
            await asyncio.sleep(min(poll_s, remaining))

        await self._send_with_retry(
            target,
            OutboundMessage(
                channel=notice.channel,
                chat_id=notice.chat_id,
                content=format_restart_completed_message(notice.started_at_raw),
                metadata={"_restart_workspace": notice.workspace}
                if notice.channel == "webui"
                else {},
            ),
            deadline=deadline,
        )

    async def stop_all(self) -> None:
        """Stop all channels and the dispatcher."""
        logger.info("Stopping all channels...")

        # Stop dispatcher
        if self._dispatch_task:
            self._dispatch_task.cancel()
            try:
                await self._dispatch_task
            except asyncio.CancelledError:
                pass

        # Stop all channels
        for name, channel in self.channels.items():
            try:
                await channel.stop()
                logger.info("Stopped {} channel", name)
            except Exception as e:
                logger.error("Error stopping {}: {}", name, e)

    async def _dispatch_outbound(self) -> None:
        """Route FIFO deliveries to independent channel-instance workers."""
        logger.info("Outbound dispatcher started")
        queues = self._outbound_queues

        async def deliver(name: str, queue: asyncio.Queue[OutboundDelivery]) -> None:
            def take_next() -> OutboundMessage:
                nonlocal consumed
                msg = queue.get_nowait().take()
                consumed += 1
                return msg

            while True:
                msg = self._outbound_heads.pop(name, None)
                if msg is None:
                    msg = (await queue.get()).take()
                consumed = 1
                try:
                    if msg.metadata.get("_stream_delta") and not msg.metadata.get("_stream_end"):
                        msg, boundary = self._coalesce_stream_deltas(msg, take_next)
                        if boundary:
                            self._outbound_heads[name] = boundary[0]
                            consumed -= 1  # This item belongs to the next delivery.
                    channel = self.channels.get(name)
                    if channel is not None:
                        await self._send_with_retry(channel, msg)
                finally:
                    for _ in range(consumed):
                        queue.task_done()
                        self.bus.outbound.task_done()

        async with asyncio.TaskGroup() as workers:
            started: set[str] = set()

            def worker_queue(name: str) -> asyncio.Queue[OutboundDelivery]:
                if name not in queues:
                    queues[name] = asyncio.Queue(self.bus.outbound.channel_capacity)
                if name not in started:
                    workers.create_task(deliver(name, queues[name]), name=f"outbound:{name}")
                    started.add(name)
                return queues[name]

            for name in queues:
                worker_queue(name)  # Resume queued work after a stop/start.
            while True:
                delivery = await self.bus.outbound.claim()
                msg = delivery.message
                if msg.channel not in self.channels:
                    logger.warning("Unknown channel: {}", msg.channel)
                elif self._outbound_enabled(msg):
                    # The publisher already reserved a slot in this channel's quota.
                    worker_queue(msg.channel).put_nowait(delivery)
                    continue
                delivery.take()
                self.bus.outbound.task_done()

    def _outbound_enabled(self, msg: OutboundMessage) -> bool:
        if not msg.metadata.get("_progress"):
            return True
        if msg.metadata.get("_tool_hint"):
            return self.config.channels.send_tool_hints
        return self.config.channels.send_progress

    def validate_proactive_origin(self, origin: TurnOrigin) -> None:
        """Revalidate private destinations whose audience can change without a new chat ID."""
        if origin.audience == "private" and origin.channel.partition("/")[0] == "matrix":
            channel = self.channels.get(origin.channel)
            permits = getattr(channel, "permits_private_proactive", None)
            if permits is None or not permits(origin.chat_id, origin.peer):
                raise ValueError("Private Matrix delivery audience is no longer confirmed")

    @staticmethod
    async def _send_once(channel: BaseChannel, msg: OutboundMessage) -> None:
        """Send one outbound message without retry policy."""
        if msg.metadata.get("_stream_end") and msg.metadata.get("_merge_next"):
            # A length-recovery boundary keeps the current channel buffer open.
            # If coalescing attached content to the boundary, deliver it as an
            # ordinary delta; a pure boundary requires no channel mutation.
            if not msg.content:
                return
            metadata = dict(msg.metadata)
            metadata["_stream_delta"] = True
            metadata.pop("_stream_end", None)
            metadata.pop("_merge_next", None)
            metadata.pop("_resuming", None)
            await channel.send_delta(msg.chat_id, msg.content, metadata)
            return
        if msg.metadata.get("_stream_delta") or msg.metadata.get("_stream_end"):
            await channel.send_delta(msg.chat_id, msg.content, msg.metadata)
        elif not msg.metadata.get("_streamed"):
            await channel.send(msg)

    def _coalesce_stream_deltas(
        self, first_msg: OutboundMessage, take_next: Callable[[], OutboundMessage]
    ) -> tuple[OutboundMessage, list[OutboundMessage]]:
        """Merge adjacent deltas with identical routing and rendering context."""
        chunks = [first_msg.content]
        metadata = first_msg.metadata
        boundary = []
        while True:
            try:
                next_msg = take_next()
            except asyncio.QueueEmpty:
                break
            next_meta = next_msg.metadata
            # Ordinary end frames finalize already delivered text. Only a merge-next
            # boundary can carry the coalesced text through _send_once as a delta.
            merge_end = next_meta.get("_stream_end") and next_meta.get("_merge_next")
            delta_meta = (
                {
                    k: v
                    for k, v in next_meta.items()
                    if k not in {"_stream_end", "_merge_next", "_resuming"}
                }
                if merge_end
                else next_meta
            )
            if (
                next_msg.channel != first_msg.channel
                or next_msg.chat_id != first_msg.chat_id
                or next_msg.reply_to != first_msg.reply_to
                or next_msg.media
                or next_msg.buttons
                or not next_meta.get("_stream_delta")
                or delta_meta != first_msg.metadata
            ):
                boundary.append(next_msg)
                break
            chunks.append(next_msg.content)
            if merge_end:
                metadata = next_meta
                break

        if len(chunks) == 1:
            return first_msg, boundary
        return replace(first_msg, content="".join(chunks), metadata=dict(metadata)), boundary

    async def _send_with_retry(
        self,
        channel: BaseChannel,
        msg: OutboundMessage,
        *,
        deadline: float | None = None,
    ) -> None:
        """Send a message with retry on failure using exponential backoff.

        When ``deadline`` is set, retry until that monotonic time instead of
        stopping at the configured attempt count. Restart completion delivery
        uses this because a channel can report running just before its transport
        is fully ready.

        Note: CancelledError is re-raised to allow graceful shutdown.
        """
        if msg.metadata.get("_stream_delta") or msg.metadata.get("_stream_end"):
            # Stateful stream adapters may mutate a per-chat buffer before a
            # transport call fails. Keep one stable delivery id across manager
            # retries so adapters can avoid appending the same delta twice.
            msg.metadata.setdefault("_delivery_id", uuid.uuid4().hex)

        max_attempts = max(self.config.channels.send_max_retries, 1)
        attempt = 0

        while True:
            attempt += 1
            try:
                await self._send_once(channel, msg)
                return  # Send succeeded
            except asyncio.CancelledError:
                raise  # Propagate cancellation for graceful shutdown
            except NonRetriableSendError as e:
                logger.error(
                    "Failed to send to {} without retry: {} - {}", msg.channel, type(e).__name__, e
                )
                break
            except Exception as e:
                loop = asyncio.get_running_loop()
                exhausted = attempt >= max_attempts if deadline is None else loop.time() >= deadline
                if exhausted:
                    logger.error(
                        "Failed to send to {} after {} attempts: {} - {}",
                        msg.channel,
                        attempt,
                        type(e).__name__,
                        e,
                    )
                    break
                delay = _SEND_RETRY_DELAYS[min(attempt - 1, len(_SEND_RETRY_DELAYS) - 1)]
                if isinstance(e, RateLimitedSendError):
                    delay = max(delay, e.retry_after)
                if deadline is not None:
                    remaining = deadline - loop.time()
                    if isinstance(e, RateLimitedSendError) and delay > remaining:
                        logger.warning(
                            "Rate limit extends beyond delivery deadline for {}", msg.channel
                        )
                        break
                    delay = min(delay, max(0.0, remaining))
                attempt_label = str(attempt)
                if deadline is None:
                    attempt_label = f"{attempt}/{max_attempts}"
                logger.warning(
                    "Send to {} failed (attempt {}): {}, retrying in {}s",
                    msg.channel,
                    attempt_label,
                    type(e).__name__,
                    delay,
                )
                try:
                    await asyncio.sleep(delay)
                except asyncio.CancelledError:
                    raise  # Propagate cancellation during sleep

        if msg.metadata.get("_stream_end") and not msg.metadata.get("_merge_next"):
            channel.discard_stream(msg.chat_id, msg.metadata)

    def get_channel(self, name: str) -> BaseChannel | None:
        """Get a channel by name."""
        return self.channels.get(name)

    def get_status(self) -> dict[str, Any]:
        """Get status of all channels."""
        return {
            name: {"enabled": True, "running": channel.is_running}
            for name, channel in self.channels.items()
        }

    @property
    def enabled_channels(self) -> list[str]:
        """Get list of enabled channel names."""
        return list(self.channels.keys())
