"""Audience routing for persisted and runtime sessions, including bot instances and threads."""

import pytest

from hahobot.agent.memory_models import is_group_memory_turn, resolve_memory_audience
from hahobot.bus.events import InboundMessage


@pytest.mark.parametrize(
    ("channel", "chat", "metadata", "group"),
    [
        ("telegram/home", "-987:topic:9", {}, True),
        ("telegram", "123", {}, False),
        ("discord", "123", {"guild_id": "42"}, True),
        ("discord/work", "123", {"is_group": False}, False),
        ("slack/work", "G123:234.12", {}, True),
        ("slack", "D123", {}, False),
        ("matrix/work", "!room:server", {}, True),
        ("matrix", "!one:server", {"is_group": False}, False),
        ("feishu", "oc_room", {}, True),
        ("feishu", "ou_user", {}, False),
        ("qq", "opaque", {}, True),
        ("qq", "opaque", {"is_group": False}, False),
        ("wecom", "opaque", {"chat_type": "single"}, False),
        ("wecom", "opaque", {"chat_type": "group"}, True),
        ("weixin", "r@chatroom", {}, True),
        ("weixin", "wx-user", {}, False),
        ("dingtalk", "group:id", {}, True),
        ("whatsapp", "r@g.us", {}, True),
        ("mochat", "opaque", {"is_group": True}, True),
        ("webui", "default", {}, False),
    ],
)
def test_known_memory_audience_routes(channel, chat, metadata, group):
    msg = InboundMessage(channel, "member", chat, "", metadata=metadata)
    assert is_group_memory_turn(msg) is group


def test_saved_audience_is_used_in_background_without_platform_event():
    assert (
        resolve_memory_audience(
            channel="qq/second", chat_id="opaque", session_metadata={"audience": "private"}
        )
        == "private"
    )
    assert (
        resolve_memory_audience(
            channel="feishu", chat_id="chat", session_metadata={"audience": "group"}
        )
        == "group"
    )
