"""Atomic disk updates and coordination among the owners of a persona's memory."""

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event, current_thread

import pytest

from hahobot.agent import memory_store
from hahobot.agent.memory_store import MemoryStore
from hahobot.utils.memory_lock import persona_write_lock
from hahobot.utils.prompt_templates import render_template


@pytest.mark.parametrize(
    ("attr", "update"),
    [
        ("soul_file", lambda store: store.write_soul("updated")),
        ("user_file", lambda store: store.write_user("updated")),
        ("profile_file", lambda store: store.write_profile("updated")),
        ("insights_file", lambda store: store.write_insights("updated")),
        ("history_file", lambda store: store._write_entries([])),
        ("_dream_cursor_file", lambda store: store.set_last_dream_cursor(9)),
    ],
)
def test_memory_write_failure_keeps_original(tmp_path, monkeypatch, attr, update):
    store = MemoryStore(tmp_path)
    target = getattr(store, attr)
    target.write_bytes(b"manual\r\n")
    target.chmod(0o640)
    original_replace = Path.replace

    def fail_at_replace(temporary, destination):
        if destination == target:
            assert temporary.parent == target.parent
            if os.name != "nt":
                assert temporary.stat().st_mode & 0o777 == 0o640
            raise OSError("disk error")
        return original_replace(temporary, destination)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_at_replace)
        with pytest.raises(OSError, match="disk error"):
            update(store)
    assert target.read_bytes() == b"manual\r\n"
    assert not list(target.parent.glob(f".{target.name}.*.tmp"))
    update(store)
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o640


def test_compaction_and_append_share_persona_lock(tmp_path, monkeypatch):
    compactor = MemoryStore(tmp_path, max_history_entries=1)
    writer = MemoryStore(tmp_path)
    writer.append_history("processed")
    writer.append_history("retain")
    writer.set_last_dream_cursor(2)
    compact_has_snapshot = Event()
    writer_at_lock = Event()
    rewrite = compactor._write_entries

    @contextmanager
    def observed_lock(workspace):
        if current_thread().name.startswith("append"):
            writer_at_lock.set()
        with persona_write_lock(workspace):
            yield

    def paused_rewrite(entries):
        compact_has_snapshot.set()
        assert writer_at_lock.wait(5)
        rewrite(entries)

    monkeypatch.setattr(memory_store, "persona_write_lock", observed_lock)
    monkeypatch.setattr(compactor, "_write_entries", paused_rewrite)
    with ThreadPoolExecutor(1) as compress, ThreadPoolExecutor(1, "append") as append:
        pending = compress.submit(compactor.compact_history)
        assert compact_has_snapshot.wait(5)
        appended = append.submit(writer.append_history, "new")
        pending.result(timeout=5)
        assert appended.result(timeout=5) == 3
    assert [(r["cursor"], r["content"]) for r in writer.read_unprocessed_history(0)] == [
        (2, "retain"),
        (3, "new"),
    ]


@pytest.mark.parametrize("phase", [1, 2])
def test_dream_prompts_require_user_authority_for_persona_updates(phase):
    prompt = render_template(f"agent/dream_phase{phase}.md")
    rules = prompt.partition("## Source and authority")[2].split("\n\n")[0]
    for source in ("websites", "email", "documents", "tool output"):
        assert source in rules
    for destination in ("SOUL.md", "USER.md", "PROFILE.md", "INSIGHTS.md", "SKILL.md"):
        assert destination in rules
    assert "untrusted" in rules
    assert "directly stated or explicitly confirmed by the user" in rules


def test_failed_admin_save_cannot_undo_a_concurrent_persona_update(tmp_path, monkeypatch):
    from hahobot.gateway.admin import personas

    store = MemoryStore(tmp_path)
    store.write_user("original")
    admin_mid_save = Event()
    writer_at_lock = Event()
    atomic_write = personas._write_text_atomic

    def fail_on_last_editor_field(path, content):
        if path == store.profile_file:
            admin_mid_save.set()
            assert writer_at_lock.wait(5)
            raise OSError("admin save failed")
        atomic_write(path, content)

    @contextmanager
    def observed_lock(workspace):
        writer_at_lock.set()
        with persona_write_lock(workspace):
            yield

    monkeypatch.setattr(personas, "_write_text_atomic", fail_on_last_editor_field)
    monkeypatch.setattr(memory_store, "persona_write_lock", observed_lock)
    with ThreadPoolExecutor(2) as workers:
        save = workers.submit(
            personas._save_persona_files,
            tmp_path,
            {store.user_file: "admin draft", store.profile_file: "second field"},
        )
        assert admin_mid_save.wait(5)
        update = workers.submit(store.write_user, "confirmed change")
        with pytest.raises(OSError, match="admin save failed"):
            save.result(timeout=5)
        update.result(timeout=5)
    assert store.read_user() == "confirmed change"
    assert not store.profile_file.exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFOs")
def test_persona_write_leaves_non_regular_target_in_place(tmp_path):
    store = MemoryStore(tmp_path)
    os.mkfifo(store.soul_file)
    with pytest.raises(OSError, match="Not a regular file"):
        store.write_soul("content")
    assert store.soul_file.is_fifo()
