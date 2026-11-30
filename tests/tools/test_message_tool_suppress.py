"""Test message tool suppress logic for final replies."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from hahobot.agent.loop import AgentLoop
from hahobot.agent.tools.message import MessageTool
from hahobot.bus.events import InboundMessage, OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.providers.base import LLMResponse, ToolCallRequest


def _make_loop(tmp_path: Path) -> AgentLoop:
    bus = MessageBus()
    provider = MagicMock()
    provider.get_default_model.return_value = "test-model"
    return AgentLoop(bus=bus, provider=provider, workspace=tmp_path, model="test-model")


class TestMessageToolSuppressLogic:
    """Final reply suppressed only when message tool sends to the same target."""

    @pytest.mark.asyncio
    async def test_suppress_when_sent_to_same_target(self, tmp_path: Path) -> None:
        loop = _make_loop(tmp_path)
        tool_call = ToolCallRequest(
            id="call1",
            name="message",
            arguments={"content": "Hello", "channel": "feishu", "chat_id": "chat123"},
        )
        calls = iter(
            [
                LLMResponse(content="", tool_calls=[tool_call]),
                LLMResponse(content="Done", tool_calls=[]),
            ]
        )
        loop.provider.chat_with_retry = AsyncMock(side_effect=lambda *a, **kw: next(calls))
        loop.tools.get_definitions = MagicMock(return_value=[])

        sent: list[OutboundMessage] = []
        mt = loop.tools.get("message")
        if isinstance(mt, MessageTool):
            mt.set_send_callback(AsyncMock(side_effect=lambda m: sent.append(m)))

        msg = InboundMessage(channel="feishu", sender_id="user1", chat_id="chat123", content="Send")
        result = await loop._process_message(msg)

        assert len(sent) == 1
        assert result is None  # suppressed

    @pytest.mark.asyncio
    async def test_not_suppress_when_sent_to_different_target(self, tmp_path: Path) -> None:
        loop = _make_loop(tmp_path)
        tool_call = ToolCallRequest(
            id="call1",
            name="message",
            arguments={
                "content": "Email content",
                "channel": "email",
                "chat_id": "user@example.com",
            },
        )
        calls = iter(
            [
                LLMResponse(content="", tool_calls=[tool_call]),
                LLMResponse(content="I've sent the email.", tool_calls=[]),
            ]
        )
        loop.provider.chat_with_retry = AsyncMock(side_effect=lambda *a, **kw: next(calls))
        loop.tools.get_definitions = MagicMock(return_value=[])

        sent: list[OutboundMessage] = []
        mt = loop.tools.get("message")
        if isinstance(mt, MessageTool):
            mt.set_send_callback(AsyncMock(side_effect=lambda m: sent.append(m)))

        msg = InboundMessage(
            channel="feishu", sender_id="user1", chat_id="chat123", content="Send email"
        )
        result = await loop._process_message(msg)

        assert len(sent) == 1
        assert sent[0].channel == "email"
        assert result is not None  # not suppressed
        assert result.channel == "feishu"

    @pytest.mark.asyncio
    async def test_not_suppress_when_no_message_tool_used(self, tmp_path: Path) -> None:
        loop = _make_loop(tmp_path)
        loop.provider.chat_with_retry = AsyncMock(
            return_value=LLMResponse(content="Hello!", tool_calls=[])
        )
        loop.tools.get_definitions = MagicMock(return_value=[])

        msg = InboundMessage(channel="feishu", sender_id="user1", chat_id="chat123", content="Hi")
        result = await loop._process_message(msg)

        assert result is not None
        assert "Hello" in result.content

    async def test_progress_hides_internal_reasoning(self, tmp_path: Path) -> None:
        loop = _make_loop(tmp_path)
        tool_call = ToolCallRequest(id="call1", name="read_file", arguments={"path": "foo.txt"})
        calls = iter(
            [
                LLMResponse(
                    content="Visible<think>hidden</think>",
                    tool_calls=[tool_call],
                    reasoning_content="secret reasoning",
                    thinking_blocks=[{"signature": "sig", "thought": "secret thought"}],
                ),
                LLMResponse(content="Done", tool_calls=[]),
            ]
        )
        loop.provider.chat_with_retry = AsyncMock(side_effect=lambda *a, **kw: next(calls))
        loop.tools.get_definitions = MagicMock(return_value=[])
        loop.tools.execute = AsyncMock(return_value="ok")

        progress: list[tuple[str, bool]] = []

        async def on_progress(content: str, *, tool_hint: bool = False) -> None:
            progress.append((content, tool_hint))

        final_content, _, _, _ = await loop._run_agent_loop([], on_progress=on_progress)

        assert final_content == "Done"
        assert progress == [
            ("Visible", False),
            ("read foo.txt", True),
        ]


class TestMessageToolTurnTracking:
    async def test_start_turn_resets_delivery(self) -> None:
        tool = MessageTool(send_callback=AsyncMock())
        tool.set_context("feishu", "chat1")
        await tool.execute(content="delivered")
        assert tool.sent_in_turn
        tool.start_turn()
        assert not tool.sent_in_turn

    async def test_overlapping_turns_route_and_suppress_only_their_own_reply(
        self, tmp_path, monkeypatch
    ) -> None:
        loop = _make_loop(tmp_path)
        message = loop.tools.get("message")
        sent, recorded = AsyncMock(), AsyncMock()
        message.set_send_callback(sent)
        message.set_record_callback(recorded)
        both_bound = asyncio.Barrier(2)
        both_sent = asyncio.Barrier(2)

        async def run_tools(messages, *, chat_id, **kwargs):
            await both_bound.wait()
            target = {"chat_id": "other"} if chat_id == "scheduled" else {}
            # Parallel tools execute in child tasks. The caller must see only
            # its own successful same-target send when deciding on a reply.
            await asyncio.create_task(message.execute(content=chat_id, **target))
            await both_sent.wait()
            return (
                "finished",
                ["message"],
                [*messages, {"role": "assistant", "content": "finished"}],
                "done",
            )

        monkeypatch.setattr(loop, "_run_agent_loop", run_tools)
        inbound = InboundMessage(
            channel="feishu",
            chat_id="room",
            sender_id="user",
            content="send",
            metadata={"message_id": "reply-here"},
        )
        async with asyncio.timeout(10):
            channel_reply, cron_reply = await asyncio.gather(
                loop._process_message(inbound),
                loop.process_direct(
                    "send", channel="telegram", chat_id="scheduled", session_key="cron:1"
                ),
            )
        assert channel_reply is None
        assert cron_reply.content == "finished"
        deliveries = {call.args[0].content: call.args[0] for call in sent.await_args_list}
        assert (deliveries["room"].channel, deliveries["room"].chat_id) == ("feishu", "room")
        assert deliveries["room"].metadata == {"message_id": "reply-here"}
        assert (deliveries["scheduled"].channel, deliveries["scheduled"].chat_id) == (
            "telegram",
            "other",
        )
        assert deliveries["scheduled"].metadata == {}
        recorded.assert_awaited_once_with(deliveries["scheduled"])
