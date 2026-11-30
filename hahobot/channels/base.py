"""Base channel interface for chat platforms."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loguru import logger

from hahobot.bus.events import InboundMessage, OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.streaming import StreamBuffers, stream_buffer_key
from hahobot.config.paths import resolve_workspace_path
from hahobot.utils.delivery import delivery_artifacts_root


class NonRetriableSendError(RuntimeError):
    """Delivery failure that should not enter the manager retry loop."""


class RateLimitedSendError(RuntimeError):
    """Transport throttling with an explicit minimum delay before another attempt."""

    def __init__(self, retry_after: float):
        super().__init__("delivery rate limited")
        self.retry_after = retry_after


def channel_allow_from(config: Any) -> list[str] | None:
    """Read the sender allowlist from a typed config or a raw plugin section."""
    if isinstance(config, Mapping):
        return config.get("allow_from", config.get("allowFrom"))
    return getattr(config, "allow_from", None)


class BaseChannel(ABC):
    """
    Abstract base class for chat channel implementations.

    Each channel (Telegram, Discord, etc.) should implement this interface
    to integrate with the hahobot message bus.
    """

    name: str = "base"
    display_name: str = "Base"
    transcription_provider: str = "groq"
    transcription_api_key: str = ""
    transcription_language: str | None = None
    _stream_bufs: StreamBuffers | None = None
    wait_for_inbound_capacity: bool = False

    @classmethod
    def default_config(cls) -> dict[str, Any] | None:
        """Return the default config payload for onboarding, if the channel provides one."""
        return None

    def __init__(self, config: Any, bus: MessageBus):
        """
        Initialize the channel.

        Args:
            config: Channel-specific configuration.
            bus: The message bus for communication.
        """
        self.config = config
        self.bus = bus
        self._running = False
        self._workspace: Path | None = None

    @property
    def outbound_media_roots(self) -> tuple[Path, ...]:
        """Local files for delivery belong under the active workspace's out directory."""
        return (delivery_artifacts_root(resolve_workspace_path(self._workspace)),)

    def resolve_outbound_media(self, path: str | Path) -> Path | None:
        """Return the canonical regular file that an adapter may hand to its transport."""
        try:
            source = Path(path).expanduser()
            if not source.is_absolute():
                source = resolve_workspace_path(self._workspace) / source
            resolved = source.resolve(strict=True)
            if (
                any(root in resolved.parents for root in self.outbound_media_roots)
                and resolved.is_file()
            ):
                return resolved
        except (OSError, RuntimeError, ValueError):
            pass
        return None

    async def transcribe_audio(self, file_path: str | Path) -> str:
        """Transcribe an audio file via Whisper (OpenAI or Groq). Returns empty string on failure."""
        if not self.transcription_api_key:
            return ""
        try:
            if self.transcription_provider == "openai":
                from hahobot.providers.transcription import OpenAITranscriptionProvider

                provider = OpenAITranscriptionProvider(
                    api_key=self.transcription_api_key,
                    language=self.transcription_language,
                )
            else:
                from hahobot.providers.transcription import GroqTranscriptionProvider

                provider = GroqTranscriptionProvider(
                    api_key=self.transcription_api_key,
                    language=self.transcription_language,
                )
            return await provider.transcribe(file_path)
        except Exception as e:
            logger.warning("{}: audio transcription failed: {}", self.name, e)
            return ""

    async def login(self, force: bool = False) -> bool:
        """
        Perform channel-specific interactive login (e.g. QR code scan).

        Args:
            force: If True, ignore existing credentials and force re-authentication.

        Returns True if already authenticated or login succeeds.
        Override in subclasses that support interactive login.
        """
        return True

    @abstractmethod
    async def start(self) -> None:
        """
        Start the channel and begin listening for messages.

        This should be a long-running async task that:
        1. Connects to the chat platform
        2. Listens for incoming messages
        3. Forwards messages to the bus via _handle_message()
        """

    @abstractmethod
    async def stop(self) -> None:
        """Stop the channel and clean up resources."""

    @abstractmethod
    async def send(self, msg: OutboundMessage) -> None:
        """
        Send a message through this channel.

        Args:
            msg: The message to send.

        Implementations should raise on delivery failure so the channel manager
        can apply any retry policy in one place.
        """

    def discard_stream(self, chat_id: str, metadata: dict[str, Any]) -> None:
        """Release the buffer after the delivery owner abandons a final frame."""
        if self._stream_bufs is not None:
            self._stream_bufs.pop(stream_buffer_key(chat_id, metadata), None)

    async def send_delta(  # noqa: B027 -- intentional no-op default; channels opt in to streaming
        self, chat_id: str, delta: str, metadata: dict[str, Any] | None = None
    ) -> None:
        """Deliver a streaming text chunk.

        Override in subclasses to enable streaming. Implementations should
        raise on delivery failure so the channel manager can retry.

        Streaming contract: ``_stream_delta`` is a chunk, ``_stream_end`` ends
        the current segment, and stateful implementations must key buffers by
        ``_stream_id`` rather than only by ``chat_id``. ``_merge_next`` marks a
        recovery boundary whose next segment continues the same visible message;
        the channel manager keeps that buffer open.
        """

    @property
    def supports_streaming(self) -> bool:
        """True when config enables streaming AND this subclass implements send_delta."""
        cfg = self.config
        streaming = (
            cfg.get("streaming", False)
            if isinstance(cfg, dict)
            else getattr(cfg, "streaming", False)
        )
        return bool(streaming) and type(self).send_delta is not BaseChannel.send_delta

    def is_allowed(self, sender_id: str) -> bool:
        """Check if *sender_id* is permitted.  Empty list → deny all; ``"*"`` → allow all."""
        allow_list = channel_allow_from(self.config)
        if not isinstance(allow_list, list) or not allow_list:
            logger.warning("{}: allow_from is empty — all access denied", self.name)
            return False
        if "*" in allow_list:
            return True
        return str(sender_id) in allow_list

    async def _handle_message(
        self,
        sender_id: str,
        chat_id: str,
        content: str,
        media: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        session_key: str | None = None,
    ) -> bool:
        """
        Handle an incoming message from the chat platform.

        This method checks permissions and forwards to the bus.

        Args:
            sender_id: The sender's identifier.
            chat_id: The chat/channel identifier.
            content: Message text content.
            media: Optional list of media URLs.
            metadata: Optional channel-specific metadata.
            session_key: Optional session key override (e.g. thread-scoped sessions).
        """
        if not self.is_allowed(sender_id):
            logger.warning(
                "Access denied for sender {} on channel {}. "
                "Add them to allowFrom list in config to grant access.",
                sender_id,
                self.name,
            )
            return False

        meta = metadata or {}
        if self.supports_streaming:
            meta = {**meta, "_wants_stream": True}

        msg = InboundMessage(
            channel=self.name,
            sender_id=str(sender_id),
            chat_id=str(chat_id),
            content=content,
            media=media or [],
            metadata=meta,
            session_key_override=session_key,
        )

        if (
            not self.wait_for_inbound_capacity
            and not msg.is_stop
            and not self.bus.inbound.can_accept(msg)
        ):
            self._report_inbound_busy(msg)
            return False
        await self.bus.publish_inbound(msg)
        return True

    def _report_inbound_busy(self, msg: InboundMessage) -> None:
        """Keep the transport reader available for the next message, including /stop."""
        from hahobot.agent.i18n import text

        # Preserve the platform's reply/thread identifiers. Internal stream or
        # progress flags would turn this independent notice into a partial response.
        metadata = {k: v for k, v in msg.metadata.items() if not k.startswith("_")}
        message_id = metadata.get("message_id") or metadata.get("event_id")
        notice = OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=text(metadata.get("language_code"), "channel_inbound_busy"),
            reply_to=str(message_id) if message_id is not None else None,
            metadata=metadata,
        )
        if not self.bus.try_queue_outbound(notice):
            logger.warning(
                "{}: inbound capacity exhausted; could not queue a busy notice", self.name
            )

    @property
    def is_running(self) -> bool:
        """Check if the channel is running."""
        return self._running
