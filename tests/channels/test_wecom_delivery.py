"""Delivery error propagation for the WeCom channel."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.base import NonRetriableSendError
from hahobot.channels.wecom import WecomChannel
from hahobot.config.schema import WecomConfig


async def test_group_sender_acl_protects_welcome_download_and_reply_frame(monkeypatch, tmp_path):
    channel = WecomChannel(WecomConfig(allow_from=["member"], welcome_message="Hi"), MessageBus())
    channel._client = SimpleNamespace(
        download_file=AsyncMock(return_value=(b"attachment", "note.txt")), reply_welcome=AsyncMock()
    )
    monkeypatch.setattr("hahobot.channels.wecom.get_media_dir", lambda _channel: tmp_path)
    frame = {
        "body": {
            "msgid": "one",
            "chatid": "member",
            "chattype": "group",
            "from": {"userid": "guest"},
            "file": {
                "url": "https://example.invalid/note.txt",
                "aeskey": "test",
                "name": "note.txt",
            },
        }
    }

    await channel._on_enter_chat(frame)
    await channel._on_file_message(frame)
    channel._client.reply_welcome.assert_not_awaited()
    channel._client.download_file.assert_not_awaited()
    assert list(tmp_path.iterdir()) == []
    assert not channel._processed_message_ids
    assert not channel._chat_frames
    assert channel.bus.inbound_size == 0

    frame["body"]["from"]["userid"] = "member"
    await channel._on_enter_chat(frame)
    await channel._on_file_message(frame)
    channel._client.reply_welcome.assert_awaited_once()
    assert (tmp_path / "note.txt").read_bytes() == b"attachment"
    assert channel._chat_frames["member"] is frame
    inbound = channel.bus.inbound.get_nowait()
    assert inbound.sender_id == "member"
    assert inbound.metadata["chat_type"] == "group"


@pytest.mark.asyncio
async def test_send_raises_when_client_is_not_initialized() -> None:
    channel = WecomChannel(
        WecomConfig(enabled=True, bot_id="bot", secret="secret", allow_from=["*"]),
        MessageBus(),
    )

    with pytest.raises(RuntimeError, match="client is not initialized"):
        await channel.send(OutboundMessage(channel="wecom", chat_id="chat1", content="hello"))


@pytest.mark.asyncio
async def test_send_raises_when_chat_frame_is_unavailable() -> None:
    channel = WecomChannel(
        WecomConfig(enabled=True, bot_id="bot", secret="secret", allow_from=["*"]),
        MessageBus(),
    )
    channel._client = object()

    with pytest.raises(NonRetriableSendError, match="chat frame is unavailable"):
        await channel.send(OutboundMessage(channel="wecom", chat_id="chat1", content="hello"))
