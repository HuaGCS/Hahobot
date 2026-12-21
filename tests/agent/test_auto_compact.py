from __future__ import annotations

import asyncio
import copy
import os
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from hahobot.agent.autocompact import AutoCompact
from hahobot.agent.loop import AgentLoop
from hahobot.bus.queue import MessageBus
from hahobot.config.schema import AgentDefaults
from hahobot.providers.base import GenerationSettings, LLMResponse
from hahobot.session.manager import SessionManager


class _FakeConsolidator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], str]] = []

    def get_lock(self, key):
        return asyncio.Lock()

    async def _archive_messages_locked(
        self,
        session,
        messages,
        *,
        source: str = "session_archive",
        on_archive=None,
    ) -> bool:
        self.calls.append((session.key, [message["content"] for message in messages], source))
        if on_archive is not None:
            on_archive(
                {
                    "history_entry": "summary one\nprivate: summary-secret",
                    "new_facts": "",
                    "raw_archive": False,
                }
            )
        return True


def _make_loop(tmp_path) -> AgentLoop:
    provider = MagicMock()
    provider.get_default_model.return_value = "test-model"
    provider.generation = GenerationSettings(max_tokens=0)
    provider.estimate_prompt_tokens.return_value = (64, "test-counter")
    response = LLMResponse(content="ok", tool_calls=[])
    provider.chat_with_retry = AsyncMock(return_value=response)
    provider.chat_stream_with_retry = AsyncMock(return_value=response)
    return AgentLoop(
        bus=MessageBus(),
        provider=provider,
        workspace=tmp_path,
        model="test-model",
        context_window_tokens=4096,
        session_ttl_minutes=15,
    )


def test_agent_defaults_accepts_idle_compact_aliases() -> None:
    defaults = AgentDefaults.model_validate({"idleCompactAfterMinutes": 30})
    assert defaults.session_ttl_minutes == 30

    legacy = AgentDefaults.model_validate({"sessionTtlMinutes": 12})
    assert legacy.session_ttl_minutes == 12

    dumped = AgentDefaults(session_ttl_minutes=45).model_dump(by_alias=True)
    assert dumped["idleCompactAfterMinutes"] == 45


@pytest.mark.parametrize("timestamp", ["not-a-timestamp", 1720000000, object()])
def test_idle_compact_ignores_malformed_timestamps(tmp_path, timestamp) -> None:
    manager = SessionManager(tmp_path)
    auto = AutoCompact(manager, _FakeConsolidator(), session_ttl_minutes=15)

    assert auto._is_expired(timestamp) is False


@pytest.mark.asyncio
async def test_auto_compact_archives_idle_prefix_and_exposes_resume_summary(tmp_path) -> None:
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("cli:test")
    for idx in range(1, 7):
        session.add_message("user", f"u{idx}")
        session.add_message("assistant", f"a{idx}")
    manager.save(session)
    stale_ts = (datetime.now() - timedelta(minutes=20)).timestamp()
    os.utime(manager._get_session_path(session.key), (stale_ts, stale_ts))

    consolidator = _FakeConsolidator()
    auto = AutoCompact(manager, consolidator, session_ttl_minutes=15)

    await auto._archive("cli:test")

    reloaded = manager.get_or_create("cli:test")
    assert consolidator.calls == [("cli:test", ["u1", "a1", "u2", "a2"], "idle_auto_compact")]
    assert [message["content"] for message in reloaded.messages] == [
        "u3",
        "a3",
        "u4",
        "a4",
        "u5",
        "a5",
        "u6",
        "a6",
    ]
    assert reloaded.last_consolidated == 0
    assert "summary-secret" not in manager._get_session_path(session.key).read_text()

    prepared, summary = auto.prepare_session(reloaded, "cli:test")
    assert prepared is reloaded
    assert summary is not None
    assert "Previous conversation summary: summary one" in summary
    assert "_last_summary" not in prepared.metadata


@pytest.mark.asyncio
async def test_auto_compact_skips_active_sessions_until_next_tick(tmp_path) -> None:
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("cli:test")
    for idx in range(1, 7):
        session.add_message("user", f"u{idx}")
        session.add_message("assistant", f"a{idx}")
    manager.save(session)
    stale_ts = (datetime.now() - timedelta(minutes=20)).timestamp()
    os.utime(manager._get_session_path("cli:test"), (stale_ts, stale_ts))

    consolidator = _FakeConsolidator()
    auto = AutoCompact(manager, consolidator, session_ttl_minutes=15)
    tasks: list[asyncio.Task[None]] = []

    def _schedule(coro) -> None:
        tasks.append(asyncio.create_task(coro))

    auto.check_expired(_schedule, active_session_keys={"cli:test"})
    await asyncio.sleep(0)
    assert tasks == []
    assert consolidator.calls == []

    auto.check_expired(_schedule)
    await asyncio.gather(*tasks)

    assert len(tasks) == 1
    assert consolidator.calls == [("cli:test", ["u1", "a1", "u2", "a2"], "idle_auto_compact")]


@pytest.mark.asyncio
async def test_process_direct_injects_resume_summary_from_auto_compact_metadata(tmp_path) -> None:
    loop = _make_loop(tmp_path)
    try:
        captured: dict[str, object] = {}

        async def _chat_with_retry(**kwargs):
            captured["messages"] = copy.deepcopy(kwargs["messages"])
            return LLMResponse(content="ok", tool_calls=[])

        loop.provider.chat_with_retry = AsyncMock(side_effect=_chat_with_retry)
        loop.provider.chat_stream_with_retry = AsyncMock(side_effect=_chat_with_retry)
        session = loop.sessions.get_or_create("cli:test")
        session.metadata["_last_summary"] = {
            "text": "summary one",
            "last_active": (datetime.now() - timedelta(minutes=20)).isoformat(),
        }
        loop.sessions.save(session)

        await loop.process_direct("hello", session_key="cli:test")

        messages = captured["messages"]
        assert isinstance(messages, list)
        user_message = messages[-1]["content"]
        assert "[Resumed Session]" in user_message
        assert "Previous conversation summary: summary one" in user_message
    finally:
        await loop.close_mcp()


@pytest.mark.parametrize(
    "metadata",
    [
        {"text": "summary one", "last_active": "not-a-date"},
        {"text": "summary one"},
    ],
)
def test_prepare_session_tolerates_malformed_persisted_summary(tmp_path, metadata) -> None:
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("cli:test")
    session.metadata["_last_summary"] = metadata
    manager.save(session)
    auto = AutoCompact(manager, _FakeConsolidator(), session_ttl_minutes=0)

    prepared, summary = auto.prepare_session(session, "cli:test")

    assert prepared is session
    assert summary is not None
    assert "summary one" in summary


def _idle_transcript(loop, key):
    session = loop.sessions.get_or_create(key)
    for idx in range(6):
        session.add_message("user", f"u{idx}")
        session.add_message("assistant", f"a{idx}")
    loop.sessions.save(session)
    _age_transcript(loop, key)
    return session


def _age_transcript(loop, key):
    stale = (datetime.now() - timedelta(minutes=20)).timestamp()
    os.utime(loop.sessions._get_session_path(key), (stale, stale))


async def _started_task(coro):
    """Wait until the operation has run up to its first suspension point."""
    entered = asyncio.Event()

    async def run():
        entered.set()
        return await coro

    task = asyncio.create_task(run())
    await entered.wait()
    return task


async def test_queued_idle_archive_rechecks_activity_after_direct_turn(tmp_path, monkeypatch):
    loop = _make_loop(tmp_path)
    key = "cli:race"
    _idle_transcript(loop, key)
    scheduled = []
    loop.auto_compact.check_expired(scheduled.append)
    assert len(scheduled) == 1

    release = asyncio.Event()
    started = asyncio.Event()

    async def process(_msg, **kwargs):
        started.set()
        await release.wait()
        session = loop.sessions.get_or_create(key)
        session.add_message("user", "fresh")
        loop.sessions.save(session)

    monkeypatch.setattr(loop, "_process_message", process)
    archive = AsyncMock(return_value=True)
    monkeypatch.setattr(loop.consolidator, "_archive_messages_locked", archive)
    async with asyncio.timeout(5):
        direct = asyncio.create_task(loop.process_direct("fresh", session_key=key))
        await started.wait()
        idle = await _started_task(scheduled.pop())
        archive.assert_not_awaited()
        assert not idle.done()
        release.set()
        await asyncio.gather(direct, idle)
        archive.assert_not_awaited()
        _age_transcript(loop, key)
        await loop.auto_compact._archive(key)
    archive.assert_awaited_once()
    assert loop.sessions.get_or_create(key).messages[-1]["content"] == "fresh"
    await loop.close_mcp()


@pytest.mark.parametrize("entry", ["direct", "thread", "unified", "system"])
async def test_idle_archive_then_turn_keeps_new_history(tmp_path, monkeypatch, entry):
    from hahobot.bus.events import InboundMessage

    loop = _make_loop(tmp_path)
    key = "matrix:room:thread:t"
    msg = InboundMessage(
        "matrix",
        "sender",
        "room",
        "during archive",
        metadata={"is_group": entry == "thread"},
        session_key_override=key,
    )
    if entry == "unified":
        msg.session_key_override = None
        loop._command_runtime_manager()._unified_session = True
        key = loop._normalize_session_message(msg).session_key
    elif entry == "system":
        msg = InboundMessage("system", "worker", "matrix:room", "during archive")
        key = "matrix:room"
    if entry == "thread":
        # The historical group and the incoming event own the same thread. A
        # pre-upgrade Matrix transcript of unknown audience is intentionally isolated.
        loop.sessions.get_or_create(key).metadata["audience"] = "group"
    _idle_transcript(loop, key)
    started = asyncio.Event()
    release = asyncio.Event()

    async def archive(session, messages, *, on_archive, source):
        started.set()
        await release.wait()
        on_archive({"history_entry": "confirmed summary"})
        return True

    monkeypatch.setattr(loop.consolidator, "_archive_messages_locked", archive)
    async with asyncio.timeout(5):
        idle = asyncio.create_task(loop.auto_compact._archive(key))
        await started.wait()
        operation = (
            loop.process_direct("during archive", session_key=key)
            if entry == "direct"
            else loop._dispatch(msg)
        )
        queued = await _started_task(operation)
        assert not queued.done()
        assert len(loop.sessions.get_or_create(key).messages) == 12
        release.set()
        await asyncio.gather(idle, queued)
        await loop.close_mcp()
    stored = SessionManager(tmp_path).get_or_create(key)
    assert stored.messages[0]["content"] == "u2"
    assert stored.messages[-2]["role"] == "user"
    assert "during archive" in stored.messages[-2]["content"]
    assert stored.messages[-1]["content"] == "ok"
    assert "_last_summary" not in stored.metadata


@pytest.mark.parametrize("change", ["proactive delivery", "delete"])
async def test_idle_archive_rechecks_unlocked_session_writes(tmp_path, monkeypatch, change):
    loop = _make_loop(tmp_path)
    key = "webui:changes"
    session = _idle_transcript(loop, key)
    started = asyncio.Event()
    release = asyncio.Event()

    async def archive(session, messages, *, on_archive, source):
        started.set()
        await release.wait()
        on_archive({"history_entry": "archived prefix"})
        return True

    monkeypatch.setattr(loop.consolidator, "_archive_messages_locked", archive)
    async with asyncio.timeout(5):
        idle = asyncio.create_task(loop.auto_compact._archive(key))
        await started.wait()
        if change == "delete":
            assert loop.sessions.delete_session(key)
        else:
            session.add_message("assistant", change, delivered_event="proactive_message")
            loop.sessions.save(session)
        release.set()
        await idle
    fresh = SessionManager(tmp_path)
    if change == "delete":
        assert fresh.list_sessions() == []
    else:
        stored = fresh.get_or_create(key)
        assert len(stored.messages) == 9
        assert stored.messages[0]["content"] == "u2"
        assert stored.messages[-1]["content"] == change
        assert stored.metadata["_last_summary"]["text"] == "archived prefix"
        _age_transcript(loop, key)
        next_archive = AsyncMock(return_value=True)
        monkeypatch.setattr(loop.consolidator, "_archive_messages_locked", next_archive)
        await loop.auto_compact._archive(key)
        # The original u0/u1 were already archived and cannot be submitted twice.
        for call in next_archive.await_args_list:
            assert "u0" not in [msg["content"] for msg in call.args[1]]
    await loop.close_mcp()


async def test_manual_compact_and_opposite_targets_share_ordered_turn_locks(tmp_path, monkeypatch):
    from hahobot.cli.session_compactor import compact_session

    loop = _make_loop(tmp_path)
    first, second = "cli:first", "cli:second"
    a = _idle_transcript(loop, first)
    b = _idle_transcript(loop, second)
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def consolidate(session):
        calls.append(session.key)
        if len(calls) == 1:
            started.set()
            await release.wait()

    monkeypatch.setattr(loop.consolidator, "maybe_consolidate_by_tokens", consolidate)
    async with asyncio.timeout(5):
        # CLI-local manual compaction owns A. A→B and B→A both have to wait.
        manual = asyncio.create_task(compact_session(a, loop))
        await started.wait()
        ab = await _started_task(loop.process_direct(f"/compact {second}", session_key=a.key))
        ba = await _started_task(loop.process_direct(f"/compact {first}", session_key=b.key))
        assert calls == [first]
        release.set()
        _, reply_ab, reply_ba = await asyncio.gather(manual, ab, ba)
    assert f"Session: {second}" in reply_ab.content
    assert f"Session: {first}" in reply_ba.content
    assert calls == [first, second, first]
    await loop.close_mcp()


async def test_idle_and_manual_compact_skip_temporary_sessions(tmp_path, monkeypatch):
    loop = _make_loop(tmp_path)
    key = "webui:__temporary__-scratch"
    session = loop.sessions.get_or_create(key)
    session.add_message("user", "temporary input")
    archive = AsyncMock()
    consolidate = AsyncMock()
    monkeypatch.setattr(loop.consolidator, "_archive_messages_locked", archive)
    monkeypatch.setattr(loop.consolidator, "maybe_consolidate_by_tokens", consolidate)
    await loop.auto_compact._archive(key)
    result = await loop.process_direct("/compact", session_key=key)
    assert "Temporary sessions" in result.content
    assert len(session.messages) == 1
    assert loop.sessions.list_sessions() == []
    archive.assert_not_awaited()
    consolidate.assert_not_awaited()
    await loop.close_mcp()


async def test_late_token_archive_cannot_restore_session_after_reset(tmp_path, monkeypatch):
    loop = _make_loop(tmp_path)
    key = "cli:reset"
    session = _idle_transcript(loop, key)
    started = asyncio.Event()
    release = asyncio.Event()
    monkeypatch.setattr(
        loop.consolidator, "estimate_session_prompt_tokens", lambda s: (9000, "test")
    )

    async def archive(session, chunk, *, source, **kwargs):
        if source == "token_consolidation":
            started.set()
            await release.wait()
        return True

    monkeypatch.setattr(loop.consolidator, "_archive_messages_locked", archive)
    async with asyncio.timeout(5):
        token = asyncio.create_task(loop.consolidator.maybe_consolidate_by_tokens(session))
        await started.wait()
        await loop.process_direct("/new", session_key=key)
        fresh = loop.sessions.get_or_create(key)
        fresh.add_message("user", "new conversation")
        loop.sessions.save(fresh)
        release.set()
        await token
        await loop.close_mcp()
    reloaded = SessionManager(tmp_path).get_or_create(key)
    assert [m["content"] for m in reloaded.messages] == ["new conversation"]
    assert reloaded.last_consolidated == 0


async def test_idle_archive_refreshes_older_cached_transcript_from_jsonl(tmp_path, monkeypatch):
    loop = _make_loop(tmp_path)
    key = "cli:external"
    cached = _idle_transcript(loop, key)
    other = SessionManager(tmp_path)
    external = other.get_or_create(key)
    external.add_message("user", "external question")
    external.add_message("assistant", "external answer")
    other.save(external)
    _age_transcript(loop, key)
    archive = AsyncMock(return_value=True)
    monkeypatch.setattr(loop.consolidator, "_archive_messages_locked", archive)

    await loop.auto_compact._archive(key)
    archive.assert_awaited_once()
    assert [row["content"] for row in archive.await_args.args[1]] == [
        "u0",
        "a0",
        "u1",
        "a1",
        "u2",
        "a2",
    ]
    assert loop.sessions.get_or_create(key) is cached
    assert [m["content"] for m in cached.messages[-2:]] == ["external question", "external answer"]
    assert SessionManager(tmp_path).get_or_create(key).messages == cached.messages
    await loop.close_mcp()


@pytest.mark.parametrize(
    "changes,marker,retained",
    [
        (["proactive", "proactive"], None, 10),
        (["proactive", "user"], None, 14),
        (["assistant"], None, 13),
        (["proactive"], "pending_user_turn", 13),
        (["proactive"], "runtime_checkpoint", 13),
    ],
)
async def test_archive_only_commits_across_settled_proactive_appends(
    tmp_path, monkeypatch, changes, marker, retained
):
    loop = _make_loop(tmp_path)
    key = "cli:external-append"
    _idle_transcript(loop, key)
    other = SessionManager(tmp_path)
    external = other.get_or_create(key)

    async def archive(*_, **kwargs):
        for change in changes:
            if change == "proactive":
                external.add_message("assistant", change, delivered_event="proactive_message")
            else:
                external.add_message(change, change)
        if marker:
            external.metadata[marker] = {"interrupted": True}
        other.save(external)
        kwargs["on_archive"]({"history_entry": "summary"})
        return True

    monkeypatch.setattr(loop.consolidator, "_archive_messages_locked", archive)
    await loop.auto_compact._archive(key)
    stored = SessionManager(tmp_path).get_or_create(key)
    assert len(stored.messages) == retained
    assert [row["content"] for row in stored.messages[-len(changes) :]] == changes
    assert ("_last_summary" in stored.metadata) == (retained == 10)
    if marker:
        assert stored.metadata[marker] == {"interrupted": True}
    await loop.close_mcp()


@pytest.mark.parametrize("message_count", [0, 2])
async def test_idle_scan_skips_unchanged_short_transcript_before_lock_or_jsonl_read(
    tmp_path, monkeypatch, message_count
):
    manager = SessionManager(tmp_path)
    key = "cli:short"
    session = manager.get_or_create(key)
    for idx in range(message_count):
        session.add_message("user", str(idx))
    manager.save(session)
    path = manager._get_session_path(key)
    stale = (datetime.now() - timedelta(minutes=20)).timestamp()
    os.utime(path, (stale, stale))
    auto = AutoCompact(manager, _FakeConsolidator(), session_ttl_minutes=15)
    scheduled = []
    auto.check_expired(scheduled.append)
    await scheduled.pop()
    with monkeypatch.context() as patch:
        opened = MagicMock(side_effect=AssertionError("opened JSONL"))
        patch.setattr("builtins.open", opened)
        auto.check_expired(scheduled.append)
        opened.assert_not_called()
    assert scheduled == []

    for idx in range(12):
        session.add_message("assistant" if idx % 2 else "user", str(idx))
    manager.save(session)
    os.utime(path, (stale, stale))
    auto.check_expired(scheduled.append)
    await scheduled.pop()
    assert len(auto.consolidator.calls) == 1


async def test_idle_scan_prefers_metadata_key_for_base64_shaped_legacy_filename(tmp_path):
    manager = SessionManager(tmp_path)
    key = "Zm9v"  # Also the current storage filename of the unrelated key "foo".
    session = manager.get_or_create(key)
    for idx in range(12):
        session.add_message("user" if idx % 2 == 0 else "assistant", str(idx))
    manager.save(session)
    canonical = manager._get_session_path(key)
    legacy = manager._get_legacy_lossy_path(key)
    assert legacy == manager._get_session_path("foo")
    canonical.rename(legacy)
    stale = (datetime.now() - timedelta(minutes=20)).timestamp()
    os.utime(legacy, (stale, stale))
    manager.invalidate(key)

    auto = AutoCompact(manager, _FakeConsolidator(), session_ttl_minutes=15)
    scheduled = []
    auto.check_expired(scheduled.append)
    await scheduled.pop()
    assert [call[0] for call in auto.consolidator.calls] == [key]
    assert canonical.is_file() and not legacy.exists()
    assert len(SessionManager(tmp_path).get_or_create(key).messages) == 8


@pytest.mark.parametrize("stop_via", ["channel", "direct_physical", "direct_logical"])
async def test_direct_stop_interrupts_locked_channel_and_restores_checkpoint(
    tmp_path, monkeypatch, stop_via
):
    from dataclasses import replace

    from hahobot.bus.events import InboundMessage

    loop = _make_loop(tmp_path)
    msg = InboundMessage("matrix", "sender", "room", "question", metadata={"is_group": True})
    original = loop.sessions.get_or_create(msg.session_key)
    original.metadata["audience"] = "private"
    original.add_message("user", "private transcript")
    loop.sessions.save(original)
    key = loop._normalize_session_message(msg).session_key
    assert key != msg.session_key
    started = asyncio.Event()

    async def process(incoming, *, session_key, **_callbacks):
        assert incoming.session_key == session_key == key
        session = loop.sessions.get_or_create(session_key)
        session.add_message("user", "question")
        session.metadata[loop._RUNTIME_CHECKPOINT_KEY] = {
            "assistant_message": {"role": "assistant", "content": "partial"}
        }
        loop.sessions.save(session)
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(loop, "_process_message", process)
    consumer = asyncio.create_task(loop.run())
    try:
        async with asyncio.timeout(5):
            await loop.bus.publish_inbound(msg)
            await started.wait()
            (task,) = loop._active_tasks[key]
            if stop_via == "channel":
                await loop.bus.publish_inbound(replace(msg, content="/stop"))
            elif stop_via == "direct_physical":
                await loop.process_direct(
                    "/stop", channel="matrix", chat_id="room", session_key=msg.session_key
                )
            else:
                await loop.process_direct("/stop", session_key=key)
            await loop.bus.consume_outbound()
            assert task.cancelled()
    finally:
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        await loop.close_mcp()
    persisted = SessionManager(tmp_path)
    assert persisted.get_or_create(msg.session_key).messages[-1]["content"] == "private transcript"
    restored = persisted.get_or_create(key)
    assert restored.messages[-1]["content"] == "partial"
    assert loop._RUNTIME_CHECKPOINT_KEY not in restored.metadata


async def test_direct_physical_matrix_request_locks_the_routed_group_history(tmp_path, monkeypatch):
    from hahobot.bus.events import InboundMessage

    loop = _make_loop(tmp_path)
    msg = InboundMessage("matrix", "sender", "room", "reply", metadata={"is_group": True})
    key = loop._normalize_session_message(msg).session_key
    entered = []

    async def process(incoming, *, session_key, **_callbacks):
        entered.append((incoming.session_key, session_key))

    monkeypatch.setattr(loop, "_process_message", process)
    async with loop.sessions.get_turn_lock(key):
        pending = await _started_task(
            loop.process_direct(
                "reply", channel="matrix", chat_id="room", session_key=msg.session_key
            )
        )
        assert not pending.done()
        assert entered == []
    await asyncio.wait_for(pending, 3)
    assert entered == [(key, key)]
    await loop.close_mcp()


async def test_idle_archive_compacts_recovered_legacy_jsonl(tmp_path, monkeypatch):
    loop = _make_loop(tmp_path)
    key = "cli:repaired"
    _idle_transcript(loop, key)
    manager = loop.sessions
    primary = manager._get_session_path(key)
    legacy = manager._get_legacy_lossy_path(key)
    primary.rename(legacy)
    with legacy.open("a", encoding="utf-8") as stream:
        stream.write('{"torn":\n')
    stale = (datetime.now() - timedelta(minutes=20)).timestamp()
    os.utime(legacy, (stale, stale))
    manager.invalidate(key)
    archive = AsyncMock(return_value=True)
    monkeypatch.setattr(loop.consolidator, "_archive_messages_locked", archive)
    await loop.auto_compact._archive(key)
    assert not legacy.exists()
    assert '{"torn":' not in primary.read_text()
    assert [row["content"] for row in archive.await_args.args[1]] == ["u0", "a0", "u1", "a1"]
    assert [row["content"] for row in SessionManager(tmp_path).get_or_create(key).messages] == [
        "u2",
        "a2",
        "u3",
        "a3",
        "u4",
        "a4",
        "u5",
        "a5",
    ]
    await loop.close_mcp()


async def test_idle_scan_offloads_listing_and_throttles(tmp_path, monkeypatch):
    import threading

    manager = SessionManager(tmp_path)
    auto = AutoCompact(manager, _FakeConsolidator(), session_ttl_minutes=15)
    loop_thread = threading.get_ident()
    scans = []
    tasks = []

    def list_session_revisions(known):
        scans.append(threading.get_ident())
        return {"cli:busy": (1, 100, 0)}

    def schedule(coro):
        tasks.append(asyncio.create_task(coro))

    monkeypatch.setattr(manager, "list_session_revisions", list_session_revisions)
    for _ in range(2):
        auto.schedule_scan_if_due(schedule, lambda: {"cli:busy"})
    await asyncio.gather(*tasks)
    auto.schedule_scan_if_due(schedule, lambda: {"cli:busy"})
    assert len(tasks) == len(scans) == 1
    assert scans[0] != loop_thread


async def test_explicit_logical_direct_session_stays_pinned_through_commands(tmp_path):
    loop = _make_loop(tmp_path)
    try:
        result = await loop.process_direct(
            "/session current", session_key="cron:job", channel="matrix", chat_id="room"
        )
        assert result.content == "Current session: cron:job"
    finally:
        await loop.close_mcp()
