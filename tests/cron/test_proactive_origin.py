"""Scheduled work retains its originating persona and route across restarts."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hahobot.agent.loop import AgentLoop
from hahobot.bus.events import InboundMessage, OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.manager import ChannelManager
from hahobot.cron.reminder import run_reminder
from hahobot.cron.service import CronService
from hahobot.cron.types import CronJob, CronPayload, CronSchedule
from hahobot.providers.base import LLMResponse, ToolCallRequest
from hahobot.session.manager import Session, SessionManager
from hahobot.session.origin import TurnOrigin


def runtime(root):
    provider = MagicMock()
    provider.get_default_model.return_value = "test-model"
    provider.chat_stream_with_retry = None
    provider.get_context_window.return_value = 60_000
    bus = MessageBus()
    cron = CronService(root / "cron/jobs.json")
    with patch("hahobot.agent.loop.SubagentManager"):
        agent = AgentLoop(bus=bus, provider=provider, workspace=root, cron_service=cron)
    return agent, cron, provider, bus


async def test_chat_cron_remembered_identity_survives_switch_restart_and_delivers_media(
    tmp_path, monkeypatch
):
    ar = tmp_path / "personas/Aria"
    ar.mkdir(parents=True)
    (ar / "SOUL.md").write_text("Aria original persona.")
    (ar / "memory").mkdir()
    (ar / "memory/MEMORY.md").write_text("Remembered tea preference.")
    (tmp_path / "SOUL.md").write_text("Default persona marker.")
    agent, cron, provider, _bus = runtime(tmp_path)
    key = "webui:owner"
    session = agent.sessions.get_or_create(key)
    session.metadata.update(persona="Aria", language="zh")
    agent.sessions.save(session)
    provider.chat_with_retry = AsyncMock(
        side_effect=[
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCallRequest(
                        "schedule",
                        "cron",
                        {"action": "add", "every_seconds": 120, "message": "Follow up about tea"},
                    )
                ],
            ),
            LLMResponse(content="scheduled"),
        ]
    )
    await agent._process_message(InboundMessage("webui", "user", "owner", "remind me about tea"))
    (job,) = cron.list_jobs()
    assert job.payload.origin == TurnOrigin(key, "webui", "owner", "Aria", "zh", "private")
    # The old role is still the author of the promise after the source chat changes.
    await agent._process_message(InboundMessage("webui", "user", "owner", "/persona set default"))
    for task in list(agent._background_tasks):
        await task

    agent, cron, provider, bus = runtime(tmp_path)
    saved = cron.get_job(job.id)
    assert saved.payload.origin == job.payload.origin
    provider.chat_with_retry = AsyncMock(return_value=LLMResponse(content="New role reply"))
    await agent.process_direct(
        "Talk to the new role", session_key=key, channel="webui", chat_id="owner"
    )
    provider.chat_with_retry = AsyncMock(return_value=LLMResponse(content="Reminder"))
    output = tmp_path / "out/audio.ogg"
    output.parent.mkdir(exist_ok=True)
    output.write_bytes(b"fixture")

    async def voice(reply, *, persona):
        assert persona == "Aria"
        reply.media = [str(output)]
        return reply

    monkeypatch.setattr(agent, "_maybe_attach_voice_reply", voice)
    monkeypatch.setattr("hahobot.utils.evaluator.evaluate_response", AsyncMock(return_value=True))

    async def execute(j):
        return await run_reminder(j, agent, bus, provider, lambda _: None)

    cron.on_job = execute
    assert await cron.run_job(job.id)

    model_input = provider.chat_with_retry.call_args.kwargs["messages"][0]["content"]
    assert "Aria original persona." in model_input and "Remembered tea preference." in model_input
    assert "Default persona marker." not in model_input
    sent = await bus.consume_outbound()
    assert sent.channel == "webui" and sent.chat_id == "owner" and sent.media == [str(output)]
    reopened = SessionManager(tmp_path)
    isolated = reopened.get_or_create(f"cron:{job.id}")
    assert isolated.metadata["persona"] == "Aria" and isolated.metadata["language"] == "zh"
    messages = reopened.get_or_create(key).messages
    assert [m["persona"] for m in messages if m.get("delivered_event")] == ["Aria"]
    assert messages[-1]["content"] == "Reminder" and messages[-1]["media"] == [str(output)]

    # Aria's reminder is still visible to the user in the original chat, but is
    # not supplied as if it were the current persona's own previous answer.
    monkeypatch.undo()
    provider.chat_with_retry = AsyncMock(return_value=LLMResponse(content="Continue"))
    await agent.process_direct(
        "continue with the new role", session_key=key, channel="webui", chat_id="owner"
    )
    projected = [m.get("content") for m in provider.chat_with_retry.await_args.kwargs["messages"]]
    assert "Reminder" not in repr(projected)
    assert "New role reply" in repr(projected)


@pytest.mark.parametrize(
    ("channel", "chat", "meta", "routed"),
    [
        ("telegram/work", "-42", {"message_thread_id": 11}, {"message_thread_id": 11}),
        (
            "slack/work",
            "C1",
            {"slack": {"thread_ts": "12.0", "channel_type": "channel"}},
            {"slack": {"thread_ts": "12.0"}},
        ),
        (
            "matrix/work",
            "!r:test",
            {"thread_root_event_id": "$t", "thread_reply_to_event_id": "$e"},
            {"thread_root_event_id": "$t", "thread_reply_to_event_id": "$e"},
        ),
        (
            "feishu/work",
            "oc_g",
            {"thread_id": "ot_1", "root_id": "om_r"},
            {"thread_id": "ot_1", "root_id": "om_r"},
        ),
    ],
)
def test_source_restores_thread_target_without_arbitrary_inbound_metadata(
    channel, chat, meta, routed
):
    s = Session(
        f"{channel}:{chat}:session:notes",
        metadata={"persona": "Aria", "language": "zh", "audience": "group"},
    )
    origin = TurnOrigin.from_session(
        s,
        channel=channel,
        chat_id=chat,
        metadata={**meta, "is_group": True, "token": "must-not-copy"},
    )
    assert "token" not in str(origin.to_dict())
    s.metadata["proactive_origin"] = origin.to_dict()
    assert TurnOrigin.for_saved_session(s) == origin
    message = origin.outbound(
        OutboundMessage(
            "cli", "direct", "", media=["file"], buttons=[["OK"]], metadata={"_streamed": True}
        )
    )
    assert (
        message.channel == channel
        and message.chat_id == chat
        and message.media == ["file"]
        and message.buttons == [["OK"]]
    )
    assert message.metadata == {**routed, "audience": "group", "proactive_persona": "Aria"}


async def test_media_only_job_preserves_group_audience_and_logical_destination(
    tmp_path, monkeypatch
):
    agent, _cron, provider, bus = runtime(tmp_path)
    origin = TurnOrigin(
        "telegram/work:-42:topic:1", "telegram/work", "-42", "default", "en", "group", 1
    )
    job = CronJob(
        "id",
        "photo",
        payload=CronPayload(
            message="photo", origin=origin, channel=origin.channel, to=origin.chat_id, deliver=True
        ),
    )
    agent.process_direct = AsyncMock(
        return_value=OutboundMessage("cli", "direct", "", media=["picture"], buttons=[["Save"]])
    )
    check = MagicMock()
    evaluator = AsyncMock()
    monkeypatch.setattr("hahobot.utils.evaluator.evaluate_response", evaluator)
    assert await run_reminder(job, agent, bus, provider, check) == ""
    assert agent.process_direct.call_args.kwargs["origin"] == origin
    evaluator.assert_not_awaited()
    assert check.call_count == 2
    out = await bus.consume_outbound()
    assert (
        out.metadata["message_thread_id"] == 1
        and out.media == ["picture"]
        and out.buttons == [["Save"]]
    )
    assert agent.sessions.get_or_create(origin.session_key).messages[-1]["media"] == ["picture"]
    assert not agent.sessions.get_or_create(f"{origin.channel}:{origin.chat_id}").messages


async def test_missing_bound_persona_fails_instead_of_falling_back(tmp_path):
    agent, _cron, provider, _bus = runtime(tmp_path)
    origin = TurnOrigin("webui:source", "webui", "source", "Deleted", "en", "private")
    with pytest.raises(ValueError, match="persona unavailable"):
        await agent.process_direct("reminder", session_key="cron:id", origin=origin)
    provider.chat_with_retry.assert_not_called()


async def test_bound_matrix_delivery_rechecks_current_room_membership_on_send(tmp_path):
    from hahobot.channels.base import NonRetriableSendError
    from hahobot.channels.matrix import MatrixChannel

    matrix = object.__new__(MatrixChannel)
    room = SimpleNamespace(
        room_id="!r:test",
        member_count=2,
        join_rule="invite",
        history_visibility="joined",
        users={"@peer:test": object()},
    )
    matrix.client = SimpleNamespace(rooms={room.room_id: room})
    matrix._direct_peers = {(room.room_id, "@peer:test")}
    matrix._direct_invites = {}
    manager = object.__new__(ChannelManager)
    manager.channels = {"matrix/test": matrix}
    origin = TurnOrigin(
        "matrix/test:!r:test",
        "matrix/test",
        room.room_id,
        "default",
        "en",
        "private",
        peer="@peer:test",
    )
    manager.validate_proactive_origin(origin)
    queued = origin.outbound(OutboundMessage("matrix/test", room.room_id, "private"))
    room.member_count = 3
    with pytest.raises(ValueError, match="audience"):
        manager.validate_proactive_origin(origin)
    with pytest.raises(NonRetriableSendError, match="audience"):
        await matrix.send(queued)


def test_jobs_without_binding_keep_original_store_shape(tmp_path):
    cron = CronService(tmp_path / "jobs.json")
    job = cron.add_job(
        "old", CronSchedule("every", every_ms=1000), "legacy", channel="cli", to="direct"
    )
    assert job.payload.origin is None
    assert '"origin"' not in cron.store_path.read_text()
    assert CronService(cron.store_path).get_job(job.id).payload.origin is None
