"""Admission for local memory reads and derived-index updates."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from weakref import WeakValueDictionary

from hahobot.agent.memory_models import MemoryScope, ResolvedMemoryContext

_MAX_WORKERS = 4
_EXECUTOR = ThreadPoolExecutor(max_workers=_MAX_WORKERS, thread_name_prefix="hahobot-memory")
_SLOTS: WeakValueDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakValueDictionary()
_PERSONA_LOCKS: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, Path, str], asyncio.Lock] = (
    WeakValueDictionary()
)


async def read_local_context(
    read: Callable[[MemoryScope], ResolvedMemoryContext], scope: MemoryScope
) -> ResolvedMemoryContext:
    loop = asyncio.get_running_loop()
    key = (loop, scope.workspace, scope.persona.casefold())
    persona = _PERSONA_LOCKS.setdefault(key, asyncio.Lock())
    slots = _SLOTS.setdefault(loop, asyncio.Semaphore(_MAX_WORKERS))

    # Wait before submitting. A burst of turns for one persona must neither occupy the
    # whole pool nor race to rebuild the same index from different MEMORY.md snapshots.
    with ExitStack() as admission:
        await persona.acquire()
        admission.callback(persona.release)
        await slots.acquire()
        admission.callback(slots.release)
        worker = loop.run_in_executor(_EXECUTOR, read, scope)
        held = admission.pop_all()

    def finished(future: asyncio.Future) -> None:
        held.close()
        if not future.cancelled():
            future.exception()  # Retrieve any error even if the caller already cancelled.

    # Cancelling the waiter cannot interrupt a running SQLite or filesystem call.
    # The worker owns both permits until it actually finishes, including across hot reload.
    worker.add_done_callback(finished)
    return await asyncio.shield(worker)
