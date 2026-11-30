"""Compatibility imports for the memory store, consolidation and Dream APIs."""

from hahobot.agent.consolidator import Consolidator, MemoryConsolidator
from hahobot.agent.dream import Dream
from hahobot.agent.memory_store import (
    MemoryStore,
    migrate_legacy_memory_file,
    migrate_legacy_memory_workspace,
)
from hahobot.agent.memory_store import (
    _format_new_facts_as_fragments as _format_new_facts_as_fragments,
)

__all__ = [
    "Consolidator",
    "Dream",
    "MemoryConsolidator",
    "MemoryStore",
    "migrate_legacy_memory_file",
    "migrate_legacy_memory_workspace",
]
