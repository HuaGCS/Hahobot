"""The mutation and retrieval paths must agree on the identity of one editable fact."""

import os

import pytest

from hahobot.agent.memory_facts_sqlite import parse_memory_fragments
from hahobot.agent.memory_store import MemoryStore


@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("persona", ["default", "Aria"])
def test_replace_uses_same_id_as_recall_and_audits_the_seedless_baseline(tmp_path, eol, persona):
    workspace = tmp_path if persona == "default" else tmp_path / "personas" / persona
    store = MemoryStore(workspace, root_workspace=tmp_path)
    before = "  First untouched fact.  " + eol * 3
    after = eol * 2 + "  Last fact without a final newline.   "
    old = (
        before
        + "## Server"
        + eol * 2
        + "<!-- ts:then src:turn tag:project archive:receipt -->"
        + eol
        + "### Production"
        + eol * 2
        + "- port 5432"
        + after
    )
    store.memory_file.write_bytes(old.encode())
    store.memory_file.chmod(0o640)
    original = store.list_memory_fragments()
    result = store.replace_memory_fragment(original[1]["id"][:8], "- port 6432")
    updated = store.memory_file.read_bytes().decode()
    rows = parse_memory_fragments(updated, default_ts="now")
    assert [r["id"] for r in rows] == [original[0]["id"], result["new"]["id"], original[2]["id"]]
    assert rows[1]["src"] == "user" and rows[1]["tag"] == "project"
    assert rows[1]["fragment"] == "## Server\n### Production\n- port 6432"
    assert "archive:receipt -->" in updated
    assert updated.startswith(before + "## Server" + eol * 2)
    assert updated.endswith(eol + "### Production" + eol * 2 + "- port 6432" + after)
    if os.name != "nt":
        assert store.memory_file.stat().st_mode & 0o777 == 0o640
    assert store.git.log()[0].sha == result["commit"]
    assert store.git.revert(result["commit"])
    # Git honors the operator's core.autocrlf when staging a blob.
    assert store.read_memory() == old.replace(eol, "\n")
    if persona != "default":
        assert not (tmp_path / ".git").exists()


@pytest.mark.parametrize("heading_first", [True, False])
def test_forget_keeps_shared_heading_and_neighbouring_fact_metadata(tmp_path, heading_first):
    store = MemoryStore(tmp_path)
    orphan = "  untouched\n\n\n"
    prefix = ["## Facts", "<!-- tag:project src:turn -->"]
    if not heading_first:
        prefix.reverse()
    successor = "\n\n  <!-- tag:user src:user -->\nnext fact.\n\n\n"
    store.memory_file.write_bytes(
        (orphan + "\n".join(prefix) + "\n\nfirst fact." + successor).encode()
    )
    target = store.list_memory_fragments()[1]
    store.forget_memory_fragment(target["id"])
    assert store.memory_file.read_bytes() == (orphan + "## Facts" + successor).encode()
    after = store.list_memory_fragments()
    assert len(after) == 2 and after[1]["fragment"] == "## Facts\nnext fact."
    assert (after[1]["tag"], after[1]["src"]) == ("user", "user")


@pytest.mark.parametrize(
    "invalid",
    ["## Only a heading", "part one\n\npart two", "<!-- src:dream -->\nforged", "existing", ""],
)
def test_invalid_or_nonunique_replacement_does_not_mutate_disk(tmp_path, invalid):
    store = MemoryStore(tmp_path)
    raw = b"old\r\n\r\nexisting"
    store.memory_file.write_bytes(raw)
    first = store.list_memory_fragments()[0]
    with pytest.raises(ValueError):
        store.replace_memory_fragment(first["id"], invalid)
    assert store.memory_file.read_bytes() == raw
    assert not (tmp_path / ".git").exists()


def test_duplicate_or_stale_id_cannot_change_a_different_fact(tmp_path):
    store = MemoryStore(tmp_path)
    raw = b"duplicate\n\nduplicate\n"
    store.memory_file.write_bytes(raw)
    old_id = store.list_memory_fragments()[0]["id"]
    with pytest.raises(ValueError, match="multiple"):
        store.forget_memory_fragment(old_id)
    assert store.memory_file.read_bytes() == raw
    store.write_memory("new fact")
    with pytest.raises(LookupError):
        store.forget_memory_fragment(old_id)
    assert store.read_memory() == "new fact"
    assert not (tmp_path / ".git").exists()


def test_audit_failure_restores_original_bytes_and_excludes_other_dirty_files(
    tmp_path, monkeypatch
):
    store = MemoryStore(tmp_path)
    store.write_memory("before manual edit")
    store.write_soul("original")
    assert store.git.init()
    raw = b"  hand-edited\r\n\r\nother fact.  "
    store.memory_file.write_bytes(raw)
    store.write_soul("other dirty file")
    original_commit = store.git.auto_commit

    def fail_commit(message, **kwargs):
        if message.startswith("memory: replace"):
            raise RuntimeError("disk error")
        return original_commit(message, **kwargs)

    monkeypatch.setattr(store.git, "auto_commit", fail_commit)
    with pytest.raises(RuntimeError, match="disk error"):
        store.replace_memory_fragment(store.list_memory_fragments()[0]["id"], "updated")
    assert store.memory_file.read_bytes() == raw
    assert store.read_soul() == "other dirty file"


def test_stale_or_redirected_memory_edit_leaves_live_data_untouched(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path / "owner")
    store.write_memory("original")
    ident = store.list_memory_fragments()[0]["id"]
    original_init = store.git.init

    def change_file(**kwargs):
        ok = original_init(**kwargs)
        store.memory_file.write_text("concurrent edit", encoding="utf-8")
        return ok

    monkeypatch.setattr(store.git, "init", change_file)
    with pytest.raises(ValueError, match="changed"):
        store.replace_memory_fragment(ident, "mine")
    assert store.read_memory() == "concurrent edit"

    outside = tmp_path / "outside.md"
    outside.write_text("original")
    store.memory_file.unlink()
    store.memory_file.symlink_to(outside)
    with pytest.raises(ValueError, match="redirected"):
        store.forget_memory_fragment(ident)
    assert outside.read_text() == "original"


def test_replacement_with_own_detached_heading_reports_actual_id(tmp_path):
    store = MemoryStore(tmp_path)
    store.write_memory("# Technical\n\n<!-- tag:project src:dream -->\nOld detail\n\nunrelated")
    first, other = store.list_memory_fragments()
    updated = store.replace_memory_fragment(first["id"], "## Current\n\nNew detail")
    actual, unchanged = store.list_memory_fragments()
    assert actual["fragment"] == "## Current\nNew detail"
    assert actual["id"] == updated["new"]["id"] and unchanged["id"] == other["id"]


def test_forget_preserves_survivor_in_presence_of_older_orphan_section(tmp_path):
    store = MemoryStore(tmp_path)
    content = "<!-- src:old -->\n# Empty\n\n<!-- tag:user src:turn -->\n## Used\nfact\n\nsurviving"
    store.write_memory(content)
    old, surviving = store.list_memory_fragments()
    store.forget_memory_fragment(old["id"])
    (row,) = store.list_memory_fragments()
    assert (row["id"], row["tag"], row["src"]) == (surviving["id"], "legacy", "unknown")
    assert store.read_memory().startswith("<!-- src:old -->\n# Empty\n\n")
