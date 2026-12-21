"""Session archive routing and token-budgeted memory consolidation."""

from __future__ import annotations

import asyncio
import contextvars
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from hahobot.agent.history_archive import ArchiveBatch, HistoryArchiveStore
from hahobot.agent.i18n import DEFAULT_LANGUAGE, resolve_language
from hahobot.agent.memory_models import resolve_memory_audience
from hahobot.agent.memory_store import MemoryStore
from hahobot.agent.personas import DEFAULT_PERSONA, persona_workspace, resolve_persona_name
from hahobot.session.temporary import is_temporary_session_key
from hahobot.utils.helpers import estimate_message_tokens, estimate_prompt_tokens_chain

if TYPE_CHECKING:
    from hahobot.providers.base import LLMProvider
    from hahobot.session.manager import Session, SessionManager


class Consolidator:
    """Lightweight consolidation: summarizes evicted messages into history.jsonl."""

    _MAX_CONSOLIDATION_ROUNDS = 5
    _MAX_ARCHIVE_ATTEMPTS = 3

    _SAFETY_BUFFER = 1024  # extra headroom for tokenizer estimation drift

    def __init__(
        self,
        store: MemoryStore,
        provider: LLMProvider,
        model: str,
        sessions: SessionManager,
        context_window_tokens: int,
        build_messages: Callable[..., list[dict[str, Any]]],
        get_tool_definitions: Callable[[], list[dict[str, Any]]],
        max_completion_tokens: int = 4096,
    ):
        self.store = store
        self.workspace = store.workspace
        self.provider = provider
        self.model = model
        self.sessions = sessions
        self.context_window_tokens = context_window_tokens
        self.max_completion_tokens = max_completion_tokens
        self._build_messages = build_messages
        self._get_tool_definitions = get_tool_definitions
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        self._stores: dict[Path, MemoryStore] = {}
        self._active_store: contextvars.ContextVar[MemoryStore | None] = contextvars.ContextVar(
            "memory_consolidation_store",
            default=None,
        )
        self._group_archive = contextvars.ContextVar("group_archive", default=False)
        self._archive_callbacks: contextvars.ContextVar[Callable[[dict[str, Any]], None] | None] = (
            contextvars.ContextVar("memory_archive_callback", default=None)
        )
        self._archive_stores: dict[Path, HistoryArchiveStore] = {}

    def _get_persona(self, session: Session) -> str:
        """Resolve the active persona for a session."""
        return (
            resolve_persona_name(self.workspace, session.metadata.get("persona")) or DEFAULT_PERSONA
        )

    def _get_language(self, session: Session) -> str:
        """Resolve the active language for a session."""
        metadata = getattr(session, "metadata", {})
        raw = metadata.get("language") if isinstance(metadata, dict) else DEFAULT_LANGUAGE
        return resolve_language(raw)

    def _get_store(self, session: Session) -> MemoryStore:
        """Return the memory store associated with the active persona."""
        store_root = persona_workspace(self.workspace, self._get_persona(session))
        return self._stores.setdefault(
            store_root, MemoryStore(store_root, root_workspace=self.workspace)
        )

    def _get_default_store(self) -> MemoryStore:
        """Return the default persona store for session-less consolidation contexts."""
        store_root = persona_workspace(self.workspace, DEFAULT_PERSONA)
        return self._stores.setdefault(
            store_root, MemoryStore(store_root, root_workspace=self.workspace)
        )

    def _get_archive_store(self, session: Session | None) -> HistoryArchiveStore:
        """Return the structured archive store for the active persona."""
        persona = self._get_persona(session) if session is not None else DEFAULT_PERSONA
        store_root = persona_workspace(self.workspace, persona)
        return self._archive_stores.setdefault(
            store_root, HistoryArchiveStore(self.workspace, persona)
        )

    def rebind_runtime(self, *, workspace: Path, sessions: SessionManager) -> None:
        """Update workspace/session bindings after a runtime workspace switch."""
        self.workspace = workspace
        self.sessions = sessions
        self._stores.clear()
        self._archive_stores.clear()

    def get_lock(self, session_key: str) -> asyncio.Lock:
        """Return the shared consolidation lock for one session."""
        return self._locks.setdefault(session_key, asyncio.Lock())

    async def consolidate_messages(self, messages: list[dict[str, object]]) -> bool:
        """Archive a selected message chunk into persistent memory."""
        store = self._active_store.get() or self._get_default_store()
        callback = self._archive_callbacks.get()
        if callback is None:
            return await store.consolidate(messages, self.provider, self.model)
        payload = (
            await store.summarize(messages, self.provider, self.model, include_private_memory=False)
            if self._group_archive.get()
            else await store.summarize(messages, self.provider, self.model)
        )
        if payload is None:
            return False
        callback(payload)
        return True

    @staticmethod
    def _batch(session: Session, messages: list[dict], source: str) -> ArchiveBatch:
        origin = f"{session.created_at.isoformat()}:{session.last_consolidated}"
        return ArchiveBatch.from_transcript(session.key, messages, source, origin=origin)

    def capture_before_reset(self, session: Session, *, source: str) -> bool:
        """Make the outgoing tail discoverable before clearing it; leave the LLM off this path."""
        tail = session.messages[session.last_consolidated :]
        if not tail or is_temporary_session_key(session.key):
            return True
        try:
            self._get_archive_store(session).commit_batch(self._batch(session, tail, source))
        except (OSError, ValueError, TypeError, KeyError):
            logger.exception("Could not capture {} before reset", session.key)
            return False
        return True

    def pick_consolidation_boundary(
        self,
        session: Session,
        tokens_to_remove: int,
    ) -> tuple[int, int] | None:
        """Pick a user-turn boundary that removes enough old prompt tokens."""
        start = session.last_consolidated
        if start >= len(session.messages) or tokens_to_remove <= 0:
            return None

        removed_tokens = 0
        last_boundary: tuple[int, int] | None = None
        for idx in range(start, len(session.messages)):
            message = session.messages[idx]
            if idx > start and message.get("role") == "user":
                last_boundary = (idx, removed_tokens)
                if removed_tokens >= tokens_to_remove:
                    return last_boundary
            removed_tokens += estimate_message_tokens(message)

        return last_boundary

    def estimate_session_prompt_tokens(self, session: Session) -> tuple[int, str]:
        """Estimate current prompt size for the normal session history view."""
        history = session.get_history(max_messages=0, include_timestamps=True)
        channel, chat_id = session.key.split(":", 1) if ":" in session.key else (None, None)
        probe_messages = self._build_messages(
            history=history,
            current_message="[token-probe]",
            channel=channel,
            chat_id=chat_id,
            persona=self._get_persona(session),
            language=self._get_language(session),
            **({"audience": "group"} if self._is_group_session(session) else {}),
        )
        return estimate_prompt_tokens_chain(
            self.provider,
            self.model,
            probe_messages,
            self._get_tool_definitions(),
        )

    @staticmethod
    def _is_group_session(session: Session) -> bool:
        """Return True when the session belongs to a multi-user group chat."""
        channel, chat_id = session.key.split(":", 1) if ":" in session.key else (None, None)
        metadata = getattr(session, "metadata", {})
        return (
            resolve_memory_audience(
                channel=channel,
                chat_id=chat_id,
                session_metadata=metadata if isinstance(metadata, dict) else None,
            )
            == "group"
        )

    async def _archive_messages_locked(
        self,
        session: Session,
        messages: list[dict[str, object]],
        *,
        source: str,
        on_archive: Callable[[dict[str, Any]], None] | None = None,
    ) -> bool:
        """Archive messages with guaranteed persistence (retries until raw-dump fallback)."""
        if not messages:
            return False
        store = self._get_store(session)
        archive = self._get_archive_store(session)
        batch = self._batch(session, messages, source)
        # Keep the complete sidecar and original batch ID/cursor. Only the current
        # persona's projection may feed its summary, private facts or Dream history.
        projection = session.persona_messages(messages, persona=self._get_persona(session))
        apply_memory = None if self._is_group_session(session) else store.apply_archive

        def report(payload: dict[str, Any]) -> None:
            if on_archive is not None:
                try:
                    on_archive(payload)
                except Exception:
                    logger.exception("Optional archive observer failed for {}", session.key)

        def commit(payload: dict[str, Any]) -> None:
            saved = archive.commit_batch(batch, payload, apply_memory=apply_memory)
            assert saved is not None
            report(saved)

        token = self._active_store.set(store)
        group_token = self._group_archive.set(apply_memory is None)
        cb_token = self._archive_callbacks.set(commit)
        try:
            if not projection:
                archive.commit_batch(batch)
                return True
            # Recover an interrupted post-summary write or reuse a completed batch.
            if archive.has_batch(batch):
                saved = archive.commit_batch(batch, apply_memory=apply_memory)
                if saved is not None:
                    report(saved)
                    return True
            return await self.archive(projection)
        except (OSError, ValueError, TypeError, KeyError):
            logger.exception("Archive commit failed for {}; retaining transcript", session.key)
            return False
        finally:
            self._group_archive.reset(group_token)
            self._archive_callbacks.reset(cb_token)
            self._active_store.reset(token)

    async def archive(self, messages: list[dict[str, object]]) -> bool:
        """Backward-compatible archive entry point used by older tests and commands."""
        if not messages:
            return False

        store = self._active_store.get() or self._get_default_store()
        for _ in range(self._MAX_ARCHIVE_ATTEMPTS):
            if await self.consolidate_messages(messages):
                return True
        if callback := self._archive_callbacks.get():
            callback(store.raw_summary(messages))
        else:
            store.raw_archive(messages)
        return True

    async def archive_messages(
        self,
        session: Session,
        messages: list[dict[str, object]],
        *,
        source: str = "session_archive",
        on_archive: Callable[[dict[str, Any]], None] | None = None,
    ) -> bool:
        """Archive messages in the background with session-scoped memory persistence."""
        if is_temporary_session_key(session.key):
            return True
        lock = self.get_lock(session.key)
        async with lock:
            return await self._archive_messages_locked(
                session,
                messages,
                source=source,
                on_archive=on_archive,
            )

    async def archive_unconsolidated(
        self,
        session: Session,
        *,
        source: str = "persona_switch",
        on_archive: Callable[[dict[str, Any]], None] | None = None,
    ) -> bool:
        """Archive the full unconsolidated tail for persona switch and similar rollover flows."""
        if is_temporary_session_key(session.key):
            return True
        lock = self.get_lock(session.key)
        async with lock:
            snapshot = session.messages[session.last_consolidated :]
            if not snapshot:
                return True
            return await self._archive_messages_locked(
                session,
                snapshot,
                source=source,
                on_archive=on_archive,
            )

    async def maybe_consolidate_by_tokens(self, session: Session) -> bool:
        """Loop: archive old messages until prompt fits within safe budget. Return False if a batch could not be committed.

        The budget reserves space for completion tokens and a safety buffer
        so the LLM request never exceeds the context window.
        """
        if (
            is_temporary_session_key(session.key)
            or not session.messages
            or self.context_window_tokens <= 0
        ):
            return True

        lock = self.get_lock(session.key)
        async with lock:
            # Refresh session reference: AutoCompact may have truncated it while we waited for the lock.
            session = self.sessions.get_or_create(session.key)
            if not session.messages:
                return True
            budget = self.context_window_tokens - self.max_completion_tokens - self._SAFETY_BUFFER
            target = budget // 2
            estimated, source = self.estimate_session_prompt_tokens(session)
            if estimated <= 0:
                return True
            if estimated < budget:
                logger.debug(
                    "Token consolidation idle {}: {}/{} via {}",
                    session.key,
                    estimated,
                    self.context_window_tokens,
                    source,
                )
                return True

            for round_num in range(self._MAX_CONSOLIDATION_ROUNDS):
                if estimated <= target:
                    return True

                boundary = self.pick_consolidation_boundary(session, max(1, estimated - target))
                if boundary is None:
                    logger.debug(
                        "Token consolidation: no safe boundary for {} (round {})",
                        session.key,
                        round_num,
                    )
                    return True

                end_idx = boundary[0]
                start_idx = session.last_consolidated
                chunk = session.messages[start_idx:end_idx]
                if not chunk:
                    return True

                logger.info(
                    "Token consolidation round {} for {}: {}/{} via {}, chunk={} msgs",
                    round_num,
                    session.key,
                    estimated,
                    self.context_window_tokens,
                    source,
                    len(chunk),
                )
                if not await self._archive_messages_locked(
                    session, chunk, source="token_consolidation"
                ):
                    return False
                # A timeout leaves preflight running in the background. /new or a
                # persona switch may replace its transcript before the LLM returns.
                if (
                    self.sessions.get_or_create(session.key) is not session
                    or session.last_consolidated != start_idx
                    or session.messages[start_idx:end_idx] != chunk
                ):
                    return True
                session.last_consolidated = end_idx
                try:
                    self.sessions.save(session)
                except OSError:
                    session.last_consolidated = start_idx
                    raise

                estimated, source = self.estimate_session_prompt_tokens(session)
                if estimated <= 0:
                    return True

        return True


MemoryConsolidator = Consolidator
