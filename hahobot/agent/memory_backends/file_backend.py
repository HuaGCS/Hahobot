"""File-backed user memory backend."""

from __future__ import annotations

import os
from datetime import datetime

from hahobot.agent.memory import MemoryStore
from hahobot.agent.memory_backends.base import UserMemoryBackend
from hahobot.agent.memory_backends.local_io import read_local_context
from hahobot.agent.memory_facts_sqlite import memory_fragment_layout
from hahobot.agent.memory_models import MemoryScope, RecalledMemoryItem, ResolvedMemoryContext
from hahobot.agent.personas import persona_workspace


class FileUserMemoryBackend(UserMemoryBackend):
    """Read user memory from the existing persona-scoped markdown files."""

    async def resolve_context(self, scope: MemoryScope) -> ResolvedMemoryContext:
        if scope.audience == "group":
            return ResolvedMemoryContext(block="", source="file")
        return await read_local_context(self._read_context, scope)

    @staticmethod
    def _read_context(scope: MemoryScope) -> ResolvedMemoryContext:
        if scope.audience == "group":
            return ResolvedMemoryContext(block="", source="file")
        store = MemoryStore(
            persona_workspace(scope.workspace, scope.persona), root_workspace=scope.workspace
        )
        try:
            with store.memory_file.open(encoding="utf-8") as source:
                mtime_ns = os.fstat(source.fileno()).st_mtime_ns
                raw_memory = source.read()
        except FileNotFoundError:
            return ResolvedMemoryContext(block="", source="file")
        if not raw_memory.strip():
            return ResolvedMemoryContext(block="", source="file")
        default_ts = datetime.fromtimestamp(mtime_ns / 1_000_000_000).strftime("%Y-%m-%dT%H:%M")
        items = tuple(
            RecalledMemoryItem.from_fragment(
                layout.record,
                source="file",
                rendered=raw_memory[layout.start : layout.body_end].strip("\r\n"),
            )
            for layout in memory_fragment_layout(raw_memory, default_ts=default_ts)
        )
        return ResolvedMemoryContext(
            block=f"## Long-term Memory\n{raw_memory}",
            source="file",
            items=items,
        )
