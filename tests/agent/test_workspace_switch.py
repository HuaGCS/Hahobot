import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from hahobot.bootstrap import build_agent_loop
from hahobot.bus.events import InboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.config.loader import save_config
from hahobot.config.schema import Config
from hahobot.cron.service import CronService
from hahobot.heartbeat.service import HeartbeatService
from hahobot.providers.base import GenerationSettings, LLMResponse
from hahobot.session.manager import SessionManager
from hahobot.session.workspace import WorkspaceGate


def _settings(path: Path, workspace: Path) -> Config:
    cfg = Config().bind_config_path(path)
    cfg.agents.defaults.workspace = str(workspace)
    return cfg


def _add_old_workspace_state(loop):
    loop._command_runtime.set_session_route("test:other", "test:old-route")
    store = loop.exec_approval_store
    ctx = store.make_context(
        session_key="test:other", sender_id="user", channel="test", chat_id="other"
    )
    pending = store.enqueue(command="pwd", working_dir=str(loop.workspace), timeout=1, context=ctx)
    assert pending is not None
    return pending


@pytest.mark.parametrize("entry", ["direct", "channel"])
@pytest.mark.parametrize("trigger", ["explicit", "file"])
async def test_switch_drains_existing_turn_before_new_request(tmp_path, entry, trigger):
    a, b = tmp_path / "a", tmp_path / "b"
    path = tmp_path / "config.json"
    config_a, config_b = _settings(path, a), _settings(path, b)
    save_config(config_a, path)
    entered, release = asyncio.Event(), asyncio.Event()
    provider = MagicMock()
    provider.generation = GenerationSettings(max_tokens=4096)
    provider.estimate_prompt_tokens.return_value = (64, "fixture")

    async def reply(**kwargs):
        if not entered.is_set():
            entered.set()
            await release.wait()
            return LLMResponse(content="answer-A")
        return LLMResponse(content="answer-B")

    provider.chat_with_retry = AsyncMock(side_effect=reply)
    cron = CronService(a / "cron" / "jobs.json")
    loop = build_agent_loop(config_a, bus=MessageBus(), provider=provider, cron_service=cron)
    key = "test:same"
    _add_old_workspace_state(loop)

    def turn(content):
        if entry == "channel":
            return loop._dispatch(InboundMessage("test", "user", "same", content))
        return loop.process_direct(content, session_key=key)

    async with asyncio.timeout(8):
        old = asyncio.create_task(turn("question-A"))
        await entered.wait()
        if trigger == "file":
            save_config(config_b, path)
            switch = asyncio.create_task(turn("question-B"))
        else:
            switch = asyncio.create_task(loop.reload_runtime_config(config_b))
        await asyncio.sleep(0)
        assert loop.workspace_gate.switching and not switch.done()
        assert loop.sessions.workspace == a
        next_turn = asyncio.create_task(turn("question-B")) if trigger == "explicit" else switch
        await asyncio.sleep(0)
        assert not next_turn.done() and provider.chat_with_retry.await_count == 1
        release.set()
        await asyncio.gather(old, switch, next_turn)
        await loop.close_mcp()

    assert loop._command_runtime.get_session_route("test:other") is None
    assert loop.exec_approval_store.consume(session_key="test:other", sender_id="user") == []
    assert cron.store_path == b / "cron" / "jobs.json"
    for root, suffix in ((a, "A"), (b, "B")):
        session = SessionManager(root).get_or_create(key)
        assert [m["content"] for m in session.messages] == [
            f"question-{suffix}",
            f"answer-{suffix}",
        ]
        assert "pending_user_turn" not in session.metadata


async def test_workspace_switch_drains_spawned_descendants_and_releases_cancelled_reader():
    gate = WorkspaceGate()
    release = asyncio.Event()
    nested = asyncio.Event()

    async def background():
        await release.wait()
        async with gate.use():
            nested.set()

    async with gate.use():
        background_task = gate.spawn(background())
        cancelled = gate.spawn(asyncio.sleep(100))
        cancelled.cancel()

    entered = asyncio.Event()

    async def change():
        async with gate.switch():
            entered.set()

    async with asyncio.timeout(3):
        switch = asyncio.create_task(change())
        await asyncio.sleep(0)
        assert gate.switching and not entered.is_set()
        abandoned = asyncio.create_task(_read_gate(gate))
        await asyncio.sleep(0)
        abandoned.cancel()
        with pytest.raises(asyncio.CancelledError):
            await abandoned
        release.set()
        await asyncio.gather(switch, background_task)
    assert nested.is_set() and entered.is_set() and gate.idle


async def _read_gate(gate):
    async with gate.use():
        pass


async def test_cancelled_switch_reopens_old_workspace():
    gate = WorkspaceGate()
    entered, release = asyncio.Event(), asyncio.Event()

    async def active():
        async with gate.use():
            entered.set()
            await release.wait()

    async def switch():
        async with gate.switch():
            pytest.fail("switch committed before draining")

    async with asyncio.timeout(3):
        active_task = asyncio.create_task(active())
        await entered.wait()
        change = asyncio.create_task(switch())
        await asyncio.sleep(0)
        assert gate.switching
        change.cancel()
        with pytest.raises(asyncio.CancelledError):
            await change
        await _read_gate(gate)
        release.set()
        await active_task
    assert gate.generation == 0


@pytest.mark.parametrize("temporary", [False, True])
def test_stale_session_reference_cannot_save_in_another_workspace(tmp_path, temporary):
    a, b = tmp_path / "a", tmp_path / "b"
    sessions = SessionManager(a)
    key = "webui:__temporary__-abc" if temporary else "cli:old"
    old = sessions.get_or_create(key)
    old.add_message("user", "in A")
    sessions.save(old)
    sessions.rebind_workspace(b)
    old.add_message("assistant", "late")
    with pytest.raises(ValueError, match="different workspace"):
        sessions.save(old)
    assert not sessions.list_sessions()
    assert not sessions.list_temporary_sessions()
    sessions.rebind_workspace(a)
    with pytest.raises(ValueError, match="workspace generation"):
        sessions.save(old)
    if not temporary:
        # Independent readers for this workspace can still pass a freshly loaded handle.
        current = SessionManager(a).get_or_create(key)
        current.add_message("assistant", "new")
        sessions.save(current)
        assert sessions.get_or_create(key).messages[-1]["content"] == "new"


async def test_heartbeat_ticks_hold_workspace_through_decision_execution_and_notification(tmp_path):
    gate = WorkspaceGate()
    decision, release = asyncio.Event(), asyncio.Event()
    a = tmp_path / "a"
    a.mkdir()
    (a / "HEARTBEAT.md").write_text("A task")
    notified = []
    service = HeartbeatService(a, MagicMock(), "fake", on_execute=AsyncMock(return_value="done"))
    service.workspace_gate = gate

    async def decide(content):
        decision.set()
        await release.wait()
        return "run", content

    async def notify(content):
        notified.append((content, service.workspace))

    async def switch():
        async with gate.switch():
            service.workspace = tmp_path / "b"

    service._decide = decide
    service.on_notify = notify
    async with asyncio.timeout(3):
        tick = asyncio.create_task(service._tick())
        await decision.wait()
        change = asyncio.create_task(switch())
        await asyncio.sleep(0)
        assert gate.switching and not change.done()
        release.set()
        await asyncio.gather(tick, change)
    assert notified == [("done", a)]


@pytest.mark.parametrize("trigger", ["admin", "file", "idle", "pinned-idle", "retry"])
def test_gateway_workspace_reload_updates_every_owner_using_one_path(
    tmp_path, monkeypatch, trigger
):
    from typer.testing import CliRunner

    from hahobot.agent.loop import AgentLoop
    from hahobot.channels.manager import ChannelManager
    from hahobot.cli.commands import app
    from hahobot.gateway.admin.constants import _ADMIN_RELOAD_RUNTIME_KEY, _ADMIN_WORKSPACE_KEY
    from hahobot.gateway.http import _HEARTBEAT_SERVICE_KEY, GatewayHttpServer
    from hahobot.gateway.webui.app import _WEBUI_AGENT_KEY, _WEBUI_CRON_KEY

    config_path = tmp_path / "config.json"
    cfg = _settings(config_path, tmp_path / "a")
    cfg.gateway.admin.enabled = cfg.gateway.webui.enabled = True
    cfg.gateway.admin.auth_key = "fake"
    cfg.gateway.heartbeat.enabled = False
    save_config(cfg, config_path)
    provider = MagicMock()
    provider.generation = GenerationSettings(max_tokens=4096)
    provider.get_default_model.return_value = "fixture"
    monkeypatch.setattr("hahobot.cli.commands.runtime._make_provider", lambda _: provider)
    monkeypatch.setattr("hahobot.config.loader.set_config_path", lambda _: None)

    class StopGatewayError(Exception):
        pass

    original = ChannelManager.apply_runtime_config
    states = []
    changed = asyncio.Event()

    def apply_channels(channels, config):
        original(channels, config)
        states.append(channels.channels["webui"]._workspace)
        if trigger == "retry" and len(states) == 1:
            raise OSError("owner staging failure")
        changed.set()

    monkeypatch.setattr(ChannelManager, "apply_runtime_config", apply_channels)

    servers = []
    target = tmp_path / "b"

    def check_owners(server, expected):
        assert server._app[_WEBUI_AGENT_KEY].sessions.workspace == expected
        assert server._app[_WEBUI_CRON_KEY].store_path == expected / "cron" / "jobs.json"
        assert server._app[_ADMIN_WORKSPACE_KEY].path == expected
        assert server._app[_HEARTBEAT_SERVICE_KEY].workspace == expected

    async def exercise(server):
        servers.append(server)
        cfg.agents.defaults.workspace = str(target)
        save_config(cfg, config_path)
        agent = server._app[_WEBUI_AGENT_KEY]
        if trigger in {"idle", "pinned-idle"}:
            return
        if trigger == "retry":
            with pytest.raises(OSError, match="owner staging"):
                await server._app[_ADMIN_RELOAD_RUNTIME_KEY]()
            check_owners(server, tmp_path / "a")
        if trigger in {"file", "retry"}:
            await agent.process_direct("/help", session_key="cli:reload")
        else:
            await server._app[_ADMIN_RELOAD_RUNTIME_KEY]()
        check_owners(server, target)
        assert states == ([target, tmp_path / "a", target] if trigger == "retry" else [target])
        raise StopGatewayError

    if trigger in {"idle", "pinned-idle"}:

        async def wait_for_watcher(_agent):
            await asyncio.wait_for(changed.wait(), 2)
            effective = tmp_path / "pinned" if trigger == "pinned-idle" else target
            check_owners(servers[0], effective)
            assert states == [effective]
            raise StopGatewayError

        monkeypatch.setattr(AgentLoop, "run", wait_for_watcher)
        monkeypatch.setattr("hahobot.cli.commands.serve._CONFIG_POLL_SECONDS", 0.01)

    monkeypatch.setattr(GatewayHttpServer, "start", exercise)
    args = ["gateway", "--config", str(config_path)]
    if trigger == "pinned-idle":
        args.extend(["--workspace", str(tmp_path / "pinned")])
    result = CliRunner().invoke(app, args)
    assert isinstance(result.exception, StopGatewayError), (result.exception, result.stdout)


@pytest.mark.parametrize("mode", ["error", "cancel"])
@pytest.mark.parametrize("stage", ["mcp", "published"])
async def test_failed_switch_retains_previous_direct_runtime(tmp_path, monkeypatch, mode, stage):
    cfg_path = tmp_path / "instance.json"
    on_disk = _settings(cfg_path, tmp_path / "disk")
    save_config(on_disk, cfg_path)
    a, b = tmp_path / "sdk-override", tmp_path / "b"
    cfg_a, cfg_b = _settings(cfg_path, a), _settings(cfg_path, b)
    cfg_a.agents.defaults.model = "model-a"
    cfg_b.agents.defaults.model = "model-b"
    provider = MagicMock()
    provider.generation = GenerationSettings(max_tokens=4096)
    cron = CronService(a / "cron" / "jobs.json")
    loop = build_agent_loop(cfg_a, bus=MessageBus(), provider=provider, cron_service=cron)
    entered = asyncio.Event()
    pending = _add_old_workspace_state(loop)

    async def interrupt():
        entered.set()
        if mode == "cancel":
            await asyncio.Event().wait()
        raise OSError("setup failed")

    owner, method = (
        (loop, "_reset_mcp_connections") if stage == "mcp" else (loop.memory_router, "start")
    )
    with monkeypatch.context() as patch:
        patch.setattr(owner, method, interrupt)
        async with asyncio.timeout(3):
            switch = asyncio.create_task(loop.reload_runtime_config(cfg_b))
            await entered.wait()
            if mode == "cancel":
                switch.cancel()
            with pytest.raises(asyncio.CancelledError if mode == "cancel" else OSError):
                await switch

    async with loop.workspace_operation():
        assert loop.sessions.workspace == loop.workspace == loop.subagents.workspace == a
        assert loop.model == "model-a"
        assert loop._command_runtime.get_session_route("test:other") == "test:old-route"
        assert loop.exec_approval_store.consume(session_key="test:other", sender_id="user") == [
            pending
        ]
        assert cron.store_path == a / "cron" / "jobs.json"
    await loop.close_mcp()


@pytest.mark.parametrize("global_full", [True, False])
async def test_old_subagent_with_full_inbound_bus_keeps_result_in_original_workspace(
    tmp_path, global_full
):
    root = tmp_path / "a"
    config_path = tmp_path / "config.json"
    provider = MagicMock()
    provider.generation = GenerationSettings()
    bus = MessageBus(inbound_maxsize=1 if global_full else 2)
    loop = build_agent_loop(_settings(config_path, root), bus=bus, provider=provider)
    await bus.publish_inbound(
        InboundMessage("test", "user", "busy" if global_full else "same", "queued")
    )
    assert bus.inbound.full() == global_full
    captured = asyncio.Event()
    original = loop.subagents.record_result

    def record(msg):
        original(msg)
        captured.set()

    loop.subagents.record_result = record
    origin = {"channel": "test", "chat_id": "same", "session_key": "test:same"}
    async with asyncio.timeout(3):
        work = loop.workspace_gate.spawn(
            loop.subagents._announce_result(
                "id-test", "job", "job details", "only in A", origin, "ok"
            )
        )
        await captured.wait()
        await loop.reload_runtime_config(_settings(config_path, tmp_path / "b"))
        await work

    session = SessionManager(root).get_or_create("test:same")
    assert len(session.messages) == 1
    assert session.messages[0]["subagent_task_id"] == "id-test"
    assert "only in A" in session.messages[0]["content"]
    assert not SessionManager(tmp_path / "b").list_sessions()
    assert (await bus.consume_inbound()).content == "queued" and bus.inbound.empty()
    await loop.close_mcp()


async def test_stop_can_interrupt_a_draining_workspace(tmp_path):
    root = tmp_path / "a"
    path = tmp_path / "config.json"
    provider = MagicMock()
    provider.generation = GenerationSettings(max_tokens=4096)
    provider.estimate_prompt_tokens.return_value = (50, "local")
    started = asyncio.Event()

    async def delayed(**kwargs):
        started.set()
        await asyncio.Event().wait()

    provider.chat_with_retry = AsyncMock(side_effect=delayed)
    bus = MessageBus()
    loop = build_agent_loop(_settings(path, root), bus=bus, provider=provider)
    supervisor = asyncio.create_task(loop.run())
    try:
        async with asyncio.timeout(5):
            await bus.publish_inbound(InboundMessage("test", "user", "one", "old turn"))
            await started.wait()
            switch = asyncio.create_task(
                loop.reload_runtime_config(_settings(path, tmp_path / "b"))
            )
            await asyncio.sleep(0)
            assert loop.workspace_gate.switching
            await bus.publish_inbound(InboundMessage("test", "user", "one", "/stop"))
            await switch
            assert not loop._active_tasks
    finally:
        loop.stop()
        supervisor.cancel()
        await asyncio.gather(supervisor, return_exceptions=True)
        await loop.close_mcp()


@pytest.mark.parametrize("force", [False, True])
async def test_sdk_workspace_override_survives_disk_reload_but_other_settings_update(
    tmp_path, monkeypatch, force
):
    from hahobot import Hahobot
    from hahobot.config.loader import load_config

    config_path = tmp_path / "instance.json"
    configured, pinned = tmp_path / "configured", tmp_path / "sdk"
    config = _settings(config_path, configured)
    save_config(config, config_path)
    provider = MagicMock()
    provider.generation = GenerationSettings()
    monkeypatch.setattr("hahobot.hahobot._make_provider", lambda _: provider)

    async with Hahobot.from_config(config_path, workspace=pinned) as sdk:
        assert sdk._loop.sessions.workspace == pinned
        config.agents.defaults.temperature = 0.19
        save_config(config, config_path)
        if force:
            await sdk._loop.reload_runtime_config(force=True)
        else:
            await sdk.run("/help")
        assert sdk._loop.sessions.workspace == sdk._loop.workspace == pinned
        assert sdk._loop.workspace_gate.generation == 0
        assert provider.generation.temperature == 0.19
        assert load_config(config_path).workspace_path == configured

        # Explicit programmatic configuration remains an intentional switch.
        await sdk._loop.reload_runtime_config(_settings(config_path, tmp_path / "intentional"))
        assert sdk._loop.workspace == tmp_path / "intentional"


@pytest.mark.parametrize("entry", ["agent", "serve", "gateway"])
def test_cli_workspace_override_wins_on_disk_reload(tmp_path, monkeypatch, entry):
    from typer.testing import CliRunner

    from hahobot.bootstrap import build_agent_loop as assemble
    from hahobot.cli.commands import app

    path = tmp_path / "instance.json"
    configured, override = tmp_path / "configured", tmp_path / "cli"
    config = _settings(path, configured)
    save_config(config, path)
    provider = MagicMock()
    provider.generation = GenerationSettings()
    monkeypatch.setattr("hahobot.config.loader.set_config_path", lambda _: None)
    monkeypatch.setattr(
        "hahobot.cli.commands.runtime.sync_workspace_templates", lambda *_a, **_kw: None
    )
    monkeypatch.setattr("hahobot.cli.commands.runtime._make_provider", lambda _: provider)

    class CheckedEntryError(Exception):
        pass

    def inspect(configured_instance, **kwargs):
        loop = assemble(configured_instance, **kwargs)
        assert loop.workspace == override

        async def reload():
            config.agents.defaults.workspace = str(tmp_path / "other-on-disk")
            config.agents.defaults.temperature = 0.43
            save_config(config, path)
            await loop.reload_runtime_config(force=True)
            assert loop.sessions.workspace == loop.workspace == override
            assert provider.generation.temperature == 0.43
            if loop.cron_service:
                assert loop.cron_service.store_path == override / "cron" / "jobs.json"
            await loop.close_mcp()

        asyncio.run(reload())
        raise CheckedEntryError

    monkeypatch.setattr("hahobot.bootstrap.build_agent_loop", inspect)
    result = CliRunner().invoke(app, [entry, "--config", str(path), "--workspace", str(override)])
    assert isinstance(result.exception, CheckedEntryError), (result.exception, result.stdout)
