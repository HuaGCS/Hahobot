"""A heartbeat decision, isolated agent turn and outbound result belong to one source."""

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from hahobot.agent.loop import AgentLoop
from hahobot.bus.queue import MessageBus
from hahobot.cli.session_inspector import is_internal_session_key
from hahobot.gateway.heartbeat import prepare_heartbeat_cycle
from hahobot.heartbeat.service import HeartbeatService, heartbeat_file_for_persona
from hahobot.providers.base import GenerationSettings, LLMResponse
from hahobot.session.manager import SessionManager


def test_persona_heartbeat_fallback_keeps_an_empty_override(tmp_path):
    root = tmp_path / "HEARTBEAT.md"
    root.write_text("root plan")
    aria = tmp_path / "personas" / "Aria"
    aria.mkdir(parents=True)
    assert heartbeat_file_for_persona(tmp_path, "Aria") == root
    local = aria / "HEARTBEAT.md"
    local.touch()  # This persona opts out of the shared plan.
    assert heartbeat_file_for_persona(tmp_path, "Aria") == local
    with pytest.raises(ValueError, match="Unknown"):
        heartbeat_file_for_persona(tmp_path, "removed")
    local.unlink()
    local.symlink_to(root)
    with pytest.raises(ValueError, match="redirected"):
        heartbeat_file_for_persona(tmp_path, "Aria")


async def test_gateway_heartbeat_holds_persona_language_target_and_media_across_both_phases(
    tmp_path, monkeypatch
):
    aria = tmp_path / "personas" / "Aria"
    (aria / "memory").mkdir(parents=True)
    (aria / "SOUL.md").write_text("Aria's unique identity")
    (aria / "memory/MEMORY.md").write_text("Aria prefers the garden")
    (aria / "HEARTBEAT.md").write_text("Aria's own plan")
    (tmp_path / "HEARTBEAT.md").write_text("workspace fallback plan")
    source_key = "webui:original"
    sm = SessionManager(tmp_path)
    source = sm.get_or_create(source_key)
    source.metadata.update(persona="Aria", language="zh", audience="private")
    source.add_message("user", "previous conversation")
    sm.save(source)
    # The most recent public chat is not a destination for private heartbeat plans.
    group = sm.get_or_create("telegram:-42")
    group.metadata["audience"] = "group"
    group.add_message("user", "in the group")
    sm.save(group)
    os.utime(sm._get_session_path(source_key), (100, 100))

    # Restart the process's session view before running the real direct-turn entry point.
    bus = MessageBus()
    provider = MagicMock()
    provider.generation = GenerationSettings()
    provider.chat_with_retry = AsyncMock(return_value=LLMResponse(content="Garden reminder"))
    agent = AgentLoop(
        bus=bus,
        workspace=tmp_path,
        config_path=tmp_path / "cfg.json",
        provider=provider,
        model="test",
    )
    sm = agent.sessions
    channels = SimpleNamespace(
        enabled_channels=("webui", "telegram"), validate_proactive_origin=lambda _: None
    )
    service = HeartbeatService(
        tmp_path,
        provider,
        "test",
        prepare_cycle=lambda ws: prepare_heartbeat_cycle(
            ws, agent=agent, sessions=sm, channels=channels, bus=bus, keep_recent_messages=4
        ),
    )

    async def decide(content):
        assert content == "Aria's own plan"
        sm.get_or_create(source_key).metadata.update(persona="default", language="en")
        sm.save(sm.get_or_create(source_key))
        newer = sm.get_or_create("webui:other")
        newer.add_message("user", "newer chat activity")
        sm.save(newer)
        return "run", "What is the garden reminder?"

    async def with_media(msg, **kwargs):
        assert kwargs["persona"] == "Aria"
        msg.media = ["https://example.test/garden.png"]
        return msg

    monkeypatch.setattr(service, "_decide", decide)
    monkeypatch.setattr(agent, "_maybe_attach_voice_reply", with_media)
    await service._tick()

    assert service.snapshot().last_status == "ok"
    msg = bus.outbound.get_nowait()
    assert (msg.channel, msg.chat_id, msg.content) == ("webui", "original", "Garden reminder")
    assert msg.media == ["https://example.test/garden.png"]
    assert (
        "Aria's unique identity"
        in provider.chat_with_retry.await_args.kwargs["messages"][0]["content"]
    )
    assert (
        "Aria prefers the garden"
        in provider.chat_with_retry.await_args.kwargs["messages"][0]["content"]
    )
    fresh = SessionManager(tmp_path)
    assert fresh.get_or_create(source_key).metadata["persona"] == "default"
    assert fresh.get_or_create(source_key).messages[-1]["media"] == msg.media
    assert len(fresh.get_or_create("webui:other").messages) == 1
    assert len(fresh.get_or_create("telegram:-42").messages) == 1
    (key,) = [row["key"] for row in fresh.list_sessions() if row["key"].startswith("heartbeat:")]
    assert is_internal_session_key(key)
    assert fresh.get_or_create(key).metadata["persona"] == "Aria"
    assert fresh.get_or_create(key).metadata["language"] == "zh"
    await agent.close_mcp()


@pytest.mark.parametrize("revoked_during_execution", [False, True])
async def test_heartbeat_skips_stale_candidate_only_before_selecting_recipient(
    tmp_path, revoked_during_execution
):
    from hahobot.bus.events import OutboundMessage

    sm = SessionManager(tmp_path)
    for stamp, key in enumerate(("webui:original", "matrix:!old:test"), start=1):
        session = sm.get_or_create(key)
        session.metadata["audience"] = "private"
        session.add_message("user", "previous turn")
        sm.save(session)
        os.utime(sm._get_session_path(key), (stamp, stamp))

    checks = []
    revoked = False

    def validate(origin):
        checks.append(origin.session_key)
        if origin.channel == "matrix" or revoked:
            raise ValueError("recipient is unavailable")

    async def execute(*args, **kwargs):
        nonlocal revoked
        revoked = revoked_during_execution
        return OutboundMessage("webui", "original", "ready")

    channels = SimpleNamespace(
        enabled_channels=("matrix", "webui"), validate_proactive_origin=validate
    )
    bus = MessageBus()
    agent = SimpleNamespace(
        process_direct=AsyncMock(side_effect=execute), _record_proactive_delivery=AsyncMock()
    )
    cycle = prepare_heartbeat_cycle(
        tmp_path, agent=agent, sessions=sm, channels=channels, bus=bus, keep_recent_messages=4
    )
    assert checks == ["matrix:!old:test", "webui:original"]
    if revoked_during_execution:
        with pytest.raises(ValueError, match="unavailable"):
            await cycle.execute("task", True)
        assert bus.outbound.empty()
        agent._record_proactive_delivery.assert_not_awaited()
    else:
        assert await cycle.execute("task", True) == "ready"
        assert bus.outbound.get_nowait().chat_id == "original"
    assert checks[2:] == ["webui:original", "webui:original"]
