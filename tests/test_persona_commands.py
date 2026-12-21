"""Tests for session-scoped persona switching."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hahobot.bus.events import InboundMessage


async def _drain_background(loop) -> None:
    """Wait for persona-switch background archival tasks to finish."""
    for task in list(loop._background_tasks):
        await task


def _make_loop(workspace: Path, provider: MagicMock | None = None):
    """Create an AgentLoop with a real workspace and lightweight mocks."""
    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.queue import MessageBus

    bus = MessageBus()
    provider = provider or MagicMock()
    provider.get_default_model.return_value = "test-model"

    with patch("hahobot.agent.loop.SubagentManager"):
        loop = AgentLoop(bus=bus, provider=provider, workspace=workspace)
    return loop, provider


def _make_persona(workspace: Path, name: str, soul: str) -> None:
    persona_dir = workspace / "personas" / name
    persona_dir.mkdir(parents=True)
    (persona_dir / "SOUL.md").write_text(soul, encoding="utf-8")


class TestPersonaCommands:
    async def test_failed_persona_save_keeps_original_session_and_defers_archival(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _make_persona(tmp_path, "coder", "You are coder.")
        loop, _ = _make_loop(tmp_path)
        session = loop.sessions.get_or_create("cli:direct")
        session.add_message("user", "original")
        loop.sessions.save(session)
        generation = loop.exec_approval_store.session_generation(session.key)
        loop.memory_consolidator.archive_unconsolidated = AsyncMock(return_value=True)
        with monkeypatch.context() as m:
            m.setattr(
                loop.sessions, "_rewrite_session_file", MagicMock(side_effect=OSError("full"))
            )
            with pytest.raises(OSError, match="full"):
                await loop._process_message(
                    InboundMessage("cli", "user", "direct", "/persona set coder")
                )
        await _drain_background(loop)
        loop.memory_consolidator.archive_unconsolidated.assert_not_awaited()
        assert loop.exec_approval_store.session_generation(session.key) == generation
        assert loop.sessions.get_or_create(session.key) is session
        assert loop._get_session_persona(session) == "default"
        assert [message["content"] for message in session.messages] == ["original"]

    @pytest.mark.asyncio
    async def test_persona_switch_clears_session_and_persists_selection(
        self, tmp_path: Path
    ) -> None:
        _make_persona(tmp_path, "coder", "You are coder persona.")
        loop, _provider = _make_loop(tmp_path)
        loop.memory_consolidator.archive_unconsolidated = AsyncMock(return_value=True)
        loop._flush_memory_session = AsyncMock()

        session = loop.sessions.get_or_create("cli:direct")
        session.add_message("user", "hello")
        session.add_message("assistant", "hi")
        loop.sessions.save(session)

        response = await loop._process_message(
            InboundMessage(
                channel="cli", sender_id="user", chat_id="direct", content="/persona set coder"
            )
        )

        assert response is not None
        assert response.content == "Switched persona to coder. New session started."

        switched = loop.sessions.get_or_create("cli:direct")
        assert switched.metadata["persona"] == "coder"
        assert switched.messages == []

        # Archival/flush now run off the reply path; drain and verify they ran.
        await _drain_background(loop)
        loop.memory_consolidator.archive_unconsolidated.assert_awaited_once()
        loop._flush_memory_session.assert_awaited_once()

        current = await loop._process_message(
            InboundMessage(
                channel="cli", sender_id="user", chat_id="direct", content="/persona current"
            )
        )
        listing = await loop._process_message(
            InboundMessage(
                channel="cli", sender_id="user", chat_id="direct", content="/persona list"
            )
        )

        assert current is not None
        assert current.content == "Current persona: coder"
        assert listing is not None
        assert "- default" in listing.content
        assert "- coder (current)" in listing.content

    @pytest.mark.asyncio
    async def test_help_includes_persona_commands(self, tmp_path: Path) -> None:
        loop, _provider = _make_loop(tmp_path)

        response = await loop._process_message(
            InboundMessage(channel="cli", sender_id="user", chat_id="direct", content="/help")
        )

        assert response is not None
        assert "/persona current" in response.content
        assert "/persona set <name>" in response.content
        assert "/stchar <list|show|load>" in response.content
        assert "/preset [show [persona]]" in response.content
        assert "/scene <list|daily|comfort|date|generate|custom>" in response.content

    @pytest.mark.asyncio
    async def test_language_switch_localizes_help(self, tmp_path: Path) -> None:
        loop, _provider = _make_loop(tmp_path)

        switched = await loop._process_message(
            InboundMessage(
                channel="cli", sender_id="user", chat_id="direct", content="/lang set zh"
            )
        )
        help_response = await loop._process_message(
            InboundMessage(channel="cli", sender_id="user", chat_id="direct", content="/help")
        )

        assert switched is not None
        assert "已切换语言为" in switched.content
        assert help_response is not None
        assert "/lang current — 查看当前语言" in help_response.content
        assert "/persona current — 查看当前人格" in help_response.content
        assert "/stchar <list|show|load>" in help_response.content
        assert "/preset [show [persona]]" in help_response.content
        assert "/scene <list|daily|comfort|date|generate|custom>" in help_response.content

    @pytest.mark.asyncio
    async def test_active_persona_changes_prompt_memory_scope(self, tmp_path: Path) -> None:
        provider = MagicMock()
        provider.get_default_model.return_value = "test-model"
        provider.chat_with_retry = AsyncMock(
            return_value=SimpleNamespace(
                has_tool_calls=False,
                content="ok",
                finish_reason="stop",
                reasoning_content=None,
                thinking_blocks=None,
                tool_calls=[],
                usage=None,
            )
        )

        (tmp_path / "SOUL.md").write_text("root soul", encoding="utf-8")
        persona_dir = tmp_path / "personas" / "coder"
        persona_dir.mkdir(parents=True)
        (persona_dir / "SOUL.md").write_text("coder soul", encoding="utf-8")
        (persona_dir / "memory").mkdir()
        (persona_dir / "memory" / "MEMORY.md").write_text("coder memory", encoding="utf-8")

        loop, provider = _make_loop(tmp_path, provider)
        session = loop.sessions.get_or_create("cli:direct")
        session.metadata["persona"] = "coder"
        loop.sessions.save(session)
        loop.context.memory.append_history("default persona pending history")
        loop.context.memory_store("coder").append_history("coder pending history")

        response = await loop._process_message(
            InboundMessage(channel="cli", sender_id="user", chat_id="direct", content="hello")
        )

        assert response is not None
        assert response.content == "ok"

        messages = provider.chat_with_retry.await_args.kwargs["messages"]
        assert "Current persona: coder" in messages[0]["content"]
        assert "coder soul" in messages[0]["content"]
        assert "coder memory" in messages[0]["content"]
        assert "coder pending history" in messages[0]["content"]
        assert "default persona pending history" not in messages[0]["content"]
        assert "root soul" not in messages[0]["content"]

    @pytest.mark.asyncio
    async def test_stchar_show_reports_persona_asset_summary(self, tmp_path: Path) -> None:
        persona_dir = tmp_path / "personas" / "coder"
        (persona_dir / ".hahobot").mkdir(parents=True)
        (persona_dir / "SOUL.md").write_text("coder soul", encoding="utf-8")
        (persona_dir / "STYLE.md").write_text("short replies", encoding="utf-8")
        (persona_dir / "VOICE.json").write_text("{}", encoding="utf-8")
        (persona_dir / ".hahobot" / "st_preset.json").write_text("{}", encoding="utf-8")
        (persona_dir / ".hahobot" / "st_manifest.json").write_text(
            '{"reference_image": "avatar.png", "response_filter_tags": ["inner"]}',
            encoding="utf-8",
        )

        loop, _provider = _make_loop(tmp_path)
        response = await loop._process_message(
            InboundMessage(
                channel="cli", sender_id="user", chat_id="direct", content="/stchar show coder"
            )
        )

        assert response is not None
        assert "Persona assets: coder" in response.content
        assert "- SOUL.md: present" in response.content
        assert "- STYLE.md: present" in response.content
        assert "- st_preset.json: present" in response.content
        assert "response_filter_tags: inner" in response.content

    @pytest.mark.asyncio
    async def test_persona_switch_returns_before_archival_completes(self, tmp_path: Path) -> None:
        _make_persona(tmp_path, "coder", "You are coder persona.")
        _make_persona(tmp_path, "writer", "You are writer persona.")
        loop, _provider = _make_loop(tmp_path)

        gate = asyncio.Event()
        captured: dict[str, object] = {}

        async def _slow_archive(session, *, source):
            # Capture the persona context the archival sees, then block until released.
            captured["persona"] = loop.memory_consolidator._get_persona(session)
            captured["messages"] = list(session.messages)
            await gate.wait()
            return True

        loop.memory_consolidator.archive_unconsolidated = AsyncMock(side_effect=_slow_archive)
        loop._flush_memory_session = AsyncMock()

        # Start on an explicit non-default persona so the detached copy must pin it.
        session = loop.sessions.get_or_create("cli:direct")
        loop._set_session_persona(session, "coder")
        session.add_message("user", "hello")
        session.add_message("assistant", "hi")
        loop.sessions.save(session)

        # Switch must return immediately even while archival is still blocked.
        response = await loop._process_message(
            InboundMessage(
                channel="cli", sender_id="user", chat_id="direct", content="/persona set writer"
            )
        )

        assert response is not None
        assert response.content == "Switched persona to writer. New session started."
        loop.memory_consolidator.archive_unconsolidated.assert_not_awaited()

        switched = loop.sessions.get_or_create("cli:direct")
        assert switched.metadata["persona"] == "writer"
        assert switched.messages == []

        # Release the background archival and confirm it ran against the OLD persona's
        # detached tail, not the freshly switched (empty) session.
        gate.set()
        await _drain_background(loop)
        loop.memory_consolidator.archive_unconsolidated.assert_awaited_once()
        assert captured["persona"] == "coder"
        assert [m["content"] for m in captured["messages"]] == ["hello", "hi"]
        loop._flush_memory_session.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_persona_switch_notifies_on_background_archival_failure(
        self, tmp_path: Path
    ) -> None:
        _make_persona(tmp_path, "coder", "You are coder persona.")
        loop, _provider = _make_loop(tmp_path)
        loop.memory_consolidator.archive_unconsolidated = AsyncMock(
            side_effect=RuntimeError("boom")
        )
        loop._flush_memory_session = AsyncMock()
        loop.bus.publish_outbound = AsyncMock()

        session = loop.sessions.get_or_create("cli:direct")
        session.add_message("user", "hello")
        loop.sessions.save(session)

        # The switch itself still succeeds even though archival will blow up.
        response = await loop._process_message(
            InboundMessage(
                channel="cli", sender_id="user", chat_id="direct", content="/persona set coder"
            )
        )

        assert response is not None
        assert response.content == "Switched persona to coder. New session started."

        await _drain_background(loop)
        loop._flush_memory_session.assert_not_awaited()
        loop.bus.publish_outbound.assert_awaited_once()
        notice = loop.bus.publish_outbound.await_args.args[0]
        assert notice.channel == "cli"
        assert notice.chat_id == "direct"
        assert "memory" in notice.content.lower()

    @pytest.mark.asyncio
    async def test_stchar_load_reuses_persona_switch_flow(self, tmp_path: Path) -> None:
        _make_persona(tmp_path, "coder", "You are coder persona.")
        loop, _provider = _make_loop(tmp_path)
        loop.memory_consolidator.archive_unconsolidated = AsyncMock(return_value=True)
        loop._flush_memory_session = AsyncMock()

        session = loop.sessions.get_or_create("cli:direct")
        session.add_message("user", "hello")
        loop.sessions.save(session)

        response = await loop._process_message(
            InboundMessage(
                channel="cli", sender_id="user", chat_id="direct", content="/stchar load coder"
            )
        )

        assert response is not None
        assert response.content == "Switched persona to coder. New session started."
        switched = loop.sessions.get_or_create("cli:direct")
        assert switched.metadata["persona"] == "coder"
        assert switched.messages == []
        await _drain_background(loop)

    @pytest.mark.asyncio
    async def test_preset_show_uses_current_persona(self, tmp_path: Path) -> None:
        persona_dir = tmp_path / "personas" / "coder"
        (persona_dir / ".hahobot").mkdir(parents=True)
        (persona_dir / "SOUL.md").write_text("coder soul", encoding="utf-8")
        (persona_dir / "STYLE.md").write_text("short replies", encoding="utf-8")
        (persona_dir / ".hahobot" / "st_preset.json").write_text("{}", encoding="utf-8")

        loop, _provider = _make_loop(tmp_path)
        session = loop.sessions.get_or_create("cli:direct")
        session.metadata["persona"] = "coder"
        loop.sessions.save(session)

        response = await loop._process_message(
            InboundMessage(channel="cli", sender_id="user", chat_id="direct", content="/preset")
        )

        assert response is not None
        assert "Preset assets: coder" in response.content
        assert "- STYLE.md: present" in response.content
        assert "- st_preset.json: present" in response.content

    @pytest.mark.asyncio
    async def test_preset_show_reports_missing_assets_cleanly(self, tmp_path: Path) -> None:
        _make_persona(tmp_path, "coder", "You are coder persona.")
        loop, _provider = _make_loop(tmp_path)

        response = await loop._process_message(
            InboundMessage(
                channel="cli", sender_id="user", chat_id="direct", content="/preset show coder"
            )
        )

        assert response is not None
        assert "No preset data found for persona coder." in response.content


async def test_manual_and_scheduled_dream_share_per_persona_reservations(tmp_path, monkeypatch):
    _make_persona(tmp_path, "coder", "coder")
    _make_persona(tmp_path, "silent", "silent")
    loop, provider = _make_loop(tmp_path)
    coder = loop.context.memory_store("coder")
    coder.append_history("only coder work")
    default = loop.context.memory
    default.append_history("only default work")
    session = loop.sessions.get_or_create("telegram:room:thread")
    session.metadata["persona"] = "coder"
    loop.sessions.save(session)

    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def phase_one(*, messages, **kwargs):
        prompt = messages[-1]["content"]
        if "only coder work" in prompt:
            assert "only default work" not in prompt
            calls.append("coder")
            started.set()
            await release.wait()
        else:
            assert "only default work" in prompt
            calls.append("default")
        return SimpleNamespace(content="analysis")

    provider.chat_with_retry = AsyncMock(side_effect=phase_one)
    phase_two = AsyncMock(return_value=SimpleNamespace(stop_reason="completed", tool_events=[]))
    monkeypatch.setattr("hahobot.agent.runner.AgentRunner.run", phase_two)
    loop.bus.publish_outbound = AsyncMock()
    first = await loop.process_direct("/dream", session_key=session.key)
    assert first.content == "Dreaming..."
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        await loop._dispatch(
            InboundMessage(
                channel="telegram",
                chat_id="room",
                sender_id="1",
                content="/dream",
                session_key_override=session.key,
                metadata={"message_thread_id": 42},
            )
        )
        duplicate = loop.bus.publish_outbound.await_args.args[0]
        assert "already running" in duplicate.content
        assert duplicate.metadata["message_thread_id"] == 42
        await asyncio.wait_for(loop.run_scheduled_dreams(), timeout=2)
        assert calls == ["coder", "default"]
        assert coder.get_last_dream_cursor() == 0
        assert default.get_last_dream_cursor() == 1
    finally:
        release.set()
        await _drain_background(loop)
    assert coder.get_last_dream_cursor() == 1
    assert not loop.dream_running(coder)
    await loop.run_scheduled_dreams()
    assert calls == ["coder", "default"]
    assert not (tmp_path / "personas/silent/memory").exists()


async def test_dream_versions_and_restore_use_current_persona_and_reject_temporary_writes(tmp_path):
    _make_persona(tmp_path, "coder", "coder")
    loop, provider = _make_loop(tmp_path)
    for persona in ("default", "coder"):
        store = loop.context.memory_store(persona)
        store.write_memory(f"{persona} before")
        if persona == "default":
            assert store.git.init()
        else:
            assert store.git.is_initialized()
        store.write_memory(f"{persona} after")
        sha = store.git.auto_commit(f"{persona} version")
        assert sha
        if persona == "coder":
            coder_sha = sha
        else:
            default_sha = sha
    session = loop.sessions.get_or_create("cli:direct")
    session.metadata["persona"] = "coder"
    loop.sessions.save(session)
    for cmd in ("/dream log", "/dream-log", "/dream restore", "/dream-restore"):
        reply = await loop.process_direct(cmd, session_key=session.key)
        assert coder_sha in reply.content
        assert default_sha not in reply.content

    temp = loop.sessions.get_or_create("webui:__temporary__-1")
    temp.metadata["persona"] = "coder"
    for cmd in ("/dream", f"/dream restore {coder_sha}", f"/dream-restore {coder_sha}"):
        reply = await loop.process_direct(cmd, session_key=temp.key)
        assert "saved chat" in reply.content
    assert not loop._background_tasks
    assert loop.context.memory_store("coder").read_memory() == "coder after"
    assert not provider.chat_with_retry.called

    reply = await loop.process_direct(f"/dream restore {coder_sha}", session_key=session.key)
    assert "Restored Dream" in reply.content
    assert loop.context.memory.read_memory() == "default after"
    assert loop.context.memory_store("coder").read_memory() == "coder before"


@pytest.mark.parametrize("unborn_repo", [False, True])
async def test_first_persona_dream_bootstraps_its_own_history_and_restores_new_file(
    tmp_path, monkeypatch, unborn_repo
):
    from dulwich import porcelain
    from dulwich.repo import Repo

    _make_persona(tmp_path, "coder", "original soul")
    _make_persona(tmp_path, "other", "unused")
    (tmp_path / ".gitignore").write_text("existing root rule\n")
    loop, provider = _make_loop(tmp_path)
    session = loop.sessions.get_or_create("cli:direct")
    session.metadata["persona"] = "coder"
    loop.sessions.save(session)
    store = loop.context.memory_store("coder")
    store.append_history("The user confirmed their preference.")
    assert not (store.workspace / ".git").exists()
    if unborn_repo:
        (store.workspace / "draft.txt").write_text("manually staged")
        with Repo.init(str(store.workspace)) as repo:
            porcelain.add(repo, paths=["draft.txt"])

    provider.chat_with_retry = AsyncMock(return_value=SimpleNamespace(content="add profile"))

    async def phase_two(_runner, spec):
        result = await spec.tools.execute(
            "write_file", {"path": "PROFILE.md", "content": "new profile"}
        )
        assert result.startswith("Successfully")
        return SimpleNamespace(
            stop_reason="completed",
            tool_events=[{"name": "write_file", "status": "ok", "detail": "PROFILE.md"}],
        )

    monkeypatch.setattr("hahobot.agent.runner.AgentRunner.run", phase_two)
    await loop.run_scheduled_dreams()
    assert store.read_profile() == "new profile"
    commits = store.git.log()
    assert len(commits) == 2
    assert commits[0].message.startswith("dream:")
    preview = await loop.process_direct("/dream log", session_key=session.key)
    assert commits[0].sha in preview.content
    assert "new profile" in preview.content
    restored = await loop.process_direct(
        f"/dream restore {commits[0].sha}", session_key=session.key
    )
    assert "Restored Dream" in restored.content
    assert not store.profile_file.exists()
    assert not store.insights_file.exists()
    assert store.read_soul() == "original soul"
    with Repo(str(store.workspace)) as repo:
        if unborn_repo:
            assert set(repo.open_index()) == {b"draft.txt", b"SOUL.md"}
            assert b"draft.txt" not in repo[repo[repo.head()].tree]
        else:
            assert set(repo.open_index()) == {b".gitignore", b"SOUL.md"}
    assert not (tmp_path / ".git").exists()
    assert (tmp_path / ".gitignore").read_text() == "existing root rule\n"
    assert not (tmp_path / "personas/other/.git").exists()


@pytest.mark.parametrize("command", ["/dream log", "/dream restore"])
async def test_persona_dream_commands_initialize_existing_persona_before_any_run(tmp_path, command):
    _make_persona(tmp_path, "coder", "coder")
    loop, _provider = _make_loop(tmp_path)
    session = loop.sessions.get_or_create("cli:direct")
    session.metadata["persona"] = "coder"
    loop.sessions.save(session)
    assert not (tmp_path / "personas/coder/.git").exists()

    reply = await loop.process_direct(command, session_key=session.key)

    store = loop.context.memory_store("coder")
    assert len(store.git.log()) == 1
    assert store.git.log()[0].sha in reply.content
    assert not store.profile_file.exists()
    assert not (tmp_path / ".git").exists()


def test_dream_runtime_config_follows_override_model_and_workspace(tmp_path):
    from hahobot.config.schema import Config

    loop, _ = _make_loop(tmp_path)
    cfg = Config()
    cfg.agents.defaults.workspace = str(tmp_path)
    cfg.agents.defaults.model = "chat-new"
    cfg.agents.defaults.dream.model_override = "dream-only"
    cfg.agents.defaults.dream.max_batch_size = 2
    cfg.agents.defaults.dream.max_iterations = 3
    loop._apply_runtime_config(cfg)
    assert (loop.dream.model, loop.dream.max_batch_size, loop.dream.max_iterations) == (
        "dream-only",
        2,
        3,
    )
    _make_persona(tmp_path, "coder", "coder")
    bound = loop.dream.for_store(loop.context.memory_store("coder"))
    assert (bound.model, bound.max_batch_size, bound.max_iterations) == ("dream-only", 2, 3)
    cfg.agents.defaults.workspace = str(tmp_path / "changed")
    cfg.agents.defaults.model = "chat-rebound"
    loop._apply_runtime_config(cfg)
    assert loop.dream.model == "dream-only"
    assert loop.dream.store.workspace == tmp_path / "changed"
    cfg.agents.defaults.dream.model_override = None
    loop._apply_runtime_config(cfg)
    assert loop.dream.model == "chat-rebound"
    assert bound.model == "dream-only"
    assert bound.store.workspace == tmp_path / "personas/coder"


async def test_archive_retry_and_sidecar_keep_original_persona(tmp_path, monkeypatch):
    from hahobot.agent.memory import MemoryStore

    _make_persona(tmp_path, "coder", "coder")
    _make_persona(tmp_path, "writer", "writer")
    loop, _ = _make_loop(tmp_path)
    session = loop.sessions.get_or_create("cli:direct")
    session.metadata["persona"] = "coder"
    session.add_message("user", "coder-only discussion")
    entered = asyncio.Event()
    release = asyncio.Event()
    attempts = []

    async def summarize(store, messages, provider, model):
        attempts.append(store.workspace)
        if len(attempts) == 1:
            entered.set()
            await release.wait()
            return None
        return {"history_entry": "coder-only summary", "new_facts": "", "raw_archive": False}

    monkeypatch.setattr(MemoryStore, "summarize", summarize)
    job = asyncio.create_task(
        loop.memory_consolidator.archive_messages(session, session.messages[:])
    )
    await asyncio.wait_for(entered.wait(), timeout=2)
    session.metadata["persona"] = "writer"
    release.set()
    assert await job
    assert attempts == [tmp_path / "personas/coder"] * 2
    archive = tmp_path / "personas/coder/memory/archive"
    assert any("coder-only summary" in item.read_text() for item in archive.glob("*.jsonl"))
    assert not (tmp_path / "personas/writer/memory/archive").exists()


async def test_scheduled_dream_persists_partial_failure_then_retries_only_pending_persona(
    tmp_path, monkeypatch
):
    from hahobot.cron.service import CronService
    from hahobot.cron.types import CronJob, CronPayload, CronSchedule

    _make_persona(tmp_path, "coder", "coder")
    loop, provider = _make_loop(tmp_path)
    first = loop.context.memory_store("default")
    second = loop.context.memory_store("coder")
    first.append_history("first pending")
    second.append_history("second pending")
    provider.chat_with_retry = AsyncMock(return_value=SimpleNamespace(content="analysis"))
    phase_two = AsyncMock(return_value=SimpleNamespace(stop_reason="completed", tool_events=[]))
    monkeypatch.setattr("hahobot.agent.runner.AgentRunner.run", phase_two)

    async def scheduled(_job):
        await loop.run_scheduled_dreams()

    jobs = tmp_path / "cron/jobs.json"
    cron = CronService(jobs, on_job=scheduled)
    cron.register_system_job(
        CronJob(
            id="dream",
            name="dream",
            schedule=CronSchedule(kind="every", every_ms=3600000),
            payload=CronPayload(kind="system_event"),
        )
    )
    with monkeypatch.context() as patch:
        patch.setattr(
            first, "set_last_dream_cursor", MagicMock(side_effect=OSError("private payload"))
        )
        assert await cron.run_job("dream")
    (job,) = CronService(jobs).list_jobs()
    assert job.state.last_status == job.state.run_history[-1].status == "error"
    assert job.state.last_error == job.state.run_history[-1].error
    assert "1 failed, 1 completed" in job.state.last_error
    assert "default (publication: OSError)" in job.state.last_error
    assert "private payload" not in job.state.last_error
    assert first.get_last_dream_cursor() == 0
    assert second.get_last_dream_cursor() == 1

    assert await cron.run_job("dream")
    assert first.get_last_dream_cursor() == 1
    assert await cron.run_job("dream")  # All acknowledged now.
    assert phase_two.await_count == 3
    (job,) = CronService(jobs).list_jobs()
    assert [r.status for r in job.state.run_history] == ["error", "ok", "ok"]
    assert job.state.last_error is None
