"""Async message queue for decoupled channel-agent communication."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from weakref import WeakValueDictionary

from hahobot.bus.events import InboundMessage, OutboundMessage

logger = logging.getLogger(__name__)

# Maximum number of messages that can queue before back-pressure kicks in.
# Prevents unbounded memory growth when the agent is slower than inbound rate.
_DEFAULT_INBOUND_MAXSIZE = 1000
_DEFAULT_OUTBOUND_MAXSIZE = 1000
_MAX_WAITING_PER_SESSION = 32
_CONTROL_CAPACITY = 16


@dataclass(slots=True)
class InboundDelivery:
    """Hold both session and shared capacity until the turn starts or is discarded."""

    message: InboundMessage
    _slots: tuple[asyncio.Queue[None], ...]

    def release(self) -> None:
        for quota in self._slots:
            quota.get_nowait()
            quota.task_done()
        self._slots = ()


class InboundQueue:
    """FIFO admission with per-session limits and separate command reserves."""

    def __init__(self, maxsize: int) -> None:
        self.maxsize = maxsize
        self._ordinary: asyncio.Queue[None] = asyncio.Queue(maxsize)
        self._session_limit = (
            min(_MAX_WAITING_PER_SESSION, max(1, maxsize // 2))
            if maxsize > 0
            else _MAX_WAITING_PER_SESSION
        )
        self._control: asyncio.Queue[None] = asyncio.Queue(_CONTROL_CAPACITY)
        self._management: asyncio.Queue[None] = asyncio.Queue(_CONTROL_CAPACITY)
        self._sessions: WeakValueDictionary[
            tuple[asyncio.Queue[None], str], asyncio.Queue[None]
        ] = WeakValueDictionary()
        self.session_key_for: Callable[[InboundMessage], str] = lambda msg: msg.session_key
        self._ready: asyncio.Queue[InboundDelivery] = asyncio.Queue()

    def _quotas(self, msg: InboundMessage) -> tuple[asyncio.Queue[None], asyncio.Queue[None]]:
        if msg.is_stop:
            shared, limit = self._control, 1
        elif msg.is_management:
            shared, limit = self._management, 2
        else:
            shared, limit = self._ordinary, self._session_limit
        key = (shared, self.session_key_for(msg))
        session = self._sessions.get(key)
        if session is None:
            session = self._sessions[key] = asyncio.Queue(limit)
        return session, shared

    def can_accept(self, msg: InboundMessage) -> bool:
        session, shared = self._quotas(msg)
        return not session.full() and not shared.full()

    def full(self) -> bool:
        """Whether all ordinary slots are in use, including waiting dispatch tasks."""
        return self._ordinary.full()

    async def put(self, msg: InboundMessage) -> None:
        while True:
            session, shared = self._quotas(msg)
            if session.full():
                blocked = session
            elif shared.full():
                blocked = shared
            else:
                self._admit(msg, session, shared)
                return
            # Wait for space without holding the other quota. After waking,
            # reselect the logical session: a route or workspace may have changed.
            await blocked.put(None)
            blocked.get_nowait()
            blocked.task_done()

    def put_nowait(self, msg: InboundMessage) -> None:
        session, shared = self._quotas(msg)
        if session.full() or shared.full():
            raise asyncio.QueueFull
        self._admit(msg, session, shared)

    def _admit(
        self, msg: InboundMessage, session: asyncio.Queue[None], shared: asyncio.Queue[None]
    ) -> None:
        # Both slots and the FIFO entry are acquired together, without yielding.
        session.put_nowait(None)
        shared.put_nowait(None)
        self._ready.put_nowait(InboundDelivery(msg, (session, shared)))

    async def claim(self) -> InboundDelivery:
        """Transfer the slot to a dispatcher waiting to enter a turn."""
        return await self._ready.get()

    async def get(self) -> InboundMessage:
        item = await self.claim()
        item.release()
        return item.message

    def get_nowait(self) -> InboundMessage:
        item = self._ready.get_nowait()
        item.release()
        return item.message

    def qsize(self) -> int:
        return self._ready.qsize()

    def empty(self) -> bool:
        return self._ready.empty()

    def task_done(self) -> None:
        self._ready.task_done()

    async def join(self) -> None:
        await self._ready.join()


@dataclass(slots=True)
class OutboundDelivery:
    """One message holding an admission slot until its consumer starts delivery."""

    message: OutboundMessage
    quota: asyncio.Queue[None]

    def take(self) -> OutboundMessage:
        self.quota.get_nowait()
        self.quota.task_done()
        return self.message


class OutboundQueue:
    """FIFO ingress with independent publication quotas for each channel instance."""

    def __init__(self, maxsize: int) -> None:
        self.maxsize = maxsize
        self.channel_capacity = maxsize if maxsize > 0 else _DEFAULT_OUTBOUND_MAXSIZE
        self._ready: asyncio.Queue[OutboundDelivery] = asyncio.Queue(maxsize)
        # A queued delivery or a blocked publisher keeps its channel quota alive.
        self._quotas: WeakValueDictionary[str, asyncio.Queue[None]] = WeakValueDictionary()

    def _delivery(self, msg: OutboundMessage) -> OutboundDelivery:
        quota = self._quotas.get(msg.channel)
        if quota is None:
            quota = self._quotas[msg.channel] = asyncio.Queue(self.channel_capacity)
        return OutboundDelivery(msg, quota)

    async def put(self, msg: OutboundMessage) -> None:
        item = self._delivery(msg)
        await item.quota.put(None)
        try:
            await self._ready.put(item)
        except BaseException:
            item.take()
            raise

    def put_nowait(self, msg: OutboundMessage) -> None:
        item = self._delivery(msg)
        item.quota.put_nowait(None)
        try:
            self._ready.put_nowait(item)
        except asyncio.QueueFull:
            item.take()
            raise

    async def claim(self) -> OutboundDelivery:
        """Transfer a queued admission slot to the channel worker."""
        return await self._ready.get()

    async def get(self) -> OutboundMessage:
        return (await self.claim()).take()

    def get_nowait(self) -> OutboundMessage:
        return self._ready.get_nowait().take()

    def qsize(self) -> int:
        return self._ready.qsize()

    def empty(self) -> bool:
        return self._ready.empty()

    def full(self) -> bool:
        return self._ready.full()

    def task_done(self) -> None:
        self._ready.task_done()

    async def join(self) -> None:
        await self._ready.join()


class MessageBus:
    """
    Async message bus that decouples chat channels from the agent core.

    Channels push messages to the inbound queue, and the agent processes
    them and pushes responses to the outbound queue.

    Queued hosts use bounded queues (default 1 000 slots). A direct host passes
    outbound_enabled=False to skip the outbound queue. An optional on_outbound
    callback receives notifications directly and takes precedence over queueing.
    """

    def __init__(
        self,
        inbound_maxsize: int = _DEFAULT_INBOUND_MAXSIZE,
        outbound_maxsize: int = _DEFAULT_OUTBOUND_MAXSIZE,
        *,
        outbound_enabled: bool = True,
        on_outbound: Callable[[OutboundMessage], Awaitable[None]] | None = None,
    ):
        self.inbound = InboundQueue(inbound_maxsize)
        self.outbound = OutboundQueue(outbound_maxsize)
        # Direct hosts return replies to the caller. Only a host with a queue
        # consumer should apply channel backpressure or enqueue progress frames.
        self.queues_outbound = outbound_enabled and on_outbound is None
        self._on_outbound = on_outbound

    @property
    def outbound_sender(self) -> Callable[[OutboundMessage], Awaitable[None]] | None:
        """Only advertise the message tool's send callback if the host can receive it."""
        return (
            self.publish_outbound if self.queues_outbound or self._on_outbound is not None else None
        )

    async def publish_inbound(self, msg: InboundMessage) -> None:
        """Publish a message from a channel to the agent."""
        if not self.inbound.can_accept(msg):
            logger.warning(
                "Inbound queue full (%d slots), waiting for capacity for %s/%s",
                self.inbound.maxsize,
                msg.channel,
                msg.chat_id,
            )
        await self.inbound.put(msg)

    async def consume_inbound(self) -> InboundMessage:
        """Consume the next inbound message (blocks until available)."""
        return await self.inbound.get()

    async def publish_outbound(self, msg: OutboundMessage) -> None:
        """Publish a notification when the host has a receiver for it."""
        if self._on_outbound is not None:
            await self._on_outbound(msg)
            return
        if not self.queues_outbound:
            return
        if self.outbound.full():
            logger.warning(
                "Outbound queue full (%d slots), waiting for capacity for %s/%s",
                self.outbound.maxsize,
                msg.channel,
                msg.chat_id,
            )
        await self.outbound.put(msg)

    async def consume_outbound(self) -> OutboundMessage:
        """Consume the next outbound message (blocks until available)."""
        return await self.outbound.get()

    def try_queue_outbound(self, msg: OutboundMessage) -> bool:
        """Best-effort feedback from a reader which must remain available for /stop."""
        if not self.queues_outbound:
            return False
        try:
            self.outbound.put_nowait(msg)
        except asyncio.QueueFull:
            return False
        return True

    @property
    def inbound_size(self) -> int:
        """Number of pending inbound messages."""
        return self.inbound.qsize()

    @property
    def outbound_size(self) -> int:
        """Number of pending outbound messages."""
        return self.outbound.qsize()
