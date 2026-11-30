"""Async message queue for decoupled channel-agent communication."""

import asyncio
import logging
from dataclasses import dataclass
from weakref import WeakValueDictionary

from hahobot.bus.events import InboundMessage, OutboundMessage

logger = logging.getLogger(__name__)

# Maximum number of messages that can queue before back-pressure kicks in.
# Prevents unbounded memory growth when the agent is slower than inbound rate.
_DEFAULT_INBOUND_MAXSIZE = 1000
_DEFAULT_OUTBOUND_MAXSIZE = 1000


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

    Both queues are bounded (default 1 000 slots each). When a queue is full,
    publishers wait until the consumer catches up, which applies natural
    back-pressure and prevents unbounded memory growth.
    """

    def __init__(
        self,
        inbound_maxsize: int = _DEFAULT_INBOUND_MAXSIZE,
        outbound_maxsize: int = _DEFAULT_OUTBOUND_MAXSIZE,
    ):
        self.inbound: asyncio.Queue[InboundMessage] = asyncio.Queue(maxsize=inbound_maxsize)
        self.outbound = OutboundQueue(outbound_maxsize)

    async def publish_inbound(self, msg: InboundMessage) -> None:
        """Publish a message from a channel to the agent."""
        if self.inbound.full():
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
        """Publish a response from the agent to channels."""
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

    @property
    def inbound_size(self) -> int:
        """Number of pending inbound messages."""
        return self.inbound.qsize()

    @property
    def outbound_size(self) -> int:
        """Number of pending outbound messages."""
        return self.outbound.qsize()
