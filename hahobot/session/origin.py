"""Persistable conversation identity for work that runs after the initiating turn."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any

from hahobot.agent.i18n import resolve_language
from hahobot.agent.memory_models import MemoryAudience, resolve_memory_audience
from hahobot.agent.personas import DEFAULT_PERSONA, normalize_persona_name
from hahobot.bus.events import OutboundMessage
from hahobot.session.temporary import is_temporary_session_key, is_temporary_webui_target

if TYPE_CHECKING:
    from hahobot.session.manager import Session


_INTERNAL_SESSION_PREFIXES = ("heartbeat:", "cron:", "api:", "system:")
_INTERNAL_SESSION_KEYS = {"heartbeat", "dream"}


def is_internal_session_key(key: str) -> bool:
    """Return True for scheduler/system sessions that should stay hidden by default."""
    return key in _INTERNAL_SESSION_KEYS or key.startswith(_INTERNAL_SESSION_PREFIXES)


@dataclass(frozen=True, slots=True)
class TurnOrigin:
    """A logical conversation and its physical delivery route in the current workspace."""

    session_key: str
    channel: str
    chat_id: str
    persona: str
    language: str
    audience: MemoryAudience
    thread: str | int | None = None
    thread_parent: str | None = None
    peer: str | None = None  # Original partner in a verified Matrix DM.

    def __post_init__(self) -> None:
        if not all(
            isinstance(v, str) and v
            for v in (self.session_key, self.channel, self.chat_id, self.language)
        ):
            raise ValueError("Incomplete proactive source or target")
        if not normalize_persona_name(self.persona) or self.audience not in ("private", "group"):
            raise ValueError("Invalid proactive persona or audience")
        if is_temporary_session_key(self.session_key) or is_temporary_webui_target(
            self.channel, self.chat_id
        ):
            raise ValueError("Temporary chats cannot own proactive work")
        if self.audience != resolve_memory_audience(
            channel=self.channel, chat_id=self.chat_id, message_metadata={"audience": self.audience}
        ):
            raise ValueError("Proactive audience conflicts with the physical destination")
        if self.thread is not None and type(self.thread) not in (str, int):
            raise ValueError("Invalid proactive thread")
        if any(v is not None and not isinstance(v, str) for v in (self.thread_parent, self.peer)):
            raise ValueError("Invalid proactive thread parent or peer")

    @classmethod
    def from_session(
        cls,
        session: Session,
        *,
        channel: str,
        chat_id: str,
        metadata: Mapping[str, Any] | None = None,
        sender_id: str | None = None,
    ) -> TurnOrigin:
        meta = metadata or {}
        base = channel.partition("/")[0]
        audience = resolve_memory_audience(
            channel=channel,
            chat_id=chat_id,
            message_metadata=meta,
            session_metadata=session.metadata,
        )
        thread = parent = None
        if base == "telegram":
            thread = meta.get("message_thread_id")
        elif base == "matrix":
            thread = meta.get("thread_root_event_id")
            parent = meta.get("thread_reply_to_event_id") or thread
        elif base == "feishu":
            thread = meta.get("thread_id")
            if thread:
                parent = meta.get("root_id") or meta.get("message_id")
        elif base == "slack" and isinstance(slack := meta.get("slack"), dict):
            if slack.get("channel_type") != "im":
                thread = slack.get("thread_ts")
        return cls(
            session.key,
            channel,
            chat_id,
            session.metadata.get("persona") or DEFAULT_PERSONA,
            resolve_language(session.metadata.get("language")),
            audience,
            thread,
            parent,
            sender_id if base == "matrix" and audience == "private" else None,
        )

    @classmethod
    def for_saved_session(cls, session: Session) -> TurnOrigin | None:
        """Restore an observed route. Legacy plain channel:chat sessions remain usable."""
        if is_temporary_session_key(session.key):
            return None
        saved = session.metadata.get("proactive_origin")
        if saved is not None:
            try:
                origin = cls.from_dict(saved)
            except (ValueError, TypeError):
                return None
            if origin.session_key != session.key:
                return None  # Forked/copied metadata cannot redirect the new conversation.
            return replace(
                origin,
                persona=session.metadata.get("persona") or DEFAULT_PERSONA,
                language=resolve_language(session.metadata.get("language")),
                audience=session.metadata.get("audience", origin.audience),
            )
        channel, sep, chat = session.key.partition(":")
        if (
            not sep
            or not channel
            or not chat
            or channel in {"cron", "system", "heartbeat", "unified"}
        ):
            return None
        base = channel.partition("/")[0]
        if any(marker in chat for marker in (":session:", ":thread:", ":topic:", ":audience:")):
            return None
        if base == "slack" and ":" in chat:
            return None
        return cls.from_session(session, channel=channel, chat_id=chat)

    @classmethod
    def from_dict(cls, value: dict) -> TurnOrigin:
        if not isinstance(value, dict):
            raise ValueError("Invalid stored proactive origin")
        return cls(**value)

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}

    def route_metadata(self) -> dict[str, Any]:
        """Only persist routing fields. Never carry arbitrary inbound metadata to jobs.json."""
        meta: dict[str, Any] = {"audience": self.audience}
        base = self.channel.partition("/")[0]
        if base == "matrix" and self.audience == "private":
            meta["_proactive_private_peer"] = self.peer or ""
        if self.thread:
            if base == "telegram":
                meta["message_thread_id"] = self.thread
            elif base == "matrix":
                meta.update(
                    thread_root_event_id=self.thread,
                    thread_reply_to_event_id=self.thread_parent or self.thread,
                )
            elif base == "feishu":
                meta.update(thread_id=self.thread, root_id=self.thread_parent)
            elif base == "slack":
                meta["slack"] = {"thread_ts": self.thread}
        return meta

    def outbound(self, result: OutboundMessage) -> OutboundMessage:
        """Route the final text/media/buttons together and label the originating persona."""
        metadata = self.route_metadata()
        metadata["proactive_persona"] = self.persona
        if "render_as" in result.metadata:
            metadata["render_as"] = result.metadata["render_as"]
        return replace(
            result,
            channel=self.channel,
            chat_id=self.chat_id,
            reply_to=None,
            metadata=metadata,
            proactive_origin=self,
        )
