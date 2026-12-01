"""Bound queued gateway turns across dequeue, session locking and model admission."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from hahobot.bootstrap import build_agent_loop
from hahobot.bus.events import InboundMessage, OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.config.schema import Config
from hahobot.providers.base import GenerationSettings, LLMResponse


def _message(chat, content):
    return InboundMessage(channel="test", sender_id="user", chat_id=chat, content=content)


@asynccontextmanager
async def _running_agent(workspace, respond, *, inbound_capacity=4, outbound_capacity=1000):
    config = Config()
    config.agents.defaults.workspace = str(workspace)
    bus = MessageBus(inbound_maxsize=inbound_capacity, outbound_maxsize=outbound_capacity)
    provider = MagicMock()
    provider.generation = GenerationSettings(max_tokens=4096)
    provider.estimate_prompt_tokens.return_value = (64, "fixture")

    async def chat(*, messages, **kwargs):
        # ContextBuilder appends the user's plain text after its runtime context.
        prompt = messages[-1]["content"].splitlines()[-1]
        await respond(prompt)
        return LLMResponse(content=f"completed {prompt}")

    provider.chat_with_retry = AsyncMock(side_effect=chat)
    loop = build_agent_loop(config, bus=bus, provider=provider)
    supervisor = asyncio.create_task(loop.run())
    try:
        async with asyncio.timeout(8):
            yield loop, bus
    finally:
        loop.stop()
        supervisor.cancel()
        await asyncio.gather(supervisor, return_exceptions=True)
        tasks = [task for session_tasks in loop._active_tasks.values() for task in session_tasks]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await loop.close_mcp()


def _observe_two_waiters(loop, monkeypatch):
    """Signal once two dispatched messages are past the ingress FIFO at turn_guard."""
    reached = asyncio.Event()
    count = 0
    get_lock = loop.sessions.get_turn_lock

    def observe(key):
        nonlocal count
        count += 1
        if count == 2:
            reached.set()
        return get_lock(key)

    monkeypatch.setattr(loop.sessions, "get_turn_lock", observe)
    return reached


async def test_stop_can_cancel_before_task_starts_and_survive_full_outbox(tmp_path):
    calls = []

    async def respond(prompt):
        calls.append(prompt)

    async with _running_agent(tmp_path, respond, outbound_capacity=1) as (_, bus):
        # The ready FIFO is prefilled before the supervisor gets a timeslice.
        bus.outbound.put_nowait(OutboundMessage("test", "a", "transport busy"))
        bus.inbound.put_nowait(_message("a", "old-1"))
        bus.inbound.put_nowait(_message("a", "old-2"))
        bus.inbound.put_nowait(_message("a", "/stop"))
        await bus.inbound.join()
        assert not calls and not bus.inbound.full()
        assert (await bus.consume_outbound()).content == "transport busy"
        await bus.publish_inbound(_message("b", "fresh"))
        assert (await bus.consume_outbound()).content == "completed fresh"
        assert calls == ["fresh"]


@pytest.mark.parametrize("same_session", [True, False], ids=["session-lock", "execution-limit"])
async def test_queued_turns_keep_their_inbound_quota_until_admitted(
    tmp_path, monkeypatch, same_session
):
    monkeypatch.setenv("NANOBOT_MAX_CONCURRENT_REQUESTS", "1")
    entered, release = asyncio.Event(), asyncio.Event()

    async def respond(prompt):
        if prompt == "slow":
            entered.set()
            await release.wait()

    async with _running_agent(tmp_path, respond, inbound_capacity=4 if same_session else 2) as (
        loop,
        bus,
    ):
        await bus.publish_inbound(_message("hot", "slow"))
        await entered.wait()
        both_waiting = _observe_two_waiters(loop, monkeypatch)

        def waiting_message(i):
            return _message("hot" if same_session else f"chat-{i}", f"queued-{i}")

        for i in range(2):
            await bus.publish_inbound(waiting_message(i))
        await both_waiting.wait()
        attempted = asyncio.Event()
        accepted = []

        async def publish_burst():
            attempted.set()
            for i in range(2, 32):
                await bus.publish_inbound(waiting_message(i))
                accepted.append(i)

        producer = asyncio.create_task(publish_burst())
        try:
            await attempted.wait()
            assert accepted == []
            assert sum(len(tasks) for tasks in loop._active_tasks.values()) <= 3
            release.set()
            await producer
            replies = [(await bus.consume_outbound()).content for _ in range(33)]
            expected = ["completed slow", *(f"completed queued-{i}" for i in range(32))]
            if same_session:
                assert replies == expected
            else:
                assert sorted(replies) == sorted(expected)
        finally:
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)


async def test_hot_session_leaves_room_for_another_turn_and_management(tmp_path, monkeypatch):
    monkeypatch.setenv("NANOBOT_MAX_CONCURRENT_REQUESTS", "2")
    started, release = asyncio.Event(), asyncio.Event()

    async def respond(prompt):
        if prompt == "slow":
            started.set()
            await release.wait()

    async with _running_agent(tmp_path, respond) as (loop, bus):
        loop.set_session_route("test:alias", "test:hot")
        try:
            await bus.publish_inbound(_message("hot", "slow"))
            await started.wait()
            for origin in ("hot", "alias"):
                await bus.publish_inbound(_message(origin, "queued"))
            assert not bus.inbound.full()
            for origin in ("hot", "alias"):
                assert not bus.inbound.can_accept(_message(origin, "overflow"))

            bus.inbound.put_nowait(_message("cold", "hello"))
            assert (await bus.consume_outbound()).content == "completed hello"
            bus.inbound.put_nowait(_message("hot", "/status"))
            assert (await bus.consume_outbound()).chat_id == "hot"
            loop.restart_handler = AsyncMock()
            bus.inbound.put_nowait(_message("alias", "/restart"))
            assert "Restarting" in (await bus.consume_outbound()).content
            loop.restart_handler.assert_awaited_once()
        finally:
            release.set()
            await bus.inbound.join()


async def test_stop_reaches_saturated_session_and_only_cancels_its_turns(tmp_path, monkeypatch):
    monkeypatch.setenv("NANOBOT_MAX_CONCURRENT_REQUESTS", "2")
    started = {prompt: asyncio.Event() for prompt in ("target", "other")}
    release_other, cancelled_target = asyncio.Event(), asyncio.Event()
    calls = []

    async def respond(prompt):
        calls.append(prompt)
        if prompt == "target":
            started[prompt].set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled_target.set()
                raise
        if prompt == "other":
            started[prompt].set()
            await release_other.wait()

    async with _running_agent(tmp_path, respond) as (loop, bus):
        for chat in ("target", "other"):
            await bus.publish_inbound(_message(chat, chat))
            await started[chat].wait()
        both_waiting = _observe_two_waiters(loop, monkeypatch)
        for content in ("old-1", "old-2"):
            await bus.publish_inbound(_message("target", content))
        await both_waiting.wait()

        await bus.publish_inbound(_message("target", "/stop"))
        ack = await bus.consume_outbound()
        assert ack.chat_id == "target" and ack.content
        assert cancelled_target.is_set()
        assert calls == ["target", "other"]

        await bus.publish_inbound(_message("target", "fresh"))
        fresh = await bus.consume_outbound()
        assert (fresh.chat_id, fresh.content) == ("target", "completed fresh")
        release_other.set()
        other = await bus.consume_outbound()
        assert (other.chat_id, other.content) == ("other", "completed other")
        assert calls == ["target", "other", "fresh"]


async def test_status_waiting_for_workspace_switch_does_not_block_stop(tmp_path):
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def respond(prompt):
        assert prompt == "old turn"
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async with _running_agent(tmp_path / "a", respond) as (loop, bus):
        await bus.publish_inbound(_message("target", "old turn"))
        await entered.wait()
        new_config = Config()
        new_config.agents.defaults.workspace = str(tmp_path / "b")
        change = asyncio.create_task(loop.reload_runtime_config(new_config))
        try:
            await loop.workspace_gate.wait_for_switch()
            # /status is registered as a priority command, but needs the new workspace.
            # /stop behind it must still reach the old turn so the switch can proceed.
            await bus.publish_inbound(_message("observer", "/status"))
            await bus.publish_inbound(_message("target", "/stop"))
            await cancelled.wait()
            await change
            replies = [await bus.consume_outbound(), await bus.consume_outbound()]
            assert [reply.chat_id for reply in replies] == ["target", "observer"]
            assert all(reply.content for reply in replies)
            assert loop.workspace == tmp_path / "b"
        finally:
            change.cancel()
            await asyncio.gather(change, return_exceptions=True)
