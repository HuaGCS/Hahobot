"""SQLite-FTS backed user memory backend.

Reads MEMORY.md from the persona workspace (the source of truth), keeps a
derived FTS5 index in ``memory/facts.sqlite`` up to date by mtime, and resolves
prompt context by running a top-K BM25 search keyed by the current turn's
inbound text (or falling back to most-recent fragments when the scope has no
query).
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from hahobot.agent.memory import MemoryStore
from hahobot.agent.memory_backends.base import UserMemoryBackend
from hahobot.agent.memory_backends.local_io import read_local_context
from hahobot.agent.memory_facts_sqlite import (
    MemoryFactsSQLiteIndex,
    parse_memory_fragments,
)
from hahobot.agent.memory_models import MemoryScope, RecalledMemoryItem, ResolvedMemoryContext
from hahobot.agent.personas import persona_workspace


class SQLiteUserMemoryBackend(UserMemoryBackend):
    """Retrieve user memory by BM25 over the persona MEMORY.md fragments."""

    _DEFAULT_TOP_K = 8
    _DEFAULT_MAX_CONTEXT_CHARS = 4_000
    _DEFAULT_MAX_FRAGMENT_CHARS = 500

    def __init__(
        self,
        *,
        top_k: int = _DEFAULT_TOP_K,
        max_context_chars: int = _DEFAULT_MAX_CONTEXT_CHARS,
        max_fragment_chars: int = _DEFAULT_MAX_FRAGMENT_CHARS,
    ) -> None:
        self._top_k = max(1, int(top_k))
        self._max_context_chars = max(0, int(max_context_chars))
        self._max_fragment_chars = max(0, int(max_fragment_chars))

    async def resolve_context(self, scope: MemoryScope) -> ResolvedMemoryContext:
        if scope.audience == "group":
            return ResolvedMemoryContext(block="", source="sqlite")
        return await read_local_context(self._read_context, scope)

    def _read_context(self, scope: MemoryScope) -> ResolvedMemoryContext:
        if scope.audience == "group":
            return ResolvedMemoryContext(block="", source="sqlite")
        workspace = persona_workspace(scope.workspace, scope.persona)
        store = MemoryStore(workspace, root_workspace=scope.workspace)
        try:
            # The source can be atomically replaced while reading. Index the revision we read.
            with store.memory_file.open(encoding="utf-8") as source:
                mtime_ns = os.fstat(source.fileno()).st_mtime_ns
                memory_text = source.read()
        except FileNotFoundError:
            return ResolvedMemoryContext(block="", source="sqlite")

        default_ts = datetime.fromtimestamp(mtime_ns / 1_000_000_000).strftime("%Y-%m-%dT%H:%M")
        fragments = parse_memory_fragments(memory_text, default_ts=default_ts)
        if not fragments:
            return ResolvedMemoryContext(block="", source="sqlite")

        index = MemoryFactsSQLiteIndex(store.memory_dir)
        try:
            index.ensure_current(fragments, source_mtime_ns=mtime_ns)
            query = (scope.query or "").strip()
            results = index.search_turn(query=query, limit=self._top_k)
        except Exception:
            logger.exception("SQLite user memory index lookup failed; returning empty context")
            return ResolvedMemoryContext(block="", source="sqlite")

        block, included = self._format_block_with_items(results)
        return ResolvedMemoryContext(block=block, source="sqlite", items=included)

    def _format_block(self, results: list[dict[str, Any]]) -> str:
        block, _ = self._format_block_with_items(results)
        return block

    def _format_block_with_items(
        self, results: list[dict[str, Any]]
    ) -> tuple[str, tuple[RecalledMemoryItem, ...]]:
        if not results:
            return "", ()
        lines = ["## Long-term Memory"]
        included: list[RecalledMemoryItem] = []
        total = len(lines[0])
        for row in results:
            fragment = row.get("fragment") or ""
            if not fragment.strip():
                continue
            if self._max_fragment_chars and len(fragment) > self._max_fragment_chars:
                fragment = (
                    fragment[: self._max_fragment_chars - 3].rstrip() + "..."
                    if self._max_fragment_chars > 3
                    else fragment[: self._max_fragment_chars]
                )
            line = f"- {fragment}"
            if self._max_context_chars and total + len(line) + 1 > self._max_context_chars:
                break
            lines.append(line)
            included.append(
                RecalledMemoryItem.from_fragment(
                    {**row, "fragment": fragment}, source="sqlite", rendered=line
                )
            )
            total += len(line) + 1
        if len(lines) <= 1:
            return "", ()
        return "\n".join(lines), tuple(included)


def _persona_workspace_for(scope: MemoryScope) -> Path:
    """Expose persona resolution for tests and callers that don't want to import twice."""
    return persona_workspace(scope.workspace, scope.persona)
