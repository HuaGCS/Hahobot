"""Exercise lossless archive publication through real session and persona files."""

import asyncio
import json
import os
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from hahobot.agent.autocompact import AutoCompact
from hahobot.agent.consolidator import Consolidator
from hahobot.agent.memory_store import MemoryStore
from hahobot.bootstrap import build_agent_loop
from hahobot.bus.queue import MessageBus
from hahobot.config.schema import Config
from hahobot.providers.base import GenerationSettings, LLMResponse, ToolCallRequest
from hahobot.session.manager import SessionManager


def _runtime(root):
    sessions = SessionManager(root)
    provider = Mock()
    provider.chat_with_retry = AsyncMock(
        return_value=LLMResponse(
            content=None,
            tool_calls=[
                ToolCallRequest(
                    "save-id",
                    "save_memory",
                    {"history_entry": "batch summary", "new_facts": "A durable test fact."},
                ),
            ],
        )
    )
    store = MemoryStore(root)
    consolidator = Consolidator(store, provider, "test", sessions, 4096, lambda **kw: [], list)
    return sessions, consolidator, AutoCompact(sessions, consolidator, session_ttl_minutes=15)


def _transcript(sessions):
    session = sessions.get_or_create("cli:archive")
    for i in range(6):
        session.add_message("user", f"question-{i}")
        session.add_message("assistant", f"answer-{i}")
    sessions.save(session)
    old = (datetime.now() - timedelta(hours=2)).timestamp()
    os.utime(sessions._get_session_path(session.key), (old, old))
    return session


@pytest.mark.parametrize("write_failure", [False, True])
async def test_switch_waits_for_old_idle_archive_outcome(tmp_path, write_failure):
    a, b = tmp_path / "a", tmp_path / "b"
    config = Config()
    config.agents.defaults.workspace = str(a)
    config.agents.defaults.session_ttl_minutes = 15
    provider = Mock()
    provider.generation = GenerationSettings()
    entered, release = asyncio.Event(), asyncio.Event()

    async def summarize(**_kwargs):
        entered.set()
        await release.wait()
        return LLMResponse(
            content=None,
            tool_calls=[ToolCallRequest("id", "save_memory", {"history_entry": "summary in A"})],
        )

    provider.chat_with_retry = AsyncMock(side_effect=summarize)
    loop = build_agent_loop(config, bus=MessageBus(), provider=provider)
    original = _transcript(loop.sessions)
    archive = loop.memory_consolidator._get_archive_store(original)
    if write_failure:
        archive.archive_dir.mkdir(parents=True, exist_ok=True)
        archive._chunks_dir.touch()
    config_b = config.model_copy(deep=True)
    config_b.agents.defaults.workspace = str(b)
    loop.auto_compact.check_expired(loop._schedule_background)
    try:
        async with asyncio.timeout(5):
            await entered.wait()
            switch = asyncio.create_task(loop.reload_runtime_config(config_b))
            await asyncio.sleep(0)
            assert loop.workspace_gate.switching and not switch.done()
            release.set()
            await switch
    finally:
        release.set()
        await loop.close_mcp()
    assert loop.workspace == b
    assert not SessionManager(b).list_sessions()
    saved = SessionManager(a).get_or_create(original.key)
    if write_failure:
        assert len(saved.messages) == 12
        assert not archive._index_path.exists()
    else:
        assert len(saved.messages) == 8
        entry = json.loads(archive._index_path.read_text())
        assert len(archive.load_entry(entry["id"])["messages"]) == 4


@pytest.mark.parametrize(
    "failure", ["chunks", "index", "missing_index", "facts", "receipt", "session"]
)
async def test_idle_archive_retains_original_and_retries_once(tmp_path, failure, monkeypatch):
    sessions, consolidator, auto = _runtime(tmp_path)
    session = _transcript(sessions)
    original = session.messages.copy()
    archive = consolidator._get_archive_store(session)
    store = consolidator._get_store(session)
    with monkeypatch.context() as m:
        if failure in {"chunks", "index"}:
            archive.archive_dir.mkdir(parents=True, exist_ok=True)
            if failure == "chunks":
                archive._chunks_dir.touch()  # A real filesystem write error.
            else:
                archive._index_path.mkdir()  # Chunk succeeds, index cannot be published.
        elif failure == "missing_index":
            m.setattr(archive, "_publish_index_entry", lambda _entry: None)
        elif failure == "facts":
            m.setattr(store, "append_memory", Mock(side_effect=OSError("cannot append facts")))
        elif failure == "receipt":
            from hahobot.agent import history_archive

            write = history_archive._write_text_atomic

            def fail_receipt(path, data):
                if path.suffix == ".json" and json.loads(data).get("memoryApplied"):
                    raise OSError("failed final archive receipt")
                return write(path, data)

            m.setattr(history_archive, "_write_text_atomic", fail_receipt)
        else:
            m.setattr(sessions, "save", Mock(side_effect=OSError("failed transcript replace")))
        await auto._archive(session.key)
        assert session.messages == original
        assert SessionManager(tmp_path).get_or_create(session.key).messages == original

    if failure == "chunks":
        archive._chunks_dir.unlink()
    elif failure == "index":
        archive._index_path.rmdir()

    # A fresh runtime must recover using persisted state, even after a partial commit.
    new_sessions, new_cons, retry = _runtime(tmp_path)
    await retry._archive(session.key)
    saved = SessionManager(tmp_path).get_or_create(session.key)
    assert saved.messages == original[4:]
    assert saved.metadata["_last_summary"]["text"] == "batch summary"
    records = [json.loads(row) for row in archive._index_path.read_text().splitlines()]
    assert len(records) == 1
    record = archive.load_entry(records[0]["id"])
    assert record["messages"] == original[:4]
    assert record["memoryApplied"]
    assert len(list(archive._chunks_dir.glob("*.json"))) == 1
    assert [r["content"] for r in store.read_unprocessed_history(0)] == ["batch summary"]
    assert store.read_memory().count("A durable test fact.") == 1
    # A successful summary already in the chunk is reused across all later failures.
    assert new_cons.provider.chat_with_retry.await_count == int(failure == "chunks")


async def test_token_cursor_write_failure_rolls_back_in_memory_and_reuses_batch(
    tmp_path, monkeypatch
):
    sessions, cons, _ = _runtime(tmp_path)
    session = _transcript(sessions)
    cons.max_completion_tokens = 16
    monkeypatch.setattr(
        cons,
        "estimate_session_prompt_tokens",
        lambda s: (0 if s.last_consolidated else 10000, "test"),
    )
    monkeypatch.setattr(cons, "pick_consolidation_boundary", lambda s, limit: (4, 0))
    with monkeypatch.context() as m:
        m.setattr(sessions, "save", Mock(side_effect=OSError("session write")))
        with pytest.raises(OSError):
            await cons.maybe_consolidate_by_tokens(session)
    assert session.last_consolidated == 0
    assert SessionManager(tmp_path).get_or_create(session.key).last_consolidated == 0
    await cons.maybe_consolidate_by_tokens(session)
    assert SessionManager(tmp_path).get_or_create(session.key).last_consolidated == 4
    archive = cons._get_archive_store(session)
    assert len(archive._load_index_entries()) == 1
    assert len(cons._get_store(session).read_unprocessed_history(0)) == 1
    assert cons.provider.chat_with_retry.await_count == 1


async def test_manual_compaction_reports_archive_failure_without_advancing(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from hahobot.cli.session_compactor import compact_session

    sessions, cons, _ = _runtime(tmp_path)
    session = _transcript(sessions)
    cons.max_completion_tokens = 16
    monkeypatch.setattr(cons, "estimate_session_prompt_tokens", lambda s: (10000, "test"))
    monkeypatch.setattr(cons, "pick_consolidation_boundary", lambda s, limit: (4, 0))
    archive = cons._get_archive_store(session)
    archive.archive_dir.mkdir(parents=True, exist_ok=True)
    archive._chunks_dir.touch()
    report = await compact_session(
        session, SimpleNamespace(sessions=sessions, memory_consolidator=cons)
    )
    assert report.status == "archive_failed"
    assert report.archived_message_count == 0
    saved = SessionManager(tmp_path).get_or_create(session.key)
    assert saved.last_consolidated == 0 and len(saved.messages) == 12


@pytest.mark.parametrize("command", ["/new", "/persona set next", "/stchar load next"])
async def test_command_reset_keeps_history_until_old_persona_capture_is_readable(tmp_path, command):
    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.queue import MessageBus

    target = tmp_path / "personas" / "next"
    target.mkdir(parents=True)
    (target / "SOUL.md").write_text("Persona")
    _, cons, _ = _runtime(tmp_path)
    provider = cons.provider
    provider.get_default_model.return_value = "test"
    loop = AgentLoop(bus=MessageBus(), provider=provider, workspace=tmp_path, model="test")
    session = _transcript(loop.sessions)
    original = session.messages.copy()
    archive = loop.memory_consolidator._get_archive_store(session)
    archive.archive_dir.mkdir(parents=True, exist_ok=True)
    archive._index_path.mkdir()
    try:
        failed = await loop.process_direct(command, session_key=session.key)
        assert "could not be archived" in failed.content
        disk = SessionManager(tmp_path).get_or_create(session.key)
        assert disk.messages == original and disk.metadata.get("persona") is None
        assert provider.chat_with_retry.await_count == 0

        archive._index_path.rmdir()
        await loop.process_direct(command, session_key=session.key)
        assert SessionManager(tmp_path).get_or_create(session.key).messages == []
        entries = archive._load_index_entries()
        assert len(entries) == 1
        assert archive.load_entry(entries[0]["id"])["messages"] == original
    finally:
        await loop.close_mcp()
    (enriched,) = archive._load_index_entries()
    assert enriched["id"] == entries[0]["id"]
    assert enriched["summary"] == "batch summary"


async def test_raw_fallback_retains_live_tail_if_archive_is_locked(tmp_path):
    from hahobot.agent.history_archive import _archive_lock

    sessions, cons, auto = _runtime(tmp_path)
    session = _transcript(sessions)
    original = session.messages.copy()
    cons.provider.chat_with_retry.return_value = LLMResponse(content="no tool calls")
    archive = cons._get_archive_store(session)
    archive.archive_dir.mkdir(parents=True, exist_ok=True)
    with _archive_lock(archive.archive_dir):
        await auto._archive(session.key)
    assert SessionManager(tmp_path).get_or_create(session.key).messages == original
    assert not cons._get_store(session).history_file.exists()
    await auto._archive(session.key)
    assert SessionManager(tmp_path).get_or_create(session.key).messages == original[4:]
    (entry,) = archive._load_index_entries()
    assert entry["rawArchive"]
    assert archive.load_entry(entry["id"])["messages"] == original[:4]


@pytest.mark.parametrize("raw_fallback", [False, True])
async def test_foreign_proactive_replies_remain_visible_without_becoming_persona_memory(
    tmp_path, raw_fallback
):
    from hahobot.bus.events import OutboundMessage

    sessions, cons, _ = _runtime(tmp_path)
    session = sessions.get_or_create("webui:conversation")
    session.add_message("user", "facts for the current persona")
    for author, value, event in [
        ("Aria", "Aria-only reminder", "proactive_message"),
        ("default", "own reminder", "proactive_message"),
        (None, "legacy reminder", "proactive_message"),
        ("Aria", "existing scene", "scene_generated"),
    ]:
        session.add_visible_reply(
            OutboundMessage("webui", "conversation", value), persona=author, delivered_event=event
        )
    sessions.save(session)
    before = list(session.messages)
    reloaded = SessionManager(tmp_path).get_or_create(session.key)
    model_history = [m["content"] for m in reloaded.get_history()]
    assert model_history == [
        "facts for the current persona",
        "own reminder",
        "legacy reminder",
        "existing scene",
    ]

    if raw_fallback:
        cons.provider.chat_with_retry.return_value = LLMResponse(content="no summary")
    assert await cons.archive_messages(session, session.messages[:])
    prompt = cons.provider.chat_with_retry.await_args.kwargs["messages"][-1]["content"]
    assert "Aria-only reminder" not in prompt
    assert all(content in prompt for content in model_history)
    archive = cons._get_archive_store(session)
    (entry,) = archive._load_index_entries()
    assert archive.load_entry(entry["id"])["messages"] == before
    store = cons._get_store(session)
    (saved,) = store.read_unprocessed_history(0)
    assert "Aria-only reminder" not in saved["content"]
    assert await cons.archive_messages(session, session.messages[:])
    assert len(archive._load_index_entries()) == len(store.read_unprocessed_history(0)) == 1


async def test_only_foreign_proactive_replies_keep_sidecar_without_private_projection(tmp_path):
    from hahobot.bus.events import OutboundMessage

    sessions, cons, _ = _runtime(tmp_path)
    session = sessions.get_or_create("webui:conversation")
    session.add_visible_reply(
        OutboundMessage("webui", "conversation", "Aria-only"),
        persona="Aria",
        delivered_event="proactive_message",
    )
    sessions.save(session)
    for _ in range(2):
        assert await cons.archive_messages(session, session.messages[:])
    cons.provider.chat_with_retry.assert_not_awaited()
    archive = cons._get_archive_store(session)
    (entry,) = archive._load_index_entries()
    assert archive.load_entry(entry["id"])["messages"] == session.messages
    store = cons._get_store(session)
    assert store.read_unprocessed_history(0) == []
    assert store.read_memory() == ""
