"""Persona-local memory files, durable facts, history and legacy migrations."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from hahobot.agent.memory_facts_sqlite import (
    MemoryFragment,
    extract_fragment_header,
    memory_fragment_layout,
    parse_memory_fragments,
)
from hahobot.agent.personas import (
    DEFAULT_PERSONA,
    PERSONAS_DIRNAME,
    list_personas,
    persona_workspace,
)
from hahobot.agent.privacy import strip_private_text
from hahobot.utils.gitstore import PERSONA_MEMORY_FILES, GitStore
from hahobot.utils.helpers import _write_text_atomic, ensure_dir, strip_think, truncate_text
from hahobot.utils.memory_lock import persona_write_lock

if TYPE_CHECKING:
    from hahobot.providers.base import LLMProvider


_SAVE_MEMORY_TOOL = [
    {
        "type": "function",
        "function": {
            "name": "save_memory",
            "description": "Save the memory consolidation result to persistent storage.",
            "parameters": {
                "type": "object",
                "properties": {
                    "history_entry": {
                        "type": "string",
                        "description": "A paragraph summarizing key events/decisions/topics. "
                        "Start with [YYYY-MM-DD HH:MM]. Include detail useful for grep search.",
                    },
                    "new_facts": {
                        "type": "string",
                        "description": "Only durable facts newly learned in this conversation. "
                        "Format: one fragment per blank-line-separated block. Optionally prefix "
                        "each block with a tag header on its own line, e.g. "
                        "'<!-- tag:preference -->' (tag is one of preference, project, reference, "
                        "feedback, user, experience). Use 'experience' only for a successful task "
                        "pattern that should guide future similar requests (sequence of tools, "
                        "common pitfall, workaround). Leave empty if nothing new. Do NOT restate "
                        "or rewrite existing memory; deduplication and cleanup happen later "
                        "during Dream reflection.",
                    },
                },
                "required": ["history_entry"],
            },
        },
    }
]


def _ensure_text(value: Any) -> str:
    """Normalize tool-call payload values to text for file storage."""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _normalize_save_memory_args(args: Any) -> dict[str, Any] | None:
    """Normalize provider tool-call arguments to the expected dict shape."""
    if isinstance(args, str):
        args = json.loads(args)
    if isinstance(args, list):
        return args[0] if args and isinstance(args[0], dict) else None
    return args if isinstance(args, dict) else None


_TOOL_CHOICE_ERROR_MARKERS = (
    "tool_choice",
    "toolchoice",
    "does not support",
    'should be ["none", "auto"]',
)

_RAW_ARCHIVE_MAX_CHARS = 16_000
_ARCHIVE_SUMMARY_MAX_CHARS = 8_000
_HISTORY_ENTRY_HARD_CAP = 64_000
_MEMORY_APPEND_MAX_CHARS = 4_000

_FRAGMENT_TAG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_FRAGMENT_DEFAULT_TAG = "preference"
_FRAGMENT_KNOWN_TAGS = frozenset(
    {"preference", "project", "reference", "feedback", "user", "experience", "legacy"}
)


def _normalize_tag(tag: str | None) -> str:
    """Coerce *tag* into a safe lowercase enum token; fall back to default."""
    if not tag:
        return _FRAGMENT_DEFAULT_TAG
    token = tag.strip().lower()
    if not _FRAGMENT_TAG_RE.match(token):
        return _FRAGMENT_DEFAULT_TAG
    if token not in _FRAGMENT_KNOWN_TAGS:
        return _FRAGMENT_DEFAULT_TAG
    return token


def _format_new_facts_as_fragments(
    text: str, *, src: str, now_iso: str, archive_id: str | None = None
) -> str:
    """Wrap each blank-line-separated block with a server-controlled metadata header.

    LLM-emitted ``<!-- tag:WORD -->`` headers are honored for the ``tag`` field;
    ``ts`` and ``src`` are always overwritten with server values so the persisted
    fragments carry trustworthy provenance.
    """
    stripped = (text or "").strip()
    if not stripped:
        return ""
    blocks = [block for block in re.split(r"\n\s*\n", stripped) if block.strip()]
    formatted: list[str] = []
    for block in blocks:
        first_line, _, remainder = block.partition("\n")
        tokens = extract_fragment_header(first_line)
        if tokens is not None:
            tag = _normalize_tag(tokens.get("tag"))
            body = remainder.strip()
        else:
            tag = _FRAGMENT_DEFAULT_TAG
            body = block.strip()
        if not body:
            continue
        receipt = f" archive:{archive_id}" if archive_id else ""
        header = f"<!-- ts:{now_iso} tag:{tag} src:{src}{receipt} -->"
        formatted.append(f"{header}\n{body}")
    return "\n\n".join(formatted)


def _is_tool_choice_unsupported(content: str | None) -> bool:
    """Detect provider errors caused by forced tool_choice being unsupported."""
    text = (content or "").lower()
    return any(marker in text for marker in _TOOL_CHOICE_ERROR_MARKERS)


def migrate_legacy_memory_file(
    path: Path,
    *,
    src: str = "migration",
    backup: bool = True,
) -> dict[str, Any]:
    """Rewrite *path* so every fragment carries a structured header.

    Legacy fragments (those without a recognized ``<!-- ts:... tag:... src:... -->``
    header) are wrapped with ``tag:legacy src:{src}`` and the file's mtime as ``ts``.
    Already-structured fragments are re-emitted unchanged. The file is left
    untouched (and ``changed=False``) when there is nothing legacy to migrate.

    Returns a summary dict with ``path``, ``exists``, ``migrated``, ``preserved``,
    ``changed``, and an optional ``backup`` path.
    """
    summary: dict[str, Any] = {
        "path": str(path),
        "exists": False,
        "migrated": 0,
        "preserved": 0,
        "changed": False,
        "backup": None,
    }
    try:
        text = path.read_text(encoding="utf-8")
        mtime_ns = path.stat().st_mtime_ns
    except FileNotFoundError:
        return summary
    summary["exists"] = True
    default_ts = datetime.fromtimestamp(mtime_ns / 1_000_000_000).strftime("%Y-%m-%dT%H:%M")
    fragments = parse_memory_fragments(text, default_ts=default_ts)
    if not fragments:
        return summary

    parts: list[str] = []
    migrated = 0
    preserved = 0
    for fragment in fragments:
        is_legacy = fragment["tag"] == "legacy" and fragment["src"] == "unknown"
        if is_legacy:
            header = f"<!-- ts:{fragment['ts']} tag:legacy src:{src} -->"
            migrated += 1
        else:
            header = f"<!-- ts:{fragment['ts']} tag:{fragment['tag']} src:{fragment['src']} -->"
            preserved += 1
        parts.append(f"{header}\n{fragment['fragment']}")
    summary["migrated"] = migrated
    summary["preserved"] = preserved

    if migrated == 0:
        return summary

    rewritten = "\n\n".join(parts) + "\n"
    if rewritten == text:
        return summary

    if backup:
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        backup_path = path.with_name(f"{path.name}.bak.{stamp}")
        backup_path.write_text(text, encoding="utf-8")
        summary["backup"] = str(backup_path)
    _write_text_atomic(path, rewritten)
    summary["changed"] = True
    return summary


def migrate_legacy_memory_workspace(workspace: Path) -> dict[str, Any]:
    """Migrate every persona's ``memory/MEMORY.md`` under *workspace*."""
    personas: list[str | None] = [None]
    personas.extend(list_personas(workspace))

    results: list[dict[str, Any]] = []
    total_migrated = 0
    total_preserved = 0
    files_changed = 0
    seen: set[Path] = set()
    for persona in personas:
        pw = persona_workspace(workspace, persona)
        memory_file = pw / "memory" / "MEMORY.md"
        if memory_file in seen:
            continue
        seen.add(memory_file)
        with persona_write_lock(pw) if pw.is_dir() else nullcontext():
            summary = migrate_legacy_memory_file(memory_file)
        summary["persona"] = persona or DEFAULT_PERSONA
        results.append(summary)
        if summary["changed"]:
            files_changed += 1
        total_migrated += summary.get("migrated", 0)
        total_preserved += summary.get("preserved", 0)
    return {
        "total_migrated": total_migrated,
        "total_preserved": total_preserved,
        "files_changed": files_changed,
        "personas_checked": len(seen),
        "results": results,
    }


class MemoryStore:
    """Pure file I/O for memory files: MEMORY.md, history.jsonl, SOUL.md, USER.md, PROFILE.md, INSIGHTS.md."""

    _DEFAULT_MAX_HISTORY = 1000
    _LEGACY_ENTRY_START_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2}[^\]]*)\]\s*")
    _LEGACY_TIMESTAMP_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\]\s*")
    _LEGACY_RAW_MESSAGE_RE = re.compile(
        r"^\[\d{4}-\d{2}-\d{2}[^\]]*\]\s+[A-Z][A-Z0-9_]*(?:\s+\[tools:\s*[^\]]+\])?:"
    )

    def __init__(
        self,
        workspace: Path,
        max_history_entries: int = _DEFAULT_MAX_HISTORY,
        *,
        root_workspace: Path | None = None,
    ):
        owner = root_workspace if root_workspace is not None else workspace
        self.root_workspace = owner.resolve()
        self.workspace = self.root_workspace / workspace.absolute().relative_to(owner.absolute())
        self._validate_persona_workspace()
        workspace = self.workspace
        self.max_history_entries = max_history_entries
        self.memory_dir = ensure_dir(workspace / "memory")
        self.memory_file = self.memory_dir / "MEMORY.md"
        self.history_file = self.memory_dir / "history.jsonl"
        self.legacy_history_file = self.memory_dir / "HISTORY.md"
        self.soul_file = workspace / "SOUL.md"
        self.user_file = workspace / "USER.md"
        self.profile_file = workspace / "PROFILE.md"
        self.insights_file = workspace / "INSIGHTS.md"
        self._cursor_file = self.memory_dir / ".cursor"
        self._dream_cursor_file = self.memory_dir / ".dream_cursor"
        self._malformed_entry_logged = False  # rate-limit bad history shape warning
        self._git = GitStore(
            workspace,
            tracked_files=PERSONA_MEMORY_FILES,
            seed_missing_files=False,
        )
        if self.legacy_history_file.exists():
            with persona_write_lock(self.workspace):
                self._maybe_migrate_legacy_history()

    def _validate_persona_workspace(self) -> None:
        if self.workspace == self.root_workspace:
            return
        if (
            self.workspace.parent != self.root_workspace / PERSONAS_DIRNAME
            or self.workspace.resolve() != self.workspace
            or (self.workspace / "memory").is_symlink()
        ):
            raise ValueError(f"Invalid persona workspace: {self.workspace}")

    @property
    def git(self) -> GitStore:
        if self.workspace != self.root_workspace:
            self._validate_persona_workspace()
            with persona_write_lock(self.workspace):
                self._git.init(bootstrap_unborn=True)
        return self._git

    # -- generic helpers -----------------------------------------------------

    @staticmethod
    def read_file(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def _maybe_migrate_legacy_history(self) -> None:
        """One-time upgrade from legacy HISTORY.md to history.jsonl.

        The migration is best-effort and prioritizes preserving as much content
        as possible over perfect parsing.
        """
        if not self.legacy_history_file.exists():
            return
        if self.history_file.exists() and self.history_file.stat().st_size > 0:
            return

        try:
            legacy_text = self.legacy_history_file.read_text(
                encoding="utf-8",
                errors="replace",
            )
        except OSError:
            logger.exception("Failed to read legacy HISTORY.md for migration")
            return

        entries = self._parse_legacy_history(legacy_text)
        try:
            if entries:
                self._write_entries(entries)
                last_cursor = entries[-1]["cursor"]
                _write_text_atomic(self._cursor_file, str(last_cursor))
                # Default to "already processed" so upgrades do not replay the
                # user's entire historical archive into Dream on first start.
                self.set_last_dream_cursor(last_cursor)

            backup_path = self._next_legacy_backup_path()
            self.legacy_history_file.replace(backup_path)
            logger.info(
                "Migrated legacy HISTORY.md to history.jsonl ({} entries)",
                len(entries),
            )
        except Exception:
            logger.exception("Failed to migrate legacy HISTORY.md")

    def _parse_legacy_history(self, text: str) -> list[dict[str, Any]]:
        normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not normalized:
            return []

        fallback_timestamp = self._legacy_fallback_timestamp()
        entries: list[dict[str, Any]] = []
        chunks = self._split_legacy_history_chunks(normalized)

        for cursor, chunk in enumerate(chunks, start=1):
            timestamp = fallback_timestamp
            content = chunk
            match = self._LEGACY_TIMESTAMP_RE.match(chunk)
            if match:
                timestamp = match.group(1)
                remainder = chunk[match.end() :].lstrip()
                if remainder:
                    content = remainder

            entries.append(
                {
                    "cursor": cursor,
                    "timestamp": timestamp,
                    "content": content,
                }
            )
        return entries

    def _split_legacy_history_chunks(self, text: str) -> list[str]:
        lines = text.split("\n")
        chunks: list[str] = []
        current: list[str] = []
        saw_blank_separator = False

        for line in lines:
            if saw_blank_separator and line.strip() and current:
                chunks.append("\n".join(current).strip())
                current = [line]
                saw_blank_separator = False
                continue
            if self._should_start_new_legacy_chunk(line, current):
                chunks.append("\n".join(current).strip())
                current = [line]
                saw_blank_separator = False
                continue
            current.append(line)
            saw_blank_separator = not line.strip()

        if current:
            chunks.append("\n".join(current).strip())
        return [chunk for chunk in chunks if chunk]

    def _should_start_new_legacy_chunk(self, line: str, current: list[str]) -> bool:
        if not current:
            return False
        if not self._LEGACY_ENTRY_START_RE.match(line):
            return False
        if self._is_raw_legacy_chunk(current) and self._LEGACY_RAW_MESSAGE_RE.match(line):
            return False
        return True

    def _is_raw_legacy_chunk(self, lines: list[str]) -> bool:
        first_nonempty = next((line for line in lines if line.strip()), "")
        match = self._LEGACY_TIMESTAMP_RE.match(first_nonempty)
        if not match:
            return False
        return first_nonempty[match.end() :].lstrip().startswith("[RAW]")

    def _legacy_fallback_timestamp(self) -> str:
        try:
            return datetime.fromtimestamp(
                self.legacy_history_file.stat().st_mtime,
            ).strftime("%Y-%m-%d %H:%M")
        except OSError:
            return datetime.now().strftime("%Y-%m-%d %H:%M")

    def _next_legacy_backup_path(self) -> Path:
        candidate = self.memory_dir / "HISTORY.md.bak"
        suffix = 2
        while candidate.exists():
            candidate = self.memory_dir / f"HISTORY.md.bak.{suffix}"
            suffix += 1
        return candidate

    # -- MEMORY.md (long-term facts) -----------------------------------------

    def read_memory(self) -> str:
        return self.read_file(self.memory_file)

    def write_memory(self, content: str) -> None:
        with persona_write_lock(self.workspace):
            _write_text_atomic(self.memory_file, content)

    def append_memory(self, fragment: str, *, max_chars: int = _MEMORY_APPEND_MAX_CHARS) -> None:
        """Append newly learned facts to MEMORY.md.

        Append-only by design: a malformed or truncated consolidation can never
        overwrite existing memory. Deduplication and compaction are left to Dream
        reflection, which edits the file incrementally.
        """
        fragment = strip_private_text(fragment.strip())
        if not fragment:
            return
        if len(fragment) > max_chars:
            logger.warning(
                "Memory append fragment exceeded {} chars ({}); truncating",
                max_chars,
                len(fragment),
            )
            fragment = truncate_text(fragment, max_chars)
        with persona_write_lock(self.workspace):
            current = self.read_memory().rstrip()
            combined = (current + "\n\n" + fragment + "\n") if current else (fragment + "\n")
            self.write_memory(combined)

    def read_long_term(self) -> str:
        """Backward-compatible alias for older callers."""
        return self.read_memory()

    def _memory_snapshot(self) -> tuple[str, str]:
        """Read bytes and mtime from the same revision, preserving original newline sequences."""
        self._validate_persona_workspace()
        if self.memory_file.resolve() != self.memory_file:
            raise ValueError("Cannot access a redirected memory file.")
        if self.memory_file.exists() and not self.memory_file.is_file():
            raise ValueError("Expected a regular memory file.")
        try:
            with self.memory_file.open(encoding="utf-8", newline="") as handle:
                mtime = os.fstat(handle.fileno()).st_mtime
                return handle.read(), datetime.fromtimestamp(mtime).strftime("%Y-%m-%dT%H:%M")
        except FileNotFoundError:
            return "", ""

    def list_memory_fragments(self) -> list[dict[str, Any]]:
        raw, stamp = self._memory_snapshot()
        return parse_memory_fragments(raw, default_ts=stamp)

    @staticmethod
    def _locate_fragment(fragments: list[MemoryFragment], prefix: str) -> int:
        prefix = prefix.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{4,16}", prefix):
            raise ValueError("Fragment ID must be 4-16 hexadecimal characters.")
        matches = [i for i, item in enumerate(fragments) if item.record["id"].startswith(prefix)]
        if not matches:
            raise LookupError(f"No memory fragment matches ID prefix {prefix!r}.")
        if len(matches) > 1:
            raise ValueError(f"Fragment ID {prefix!r} matches multiple entries.")
        return matches[0]

    def forget_memory_fragment(self, fragment_id_prefix: str) -> dict[str, Any]:
        """Forget one unique fact and remove its metadata; retain a still-used section heading."""
        return self._edit_memory_fragment(fragment_id_prefix, None)

    def replace_memory_fragment(
        self,
        fragment_id_prefix: str,
        new_content: str,
        *,
        max_chars: int = _MEMORY_APPEND_MAX_CHARS,
    ) -> dict[str, Any]:
        """Replace a single fact, retaining its tag and making the user the new source."""
        cleaned = strip_private_text((new_content or "").strip()).strip()
        if not cleaned or len(cleaned) > max_chars:
            raise ValueError(f"Replacement must contain 1-{max_chars} characters.")
        return self._edit_memory_fragment(fragment_id_prefix, cleaned)

    def _edit_memory_fragment(self, prefix: str, replacement: str | None) -> dict[str, Any]:
        with persona_write_lock(self.workspace):
            raw, stamp = self._memory_snapshot()
            fragments = list(memory_fragment_layout(raw, default_ts=stamp))
            index = self._locate_fragment(fragments, prefix)
            target = fragments[index]
            next_item = fragments[index + 1] if index + 1 < len(fragments) else None
            if replacement is None:
                keep_heading = bool(next_item and not next_item.headings)
                updated = target.remove_from(raw, keep_heading=keep_heading)
                action = "forget"
            else:
                updated = target.replace_in(
                    raw, replacement, timestamp=datetime.now().strftime("%Y-%m-%dT%H:%M")
                )
                action = "replace"
            edited = parse_memory_fragments(updated, default_ts=stamp)
            if len(edited) != len(fragments) - (replacement is None):
                raise ValueError("Edit would change the boundaries of another memory fragment.")
            if replacement is None and next_item:
                # Deleting the separator for an earlier empty section must never silently
                # reassign its provenance to a surviving, unrelated fact.
                next_row = next_item.record
                headings = target.headings if keep_heading else ()
                expected = "\n".join((*headings, next_row["fragment"]))
                successor = edited[index]
                if (
                    successor["fragment"] != expected
                    or successor["id"] == target.record["id"]
                    or any(successor[k] != next_row[k] for k in ("ts", "tag", "src"))
                ):
                    updated = target.remove_preserving_successor(raw, next_item)
                    repaired = parse_memory_fragments(updated, default_ts=stamp)
                    if len(repaired) != len(edited) or any(
                        repaired[index][k] != next_row[k] for k in ("id", "ts", "tag", "src")
                    ):
                        raise ValueError("Cannot isolate this fragment's section metadata.")
            if replacement is not None:
                new = edited[index]
                if new["src"] != "user" or any(
                    row["id"] == new["id"] for i, row in enumerate(edited) if i != index
                ):
                    raise ValueError(
                        "Replacement must produce one uniquely identifiable user fact."
                    )

            # On first edit the baseline must precede the write; otherwise restore would
            # only see the corrected bytes. Limit audit commits to this persona's MEMORY.md.
            git = self._git
            git.init(bootstrap_unborn=True)
            if not git.is_initialized():
                raise OSError("Cannot initialize memory version history.")
            git.auto_commit(
                "memory: snapshot before user correction", paths=["memory/MEMORY.md"], strict=True
            )
            if (
                self.memory_file.resolve() != self.memory_file
                or self.memory_file.read_bytes() != raw.encode("utf-8")
            ):
                raise ValueError("Memory changed during the edit. List the fragments again.")
            _write_text_atomic(self.memory_file, updated, newline="")
            try:
                sha = git.auto_commit(
                    f"memory: {action} {target.record['id'][:8]}",
                    paths=["memory/MEMORY.md"],
                    strict=True,
                )
            except Exception:
                # External editors may not participate in the persona lock.
                if (
                    self.memory_file.resolve() == self.memory_file
                    and self.memory_file.read_bytes() == updated.encode("utf-8")
                ):
                    _write_text_atomic(self.memory_file, raw, newline="")
                raise
            if replacement is None:
                return {**target.record, "commit": sha}
            return {"old": target.record, "new": edited[index], "commit": sha}

    # -- SOUL.md -------------------------------------------------------------

    def read_soul(self) -> str:
        return self.read_file(self.soul_file)

    def write_soul(self, content: str) -> None:
        with persona_write_lock(self.workspace):
            _write_text_atomic(self.soul_file, content)

    # -- USER.md -------------------------------------------------------------

    def read_user(self) -> str:
        return self.read_file(self.user_file)

    def write_user(self, content: str) -> None:
        with persona_write_lock(self.workspace):
            _write_text_atomic(self.user_file, content)

    # -- PROFILE.md ----------------------------------------------------------

    def read_profile(self) -> str:
        return self.read_file(self.profile_file)

    def write_profile(self, content: str) -> None:
        with persona_write_lock(self.workspace):
            _write_text_atomic(self.profile_file, content)

    # -- INSIGHTS.md --------------------------------------------------------

    def read_insights(self) -> str:
        return self.read_file(self.insights_file)

    def write_insights(self, content: str) -> None:
        with persona_write_lock(self.workspace):
            _write_text_atomic(self.insights_file, content)

    # -- context injection (used by context.py) ------------------------------

    def get_memory_context(self) -> str:
        long_term = self.read_memory()
        return f"## Long-term Memory\n{long_term}" if long_term else ""

    # -- history.jsonl — append-only, JSONL format ---------------------------

    def append_history(
        self, entry: str, *, max_chars: int | None = None, archive_id: str | None = None
    ) -> int:
        """Append *entry* to history.jsonl and return its auto-incrementing cursor."""
        with persona_write_lock(self.workspace):
            return self._append_history(entry, max_chars, archive_id)

    def _append_history(self, entry: str, max_chars: int | None, archive_id: str | None) -> int:
        if archive_id is not None:
            for saved in self._read_entries():
                if saved.get("archiveId") == archive_id:
                    return saved["cursor"]
        cursor = self._next_cursor()
        ts = datetime.now().strftime("%Y-%m-%d %H:%M")
        raw = strip_private_text(entry.rstrip())
        limit = max_chars if max_chars is not None else _HISTORY_ENTRY_HARD_CAP
        if len(raw) > limit:
            logger.warning("History entry exceeded {} chars ({}); truncating", limit, len(raw))
            raw = truncate_text(raw, limit)
        content = strip_think(raw) or raw
        record = {"cursor": cursor, "timestamp": ts, "content": content}
        try:
            payload = json.loads(content)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            for key, value in payload.items():
                if key not in {"cursor", "timestamp", "content", "archiveId"}:
                    record[key] = value
        if archive_id:
            record["archiveId"] = archive_id
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        with self.history_file.open("a+b") as handle:
            if handle.tell():
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    line = b"\n" + line  # Preserve and isolate a previously interrupted row.
            handle.write(line)
            if archive_id:
                handle.flush()
                os.fsync(handle.fileno())
        _write_text_atomic(self._cursor_file, str(cursor))
        return cursor

    @staticmethod
    def _valid_cursor(value: Any) -> int | None:
        """Non-negative int cursors only; reject bool (``isinstance(True, int)`` is True)."""
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return value

    def _read_cursor_counter(self) -> int | None:
        """Return the persisted ``.cursor`` counter when it is a usable non-negative int."""
        if not self._cursor_file.exists():
            return None
        try:
            cursor = int(self._cursor_file.read_text(encoding="utf-8").strip())
        except (ValueError, OSError):
            return None
        return cursor if cursor >= 0 else None

    def _max_history_cursor(self) -> int:
        return max((e["cursor"] for e in self._read_entries()), default=0)

    def _next_cursor(self) -> int:
        """Read the current cursor counter and return the next value.

        The allocated cursor must stay strictly monotonic even if the ``.cursor``
        sidecar lags behind history.jsonl (truncation, external writers) or carries
        a corrupt / negative value, otherwise ``read_unprocessed_history`` / dream /
        consolidation would re-process or skip entries. So take the max of the
        ``.cursor`` counter and the history tail rather than trusting either alone.
        """
        cursor_counter = self._read_cursor_counter()
        last = self._read_last_entry() or {}
        last_cursor = self._valid_cursor(last.get("cursor"))
        if cursor_counter is not None:
            if last_cursor is not None:
                return max(cursor_counter, last_cursor) + 1
            return max(cursor_counter, self._max_history_cursor()) + 1
        if last_cursor is not None:
            return last_cursor + 1
        return self._max_history_cursor() + 1

    def read_unprocessed_history(self, since_cursor: int) -> list[dict[str, Any]]:
        """Return history entries with cursor > *since_cursor*."""
        return [e for e in self._read_entries() if e["cursor"] > since_cursor]

    def compact_history(self) -> None:
        """Drop processed entries without discarding pending Dream input."""
        if self.max_history_entries <= 0:
            return
        with persona_write_lock(self.workspace):
            self._compact_history()

    def _compact_history(self) -> None:
        entries = self._read_entries()
        if len(entries) <= self.max_history_entries:
            return
        last_dream_cursor = self.get_last_dream_cursor()
        first_unprocessed = next(
            (index for index, entry in enumerate(entries) if entry["cursor"] > last_dream_cursor),
            len(entries),
        )
        keep_from = min(len(entries) - self.max_history_entries, first_unprocessed)
        kept = entries[keep_from:]
        if len(kept) > self.max_history_entries:
            logger.warning(
                "History compaction retained {} unprocessed entries beyond the configured "
                "limit of {}",
                len(kept),
                self.max_history_entries,
            )
        self._write_entries(kept)

    # -- JSONL helpers -------------------------------------------------------

    def _read_entries(self) -> list[dict[str, Any]]:
        """Read all well-formed entries from history.jsonl.

        Entries that parse as JSON but carry a malformed shape (missing int
        cursor, non-string timestamp/content) are dropped so an external writer
        cannot crash history slicing, dream, or consolidation. Warns once.
        """
        entries: list[dict[str, Any]] = []
        malformed = False
        try:
            with open(self.history_file, encoding="utf-8-sig") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not self._valid_history_payload(entry):
                        malformed = True
                        continue
                    entries.append(entry)
        except FileNotFoundError:
            pass
        if malformed and not self._malformed_entry_logged:
            self._malformed_entry_logged = True
            logger.warning(
                "history.jsonl contains a malformed entry; dropping it. "
                "Usually caused by an external writer; further occurrences suppressed."
            )
        return entries

    @staticmethod
    def _valid_history_payload(entry: Any) -> bool:
        if not isinstance(entry, dict):
            return False
        # Non-negative int cursor only (reject bool / negative); read_unprocessed_history
        # filters on ``cursor > since`` and a negative cursor would break that ordering.
        if MemoryStore._valid_cursor(entry.get("cursor")) is None:
            return False
        if not isinstance(entry.get("timestamp"), str):
            return False
        return isinstance(entry.get("content"), str)

    def _read_last_entry(self) -> dict[str, Any] | None:
        """Read the last entry from the JSONL file efficiently."""
        try:
            with open(self.history_file, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                if size == 0:
                    return None
                read_size = min(size, 4096)
                f.seek(size - read_size)
                # Tail read: the 4096-byte window can start mid-character when the
                # file holds multibyte UTF-8 (Chinese content, ensure_ascii=False).
                # errors="ignore" drops the leading partial char — harmless because
                # we only use lines[-1], the last *complete* JSON line.
                encoding = "utf-8-sig" if read_size == size else "utf-8"
                data = f.read().decode(encoding, errors="ignore")
                lines = [line for line in data.split("\n") if line.strip()]
                if not lines:
                    return None
                entry = json.loads(lines[-1])
                return entry if self._valid_history_payload(entry) else None
        except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
            return None

    def _write_entries(self, entries: list[dict[str, Any]]) -> None:
        """Overwrite history.jsonl with the given entries."""
        _write_text_atomic(
            self.history_file,
            "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries),
        )

    # -- dream cursor --------------------------------------------------------

    def get_last_dream_cursor(self) -> int:
        if self._dream_cursor_file.exists():
            try:
                return int(self._dream_cursor_file.read_text(encoding="utf-8").strip())
            except (ValueError, OSError):
                pass
        return 0

    def set_last_dream_cursor(self, cursor: int) -> None:
        with persona_write_lock(self.workspace):
            _write_text_atomic(self._dream_cursor_file, str(cursor))

    # -- message formatting utility ------------------------------------------

    @staticmethod
    def _format_messages(messages: list[dict]) -> str:
        lines = []
        for message in messages:
            if not message.get("content"):
                continue
            tools = (
                f" [tools: {', '.join(message['tools_used'])}]" if message.get("tools_used") else ""
            )
            raw_timestamp = message.get("timestamp")
            timestamp = str(raw_timestamp) if raw_timestamp is not None else "?"
            role = str(message.get("role") or "unknown")
            lines.append(f"[{timestamp[:16]}] {role.upper()}{tools}: {message['content']}")
        return "\n".join(lines)

    async def consolidate(
        self,
        messages: list[dict],
        provider: LLMProvider,
        model: str,
        *,
        on_archive: Callable[[dict[str, Any]], None] | None = None,
    ) -> bool:
        """Consolidate the provided message chunk into MEMORY.md + HISTORY.md."""
        if not messages:
            return True

        payload = await self.summarize(messages, provider, model)
        if payload is None:
            return False
        try:
            if on_archive is not None:
                on_archive(payload)
            self.apply_archive(payload)
            return True
        except Exception:
            logger.exception("Memory consolidation write failed")
            return False

    async def summarize(
        self,
        messages: list[dict],
        provider: LLMProvider,
        model: str,
        *,
        include_private_memory: bool = True,
    ) -> dict[str, Any] | None:
        """Generate a projection without modifying any files."""
        current_memory = self.read_long_term() if include_private_memory else ""
        prompt = f"""Process this conversation and call the save_memory tool with your consolidation.

Write `history_entry` summarizing what happened. In `new_facts`, list ONLY durable facts newly
learned in this conversation that are not already in current memory below — leave it empty if
there is nothing new. Do not restate or rewrite existing memory.

Fragment format for `new_facts`:
- One fragment per blank-line-separated block.
- Optionally prefix each block with a tag on its own line: `<!-- tag:WORD -->`
  where WORD is one of preference, project, reference, feedback, user, experience.
- Use `experience` only for a successful task pattern worth reusing later
  (e.g. "for image-to-text tasks, run image_gen → ffmpeg → web_search"),
  not for plain facts.
- Server-side ts and src are filled in automatically — do not emit them.

## Current Long-term Memory
{current_memory or "(empty)"}

## Conversation to Process
{self._format_messages(messages)}"""

        chat_messages = [
            {
                "role": "system",
                "content": "You are a memory consolidation agent. Call the save_memory tool with your consolidation of the conversation.",
            },
            {"role": "user", "content": prompt},
        ]

        try:
            forced = {"type": "function", "function": {"name": "save_memory"}}
            response = await provider.chat_with_retry(
                messages=chat_messages,
                tools=_SAVE_MEMORY_TOOL,
                model=model,
                tool_choice=forced,
            )

            if response.finish_reason == "error" and _is_tool_choice_unsupported(response.content):
                logger.warning("Forced tool_choice unsupported, retrying with auto")
                response = await provider.chat_with_retry(
                    messages=chat_messages,
                    tools=_SAVE_MEMORY_TOOL,
                    model=model,
                    tool_choice="auto",
                )

            if not response.has_tool_calls:
                logger.warning(
                    "Memory consolidation: LLM did not call save_memory "
                    "(finish_reason={}, content_len={}, content_preview={})",
                    response.finish_reason,
                    len(response.content or ""),
                    (response.content or "")[:200],
                )
                return None

            args = _normalize_save_memory_args(response.tool_calls[0].arguments)
            if args is None:
                logger.warning("Memory consolidation: unexpected save_memory arguments")
                return None

            if "history_entry" not in args:
                logger.warning("Memory consolidation: save_memory payload missing history_entry")
                return None

            entry = args["history_entry"]
            if entry is None:
                logger.warning("Memory consolidation: save_memory payload has null history_entry")
                return None

            entry = _ensure_text(entry).strip()
            if not entry:
                logger.warning("Memory consolidation: history_entry is empty after normalization")
                return None

            return {
                "history_entry": entry,
                "new_facts": _ensure_text(args.get("new_facts") or "").strip(),
                "raw_archive": False,
            }
        except Exception:
            logger.exception("Memory consolidation failed")
            return None

    def apply_archive(
        self,
        payload: dict[str, Any],
        *,
        archive_id: str | None = None,
        archived_at: str | None = None,
    ) -> None:
        """Apply the saved projection, detecting partial writes from a previous attempt."""
        with persona_write_lock(self.workspace):
            self.append_history(
                payload["history_entry"],
                max_chars=None if payload["raw_archive"] else _ARCHIVE_SUMMARY_MAX_CHARS,
                archive_id=archive_id,
            )
            facts = payload.get("new_facts") or ""
            if not facts:
                return
            if archive_id and f" archive:{archive_id} -->" in self.read_memory():
                return
            stamp = archived_at[:16] if archived_at else datetime.now().strftime("%Y-%m-%dT%H:%M")
            wrapped = _format_new_facts_as_fragments(
                facts, src="turn", now_iso=stamp, archive_id=archive_id
            )
            if wrapped or not archive_id:
                self.append_memory(wrapped or facts)

    def raw_summary(self, messages: list[dict]) -> dict[str, Any]:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M")
        formatted = truncate_text(self._format_messages(messages), _RAW_ARCHIVE_MAX_CHARS)
        return {
            "history_entry": f"[{ts}] [RAW] {len(messages)} messages\n{formatted}",
            "new_facts": "",
            "raw_archive": True,
        }

    def raw_archive(
        self,
        messages: list[dict],
        *,
        on_archive: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        """Fallback: dump raw messages to HISTORY.md without LLM summarization."""
        payload = self.raw_summary(messages)
        if on_archive is not None:
            on_archive(payload)
        self.apply_archive(payload)
        logger.warning("Memory consolidation degraded: raw-archived {} messages", len(messages))
