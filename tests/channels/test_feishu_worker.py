"""Exercise two SDK dispatchers in independent processes without connecting to Feishu."""

import asyncio
import json
import multiprocessing
import os
from unittest.mock import patch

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
