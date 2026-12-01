from __future__ import annotations

import asyncio

import pytest

from hahobot.bus.events import InboundMessage, OutboundMessage
from hahobot.bus.queue import MessageBus


@pytest.mark.asyncio
async def test_publish_inbound_waits_for_capacity() -> None:
    bus = MessageBus(inbound_maxsize=1)
    first = InboundMessage(channel="cli", sender_id="u1", chat_id="c1", content="one")
    second = InboundMessage(channel="cli", sender_id="u1", chat_id="c1", content="two")

    await bus.publish_inbound(first)
    blocked = asyncio.create_task(bus.publish_inbound(second))
    await asyncio.sleep(0)

    assert not blocked.done()

    consumed = await bus.consume_inbound()
    assert consumed.content == "one"

    await asyncio.wait_for(blocked, timeout=1)
    assert bus.inbound_size == 1
    assert (await bus.consume_inbound()).content == "two"


async def test_inbound_stop_reserve_and_claimed_slots():
    bus = MessageBus(inbound_maxsize=1)
    normal = InboundMessage("test", "u", "c", "one")
    stop = InboundMessage("test", "u", "c", "  /STOP  ")
    bus.inbound.put_nowait(normal)
    bus.inbound.put_nowait(stop)
    for msg in (normal, stop, InboundMessage("test", "u", "c", "/stop later")):
        with pytest.raises(asyncio.QueueFull):
            bus.inbound.put_nowait(msg)

    # A previously admitted normal message stays ahead of the command.
    held = await bus.inbound.claim()
    assert held.message is normal
    assert bus.inbound.get_nowait() is stop
    bus.inbound.task_done()
    assert bus.inbound.empty() and bus.inbound.full()
    assert bus.inbound.can_accept(stop)
    assert not bus.inbound.can_accept(InboundMessage("system", "agent", "c", "/stop"))
    assert not bus.inbound.can_accept(InboundMessage("test", "u", "c", "/stop later"))
    held.release()
    held.release()  # Cancellation and successful turn admission share cleanup.
    bus.inbound.task_done()
    await asyncio.wait_for(bus.inbound.join(), 1)
    assert bus.inbound.can_accept(normal)


async def test_full_global_queue_does_not_leak_slot_when_publisher_is_cancelled():
    bus = MessageBus(inbound_maxsize=2)
    first, other, waiting = (InboundMessage("cli", "member", k, "hi") for k in ("a", "b", "c"))
    for msg in (first, other):
        bus.inbound.put_nowait(msg)
    with pytest.raises(asyncio.QueueFull):
        bus.inbound.put_nowait(waiting)
    publish = asyncio.create_task(bus.publish_inbound(waiting))
    await asyncio.sleep(0)
    assert not publish.done()
    publish.cancel()
    with pytest.raises(asyncio.CancelledError):
        await publish
    assert await bus.consume_inbound() is first
    bus.inbound.task_done()
    assert bus.inbound.can_accept(waiting)
    bus.inbound.put_nowait(waiting)
    for expected in (other, waiting):
        assert await bus.consume_inbound() is expected
        bus.inbound.task_done()
    await asyncio.wait_for(bus.inbound.join(), 1)


async def test_waiting_publisher_rechecks_changed_route_before_admission():
    bus = MessageBus(inbound_maxsize=2)
    routes = {}
    bus.inbound.session_key_for = lambda msg: routes.get(msg.session_key, msg.session_key)
    first, hot, routed = (InboundMessage("cli", "u", key, "hi") for key in ("a", "b", "alias"))
    bus.inbound.put_nowait(first)
    bus.inbound.put_nowait(hot)
    task = asyncio.create_task(bus.publish_inbound(routed))
    try:
        await asyncio.sleep(0)
        assert not task.done()
        routes[routed.session_key] = hot.session_key
        assert await bus.consume_inbound() is first
        bus.inbound.task_done()
        await asyncio.sleep(0)
        assert not task.done()  # One global slot is free, but the new target is full.
        assert await bus.consume_inbound() is hot
        bus.inbound.task_done()
        await asyncio.wait_for(task, 1)
        assert bus.inbound.get_nowait() is routed
        bus.inbound.task_done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_concurrent_stops_and_operator_commands_have_bounded_independent_reserves():
    bus = MessageBus(inbound_maxsize=1)
    put = bus.inbound.put_nowait
    put(InboundMessage("test", "a", "room", "ordinary"))
    for i in range(16):
        put(InboundMessage("test", "a", str(i), "/stop"))
    assert not bus.inbound.can_accept(InboundMessage("test", "a", "another", "/STOP"))
    for command in ("/status", "/restart"):
        put(InboundMessage("test", "a", "room", command))
    assert not bus.inbound.can_accept(InboundMessage("test", "a", "room", "/status"))
    assert bus.inbound.can_accept(InboundMessage("test", "a", "another", " /STATUS "))
    for i in range(7):
        for command in ("/status", "/restart"):
            put(InboundMessage("test", "a", str(i), command))
    assert not bus.inbound.can_accept(InboundMessage("test", "a", "another", "/status"))
    for content in ("/status more", "/restart now"):
        assert not bus.inbound.can_accept(InboundMessage("test", "a", "another", content))
    assert not bus.inbound.can_accept(InboundMessage("system", "agent", "another", "/status"))


@pytest.mark.asyncio
async def test_publish_outbound_waits_for_capacity() -> None:
    bus = MessageBus(outbound_maxsize=1)
    first = OutboundMessage(channel="cli", chat_id="c1", content="one")
    second = OutboundMessage(channel="cli", chat_id="c1", content="two")

    await bus.publish_outbound(first)
    blocked = asyncio.create_task(bus.publish_outbound(second))
    await asyncio.sleep(0)

    assert not blocked.done()

    consumed = await bus.consume_outbound()
    assert consumed.content == "one"

    await asyncio.wait_for(blocked, timeout=1)
    assert bus.outbound_size == 1
    assert (await bus.consume_outbound()).content == "two"


@pytest.mark.parametrize("subscribe", [False, True])
async def test_direct_host_notifications_never_use_channel_queue(subscribe) -> None:
    received = []

    async def notify(message):
        received.append(message)

    bus = MessageBus(
        outbound_maxsize=1, outbound_enabled=False, on_outbound=notify if subscribe else None
    )
    messages = [OutboundMessage("sdk", "c1", text) for text in ("first", "second")]
    async with asyncio.timeout(1):
        for message in messages:
            await bus.publish_outbound(message)
    assert received == (messages if subscribe else [])
    assert (bus.outbound_sender is not None) is subscribe
    assert bus.outbound.empty()
