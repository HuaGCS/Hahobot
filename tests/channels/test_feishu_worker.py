"""Exercise two SDK dispatchers in independent processes without connecting to Feishu."""

import asyncio
import json
import multiprocessing
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

pytest.importorskip("lark_oapi")

from hahobot.bus.queue import MessageBus
from hahobot.channels.feishu import FeishuChannel
from hahobot.channels.feishu_ws import receive_feishu_events
from hahobot.config.schema import FeishuConfig


def _offline_feishu_worker(sender, app_id, app_secret, encrypt_key, verification_token):
    import lark_oapi.ws.client as sdk

    def feed_events(client):
        async def run():
            event = {
                "schema": "2.0",
                "header": {"event_type": "im.message.receive_v1"},
                "event": {"message": {"message_id": app_id, "content": str(os.getpid())}},
            }
            assert client._event_handler.do_without_validation(json.dumps(event).encode()) is None
            await asyncio.Event().wait()

        sdk.loop.run_until_complete(run())

    with patch.object(sdk.Client, "start", feed_events):
        receive_feishu_events(sender, app_id, app_secret, encrypt_key, verification_token)


@pytest.mark.asyncio
async def test_feishu_instances_own_and_reap_independent_sdk_workers(monkeypatch):
    monkeypatch.setattr("hahobot.channels.feishu.receive_feishu_events", _offline_feishu_worker)
    monkeypatch.setattr(FeishuChannel, "_fetch_bot_open_id", lambda _: "ou_test")
    channels = [
        FeishuChannel(FeishuConfig(app_id=app_id, app_secret="local"), MessageBus())
        for app_id in ("first", "second")
    ]
    events = asyncio.Queue()

    async def on_message(self, data):
        await events.put((self.config.app_id, data.event.message))

    monkeypatch.setattr(FeishuChannel, "_on_message", on_message)
    tasks = [asyncio.create_task(channel.start()) for channel in channels]
    try:
        received = [await asyncio.wait_for(events.get(), 60) for _ in channels]
        assert {name for name, _ in received} == {"first", "second"}
        assert all(name == message.message_id for name, message in received)
        pids = {int(message.content) for _, message in received}
        assert len(pids) == 2
        await channels[0].stop()
        assert tasks[0].done() and not tasks[1].done()
    finally:
        await asyncio.gather(*(channel.stop() for channel in channels))
        await asyncio.gather(*tasks)
    assert pids.isdisjoint(p.pid for p in multiprocessing.active_children())


async def test_cancel_during_worker_join_reaps_child_before_pipe_is_closed(monkeypatch):
    loop = asyncio.get_running_loop()
    reading = asyncio.Event()
    joining = asyncio.Event()
    finish_join = threading.Event()
    child_exited = threading.Event()
    read_finished = threading.Event()
    process = Mock(pid=12345)
    process.is_alive.side_effect = lambda: not child_exited.is_set()
    process.kill.side_effect = child_exited.set

    def join(timeout=None):
        if timeout is not None:
            loop.call_soon_threadsafe(joining.set)
            assert finish_join.wait(3)
        else:
            assert child_exited.is_set()

    def recv_bytes():
        loop.call_soon_threadsafe(reading.set)
        assert child_exited.wait(3)
        read_finished.set()
        raise EOFError

    def close_reader():
        assert read_finished.is_set()

    receiver = SimpleNamespace(recv_bytes=recv_bytes, close=Mock(side_effect=close_reader))
    sender = Mock()
    process.join.side_effect = join
    ctx = SimpleNamespace(Pipe=lambda **kw: (receiver, sender), Process=lambda **kw: process)
    monkeypatch.setattr("hahobot.channels.feishu.multiprocessing.get_context", lambda method: ctx)
    channel = FeishuChannel(FeishuConfig(), MessageBus())
    channel._running = True
    # Simulate full occupancy of the shared pool by blocking receivers.
    with ThreadPoolExecutor(max_workers=1) as default_pool:
        run_in_executor = loop.run_in_executor

        def use_small_default(executor, fn, *args):
            return run_in_executor(executor or default_pool, fn, *args)

        monkeypatch.setattr(loop, "run_in_executor", use_small_default)
        task = asyncio.create_task(channel._receive_events(set()))
        try:
            await asyncio.wait_for(reading.wait(), 1)
            task.cancel()
            await asyncio.wait_for(joining.wait(), 1)
            task.cancel()
            await asyncio.sleep(0)
            receiver.close.assert_not_called()
        finally:
            finish_join.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
    process.kill.assert_called_once()
    process.close.assert_called_once()
    receiver.close.assert_called_once()
