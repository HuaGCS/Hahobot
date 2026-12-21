"""Event types for the message bus."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hahobot.session.origin import TurnOrigin


@dataclass
class InboundMessage:
    """Message received from a chat channel."""

    channel: str  # telegram, discord, slack, whatsapp
    sender_id: str  # User identifier
    chat_id: str  # Chat/channel identifier
    content: str  # Message text
    timestamp: datetime = field(default_factory=datetime.now)
    media: list[str] = field(default_factory=list)  # Media URLs
    metadata: dict[str, Any] = field(default_factory=dict)  # Channel-specific data
    session_key_override: str | None = None  # Optional override for thread-scoped sessions

    proactive_origin: "TurnOrigin | None" = (
        None  # Set only by the host for a bound background turn.
    )

    @property
    def session_key(self) -> str:
        """Unique key for session identification."""
        return self.session_key_override or f"{self.channel}:{self.chat_id}"

    @property
    def is_stop(self) -> bool:
        """An exact user stop command may enter even when normal turns are saturated."""
        return self.channel != "system" and self.content.strip().lower() == "/stop"

    @property
    def is_management(self) -> bool:
        """Exact status and restart requests share a bounded management reserve."""
        return self.channel != "system" and self.content.strip().lower() in {"/status", "/restart"}


@dataclass
class OutboundMessage:
    """Message to send to a chat channel."""

    channel: str
    chat_id: str
    content: str
    reply_to: str | None = None
    media: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    buttons: list[list[str]] = field(default_factory=list)
    proactive_origin: "TurnOrigin | None" = (
        None  # Host-bound destination, independent of user metadata.
    )
