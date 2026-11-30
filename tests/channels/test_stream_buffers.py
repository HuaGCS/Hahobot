from unittest.mock import patch

import pytest

from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.base import NonRetriableSendError
from hahobot.channels.manager import ChannelManager
from hahobot.channels.streaming import StreamBufferMixin, StreamBuffers
from hahobot.config.schema import Config


def test_stream_buffers_evict_inactive_and_expired_entries(monkeypatch):
    now = 1.0
    monkeypatch.setattr("hahobot.channels.streaming.monotonic", lambda: now)
    buffers = StreamBuffers(capacity=2, ttl=10)
    a, b, c = (("room", name, None) for name in "abc")
    buffers[a] = StreamBufferMixin(text="first")
    buffers[b] = StreamBufferMixin(text="second")
    now = 9.0
    assert buffers.get(a).text == "first"
    buffers[c] = StreamBufferMixin(text="third")
    assert list(buffers) == [a, c]
    now = 18.0
    assert buffers.get(c).text == "third"
    now = 19.0
    assert buffers.get(a) is None
    assert list(buffers) == [c]


@pytest.mark.parametrize("name", ["telegram", "discord", "matrix", "feishu"])
async def test_stream_cleanup_after_failed_end_and_stop(name):
    from hahobot.channels.registry import load_channel_class

    if name == "matrix":
        pytest.importorskip("nio")
    cfg = Config()
    cfg.channels.send_max_retries = 2
    bus = MessageBus()
    manager = ChannelManager(cfg, bus)
    channel = load_channel_class(name)(getattr(cfg.channels, name), bus)
    end = OutboundMessage(name, "chat", "", metadata={"_stream_end": True, "_stream_id": "lost"})
    active = ("chat", "active", None)
    abandoned = ("chat", "lost", None)
    channel._stream_bufs[active] = StreamBufferMixin(text="another turn")
    channel._stream_bufs[abandoned] = StreamBufferMixin(text="track until retry finishes")

    async def failure(*args):
        assert channel._stream_bufs.get(abandoned) is not None
        raise RuntimeError("temporarily unavailable")

    with (
        patch.object(channel, "send_delta", side_effect=failure) as send_delta,
        patch("hahobot.channels.manager._SEND_RETRY_DELAYS", (0,)),
    ):
        await manager._send_with_retry(channel, end)

    assert send_delta.await_count == 2
    assert list(channel._stream_bufs) == [active]
    with patch.object(channel, "send_delta", side_effect=NonRetriableSendError("closed")):
        end.metadata["_stream_id"] = "active"
        await manager._send_with_retry(channel, end)
    assert not channel._stream_bufs

    channel._stream_bufs[active] = StreamBufferMixin(text="unfinished")
    await channel.stop()
    assert not channel._stream_bufs
