"""Auto compact idle sessions into archived summaries plus a fresh live suffix."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Collection, Coroutine
from datetime import datetime
from typing import TYPE_CHECKING, Any

from loguru import logger

from hahobot.agent.privacy import strip_private_text
from hahobot.session.manager import Session, SessionManager
from hahobot.session.temporary import is_temporary_session_key

if TYPE_CHECKING:
    from hahobot.agent.memory import Consolidator


class AutoCompact:
    """Archive idle session tails and inject a one-shot summary on resume."""

    _RECENT_SUFFIX_MESSAGES = 8
    _SCAN_INTERVAL_SECONDS = 60
    _TURN_MARKERS = frozenset(
        {"pending_user_turn", "runtime_checkpoint", "_pending_user_turn", "_runtime_checkpoint"}
    )

    def __init__(
        self,
        sessions: SessionManager,
        consolidator: Consolidator,
        session_ttl_minutes: int = 0,
    ) -> None:
        self.sessions = sessions
        self.consolidator = consolidator
        self._ttl = max(0, int(session_ttl_minutes))
        self._archiving: set[str] = set()
        self._skipped_revisions: dict[str, tuple[int, int, int]] = {}
        self._next_scan = 0.0
        self._scan_pending = False

    def set_session_ttl_minutes(self, minutes: int) -> None:
        """Update the idle compact threshold for future checks."""
        self._ttl = max(0, int(minutes))

    def _is_expired(
        self,
        ts: datetime | str | None,
        now: datetime | None = None,
    ) -> bool:
        if self._ttl <= 0 or not ts:
            return False
        try:
            if isinstance(ts, str):
                ts = datetime.fromisoformat(ts)
            current = now or datetime.now()
            if ts.tzinfo is not None or current.tzinfo is not None:
                idle_seconds = current.timestamp() - ts.timestamp()
            else:
                idle_seconds = (current - ts).total_seconds()
        except (AttributeError, OSError, OverflowError, TypeError, ValueError):
            return False
        return idle_seconds >= self._ttl * 60

    @staticmethod
    def _format_summary(text: str, last_active: datetime) -> str:
        idle_min = max(0, int((datetime.now().timestamp() - last_active.timestamp()) / 60))
        return f"Inactive for {idle_min} minutes.\nPrevious conversation summary: {text}"

    def _split_unconsolidated(
        self,
        session: Session,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Split the live tail into archiveable history and a retained legal suffix."""
        tail = list(session.messages[session.last_consolidated :])
        if not tail:
            return [], []

        probe = Session(
            key=session.key,
            messages=tail.copy(),
            created_at=session.created_at,
            updated_at=session.updated_at,
            metadata={},
            last_consolidated=0,
        )
        probe.retain_recent_legal_suffix(self._RECENT_SUFFIX_MESSAGES)
        kept = probe.messages
        cut = len(tail) - len(kept)
        return tail[:cut], kept

    def schedule_scan_if_due(
        self,
        schedule_background: Callable[[Coroutine[Any, Any, Any]], Any],
        active_session_keys: Callable[[], Collection[str]],
    ) -> None:
        """Discover idle transcripts off-loop, at most once per minute."""
        if self._ttl <= 0 or self._scan_pending or time.monotonic() < self._next_scan:
            return
        self._scan_pending = True
        self._next_scan = time.monotonic() + self._SCAN_INTERVAL_SECONDS

        async def scan() -> None:
            try:
                directory = self.sessions.sessions_dir
                revisions = await asyncio.to_thread(
                    self.sessions.list_session_revisions, self._skipped_revisions.copy()
                )
                if directory == self.sessions.sessions_dir:
                    self._schedule_expired(revisions, schedule_background, active_session_keys())
            except Exception:
                logger.exception("Auto-compact: idle session scan failed")
            finally:
                self._scan_pending = False

        schedule_background(scan())

    def check_expired(
        self,
        schedule_background: Callable[[Coroutine[Any, Any, Any]], None],
        active_session_keys: Collection[str] = (),
    ) -> None:
        """Schedule background archival for expired sessions."""
        if self._ttl <= 0:
            return
        self._schedule_expired(
            self.sessions.list_session_revisions(self._skipped_revisions),
            schedule_background,
            active_session_keys,
        )

    def _schedule_expired(
        self,
        revisions: dict[str, tuple[int, int, int]],
        schedule_background: Callable[[Coroutine[Any, Any, Any]], Any],
        active_session_keys: Collection[str],
    ) -> None:
        now = datetime.now()
        self._skipped_revisions = {
            key: rev for key, rev in self._skipped_revisions.items() if revisions.get(key) == rev
        }
        for key, revision in revisions.items():
            if not key or key in self._archiving or is_temporary_session_key(key):
                continue
            if key in active_session_keys or key in self._skipped_revisions:
                continue
            if self._is_expired(datetime.fromtimestamp(revision[2] / 1e9), now):
                self._archiving.add(key)
                logger.debug(
                    "Auto-compact: scheduling archival for {} (idle > {} min)",
                    key,
                    self._ttl,
                )
                schedule_background(self._archive(key))

    async def _archive(self, key: str) -> None:
        """Archive the stale live prefix of one session and retain a fresh suffix."""
        try:
            if is_temporary_session_key(key):
                return
            # Turns and manual compaction take the transcript lock first. Background
            # token consolidation uses only the inner lock and can finish independently.
            async with self.sessions.get_turn_lock(key), self.consolidator.get_lock(key):
                session = self.sessions.get_or_create(key)
                revision = self.sessions.file_revision(key)
                if revision is None:
                    return
                last_active = datetime.fromtimestamp(revision[2] / 1e9)
                if not self._is_expired(last_active) or not self.sessions.refresh_clean_session(
                    session
                ):
                    return
                if not self._TURN_MARKERS.isdisjoint(session.metadata):
                    return

                created_at = session.created_at
                persona = session.metadata.get("persona")
                cursor = session.last_consolidated
                original = session.messages.copy()
                archive_msgs, kept_msgs = self._split_unconsolidated(session)
                if not cursor and not archive_msgs:
                    self._skipped_revisions[key] = revision
                    return

                archived_payload: dict[str, Any] = {}
                if archive_msgs and not await self.consolidator._archive_messages_locked(
                    session,
                    archive_msgs,
                    source="idle_auto_compact",
                    on_archive=archived_payload.update,
                ):
                    return

                # A proactive delivery can append without the turn lock. Keep its
                # complete suffix and commit only the already archived prefix. A
                # reset, deletion or incompatible replacement invalidates the cut.
                current = self.sessions.file_revision(key)
                if current is None or self.sessions.get_or_create(key) is not session:
                    return
                if current != revision and not self.sessions.refresh_clean_session(session):
                    return
                if (
                    session.created_at != created_at
                    or session.metadata.get("persona") != persona
                    or not self._TURN_MARKERS.isdisjoint(session.metadata)
                    or session.last_consolidated != cursor
                    or session.messages[: len(original)] != original
                ):
                    return
                appended = session.messages[len(original) :]
                if appended:
                    if current == revision or any(
                        row.get("delivered_event") != "proactive_message" for row in appended
                    ):
                        return
                elif current != revision or not self._is_expired(last_active):
                    return

                summary = strip_private_text(str(archived_payload.get("history_entry") or ""))
                previous_metadata = session.metadata
                previous_messages = session.messages
                previous_updated = session.updated_at
                if summary:
                    session.metadata = {
                        **previous_metadata,
                        "_last_summary": {"text": summary, "last_active": last_active.isoformat()},
                    }
                session.messages = kept_msgs + appended
                session.last_consolidated = 0
                try:
                    self.sessions.save(session)
                except OSError:
                    # The atomic rewrite left the old JSONL intact.
                    session.metadata = previous_metadata
                    session.messages = previous_messages
                    session.last_consolidated = cursor
                    session.updated_at = previous_updated
                    raise
                logger.info(
                    "Auto-compact: archived {} (archived={}, kept={}, summary={})",
                    key,
                    len(archive_msgs),
                    len(kept_msgs),
                    bool(summary),
                )
        except Exception:
            logger.exception("Auto-compact: failed for {}", key)
        finally:
            self._archiving.discard(key)

    def prepare_session(self, session: Session, key: str) -> tuple[Session, str | None]:
        """Consume the committed resume summary while the caller holds the turn lock."""
        if "_last_summary" in session.metadata:
            meta = session.metadata.pop("_last_summary")
            self.sessions.save(session)
            if isinstance(meta, dict):
                summary_text = meta.get("text")
                if isinstance(summary_text, str) and summary_text:
                    raw_last_active = meta.get("last_active")
                    try:
                        last_active = (
                            datetime.fromisoformat(raw_last_active)
                            if isinstance(raw_last_active, str)
                            else session.updated_at
                        )
                    except ValueError:
                        last_active = session.updated_at
                    return session, self._format_summary(summary_text, last_active)

        return session, None
