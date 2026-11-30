"""In-process admission and draining for a runtime workspace change."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from contextvars import ContextVar, copy_context
from typing import Any, TypeVar

_T = TypeVar("_T")


class WorkspaceGate:
    """Keep admitted operations and their children on one workspace until completion."""

    def __init__(self) -> None:
        self.generation = 0
        self._available = asyncio.Event()
        self._available.set()
        self._closing = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._leases: set[object] = set()
        self._lease: ContextVar[object | None] = ContextVar("workspace_lease", default=None)

    @property
    def using(self) -> bool:
        return self._lease.get() in self._leases

    @property
    def idle(self) -> bool:
        return self._idle.is_set()

    @property
    def switching(self) -> bool:
        return not self._available.is_set()

    def _reserve(self) -> object:
        lease = object()
        self._leases.add(lease)
        self._idle.clear()
        return lease

    def _release(self, lease: object) -> None:
        self._leases.remove(lease)
        if not self._leases:
            self._idle.set()

    async def wait_for_switch(self) -> None:
        await self._closing.wait()

    @asynccontextmanager
    async def use(self, *, interrupt: bool = False) -> AsyncIterator[None]:
        # Nested work may finish in A while new independent requests queue for B.
        while self.switching and not self.using and not (interrupt and self._leases):
            await self._available.wait()
        lease = self._reserve()
        token = self._lease.set(lease)
        try:
            yield
        finally:
            self._lease.reset(token)
            self._release(lease)

    def spawn(self, coro: Coroutine[Any, Any, _T]) -> asyncio.Task[_T]:
        """Reserve before scheduling, including tasks cancelled before their first step."""
        if self.switching and not self.using:
            coro.close()
            raise RuntimeError("Cannot start old workspace work during a workspace switch")
        lease = self._reserve()
        context = copy_context()
        context.run(self._lease.set, lease)
        try:
            task = asyncio.create_task(coro, context=context)
        except BaseException:
            self._release(lease)
            coro.close()
            raise
        task.add_done_callback(lambda _: self._release(lease))
        return task

    @asynccontextmanager
    async def switch(self) -> AsyncIterator[None]:
        """Close admission under the runtime config writer lock and await existing leases."""
        if self.using or self.switching:
            raise RuntimeError("Cannot switch workspace from inside an active workspace operation")
        self._available.clear()
        self._closing.set()
        try:
            await self._idle.wait()
            yield
        finally:
            self._closing.clear()
            self._available.set()
