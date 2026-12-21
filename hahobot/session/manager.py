"""Session management for conversation history."""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import os
import shutil
import tempfile
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from loguru import logger

from hahobot.agent.privacy import strip_private_text
from hahobot.config.paths import get_legacy_sessions_dir
from hahobot.session.temporary import is_temporary_session_key
from hahobot.session.workspace import WorkspaceGate
from hahobot.utils.helpers import ensure_dir, find_legal_message_start, safe_filename

if TYPE_CHECKING:
    from hahobot.bus.events import OutboundMessage

SESSION_CACHE_MAX_SIZE = 128
TEMPORARY_SESSION_CACHE_MAX_SIZE = 32
_TURN_RECOVERY_KEYS = {
    "pending_user_turn",
    "runtime_checkpoint",
    "_pending_user_turn",
    "_runtime_checkpoint",
}


@dataclass(frozen=True, slots=True)
class _StorageBinding:
    root: Path
    manager: int
    generation: int


class _TranscriptBinding:
    """Shared by live handles, including snapshots made before deletion or clear."""

    retired = False

    def __deepcopy__(self, memo):
        return self


@dataclass
class Session:
    """A conversation session."""

    key: str  # channel:chat_id
    messages: list[dict[str, Any]] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    metadata: dict[str, Any] = field(default_factory=dict)
    last_consolidated: int = 0  # Number of messages already consolidated to files
    _persisted_message_count: int = field(default=0, init=False, repr=False)
    _persisted_metadata_state: str = field(default="", init=False, repr=False)
    _requires_full_save: bool = field(default=False, init=False, repr=False)
    _transcript: _TranscriptBinding | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _storage_binding: _StorageBinding | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        # Persisted sessions can contain ``"metadata": null`` (or another
        # malformed JSON type). Runtime callers universally treat metadata as a
        # mutable mapping, so normalize it at the boundary instead of crashing
        # much later on ``metadata.get(...)``.
        if not isinstance(self.metadata, dict):
            self.metadata = {}

        # Corrupt metadata could carry a non-integer or out-of-range last_consolidated
        # offset, which would either crash history slicing or silently hide every
        # message (offset past the tail). Reset to a safe value on load/construction.
        # Ported from nanobot 0307ee6 / 13178f3.
        if isinstance(self.last_consolidated, bool) or not isinstance(self.last_consolidated, int):
            self.last_consolidated = 0
        elif not 0 <= self.last_consolidated <= len(self.messages):
            self.last_consolidated = 0

    @staticmethod
    def _annotate_message_time(message: dict[str, Any], content: Any) -> Any:
        """Expose persisted turn timestamps to the model for relative-date reasoning."""
        timestamp = message.get("timestamp")
        if (
            not timestamp
            or message.get("role") not in {"user", "assistant"}
            or not isinstance(content, str)
        ):
            return content
        return f"[Message Time: {timestamp}]\n{content}"

    def add_message(self, role: str, content: str, **kwargs: Any) -> None:
        """Add a message to the session."""
        msg = {"role": role, "content": content, "timestamp": datetime.now().isoformat(), **kwargs}
        self.messages.append(msg)
        self.updated_at = datetime.now()

    def add_visible_reply(
        self,
        response: OutboundMessage,
        *,
        persona: str | None = None,
        delivered_event: str | None = None,
    ) -> None:
        """Record the visible caption and media independently of wire/request metadata."""
        fields: dict[str, Any] = {"media": list(response.media or [])}
        if persona:
            fields["persona"] = persona
        if delivered_event:
            fields["delivered_event"] = delivered_event
        self.add_message("assistant", strip_private_text(response.content), **fields)

    def persona_messages(self, messages: list[dict], *, persona: str | None = None) -> list[dict]:
        """Select model/memory input while preserving foreign reminders in the visible transcript."""
        active = str(persona or self.metadata.get("persona") or "default").casefold()
        return [
            row
            for row in messages
            if not (
                row.get("role") == "assistant"
                and row.get("delivered_event") == "proactive_message"
                and isinstance(author := row.get("persona"), str)
                and author
                and author.casefold() != active
            )
        ]

    def get_history(
        self,
        max_messages: int = 500,
        *,
        include_timestamps: bool = False,
        persona: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return unconsolidated messages for LLM input, aligned to a legal tool-call boundary."""
        unconsolidated = self.persona_messages(
            self.messages[self.last_consolidated :], persona=persona
        )
        sliced = unconsolidated[-max_messages:]

        # Avoid starting mid-turn when possible.
        for i, message in enumerate(sliced):
            if message.get("role") == "user":
                sliced = sliced[i:]
                break

        # Drop orphan tool results at the front.
        start = find_legal_message_start(sliced)
        if start:
            sliced = sliced[start:]

        out: list[dict[str, Any]] = []
        for message in sliced:
            content = message.get("content", "")
            if (
                message.get("delivered_event") == "scene_generated"
                and isinstance(content, str)
                and isinstance(media := message.get("media"), list)
            ):
                # The browser renders the attachment separately; later model turns
                # need its artifact reference alongside the caption.
                content = "\n".join(
                    [content, *(f"[file: {path}]" for path in media if isinstance(path, str))]
                )
            if include_timestamps:
                content = self._annotate_message_time(message, content)
            entry: dict[str, Any] = {"role": message["role"], "content": content}
            for key in ("tool_calls", "tool_call_id", "name", "reasoning_content"):
                if key in message:
                    entry[key] = message[key]
            if message["role"] == "assistant" and isinstance(message.get("thinking_blocks"), list):
                entry["thinking_blocks"] = message["thinking_blocks"]
            out.append(entry)
        return out

    def clear(self) -> None:
        """Clear all messages and reset session to initial state."""
        self.messages = []
        self.metadata.pop("last_memory_recall", None)
        self.last_consolidated = 0
        self.updated_at = datetime.now()
        self._requires_full_save = True

    def retain_recent_legal_suffix(self, max_messages: int) -> None:
        """Keep a legal recent suffix, mirroring get_history boundary rules."""
        if max_messages <= 0:
            self.clear()
            return
        if len(self.messages) <= max_messages:
            return

        start_idx = max(0, len(self.messages) - max_messages)

        # If the cutoff lands mid-turn, extend backward to the nearest user turn.
        while start_idx > 0 and self.messages[start_idx].get("role") != "user":
            start_idx -= 1

        retained = self.messages[start_idx:]

        # Mirror get_history(): avoid persisting orphan tool results at the front.
        start = find_legal_message_start(retained)
        if start:
            retained = retained[start:]

        dropped = len(self.messages) - len(retained)
        self.messages = retained
        self.last_consolidated = max(0, self.last_consolidated - dropped)
        self.updated_at = datetime.now()


class SessionManager:
    """
    Manages conversation sessions.

    Sessions are stored as JSONL files in the sessions directory.
    """

    def __init__(self, workspace: Path):
        self.workspace_gate = WorkspaceGate()
        self._storage_binding = _StorageBinding(workspace.resolve(), id(self), 0)
        self.workspace = workspace
        self.sessions_dir = ensure_dir(self.workspace / "sessions")
        self.legacy_sessions_dir = get_legacy_sessions_dir()
        self._turn_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._transcripts: WeakValueDictionary[str, _TranscriptBinding] = WeakValueDictionary()
        self._cache: OrderedDict[str, Session] = OrderedDict()
        # Evicted sessions that active callers still hold stay discoverable by
        # identity, without keeping inactive sessions alive indefinitely.
        self._overflow_cache: WeakValueDictionary[str, Session] = WeakValueDictionary()
        self._max_cached_sessions = SESSION_CACHE_MAX_SIZE
        # Temporary WebUI chats are deliberately strong, process-local entries:
        # they survive page reloads but never acquire a backing JSONL file.
        self._temporary_sessions: OrderedDict[str, Session] = OrderedDict()

    def get_turn_lock(self, key: str) -> asyncio.Lock:
        """Share the live transcript boundary across turns and compaction."""
        return self._turn_locks.setdefault(key, asyncio.Lock())

    def _remember_temporary(self, session: Session) -> None:
        self._bind(session)
        self._temporary_sessions[session.key] = session
        self._temporary_sessions.move_to_end(session.key)
        while len(self._temporary_sessions) > TEMPORARY_SESSION_CACHE_MAX_SIZE:
            self._temporary_sessions.popitem(last=False)

    def _remember(self, session: Session) -> None:
        """Keep recent sessions strongly cached without duplicating live objects."""
        self._bind(session)
        self._overflow_cache.pop(session.key, None)
        self._cache[session.key] = session
        self._cache.move_to_end(session.key)
        while len(self._cache) > self._max_cached_sessions:
            key, evicted = self._cache.popitem(last=False)
            self._overflow_cache[key] = evicted

    def _bind(self, session: Session) -> None:
        session._storage_binding = self._storage_binding
        binding = self._transcripts.get(session.key)
        if binding is None:
            binding = self._transcripts[session.key] = _TranscriptBinding()
        session._transcript = binding

    def _retire_transcript(self, key: str) -> None:
        binding = self._transcripts.pop(key, None)
        if binding is not None:
            binding.retired = True

    def _cached(self, key: str) -> Session | None:
        session = self._cache.get(key)
        if session is not None:
            self._cache.move_to_end(key)
            return session

        session = self._overflow_cache.get(key)
        if session is not None:
            self._remember(session)
        return session

    def rebind_workspace(self, workspace: Path) -> None:
        """Repoint session storage to a new workspace root."""
        root = workspace.resolve()
        if root != self._storage_binding.root and not self.workspace_gate.idle:
            raise RuntimeError(
                "Cannot rebind session storage while workspace operations are active"
            )
        new_directory = ensure_dir(workspace / "sessions")
        if root != self._storage_binding.root:
            self.workspace_gate.generation += 1
            self._transcripts.clear()
        self._storage_binding = _StorageBinding(root, id(self), self.workspace_gate.generation)
        self.workspace = workspace
        self.sessions_dir = new_directory
        self._cache.clear()
        self._overflow_cache.clear()
        self._temporary_sessions.clear()

    @staticmethod
    def _storage_key(key: str) -> str:
        """Collision-resistant filename stem for a session key.

        The previous scheme, ``safe_filename(key.replace(":", "_"))``, is lossy:
        distinct keys collapse onto the same stem (e.g. ``tg:a_b`` and ``tg:a:b``
        both became ``tg_a_b``), so one session's file silently overwrote another.
        base64url (no padding) is reversible and collision-free.
        Ported from nanobot 463f5367 / cf2f5896 / 00a907c4 / 3ce77633.
        """
        return base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")

    @staticmethod
    def _decode_storage_key(stem: str) -> str | None:
        """Reverse :meth:`_storage_key`: decode a base64url stem back to the key."""
        try:
            padding = 4 - len(stem) % 4
            if padding != 4:
                stem += "=" * padding
            return base64.urlsafe_b64decode(stem).decode("utf-8")
        except Exception:
            return None

    @staticmethod
    def _stored_key_for_path(path: Path) -> str | None:
        """Read the session key recorded in a file's metadata row, if present."""
        try:
            with open(path, encoding="utf-8-sig") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    data = json.loads(line)
                    if data.get("_type") == "metadata":
                        stored = data.get("key")
                        return stored if isinstance(stored, str) else None
                    return None
        except Exception:
            return None
        return None

    def _get_session_path(self, key: str) -> Path:
        """Get the collision-resistant workspace path for a session."""
        return self.sessions_dir / f"{self._storage_key(key)}.jsonl"

    def file_revision(self, key: str) -> tuple[int, int, int] | None:
        """Identify the JSONL revision, including appends after its last metadata row."""
        try:
            stat = self._get_session_path(key).stat()
        except FileNotFoundError:
            return None
        return stat.st_ino, stat.st_size, stat.st_mtime_ns

    def list_session_revisions(
        self, known: Mapping[str, tuple[int, int, int]] | None = None
    ) -> dict[str, tuple[int, int, int]]:
        """List revisions, avoiding metadata reads for already verified unchanged files."""
        revisions = {}
        for path in self.sessions_dir.glob("*.jsonl"):
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            revision = stat.st_ino, stat.st_size, stat.st_mtime_ns
            decoded = self._decode_storage_key(path.stem)
            if (
                decoded
                and known is not None
                and known.get(decoded) == revision
                and self._storage_key(decoded) == path.stem
            ):
                key = decoded
            else:
                # A legacy filename can also be valid base64. Its stored key is authoritative.
                key = self._stored_key_for_path(path) or decoded or path.stem.replace("_", ":", 1)
            revisions[key] = revision
        return revisions

    def refresh_clean_session(self, session: Session) -> bool:
        """Refresh a settled transcript from JSONL without detaching existing references."""
        fresh = self._load(session.key)
        if fresh is None:
            return False
        dirty = (
            session._requires_full_save
            or session._persisted_message_count != len(session.messages)
            or session._persisted_metadata_state != self._metadata_state(session)
        )
        # A repaired JSONL also needs a full save. Accept its recovered rows
        # when they match disk, but never discard an unsaved live mutation.
        if dirty and (
            session.messages != fresh.messages
            or session.metadata != fresh.metadata
            or session.last_consolidated != fresh.last_consolidated
        ):
            return False
        session.created_at = fresh.created_at
        session.updated_at = fresh.updated_at
        session.messages = fresh.messages
        session.metadata = fresh.metadata
        session.last_consolidated = fresh.last_consolidated
        self._mark_persisted(session)
        session._requires_full_save = fresh._requires_full_save
        return True

    def _get_legacy_lossy_path(self, key: str) -> Path:
        """Previous workspace path using the lossy ':' -> '_' replacement scheme."""
        return self.sessions_dir / f"{safe_filename(key.replace(':', '_'))}.jsonl"

    def _get_legacy_session_path(self, key: str) -> Path:
        """Legacy global session path (~/.hahobot/sessions/)."""
        safe_key = safe_filename(key.replace(":", "_"))
        return self.legacy_sessions_dir / f"{safe_key}.jsonl"

    def get_or_create(self, key: str) -> Session:
        """
        Get an existing session or create a new one.

        Args:
            key: Session key (usually channel:chat_id).

        Returns:
            The session.
        """
        if is_temporary_session_key(key):
            session = self._temporary_sessions.get(key)
            if session is None:
                session = Session(key=key)
            self._remember_temporary(session)
            return session

        session = self._cached(key)
        if session is not None:
            return session

        session = self._load(key)
        if session is None:
            session = Session(key=key)

        self._remember(session)
        return session

    def _load(self, key: str) -> Session | None:
        """Load a session from disk."""
        path = self._get_session_path(key)
        if not path.exists():
            # Migrate from older filename schemes, newest-scheme-first. Guard each
            # migration by the file's stored key so a lossy-scheme file shared by two
            # colliding keys is only adopted by its rightful owner (the other key
            # falls through to a fresh session instead of stealing the wrong history).
            for legacy_path, desc in (
                (self._get_legacy_lossy_path(key), "legacy lossy path"),
                (self._get_legacy_session_path(key), "legacy global path"),
            ):
                if legacy_path == path or not legacy_path.exists():
                    continue
                stored_key = self._stored_key_for_path(legacy_path)
                if stored_key and stored_key != key:
                    logger.info(
                        "Skipping migration of {} from {}: file belongs to {}",
                        key,
                        desc,
                        stored_key,
                    )
                    continue
                try:
                    shutil.move(str(legacy_path), str(path))
                    logger.info("Migrated session {} from {}", key, desc)
                    break
                except Exception:
                    logger.exception("Failed to migrate session {}", key)

        if not path.exists():
            return None

        try:
            messages, metadata, created_at, updated_at, last_consolidated, _ = (
                self._read_session_file(path)
            )
            session = self._build_session(
                key,
                path,
                messages=messages,
                metadata=metadata,
                created_at=created_at,
                updated_at=updated_at,
                last_consolidated=last_consolidated,
            )
            self._mark_persisted(session)
            return session
        except Exception as e:
            logger.warning("Failed to load session {}: {}", key, e)
            repaired = self._repair(key)
            if repaired is not None:
                logger.info(
                    "Recovered session {} from corrupt file ({} messages)",
                    key,
                    len(repaired.messages),
                )
            return repaired

    @staticmethod
    def _metadata_state(session: Session) -> str:
        """Serialize metadata fields that require a checkpoint line."""
        return json.dumps(
            {
                "key": session.key,
                "created_at": session.created_at.isoformat(),
                "metadata": session.metadata,
                "last_consolidated": session.last_consolidated,
            },
            ensure_ascii=False,
            sort_keys=True,
        )

    @staticmethod
    def _metadata_line(session: Session) -> dict[str, Any]:
        """Build a metadata checkpoint record."""
        return {
            "_type": "metadata",
            "key": session.key,
            "created_at": session.created_at.isoformat(),
            "updated_at": session.updated_at.isoformat(),
            "metadata": session.metadata,
            "last_consolidated": session.last_consolidated,
        }

    @staticmethod
    def _write_jsonl_line(handle: Any, payload: dict[str, Any]) -> None:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    @staticmethod
    def _parse_iso_datetime(value: Any) -> datetime | None:
        if not isinstance(value, str) or not value:
            return None
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None

    def _read_session_file(
        self,
        path: Path,
        *,
        tolerate_corrupt: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], datetime | None, datetime | None, int, int]:
        messages: list[dict[str, Any]] = []
        metadata: dict[str, Any] = {}
        created_at: datetime | None = None
        updated_at: datetime | None = None
        last_consolidated = 0
        skipped = 0

        with open(path, encoding="utf-8-sig") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    if not tolerate_corrupt:
                        raise
                    skipped += 1
                    continue

                if not isinstance(data, dict):
                    if not tolerate_corrupt:
                        raise ValueError("session JSONL records must be objects")
                    skipped += 1
                    continue

                if data.get("_type") == "metadata":
                    raw_metadata = data.get("metadata", {})
                    metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
                    created_at = self._parse_iso_datetime(data.get("created_at")) or created_at
                    updated_at = self._parse_iso_datetime(data.get("updated_at")) or updated_at
                    last_consolidated = data.get("last_consolidated", 0)
                else:
                    messages.append(data)

        return messages, metadata, created_at, updated_at, last_consolidated, skipped

    def _build_session(
        self,
        key: str,
        path: Path,
        *,
        messages: list[dict[str, Any]],
        metadata: dict[str, Any],
        created_at: datetime | None,
        updated_at: datetime | None,
        last_consolidated: int,
    ) -> Session:
        resolved_created_at = created_at or datetime.now()
        resolved_updated_at = updated_at or datetime.fromtimestamp(path.stat().st_mtime)
        if resolved_updated_at < resolved_created_at:
            resolved_updated_at = resolved_created_at

        return Session(
            key=key,
            messages=messages,
            created_at=resolved_created_at,
            updated_at=resolved_updated_at,
            metadata=metadata,
            last_consolidated=last_consolidated,
        )

    def _mark_persisted(self, session: Session) -> None:
        session._persisted_message_count = len(session.messages)
        session._persisted_metadata_state = self._metadata_state(session)
        session._requires_full_save = False

    def _rewrite_session_file(self, path: Path, session: Session) -> None:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                self._write_jsonl_line(f, self._metadata_line(session))
                for msg in session.messages:
                    self._write_jsonl_line(f, msg)
            os.replace(tmp_path, path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        self._mark_persisted(session)

    def _repair(self, key: str, *, path: Path | None = None) -> Session | None:
        """Recover valid lines from a partially written or corrupt JSONL session.

        ``path`` may be passed explicitly so ``list_sessions`` can repair the actual
        on-disk file even when its stem does not round-trip to *key*.
        """
        if path is None:
            path = self._get_session_path(key)
        if not path.exists():
            return None

        try:
            messages, metadata, created_at, updated_at, last_consolidated, skipped = (
                self._read_session_file(path, tolerate_corrupt=True)
            )
            if skipped:
                logger.warning("Skipped {} corrupt lines in session {}", skipped, key)
            if (
                not messages
                and not metadata
                and created_at is None
                and updated_at is None
                and last_consolidated == 0
            ):
                return None

            session = self._build_session(
                key,
                path,
                messages=messages,
                metadata=metadata,
                created_at=created_at,
                updated_at=updated_at,
                last_consolidated=last_consolidated,
            )
            session._requires_full_save = True
            return session
        except Exception as e:
            logger.warning("Repair failed for session {}: {}", key, e)
            return None

    def save_visible_exchange(
        self,
        session: Session,
        request_text: str,
        response: OutboundMessage,
        *,
        persona: str,
        delivered_event: str,
    ) -> None:
        """Publish a completed command and its reply together under the caller's turn lock."""
        if is_temporary_session_key(session.key):
            return
        start = len(session.messages)
        previous_update = session.updated_at
        previously_dirty = session._requires_full_save
        try:
            session.add_message("user", strip_private_text(request_text))
            session.add_visible_reply(response, persona=persona, delivered_event=delivered_event)
            # A short-circuited command has no early-persisted user turn to recover.
            # Its two records must also appear together after a disk/replace failure.
            session._requires_full_save = True
            self.save(session)
        except BaseException:
            del session.messages[start:]
            session.updated_at = previous_update
            session._requires_full_save = previously_dirty
            raise

    def save(self, session: Session) -> None:
        """Save a session to the workspace that admitted it."""
        if session._transcript is not None and session._transcript.retired:
            raise ValueError("Session has been cleared or deleted")
        owner = session._storage_binding
        if owner is not None and (
            owner.root != self._storage_binding.root
            or owner.manager == id(self)
            and owner.generation != self.workspace_gate.generation
        ):
            raise ValueError("Session belongs to a different workspace generation")
        if is_temporary_session_key(session.key):
            self._remember_temporary(session)
            return

        path = self._get_session_path(session.key)
        metadata_state = self._metadata_state(session)
        needs_full_rewrite = (
            session._requires_full_save
            or not path.exists()
            or session._persisted_message_count > len(session.messages)
        )

        if needs_full_rewrite:
            session.updated_at = datetime.now()
            self._rewrite_session_file(path, session)
        else:
            new_messages = session.messages[session._persisted_message_count :]
            metadata_changed = metadata_state != session._persisted_metadata_state

            if new_messages or metadata_changed:
                session.updated_at = datetime.now()
                with open(path, "a", encoding="utf-8") as f:
                    for msg in new_messages:
                        self._write_jsonl_line(f, msg)
                    if metadata_changed:
                        self._write_jsonl_line(f, self._metadata_line(session))
                self._mark_persisted(session)

        self._remember(session)

    def invalidate(self, key: str) -> None:
        """Remove a session from the in-memory cache."""
        if is_temporary_session_key(key):
            # There is no disk copy to reload. Keep the live object until the
            # user explicitly closes it or the gateway process exits.
            return
        self._cache.pop(key, None)
        self._overflow_cache.pop(key, None)

    def clear_session(self, key: str) -> None:
        """Reset a settled conversation while retaining its persona and preferences."""
        source = self.get_or_create(key)
        discarded = _TURN_RECOVERY_KEYS | {"working_checkpoint", "_last_summary"}
        cleared = Session(
            key=key,
            created_at=source.created_at,
            metadata={k: v for k, v in source.metadata.items() if k not in discarded},
        )
        self.replace_session(cleared)

    def replace_session(self, replacement: Session) -> None:
        """Save the new transcript before retiring handles to the previous one."""
        replacement._requires_full_save = True
        self.save(replacement)
        self._retire_transcript(replacement.key)
        self._bind(replacement)

    def fork_session(self, source_key: str, fork_key: str) -> None:
        """Persist an independent snapshot without giving the copy a pending turn."""
        if self._cached(fork_key) is not None or self._get_session_path(fork_key).exists():
            raise FileExistsError(f"Session already exists: {fork_key}")
        source = self.get_or_create(source_key)
        fork = Session(
            key=fork_key,
            messages=copy.deepcopy(source.messages),
            metadata=copy.deepcopy(source.metadata),
            last_consolidated=source.last_consolidated,
        )
        for marker in _TURN_RECOVERY_KEYS:
            fork.metadata.pop(marker, None)
        working = fork.metadata.get("working_checkpoint")
        if isinstance(working, dict) and working.get("status") in ("pending", "running"):
            fork.metadata.pop("working_checkpoint")
        self.save(fork)

    def delete_session(self, key: str) -> bool:
        """Delete a session's persisted file(s) and drop it from the cache.

        Removes the primary storage file plus both legacy path variants (lossy
        workspace stem and the legacy global dir) so a deleted session cannot
        reappear via :meth:`list_sessions`. Returns True if any file was removed.
        """
        if is_temporary_session_key(key):
            self._retire_transcript(key)
            return self._temporary_sessions.pop(key, None) is not None

        removed = False
        # Remove legacy locations first so a failed unlink cannot resurrect old
        # history through the migration path after the primary file is deleted.
        primary = self._get_session_path(key)
        for path in (self._get_legacy_lossy_path(key), self._get_legacy_session_path(key), primary):
            if path != primary and path.exists():
                stored_key = self._stored_key_for_path(path)
                if stored_key and stored_key != key:
                    continue
            try:
                path.unlink()
                removed = True
            except FileNotFoundError:
                continue
        self.invalidate(key)
        self._retire_transcript(key)
        return removed

    def list_sessions(self) -> list[dict[str, Any]]:
        """
        List all sessions.

        Returns:
            List of session info dicts.
        """
        sessions = []

        for path in self.sessions_dir.glob("*.jsonl"):
            # Prefer the reversible base64url stem; fall back to the old lossy scheme
            # for files written before the storage-key migration.
            fallback_key = self._decode_storage_key(path.stem) or path.stem.replace("_", ":", 1)
            try:
                created_at = None
                key = fallback_key
                with open(path, encoding="utf-8-sig") as f:
                    first_line = f.readline().strip()
                    if first_line:
                        data = json.loads(first_line)
                        if data.get("_type") == "metadata":
                            key = data.get("key") or key
                            created_at = data.get("created_at")

                if is_temporary_session_key(str(key)):
                    continue

                # Incremental saves append messages without rewriting the first metadata line,
                # so use file mtime as the session's latest activity timestamp.
                sessions.append(
                    {
                        "key": key,
                        "created_at": created_at,
                        "updated_at": datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
                        "path": str(path),
                    }
                )
            except Exception:
                repaired = self._repair(fallback_key, path=path)
                if repaired is not None:
                    sessions.append(
                        {
                            "key": repaired.key,
                            "created_at": repaired.created_at.isoformat(),
                            "updated_at": datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
                            "path": str(path),
                        }
                    )
                continue

        return sorted(sessions, key=lambda x: x.get("updated_at", ""), reverse=True)

    def list_temporary_sessions(self) -> list[dict[str, Any]]:
        """List live in-memory WebUI chats without exposing them as saved sessions."""
        return sorted(
            (
                {
                    "key": session.key,
                    "created_at": session.created_at.isoformat(),
                    "updated_at": session.updated_at.isoformat(),
                    "path": None,
                    "temporary": True,
                }
                for session in self._temporary_sessions.values()
            ),
            key=lambda item: item["updated_at"],
            reverse=True,
        )
