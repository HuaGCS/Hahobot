"""Shared models for memory routing and backend integration."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from hahobot.bus.events import InboundMessage
    from hahobot.session.manager import Session

MemoryAudience = Literal["private", "group"]

_GROUP_CHAT_TYPES = frozenset({"group", "supergroup", "channel", "room", "guild"})
_PRIVATE_CHAT_TYPES = frozenset({"private", "direct", "dm", "single", "c2c", "p2p"})
_PREVIEW_MAX_CHARS = 160


def format_memory_preview(text: str, *, max_chars: int = _PREVIEW_MAX_CHARS) -> str:
    """Collapse a multi-line memory fragment into a single-line human-readable preview."""
    collapsed = " / ".join(line.strip() for line in (text or "").splitlines() if line.strip())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max(1, max_chars - 3)].rstrip() + "..."


def resolve_memory_audience(
    *,
    channel: str | None = None,
    chat_id: str | None = None,
    message_metadata: Mapping[str, Any] | None = None,
    session_metadata: Mapping[str, Any] | None = None,
) -> MemoryAudience:
    """Classify whether a turn belongs to a private 1:1 chat or a multi-user group surface."""
    meta = message_metadata or {}
    base = (channel or "").partition("/")[0]
    route = (chat_id or "").lower()
    chat_type = str(meta.get("chat_type") or "").lower()
    # Prefer positive group evidence over a contradictory private flag. IDs also
    # protect legacy sessions (and thread keys) that predate audience metadata.
    if (
        meta.get("audience") == "group"
        or meta.get("is_group") is True
        or chat_type in _GROUP_CHAT_TYPES
        or (base == "discord" and meta.get("guild_id"))
        or (base == "telegram" and route.partition(":")[0].startswith("-"))
        or (base == "whatsapp" and route.endswith("@g.us"))
        or route.startswith("group:")
        or (base == "weixin" and route.endswith("@chatroom"))
        or (base == "slack" and route.startswith(("c", "g")))
    ):
        return "group"
    if (
        meta.get("audience") == "private"
        or meta.get("is_group") is False
        or chat_type in _PRIVATE_CHAT_TYPES
    ):
        return "private"

    saved = (session_metadata or {}).get("audience")
    if saved in ("private", "group"):
        return saved
    if base == "slack":
        return "private" if route.startswith("d") else "group"
    if base == "feishu":
        # Feishu addresses a DM by its sender's open_id; groups by chat ID.
        return "private" if route.startswith("ou_") else "group"
    if base in {"discord", "matrix", "qq", "wecom", "mochat"}:
        # These route IDs alone do not establish a one-to-one audience.
        return "group"
    return "private"


def is_group_memory_turn(msg: InboundMessage, session: Session | None = None) -> bool:
    """Apply the same audience decision to slash commands and model turns."""
    return (
        resolve_memory_audience(
            channel=msg.channel,
            chat_id=msg.chat_id,
            message_metadata=msg.metadata,
            session_metadata=session.metadata if session is not None else None,
        )
        == "group"
    )


@dataclass(frozen=True, slots=True)
class RecalledMemoryItem:
    """One durable memory fragment actually provided to the model on a turn."""

    id: str
    source: str
    tag: str
    ts: str
    src: str
    preview: str
    # Match complete rendered rows when a hook edits the final request. Only the
    # preview is persisted by to_dict(); full memory text stays on this turn.
    rendered: str = field(default="", repr=False, compare=False)

    @classmethod
    def from_fragment(
        cls, row: Mapping[str, Any], *, source: str, rendered: str = ""
    ) -> RecalledMemoryItem:
        raw_id = str(row.get("id") or "")
        return cls(
            id=raw_id,
            source=source,
            tag=str(row.get("tag") or "legacy"),
            ts=str(row.get("ts") or ""),
            src=str(row.get("src") or "unknown"),
            preview=format_memory_preview(str(row.get("fragment") or "")),
            rendered=rendered,
        )

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "source": self.source,
            "tag": self.tag,
            "ts": self.ts,
            "src": self.src,
            "preview": self.preview,
        }


@dataclass(frozen=True, slots=True)
class MemoryScope:
    """Resolved scope for one memory read/write operation."""

    workspace: Path
    session_key: str
    channel: str
    chat_id: str
    sender_id: str | None
    persona: str
    language: str
    query: str | None = None
    audience: MemoryAudience = "private"


@dataclass(frozen=True, slots=True)
class ResolvedMemoryContext:
    """Prepared memory block ready for prompt injection."""

    block: str = ""
    source: str = "file"
    external_block: str = ""
    items: tuple[RecalledMemoryItem, ...] = ()

    def items_in_prompt(self, system_text: str) -> tuple[RecalledMemoryItem, ...]:
        """Match only the local Memory section of the dispatched system message."""
        if not self.items:
            return ()
        _, marker, remainder = ("\n\n---\n\n" + system_text).partition("\n\n---\n\n# Memory\n\n")
        if not marker:
            return ()
        if remainder.startswith(self.block):
            return self.items
        section, _, _ = remainder.partition("\n\n---\n\n")
        section = "\n" + section + "\n"
        return tuple(
            item for item in self.items if item.rendered and f"\n{item.rendered}\n" in section
        )


@dataclass(frozen=True, slots=True)
class MemoryCommitRequest:
    """Normalized turn payload for future memory backend writes."""

    scope: MemoryScope
    inbound_content: Any | None = None
    outbound_content: str | None = None
    persisted_messages: tuple[dict[str, Any], ...] = ()
