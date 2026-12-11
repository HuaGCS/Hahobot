from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

import pytest

from hahobot.session.manager import Session, SessionManager
from hahobot.session.temporary import TEMPORARY_WEBUI_SESSION_PREFIX


def _read_jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


@pytest.mark.parametrize("damaged_row", [False, True])
def test_bom_session_retains_metadata_during_listing_load_and_repair(tmp_path, damaged_row):
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("cli:profile")
    session.metadata = {"persona": "Aria"}
    session.add_message("user", "hello\u2028world")
    manager.save(session)
    path = manager._get_session_path(session.key)
    data = path.read_text(encoding="utf-8")
    if damaged_row:
        data += '\ufeff{"role":"assistant","content":"unexpected mid-file BOM"}\n'
    path.write_bytes(data.replace("\n", "\r\n").encode("utf-8-sig"))

    fresh = SessionManager(tmp_path)
    assert fresh._stored_key_for_path(path) == session.key
    assert fresh.list_sessions()[0]["created_at"] == session.created_at.isoformat()
    loaded = fresh.get_or_create(session.key)
    assert loaded.metadata == session.metadata
    assert loaded.messages == session.messages
    assert loaded._requires_full_save is damaged_row


def test_save_appends_only_new_messages(tmp_path: Path) -> None:
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("qq:test")
    session.add_message("user", "hello")
    session.add_message("assistant", "hi")
    manager.save(session)

    path = manager._get_session_path(session.key)
    original_text = path.read_text(encoding="utf-8")

    session.add_message("user", "next")
    manager.save(session)

    lines = _read_jsonl(path)
    assert path.read_text(encoding="utf-8").startswith(original_text)
    assert sum(1 for line in lines if line.get("_type") == "metadata") == 1
    assert [line["content"] for line in lines if line.get("role")] == ["hello", "hi", "next"]


def test_save_appends_metadata_checkpoint_without_rewriting_history(tmp_path: Path) -> None:
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("qq:test")
    session.add_message("user", "hello")
    session.add_message("assistant", "hi")
    manager.save(session)

    path = manager._get_session_path(session.key)
    original_text = path.read_text(encoding="utf-8")

    session.last_consolidated = 2
    manager.save(session)

    lines = _read_jsonl(path)
    assert path.read_text(encoding="utf-8").startswith(original_text)
    assert sum(1 for line in lines if line.get("_type") == "metadata") == 2
    assert lines[-1]["_type"] == "metadata"
    assert lines[-1]["last_consolidated"] == 2

    manager.invalidate(session.key)
    reloaded = manager.get_or_create("qq:test")
    assert reloaded.last_consolidated == 2
    assert [message["content"] for message in reloaded.messages] == ["hello", "hi"]


def test_clear_rewrites_session_file(tmp_path: Path) -> None:
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("qq:test")
    session.add_message("user", "hello")
    session.add_message("assistant", "hi")
    manager.save(session)

    path = manager._get_session_path(session.key)
    session.clear()
    manager.save(session)

    lines = _read_jsonl(path)
    assert len(lines) == 1
    assert lines[0]["_type"] == "metadata"
    assert lines[0]["last_consolidated"] == 0

    manager.invalidate(session.key)
    reloaded = manager.get_or_create("qq:test")
    assert reloaded.messages == []
    assert reloaded.last_consolidated == 0


def test_list_sessions_uses_file_mtime_for_append_only_updates(tmp_path: Path) -> None:
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("qq:test")
    session.add_message("user", "hello")
    manager.save(session)

    path = manager._get_session_path(session.key)
    stale_time = time.time() - 3600
    os.utime(path, (stale_time, stale_time))

    before = datetime.fromisoformat(manager.list_sessions()[0]["updated_at"])
    assert before.timestamp() < time.time() - 3000

    session.add_message("assistant", "hi")
    manager.save(session)

    after = datetime.fromisoformat(manager.list_sessions()[0]["updated_at"])
    assert after > before


def test_full_rewrite_is_atomic_when_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("qq:test")
    session.add_message("user", "hello")
    session.add_message("assistant", "hi")
    manager.save(session)

    path = manager._get_session_path(session.key)
    original_text = path.read_text(encoding="utf-8")
    session.clear()

    original_write = manager._write_jsonl_line
    seen = {"count": 0}

    def _boom(handle, payload):
        original_write(handle, payload)
        seen["count"] += 1
        if seen["count"] == 1:
            raise RuntimeError("boom")

    monkeypatch.setattr(manager, "_write_jsonl_line", _boom)

    with pytest.raises(RuntimeError, match="boom"):
        manager.save(session)

    assert path.read_text(encoding="utf-8") == original_text
    assert list(path.parent.glob("*.tmp")) == []


def test_load_repairs_corrupt_session_and_rewrites_clean_file(tmp_path: Path) -> None:
    manager = SessionManager(tmp_path)
    path = manager._get_session_path("qq:test")
    path.parent.mkdir(parents=True, exist_ok=True)
    created_at = "2026-04-20T00:00:00"
    path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "_type": "metadata",
                        "key": "qq:test",
                        "created_at": created_at,
                        "updated_at": created_at,
                        "metadata": {"persona": "Aria"},
                        "last_consolidated": 0,
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "role": "user",
                        "content": "hello",
                        "timestamp": created_at,
                    },
                    ensure_ascii=False,
                ),
                '{"role":"assistant","content":"broken"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    session = manager.get_or_create("qq:test")

    assert [message["content"] for message in session.messages] == ["hello"]
    assert session.metadata["persona"] == "Aria"
    assert session._requires_full_save is True

    session.add_message("assistant", "fixed")
    manager.save(session)

    lines = _read_jsonl(path)
    assert sum(1 for line in lines if line.get("_type") == "metadata") == 1
    assert [line["content"] for line in lines if line.get("role")] == ["hello", "fixed"]


def test_session_normalizes_null_metadata() -> None:
    session = Session(key="cli:null", metadata=None)  # type: ignore[arg-type]

    assert session.metadata == {}


def test_load_normalizes_null_metadata_and_repairs_scalar_lines(tmp_path: Path) -> None:
    manager = SessionManager(tmp_path)
    path = manager._get_session_path("cli:scalar")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                json.dumps({"_type": "metadata", "key": "cli:scalar", "metadata": None}),
                "null",
                json.dumps({"role": "user", "content": "kept"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    session = manager.get_or_create("cli:scalar")

    assert session.metadata == {}
    assert session.messages == [{"role": "user", "content": "kept"}]
    assert session._requires_full_save is True


def test_list_sessions_recovers_corrupt_first_line(tmp_path: Path) -> None:
    manager = SessionManager(tmp_path)
    path = manager._get_session_path("cli:broken")
    path.parent.mkdir(parents=True, exist_ok=True)
    created_at = "2026-04-20T01:23:45"
    path.write_text(
        "\n".join(
            [
                '{"_type":"metadata"',
                json.dumps(
                    {
                        "_type": "metadata",
                        "key": "cli:broken",
                        "created_at": created_at,
                        "updated_at": created_at,
                        "metadata": {},
                        "last_consolidated": 0,
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    sessions = manager.list_sessions()

    assert sessions
    assert sessions[0]["key"] == "cli:broken"
    assert sessions[0]["created_at"] == created_at


def test_delete_session_removes_file_and_cache(tmp_path: Path) -> None:
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("webui:gone")
    session.add_message("user", "hello")
    manager.save(session)
    path = manager._get_session_path(session.key)
    assert path.exists()
    assert any(s["key"] == "webui:gone" for s in manager.list_sessions())

    assert manager.delete_session("webui:gone") is True
    assert not path.exists()
    assert "webui:gone" not in manager._cache
    assert not any(s["key"] == "webui:gone" for s in manager.list_sessions())


def test_delete_session_missing_is_noop(tmp_path: Path) -> None:
    manager = SessionManager(tmp_path)
    assert manager.delete_session("webui:never") is False


@pytest.mark.parametrize("key", ["webui:stale", f"{TEMPORARY_WEBUI_SESSION_PREFIX}stale"])
@pytest.mark.parametrize("action", ["clear_session", "delete_session"])
def test_destructive_session_changes_invalidate_issued_handles(tmp_path, key, action):
    from copy import deepcopy

    sm = SessionManager(tmp_path)
    sm.legacy_sessions_dir = tmp_path / "legacy-sessions"
    old = sm.get_or_create(key)
    old.add_message("user", "previous")
    sm.save(old)
    snapshot = deepcopy(old)
    sm.invalidate(key)
    getattr(sm, action)(key)
    for handle in [old, snapshot]:
        handle.add_message("assistant", "late reply")
        with pytest.raises(ValueError, match="cleared or deleted"):
            sm.save(handle)
    if action == "delete_session":
        assert not sm._get_session_path(key).exists()
        assert key not in sm._temporary_sessions
    current = sm.get_or_create(key)
    assert current.messages == []
    current.add_message("user", "new turn")
    sm.save(current)


def test_failed_clear_keeps_original_handle_writable(tmp_path, monkeypatch):
    sm = SessionManager(tmp_path)
    session = sm.get_or_create("webui:failed")
    session.add_message("user", "keep")
    sm.save(session)
    with monkeypatch.context() as patch:

        def fail(*args):
            raise OSError("unavailable")

        patch.setattr(sm, "_rewrite_session_file", fail)
        with pytest.raises(OSError, match="unavailable"):
            sm.clear_session(session.key)
    session.add_message("assistant", "still current")
    sm.save(session)
    assert [
        msg["content"] for msg in SessionManager(tmp_path).get_or_create(session.key).messages
    ] == [
        "keep",
        "still current",
    ]


def test_interrupted_session_copy_and_clear_cannot_replay_source_turn(tmp_path: Path):
    manager = SessionManager(tmp_path)
    key, fork_key = "webui:interrupted", "webui:copy"
    source = manager.get_or_create(key)
    source.add_message("user", "unfinished question")
    source.metadata = {
        "persona": "Aria",
        "runtime_checkpoint": {"phase": "awaiting_tools"},
        "_pending_user_turn": True,
        "working_checkpoint": {"status": "running"},
        "_last_summary": {"text": "prior turn"},
    }
    manager.save(source)
    manager.fork_session(key, fork_key)
    fresh = SessionManager(tmp_path)
    fork = fresh.get_or_create(fork_key)
    assert fork.messages == source.messages
    assert fork.metadata == {"persona": "Aria", "_last_summary": {"text": "prior turn"}}
    assert fresh.get_or_create(key).metadata == source.metadata
    manager.clear_session(key)
    cleared = SessionManager(tmp_path).get_or_create(key)
    assert not cleared.messages and cleared.metadata == {"persona": "Aria"}


def test_temporary_session_stays_in_memory_without_creating_jsonl(tmp_path: Path) -> None:
    manager = SessionManager(tmp_path)
    key = f"{TEMPORARY_WEBUI_SESSION_PREFIX}abc123"
    session = manager.get_or_create(key)
    session.add_message("user", "private scratch")
    manager.save(session)

    assert manager.get_or_create(key) is session
    assert manager._get_session_path(key).exists() is False
    assert manager.list_sessions() == []
    assert [item["key"] for item in manager.list_temporary_sessions()] == [key]

    # invalidate cannot reload an in-memory-only chat from disk, so it retains it.
    manager.invalidate(key)
    assert manager.get_or_create(key).messages[0]["content"] == "private scratch"

    assert manager.delete_session(key) is True
    assert manager.list_temporary_sessions() == []
    assert manager.delete_session(key) is False


def test_temporary_sessions_disappear_with_manager_process_state(tmp_path: Path) -> None:
    key = f"{TEMPORARY_WEBUI_SESSION_PREFIX}restart"
    manager = SessionManager(tmp_path)
    session = manager.get_or_create(key)
    session.add_message("user", "not durable")
    manager.save(session)

    restarted = SessionManager(tmp_path)

    assert restarted.get_or_create(key).messages == []
    assert list((tmp_path / "sessions").glob("*.jsonl")) == []
