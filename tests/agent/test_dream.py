"""Tests for the Dream class — two-phase memory consolidation via AgentRunner."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from hahobot.agent.memory import Dream, MemoryStore
from hahobot.agent.runner import AgentRunResult
from hahobot.utils.prompt_templates import render_template


@pytest.fixture
def store(tmp_path):
    s = MemoryStore(tmp_path)
    s.write_soul("# Soul\n- Helpful")
    s.write_user("# User\n- Developer")
    s.write_profile(
        "# Profile\n"
        "- Likes concise answers <!-- hahobot-meta: confidence=high last_verified=2026-04-01 -->"
    )
    s.write_insights("# Insights\n- Prefers short review cycles before large refactors (verify)")
    s.write_memory("# Memory\n- Project X active")
    return s


@pytest.fixture
def mock_provider():
    p = MagicMock()
    p.chat_with_retry = AsyncMock()
    return p


@pytest.fixture
def mock_runner():
    return MagicMock()


@pytest.fixture
def dream(store, mock_provider, mock_runner):
    d = Dream(store=store, provider=mock_provider, model="test-model", max_batch_size=5)
    d._runner = mock_runner
    return d


def _make_run_result(
    stop_reason="completed",
    final_content=None,
    tool_events=None,
    usage=None,
):
    return AgentRunResult(
        final_content=final_content or stop_reason,
        stop_reason=stop_reason,
        messages=[],
        tools_used=[],
        usage={},
        tool_events=tool_events or [],
    )


class TestDreamRun:
    def test_prompt_templates_include_conflict_and_verify_guidance(self):
        phase1 = render_template("agent/dream_phase1.md", strip=True)
        phase2 = render_template("agent/dream_phase2.md", strip=True)

        assert "hahobot-meta: confidence=low" in phase1
        assert "instead of relying only on `(verify)`" in phase1
        assert "replace the old bullet instead of keeping both versions" in phase1
        assert "Resolve contradictions by editing or deleting older bullets" in phase2
        assert "hahobot-meta: confidence=high last_verified=2026-04-08" in phase2
        assert "Legacy `(verify)` markers may remain on untouched bullets" in phase2

    async def test_noop_when_no_unprocessed_history(self, dream, mock_provider, mock_runner, store):
        """Dream should not call LLM when there's nothing to process."""
        result = await dream.run()
        assert result is False
        mock_provider.chat_with_retry.assert_not_called()
        mock_runner.run.assert_not_called()

    async def test_calls_runner_for_unprocessed_entries(
        self, dream, mock_provider, mock_runner, store
    ):
        """Dream should call AgentRunner when there are unprocessed history entries."""
        store.append_history("User prefers dark mode")
        mock_provider.chat_with_retry.return_value = MagicMock(content="New fact")
        mock_runner.run = AsyncMock(
            return_value=_make_run_result(
                tool_events=[{"name": "edit_file", "status": "ok", "detail": "memory/MEMORY.md"}],
            )
        )
        result = await dream.run()
        assert result is True
        mock_runner.run.assert_called_once()
        spec = mock_runner.run.call_args[0][0]
        assert set(spec.tools.tool_names) == {"read_file", "edit_file", "write_file"}
        assert spec.max_iterations == 10
        assert spec.fail_on_tool_error is False
        assert "## Current PROFILE.md" in spec.initial_messages[1]["content"]
        assert (
            "hahobot-meta: confidence=high last_verified=2026-04-01"
            in (spec.initial_messages[1]["content"])
        )
        assert "## PROFILE.md Metadata Summary" in spec.initial_messages[1]["content"]
        assert "- Tagged bullets: 1" in spec.initial_messages[1]["content"]
        assert "- Bullets with last_verified: 1" in spec.initial_messages[1]["content"]
        assert "## Current INSIGHTS.md" in spec.initial_messages[1]["content"]
        assert (
            "# Insights\n- Prefers short review cycles before large refactors (verify)"
            in (spec.initial_messages[1]["content"])
        )
        assert "## INSIGHTS.md Metadata Summary" in spec.initial_messages[1]["content"]
        assert "- Legacy (verify) markers: 1" in (spec.initial_messages[1]["content"])

    async def test_advances_dream_cursor(self, dream, mock_provider, mock_runner, store):
        """Dream should advance the cursor after processing."""
        store.append_history("event 1")
        store.append_history("event 2")
        mock_provider.chat_with_retry.return_value = MagicMock(content="Nothing new")
        mock_runner.run = AsyncMock(return_value=_make_run_result())
        await dream.run()
        assert store.get_last_dream_cursor() == 2

    async def test_incomplete_runner_keeps_batch_retryable(
        self, dream, mock_provider, mock_runner, store
    ):
        store.append_history("retry me")
        mock_provider.chat_with_retry.return_value = MagicMock(content="New fact")
        mock_runner.run = AsyncMock(return_value=_make_run_result(stop_reason="max_iterations"))

        assert await dream.run() is True
        assert store.get_last_dream_cursor() == 0
        assert [entry["content"] for entry in store.read_unprocessed_history(0)] == ["retry me"]

    async def test_runner_exception_keeps_batch_retryable(
        self, dream, mock_provider, mock_runner, store
    ):
        store.append_history("retry after exception")
        mock_provider.chat_with_retry.return_value = MagicMock(content="New fact")
        mock_runner.run = AsyncMock(side_effect=RuntimeError("boom"))

        assert await dream.run() is True
        assert store.get_last_dream_cursor() == 0
        assert len(store.read_unprocessed_history(0)) == 1

    async def test_compacts_processed_history(self, dream, mock_provider, mock_runner, store):
        """Dream should compact history after processing."""
        store.append_history("event 1")
        store.append_history("event 2")
        store.append_history("event 3")
        mock_provider.chat_with_retry.return_value = MagicMock(content="Nothing new")
        mock_runner.run = AsyncMock(return_value=_make_run_result())
        await dream.run()
        # After Dream, cursor is advanced and 3, compact keeps last max_history_entries
        entries = store.read_unprocessed_history(since_cursor=0)
        assert all(e["cursor"] > 0 for e in entries)


@pytest.mark.parametrize("outcome", ["max_iterations", "exception", "cancel"])
async def test_incomplete_dream_discards_partial_files_and_proposal(store, dream, outcome):
    store.git.init()
    store.write_user("manual uncommitted change\n")
    store.insights_file.unlink()
    store.append_history("retry the entire batch")
    before = store.git.log()
    staged = asyncio.Event()

    async def partial(spec):
        edit = await spec.tools.execute(
            "edit_file", {"path": "USER.md", "old_text": "manual", "new_text": "partial"}
        )
        assert edit.startswith("Successfully")
        for path in ("INSIGHTS.md", "skills/proposed/example/SKILL.md"):
            write = await spec.tools.execute("write_file", {"path": path, "content": "draft"})
            assert write.startswith("Successfully")
        assert store.read_user() == "manual uncommitted change\n"
        assert not store.insights_file.exists()
        assert not (store.workspace / "skills/proposed/example").exists()
        staged.set()
        if outcome == "cancel":
            raise asyncio.CancelledError
        if outcome == "exception":
            raise RuntimeError("runner failed")
        return _make_run_result(stop_reason=outcome)

    dream._runner.run = partial
    if outcome == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await dream.run()
    else:
        assert await dream.run()
    assert store.read_user() == "manual uncommitted change\n"
    assert not store.insights_file.exists()
    assert not (store.workspace / "skills/proposed/example").exists()
    assert store.get_last_dream_cursor() == 0
    assert staged.is_set() and store.git.log() == before


@pytest.mark.parametrize("phase", ["analysis", "editing"])
async def test_concurrent_memory_append_preserves_live_files_and_batch(store, dream, phase):
    store.append_history("process me")
    original = store.read_memory()
    user = store.read_user()
    staged = asyncio.Event()

    async def analyze(**kwargs):
        if phase == "analysis":
            await asyncio.wait_for(asyncio.to_thread(store.append_memory, "new foreground fact"), 5)
        return MagicMock(content="edits needed")

    async def edit(spec):
        if phase == "editing":
            await asyncio.wait_for(asyncio.to_thread(store.append_memory, "new foreground fact"), 5)
        data = await spec.tools.execute("read_file", {"path": "memory/MEMORY.md"})
        assert "new foreground fact" not in data
        for path in ("memory/MEMORY.md", "USER.md"):
            result = await spec.tools.execute("write_file", {"path": path, "content": "stale edit"})
            assert result.startswith("Successfully")
        staged.set()
        return _make_run_result()

    dream.provider.chat_with_retry = analyze
    dream._runner.run = edit
    assert await dream.run()
    assert staged.is_set()
    assert original in store.read_memory() and "new foreground fact" in store.read_memory()
    assert store.read_user() == user
    assert store.get_last_dream_cursor() == 0


async def test_completed_persona_dream_publishes_only_to_root_review_queue(tmp_path, mock_provider):
    from hahobot.agent.skill_proposals import approve_proposed_skill, list_proposed_skills

    child = tmp_path / "personas" / "chef"
    store = MemoryStore(child, root_workspace=tmp_path)
    store.write_soul("before")
    store.append_history("review candidate")
    dream = Dream(store, mock_provider, "test-model")
    root_soul = tmp_path / "SOUL.md"
    root_soul.write_text("root persona")
    skill = "skills/proposed/check-menu/SKILL.md"
    content = "---\nname: check-menu\ndescription: Check a menu\n---\n1. Review menu.\n"

    async def propose(spec):
        for path in (
            str(root_soul),
            "../../SOUL.md",
            "skills/proposed/../bad/SKILL.md",
            "skills/live/SKILL.md",
            "skills/proposed/check-menu/tools.py",
            ".git/config",
        ):
            denied = await spec.tools.execute("write_file", {"path": path, "content": "invalid"})
            assert denied.startswith("Error")
        assert (
            await spec.tools.execute("write_file", {"path": skill, "content": content})
        ).startswith("Successfully")
        assert (
            await spec.tools.execute("write_file", {"path": "PROFILE.md", "content": "New layer"})
        ).startswith("Successfully")
        assert list_proposed_skills(tmp_path) == []
        return _make_run_result()

    dream._runner.run = propose
    assert await dream.run()
    assert root_soul.read_text() == "root persona"
    assert store.get_last_dream_cursor() == 1
    assert store.read_profile() == "New layer"
    assert not (child / "skills").exists()
    assert [p.name for p in list_proposed_skills(tmp_path)] == ["check-menu"]
    active = approve_proposed_skill(tmp_path, "check-menu")
    assert (active / "SKILL.md").read_text() == content
    versions = store.git.log()
    assert len(versions) == 2 and versions[0].message.startswith("dream:")
    assert store.git.revert(versions[0].sha)
    assert not store.profile_file.exists()


@pytest.mark.parametrize("collision", ["pending", "active", "symlink"])
async def test_proposal_collision_leaves_existing_skill_and_cursor_intact(
    tmp_path, dream, store, collision
):
    from hahobot.agent.skill_proposals import proposed_skills_dir

    target = proposed_skills_dir(tmp_path) if collision != "active" else tmp_path / "skills"
    if collision == "symlink":
        external = tmp_path / "elsewhere"
        external.mkdir()
        target.parent.mkdir(parents=True)
        target.symlink_to(external, target_is_directory=True)
        (external / "sentinel").write_text("keep")
    else:
        (target / "shared").mkdir(parents=True)
        (target / "shared/SKILL.md").write_text("existing")
    store.append_history("discover a skill")

    async def collide(spec):
        await spec.tools.execute("write_file", {"path": "SOUL.md", "content": "draft soul"})
        await spec.tools.execute(
            "write_file", {"path": "skills/proposed/shared/SKILL.md", "content": "new"}
        )
        return _make_run_result()

    dream._runner.run = collide
    assert await dream.run()
    if collision == "symlink":
        assert [p.name for p in external.iterdir()] == ["sentinel"]
    else:
        assert (target / "shared/SKILL.md").read_text() == "existing"
    assert store.get_last_dream_cursor() == 0
    assert store.read_soul() == "# Soul\n- Helpful"


async def test_dream_publish_io_failure_restores_preexisting_bytes_and_mode(
    store, dream, monkeypatch
):
    store.user_file.write_bytes(b"dirty\r\ntext\r\n")
    store.user_file.chmod(0o640)
    mode = store.user_file.stat().st_mode
    store.profile_file.unlink()
    store.append_history("retry after I/O failure")

    async def changes(spec):
        for path in ("USER.md", "PROFILE.md", "skills/proposed/create/SKILL.md"):
            await spec.tools.execute("write_file", {"path": path, "content": "new"})
        return _make_run_result()

    dream._runner.run = changes
    save_cursor = MagicMock(side_effect=OSError("full"))
    monkeypatch.setattr(store, "set_last_dream_cursor", save_cursor)
    assert await dream.run()
    save_cursor.assert_called_once_with(1)
    assert store.get_last_dream_cursor() == 0
    assert store.user_file.read_bytes() == b"dirty\r\ntext\r\n"
    assert store.user_file.stat().st_mode == mode
    assert not store.profile_file.exists()
    assert not (store.workspace / "skills/proposed/create").exists()


async def test_git_failure_discards_published_edits_proposal_and_ack(store, dream, monkeypatch):
    git = store.git
    git.init()
    store.write_user("manual edit")
    store.write_soul("unrelated dirty file")
    store.append_history("retry me")
    cursor_file = store.memory_dir / ".dream_cursor"
    assert not cursor_file.exists()
    proposal = store.workspace / "skills/proposed/candidate/SKILL.md"

    async def edit(spec):
        for path in ("USER.md", "skills/proposed/candidate/SKILL.md"):
            await spec.tools.execute("write_file", {"path": path, "content": "new"})
        return _make_run_result()

    def fail(message, *, paths, strict):
        assert paths == ["USER.md"] and strict
        assert store.get_last_dream_cursor() == 1
        assert store.read_user() == proposal.read_text() == "new"
        raise RuntimeError("cannot create Git commit")

    dream._runner.run = edit
    commit = MagicMock(side_effect=fail)
    monkeypatch.setattr(git, "auto_commit", commit)
    assert await dream.run()
    commit.assert_called_once()
    assert not cursor_file.exists()
    assert store.read_user() == "manual edit"
    assert store.read_soul() == "unrelated dirty file"
    assert not proposal.parent.exists()


async def test_history_compaction_failure_keeps_completed_batch_acknowledged(
    store, dream, monkeypatch
):
    store.append_history("processed once")

    async def edit(spec):
        await spec.tools.execute("write_file", {"path": "USER.md", "content": "new"})
        return _make_run_result()

    dream._runner.run = AsyncMock(side_effect=edit)
    monkeypatch.setattr(store, "compact_history", MagicMock(side_effect=OSError("disk full")))
    assert await dream.run()
    assert store.read_user() == "new"
    assert store.get_last_dream_cursor() == 1
    assert not await dream.run()
    dream._runner.run.assert_awaited_once()


@pytest.mark.parametrize("failure", ["provider", "exception", "max_iterations"])
async def test_dream_batch_reports_failed_stage_without_acknowledging(dream, store, failure):
    from hahobot.agent.dream import DreamBatchError

    store.append_history("pending")
    if failure == "provider":
        dream.provider.chat_with_retry.return_value = MagicMock(
            content="provider text", finish_reason="error"
        )
    elif failure == "exception":
        dream._runner.run = AsyncMock(side_effect=OSError("private detail"))
    else:
        dream._runner.run = AsyncMock(return_value=_make_run_result(stop_reason=failure))
    with pytest.raises(DreamBatchError) as error:
        await dream.run_batch()
    expected = {
        "provider": "analysis: error",
        "exception": "editing: OSError",
        "max_iterations": "editing: max_iterations",
    }
    assert str(error.value) == expected[failure]
    assert store.get_last_dream_cursor() == 0
