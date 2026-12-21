from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

# Check optional Slack dependencies before running tests
try:
    import slack_sdk  # noqa: F401
except ImportError:
    pytest.skip("Slack dependencies not installed (slack-sdk)", allow_module_level=True)

from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.slack import SlackChannel
from hahobot.config.schema import SlackConfig


class _FakeAsyncWebClient:
    def __init__(self) -> None:
        self.chat_post_calls: list[dict[str, object | None]] = []
        self.file_upload_calls: list[dict[str, object | None]] = []
        self.reactions_add_calls: list[dict[str, object | None]] = []
        self.reactions_remove_calls: list[dict[str, object | None]] = []

    async def chat_postMessage(  # noqa: N802
        self,
        *,
        channel: str,
        text: str,
        thread_ts: str | None = None,
    ) -> None:
        self.chat_post_calls.append(
            {
                "channel": channel,
                "text": text,
                "thread_ts": thread_ts,
            }
        )

    async def files_upload_v2(
        self,
        *,
        channel: str,
        file: str,
        thread_ts: str | None = None,
    ) -> None:
        self.file_upload_calls.append(
            {
                "channel": channel,
                "file": file,
                "thread_ts": thread_ts,
            }
        )

    async def reactions_add(
        self,
        *,
        channel: str,
        name: str,
        timestamp: str,
    ) -> None:
        self.reactions_add_calls.append(
            {
                "channel": channel,
                "name": name,
                "timestamp": timestamp,
            }
        )

    async def reactions_remove(
        self,
        *,
        channel: str,
        name: str,
        timestamp: str,
    ) -> None:
        self.reactions_remove_calls.append(
            {
                "channel": channel,
                "name": name,
                "timestamp": timestamp,
            }
        )


@pytest.mark.asyncio
async def test_send_uses_thread_for_channel_messages(delivery_dir) -> None:
    channel = SlackChannel(SlackConfig(enabled=True), MessageBus())
    channel._workspace = delivery_dir.parent
    attachment = delivery_dir / "demo.txt"
    attachment.write_text("test attachment")
    fake_web = _FakeAsyncWebClient()
    channel._web_client = fake_web

    private = delivery_dir.parent / "draft.txt"
    private.write_text("private draft")
    await channel.send(
        OutboundMessage(
            channel="slack",
            chat_id="C123",
            content="hello",
            media=[str(private), str(attachment)],
            metadata={"slack": {"thread_ts": "1700000000.000100", "channel_type": "channel"}},
        )
    )

    assert len(fake_web.chat_post_calls) == 1
    assert fake_web.chat_post_calls[0]["text"] == "hello\n"
    assert fake_web.chat_post_calls[0]["thread_ts"] == "1700000000.000100"
    assert [call["file"] for call in fake_web.file_upload_calls] == [str(attachment)]
    assert fake_web.file_upload_calls[0]["thread_ts"] == "1700000000.000100"


@pytest.mark.asyncio
async def test_send_omits_thread_for_dm_messages(delivery_dir) -> None:
    channel = SlackChannel(SlackConfig(enabled=True), MessageBus())
    channel._workspace = delivery_dir.parent
    attachment = delivery_dir / "demo.txt"
    attachment.write_text("test attachment")
    fake_web = _FakeAsyncWebClient()
    channel._web_client = fake_web

    await channel.send(
        OutboundMessage(
            channel="slack",
            chat_id="D123",
            content="hello",
            media=[str(attachment)],
            metadata={"slack": {"thread_ts": "1700000000.000100", "channel_type": "im"}},
        )
    )

    assert len(fake_web.chat_post_calls) == 1
    assert fake_web.chat_post_calls[0]["text"] == "hello\n"
    assert fake_web.chat_post_calls[0]["thread_ts"] is None
    assert [call["file"] for call in fake_web.file_upload_calls] == [str(attachment)]
    assert fake_web.file_upload_calls[0]["thread_ts"] is None


@pytest.mark.asyncio
async def test_send_updates_reaction_when_final_response_sent() -> None:
    channel = SlackChannel(SlackConfig(enabled=True, react_emoji="eyes"), MessageBus())
    fake_web = _FakeAsyncWebClient()
    channel._web_client = fake_web

    await channel.send(
        OutboundMessage(
            channel="slack",
            chat_id="C123",
            content="done",
            metadata={
                "slack": {"event": {"ts": "1700000000.000100"}, "channel_type": "channel"},
            },
        )
    )

    assert fake_web.reactions_remove_calls == [
        {"channel": "C123", "name": "eyes", "timestamp": "1700000000.000100"}
    ]
    assert fake_web.reactions_add_calls == [
        {"channel": "C123", "name": "white_check_mark", "timestamp": "1700000000.000100"}
    ]


async def test_overload_keeps_socket_ack_but_only_reacts_to_accepted_message():
    bus = MessageBus(inbound_maxsize=1)
    channel = SlackChannel(SlackConfig(enabled=True, allow_from=["*"]), bus)
    web = channel._web_client = _FakeAsyncWebClient()
    socket = SimpleNamespace(send_socket_mode_response=AsyncMock())

    async def react_after_admission(**kwargs):
        assert bus.inbound_size == 1
        web.reactions_add_calls.append(kwargs)

    web.reactions_add = react_after_admission
    for ts in ("1.1", "1.2"):
        event = {"type": "app_mention", "user": "U1", "channel": "C1", "ts": ts, "text": "hi"}
        req = SimpleNamespace(type="events_api", envelope_id=ts, payload={"event": event})
        await channel._on_socket_request(socket, req)
    assert socket.send_socket_mode_response.await_count == 2
    assert [item["timestamp"] for item in web.reactions_add_calls] == ["1.1"]
    await channel.send(bus.outbound.get_nowait())
    assert [item["timestamp"] for item in web.reactions_add_calls] == ["1.1"]
    assert not web.reactions_remove_calls


def test_to_mrkdwn_keeps_fenced_markdown_tables_intact() -> None:
    text = "Intro\n\n```\n| a | b |\n| - | - |\n| 1 | 2 |\n```\n\nOutro"

    rendered = SlackChannel._to_mrkdwn(text)

    assert "```\n| a | b |\n| - | - |\n| 1 | 2 |\n```" in rendered
    assert "**a**: 1" not in rendered
    assert "*a*: 1" not in rendered


def test_to_mrkdwn_still_converts_unfenced_markdown_tables() -> None:
    rendered = SlackChannel._to_mrkdwn("| a | b |\n| - | - |\n| 1 | 2 |")

    assert "| a | b |" not in rendered
    assert all(value in rendered for value in ("a", "1", "b", "2"))


@pytest.mark.parametrize(
    ("chat", "kind", "group"),
    [
        ("D123", "im", False),
        ("D123", "", False),
        ("C123", "channel", True),
        ("G123", "group", True),
        ("G123", "mpim", True),
        ("C123", "", True),
    ],
)
async def test_slack_inbound_reports_audience_even_on_thread_replies(chat, kind, group):
    channel = SlackChannel(SlackConfig(allow_from=["*"], group_policy="open"), MessageBus())
    channel.name = "slack/work"
    channel._handle_message = AsyncMock(return_value=True)
    req = SimpleNamespace(
        type="events_api",
        envelope_id="id",
        payload={
            "event": {
                "user": "U123",
                "channel": chat,
                "type": "message",
                "channel_type": kind,
                "text": "hello",
                "thread_ts": "123.1",
            }
        },
    )
    await channel._on_socket_request(AsyncMock(), req)
    kwargs = channel._handle_message.await_args.kwargs
    assert kwargs["metadata"]["is_group"] is group
    assert kwargs["session_key"] == (f"slack/work:{chat}:123.1" if group else None)
