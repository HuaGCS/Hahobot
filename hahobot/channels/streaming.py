"""Shared state for platform-specific progressive message delivery."""

from collections import OrderedDict
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, TypeVar

StreamKey = tuple[str, str | None, str | None]


def stream_buffer_key(chat_id: str, metadata: dict[str, Any]) -> StreamKey:
    """Identify a segment, including its platform thread for legacy senders."""
    stream = metadata.get("_stream_id")
    thread = next(
        (
            metadata[k]
            for k in ("message_thread_id", "thread_id", "thread_root_event_id")
            if metadata.get(k) is not None
        ),
        None,
    )
    return (
        chat_id,
        str(stream) if stream is not None else None,
        str(thread) if thread is not None else None,
    )


@dataclass
class StreamBufferMixin:
    """Accumulate a delta once across consecutive retries of a delivery."""

    text: str = ""
    last_delivery_id: str | None = None
    last_used: float = field(default=0.0, init=False, repr=False, compare=False)

    def append_delta(self, delta: str, delivery_id: str | None) -> None:
        if delivery_id is None or delivery_id != self.last_delivery_id:
            self.text += delta
            self.last_delivery_id = delivery_id


_Buffer = TypeVar("_Buffer", bound=StreamBufferMixin)


class StreamBuffers(OrderedDict[StreamKey, _Buffer]):
    """Bound unfinished streams by capacity and idle time, refreshing on delivery."""

    def __init__(self, capacity: int = 256, ttl: float = 1800.0):
        super().__init__()
        self.capacity = capacity
        self.ttl = ttl

    def _expire(self, now: float) -> None:
        while self:
            oldest = next(iter(self.values()))
            if now - oldest.last_used < self.ttl:
                break
            self.popitem(last=False)

    def get(self, key: StreamKey) -> _Buffer | None:
        now = monotonic()
        self._expire(now)
        buf = super().get(key)
        if buf is not None:
            buf.last_used = now
            self.move_to_end(key)
        return buf

    def __setitem__(self, key: StreamKey, buf: _Buffer) -> None:
        now = monotonic()
        self._expire(now)
        buf.last_used = now
        super().__setitem__(key, buf)
        self.move_to_end(key)
        if len(self) > self.capacity:
            self.popitem(last=False)
