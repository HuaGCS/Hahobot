"""Shared state for platform-specific progressive message delivery."""

from dataclasses import dataclass
from typing import Any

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

    def append_delta(self, delta: str, delivery_id: str | None) -> None:
        if delivery_id is None or delivery_id != self.last_delivery_id:
            self.text += delta
            self.last_delivery_id = delivery_id
