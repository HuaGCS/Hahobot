"""Tests for ChannelManager delta coalescing to reduce streaming latency."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.base import BaseChannel
from hahobot.channels.manager import ChannelManager
from hahobot.config.schema import Config


class MockChannel(BaseChannel):
    """Mock channel for testing."""

    name = "mock"
    display_name = "Mock"

    def __init__(self, config, bus):
        super().__init__(config, bus)
        self._send_delta_mock = AsyncMock()
        self._send_mock = AsyncMock()

    async def start(self):
        pass

    async def stop(self):
        pass

    async def send(self, msg):
        """Implement abstract method."""
        return await self._send_mock(msg)

    async def send_delta(self, chat_id, delta, metadata=None):
        """Override send_delta for testing."""
        return await self._send_delta_mock(chat_id, delta, metadata)


@pytest.fixture
def config():
    """Create a minimal config for testing."""
    return Config()


@pytest.fixture
def bus():
    """Create a message bus for testing."""
    return MessageBus()


@pytest.fixture
def manager(config, bus):
    """Create a channel manager with a mock channel."""
    manager = ChannelManager(config, bus)
    manager.channels["mock"] = MockChannel({}, bus)
    return manager


async def test_workspace_change_drains_queued_and_inflight_media(manager, bus, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for workspace in (a, b):
        (workspace / "out").mkdir(parents=True)
        (workspace / "out" / "report.txt").write_text(workspace.name)
    config = Config()
    config.agents.defaults.workspace = str(a)
    manager.apply_runtime_config(config)
    channel = manager.channels["mock"]
    started, release, switching = asyncio.Event(), asyncio.Event(), asyncio.Event()
    seen = []

    async def send(msg):
        started.set()
        await release.wait()
        seen.append((msg.content, channel.resolve_outbound_media(msg.media[0]).read_text()))

    async def rebind():
        switching.set()
        await manager.drain_outbound_for_workspace_switch()
        config_b = Config()
        config_b.agents.defaults.workspace = str(b)
        manager.apply_runtime_config(config_b)

    channel._send_mock.side_effect = send
    manager._dispatch_task = asyncio.create_task(manager._dispatch_outbound())
    try:
        for label in ("first", "second"):
            await bus.publish_outbound(
                OutboundMessage("mock", "chat", label, media=["out/report.txt"])
            )
        await asyncio.wait_for(started.wait(), 1)
        change = asyncio.create_task(rebind())
        await switching.wait()
        assert not change.done()
        release.set()
        await asyncio.wait_for(change, 2)
        await bus.publish_outbound(
            OutboundMessage("mock", "chat", "third", media=["out/report.txt"])
        )
        await asyncio.wait_for(bus.outbound.join(), 1)
        assert seen == [("first", "a"), ("second", "a"), ("third", "b")]
    finally:
        release.set()
        await manager.stop_all()


async def test_workspace_drain_keeps_backlog_if_dispatcher_is_offline(manager, bus):
    await manager.drain_outbound_for_workspace_switch()
    msg = OutboundMessage("mock", "chat", "pending")
    await bus.publish_outbound(msg)
    with pytest.raises(RuntimeError, match="undelivered"):
        await manager.drain_outbound_for_workspace_switch()
    assert await bus.consume_outbound() is msg
    bus.outbound.task_done()


class TestDeltaCoalescing:
    """Tests for _stream_delta message coalescing."""

    @pytest.mark.asyncio
    async def test_single_delta_not_coalesced(self, manager, bus):
        """A single delta should be sent as-is."""
        msg = OutboundMessage(
            channel="mock",
            chat_id="chat1",
            content="Hello",
            metadata={"_stream_delta": True},
        )
        await bus.publish_outbound(msg)

        # Process one message
        async def process_one():
            try:
                m = await asyncio.wait_for(bus.consume_outbound(), timeout=0.1)
                if m.metadata.get("_stream_delta"):
                    m, pending = manager._coalesce_stream_deltas(m, bus.outbound.get_nowait)
                    # Put pending back (none expected)
                    for p in pending:
                        await bus.publish_outbound(p)
                channel = manager.channels.get(m.channel)
                if channel:
                    await channel.send_delta(m.chat_id, m.content, m.metadata)
            except TimeoutError:
                pass

        await process_one()

        manager.channels["mock"]._send_delta_mock.assert_called_once_with(
            "chat1", "Hello", {"_stream_delta": True}
        )

    @pytest.mark.asyncio
    async def test_multiple_deltas_coalesced(self, manager, bus):
        """Multiple consecutive deltas for same chat should be merged."""
        # Put multiple deltas in queue
        for text in ["Hello", " ", "world", "!"]:
            await bus.publish_outbound(
                OutboundMessage(
                    channel="mock",
                    chat_id="chat1",
                    content=text,
                    metadata={"_stream_delta": True},
                )
            )

        # Process using coalescing logic
        first_msg = await bus.consume_outbound()
        merged, pending = manager._coalesce_stream_deltas(first_msg, bus.outbound.get_nowait)

        # Should have merged all deltas
        assert merged.content == "Hello world!"
        assert merged.metadata.get("_stream_delta") is True
        # No pending messages (all were coalesced)
        assert len(pending) == 0

    @pytest.mark.asyncio
    async def test_deltas_different_chats_not_coalesced(self, manager, bus):
        """Deltas for different chats should not be merged."""
        # Put deltas for different chats
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content="Hello",
                metadata={"_stream_delta": True},
            )
        )
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat2",
                content="World",
                metadata={"_stream_delta": True},
            )
        )

        first_msg = await bus.consume_outbound()
        merged, pending = manager._coalesce_stream_deltas(first_msg, bus.outbound.get_nowait)

        # First chat should not include second chat's content
        assert merged.content == "Hello"
        assert merged.chat_id == "chat1"
        # Second chat should be in pending
        assert len(pending) == 1
        assert pending[0].chat_id == "chat2"
        assert pending[0].content == "World"

    @pytest.mark.asyncio
    async def test_stream_end_terminates_coalescing(self, manager, bus):
        """_stream_end should stop coalescing and be included in final message."""
        # Put deltas with stream_end at the end
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content="Hello",
                metadata={"_stream_delta": True, "_stream_id": "stream-1"},
            )
        )
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content=" world",
                metadata={
                    "_stream_delta": True,
                    "_stream_end": True,
                    "_merge_next": True,
                    "_resuming": True,
                    "_stream_id": "stream-1",
                },
            )
        )

        first_msg = await bus.consume_outbound()
        merged, pending = manager._coalesce_stream_deltas(first_msg, bus.outbound.get_nowait)

        # Should have merged content
        assert merged.content == "Hello world"
        # Should have stream_end flag
        assert merged.metadata.get("_stream_end") is True
        assert merged.metadata.get("_merge_next") is True
        assert merged.metadata.get("_resuming") is True
        assert merged.metadata.get("_stream_id") == "stream-1"
        # No pending
        assert len(pending) == 0

    @pytest.mark.asyncio
    async def test_merge_next_boundary_keeps_channel_buffer_open(self, manager):
        channel = manager.channels["mock"]
        msg = OutboundMessage(
            channel="mock",
            chat_id="chat1",
            content="",
            metadata={
                "_stream_end": True,
                "_merge_next": True,
                "_resuming": True,
                "_stream_id": "stream-1",
            },
        )

        await manager._send_once(channel, msg)

        channel._send_delta_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_coalesced_merge_boundary_delivers_content_as_idempotent_delta(self, manager):
        channel = manager.channels["mock"]
        msg = OutboundMessage(
            channel="mock",
            chat_id="chat1",
            content="first ",
            metadata={
                "_stream_delta": True,
                "_stream_end": True,
                "_merge_next": True,
                "_resuming": True,
                "_stream_id": "stream-1",
                "_delivery_id": "delivery-1",
            },
        )

        await manager._send_once(channel, msg)

        channel._send_delta_mock.assert_awaited_once_with(
            "chat1",
            "first ",
            {
                "_stream_delta": True,
                "_stream_id": "stream-1",
                "_delivery_id": "delivery-1",
            },
        )

    @pytest.mark.asyncio
    async def test_coalescing_stops_at_first_non_matching_boundary(self, manager, bus):
        """Only consecutive deltas should be merged; later deltas stay queued."""
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content="Hello",
                metadata={"_stream_delta": True, "_stream_id": "seg-1"},
            )
        )
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content="",
                metadata={"_stream_end": True, "_stream_id": "seg-1"},
            )
        )
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content="world",
                metadata={"_stream_delta": True, "_stream_id": "seg-2"},
            )
        )

        first_msg = await bus.consume_outbound()
        merged, pending = manager._coalesce_stream_deltas(first_msg, bus.outbound.get_nowait)

        assert merged.content == "Hello"
        assert merged.metadata.get("_stream_end") is None
        assert len(pending) == 1
        assert pending[0].metadata.get("_stream_end") is True
        assert pending[0].metadata.get("_stream_id") == "seg-1"

        # The next stream segment must remain in queue order for later dispatch.
        remaining = await bus.consume_outbound()
        assert remaining.content == "world"
        assert remaining.metadata.get("_stream_id") == "seg-2"

    @pytest.mark.asyncio
    async def test_non_delta_message_preserved(self, manager, bus):
        """Non-delta messages should be preserved in pending list."""
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content="Delta",
                metadata={"_stream_delta": True},
            )
        )
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content="Final message",
                metadata={},  # Not a delta
            )
        )

        first_msg = await bus.consume_outbound()
        merged, pending = manager._coalesce_stream_deltas(first_msg, bus.outbound.get_nowait)

        assert merged.content == "Delta"
        assert len(pending) == 1
        assert pending[0].content == "Final message"
        assert pending[0].metadata.get("_stream_delta") is None

    @pytest.mark.asyncio
    async def test_empty_queue_stops_coalescing(self, manager, bus):
        """Coalescing should stop when queue is empty."""
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content="Only message",
                metadata={"_stream_delta": True},
            )
        )

        first_msg = await bus.consume_outbound()
        merged, pending = manager._coalesce_stream_deltas(first_msg, bus.outbound.get_nowait)

        assert merged.content == "Only message"
        assert len(pending) == 0


class TestDispatchOutboundWithCoalescing:
    """Tests for the full _dispatch_outbound flow with coalescing."""

    @pytest.mark.asyncio
    async def test_dispatch_coalesces_and_processes_pending(self, manager, bus):
        """_dispatch_outbound should coalesce deltas and process pending messages."""
        # Put multiple deltas followed by a regular message
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content="A",
                metadata={"_stream_delta": True},
            )
        )
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content="B",
                metadata={"_stream_delta": True},
            )
        )
        await bus.publish_outbound(
            OutboundMessage(
                channel="mock",
                chat_id="chat1",
                content="Final",
                metadata={},  # Regular message
            )
        )

        # Run one iteration of dispatch logic manually
        pending = []
        processed = []

        # First iteration: should coalesce A+B
        if pending:
            msg = pending.pop(0)
        else:
            msg = await bus.consume_outbound()

        if msg.metadata.get("_stream_delta") and not msg.metadata.get("_stream_end"):
            msg, extra_pending = manager._coalesce_stream_deltas(msg, bus.outbound.get_nowait)
            pending.extend(extra_pending)

        channel = manager.channels.get(msg.channel)
        if channel:
            await channel.send_delta(msg.chat_id, msg.content, msg.metadata)
            processed.append(("delta", msg.content))

        # Should have sent coalesced delta
        assert processed == [("delta", "AB")]
        # Should have pending regular message
        assert len(pending) == 1
        assert pending[0].content == "Final"


async def test_dispatch_keeps_working_during_another_instances_retry(manager, bus, monkeypatch):
    slow = manager.channels["mock"]
    fast = manager.channels["mock/other"] = MockChannel({}, bus)
    sleeping = asyncio.Event()
    cancelled = asyncio.Event()
    fast_delivered = asyncio.Event()
    release = asyncio.Event()
    slow._send_mock.side_effect = RuntimeError("offline")
    fast._send_mock.side_effect = lambda msg: fast_delivered.set()

    async def hold_backoff(delay):
        sleeping.set()
        try:
            await release.wait()
        finally:
            cancelled.set()

    monkeypatch.setattr("hahobot.channels.manager.asyncio.sleep", hold_backoff)
    manager._dispatch_task = asyncio.create_task(manager._dispatch_outbound())
    try:
        await bus.publish_outbound(OutboundMessage("mock", "c", "first"))
        await asyncio.wait_for(sleeping.wait(), 1)
        await bus.publish_outbound(OutboundMessage("mock", "c", "second"))
        await bus.publish_outbound(OutboundMessage("mock/other", "c", "other"))
        await asyncio.wait_for(fast_delivered.wait(), 1)
        assert slow._send_mock.await_count == 1
    finally:
        await manager.stop_all()
    assert cancelled.is_set()

    resumed = asyncio.Event()
    slow._send_mock.side_effect = lambda msg: resumed.set()
    manager._dispatch_task = asyncio.create_task(manager._dispatch_outbound())
    try:
        await asyncio.wait_for(resumed.wait(), 1)
        assert slow._send_mock.await_args.args[0].content == "second"
    finally:
        await manager.stop_all()


async def test_interleaved_streams_keep_fifo_and_payloads(manager, bus):
    a = {"_stream_delta": True, "_stream_id": "a", "thread_id": "1"}
    b = {**a, "_stream_id": "b"}
    first = OutboundMessage(
        "mock", "c", "one", reply_to="m", media=["pic"], metadata=a, buttons=[["ok"]]
    )
    await bus.publish_outbound(OutboundMessage("mock", "c", "two", reply_to="m", metadata=a))
    other = OutboundMessage("mock", "c", "three", metadata=b)
    await bus.publish_outbound(other)
    await bus.publish_outbound(OutboundMessage("mock", "c", "four", metadata=a))
    merged, boundary = manager._coalesce_stream_deltas(first, bus.outbound.get_nowait)
    assert merged.content == "onetwo"
    assert merged.reply_to == "m"
    assert merged.media == ["pic"]
    assert merged.buttons == [["ok"]]
    assert boundary == [other]
    assert (await bus.consume_outbound()).content == "four"


@pytest.mark.parametrize(
    "fields",
    [
        {"media": ["attachment"]},
        {"buttons": [["ok"]]},
        {"reply_to": "m"},
        {"metadata": {"_stream_delta": True, "thread_id": "other"}},
    ],
)
async def test_distinct_delta_payloads_form_fifo_boundary(manager, bus, fields):
    first = OutboundMessage("mock", "c", "first", metadata={"_stream_delta": True})
    next_msg = OutboundMessage("mock", "c", "second", **{"metadata": first.metadata, **fields})
    await bus.publish_outbound(next_msg)
    assert manager._coalesce_stream_deltas(first, bus.outbound.get_nowait) == (first, [next_msg])


async def test_full_channel_backpressures_only_its_own_publishers_and_discovers_new_channel(config):
    bus = MessageBus(outbound_maxsize=1)
    manager = ChannelManager(config, bus)
    slow = manager.channels["slow"] = MockChannel({}, bus)
    in_flight = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def slow_send(msg):
        if msg.content == "running":
            in_flight.set()
            await release.wait()
        if msg.content == "third":
            finished.set()

    slow._send_mock.side_effect = slow_send
    manager._dispatch_task = asyncio.create_task(manager._dispatch_outbound())
    extra = None
    try:
        await bus.publish_outbound(OutboundMessage("slow", "c", "running"))
        await asyncio.wait_for(in_flight.wait(), 1)
        await bus.publish_outbound(OutboundMessage("slow", "c", "second"))
        extra = asyncio.create_task(bus.publish_outbound(OutboundMessage("slow", "c", "third")))
        await asyncio.sleep(0)
        assert not extra.done()

        fast = manager.channels["late"] = MockChannel({}, bus)
        sent = asyncio.Event()
        fast._send_mock.side_effect = lambda msg: sent.set()
        await asyncio.wait_for(bus.publish_outbound(OutboundMessage("late", "c", "ok")), 1)
        await asyncio.wait_for(sent.wait(), 1)
        assert not extra.done()

        joined = asyncio.create_task(bus.outbound.join())
        await asyncio.sleep(0)
        assert not joined.done()
        release.set()
        await asyncio.wait_for(extra, 1)
        await asyncio.wait_for(finished.wait(), 1)
        await asyncio.wait_for(joined, 1)
        assert [call.args[0].content for call in slow._send_mock.await_args_list] == [
            "running",
            "second",
            "third",
        ]
    finally:
        release.set()
        if extra is not None:
            extra.cancel()
            await asyncio.gather(extra, return_exceptions=True)
        await manager.stop_all()


async def test_slow_worker_coalesces_deltas_published_after_first_send(manager, bus):
    slow = manager.channels["mock"]
    routed = manager.channels["barrier"] = MockChannel({}, bus)
    first_sending = asyncio.Event()
    release = asyncio.Event()
    all_routed = asyncio.Event()
    finished = asyncio.Event()

    async def delta(chat, content, metadata):
        if content == "A":
            first_sending.set()
            await release.wait()
        if metadata.get("_stream_end"):
            finished.set()

    slow._send_delta_mock.side_effect = delta
    routed._send_mock.side_effect = lambda msg: all_routed.set()
    manager._dispatch_task = asyncio.create_task(manager._dispatch_outbound())
    try:

        def frame(content, **extra):
            return OutboundMessage(
                "mock", "c", content, metadata={"_stream_delta": True, "_stream_id": "id", **extra}
            )

        await bus.publish_outbound(frame("A"))
        await asyncio.wait_for(first_sending.wait(), 1)
        # Each delta arrives in a different loop turn while transport is blocked.
        for content in ("B", "C", "D"):
            await bus.publish_outbound(frame(content))
            await asyncio.sleep(0)
        await bus.publish_outbound(frame("", _stream_end=True))
        await bus.publish_outbound(OutboundMessage("barrier", "c", "ok"))
        await asyncio.wait_for(all_routed.wait(), 1)
        release.set()
        await asyncio.wait_for(finished.wait(), 1)
        await asyncio.wait_for(bus.outbound.join(), 1)
        assert [call.args[1] for call in slow._send_delta_mock.await_args_list] == ["A", "BCD", ""]
    finally:
        release.set()
        await manager.stop_all()


async def test_cancelled_publish_and_nowait_full_refund_channel_quota():
    bus = MessageBus(outbound_maxsize=1)
    using_ingress = OutboundMessage("a", "c", "first")
    waiting = OutboundMessage("b", "c", "next")
    bus.outbound.put_nowait(using_ingress)
    with pytest.raises(asyncio.QueueFull):
        bus.outbound.put_nowait(waiting)
    extra = asyncio.create_task(bus.publish_outbound(waiting))
    await asyncio.sleep(0)
    assert not extra.done()
    extra.cancel()
    with pytest.raises(asyncio.CancelledError):
        await extra
    assert bus.outbound.get_nowait() is using_ingress
    bus.outbound.task_done()
    bus.outbound.put_nowait(waiting)
    assert await bus.consume_outbound() is waiting
    bus.outbound.task_done()
    await asyncio.wait_for(bus.outbound.join(), 1)
