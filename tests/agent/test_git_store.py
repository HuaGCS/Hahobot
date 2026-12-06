"""Tests for GitStore — git-backed version control for memory files."""

import os

import pytest

from hahobot.utils.gitstore import CommitInfo, GitStore

TRACKED = ["SOUL.md", "USER.md", "memory/MEMORY.md"]


@pytest.fixture
def git(tmp_path):
    """Uninitialized GitStore."""
    return GitStore(tmp_path, tracked_files=TRACKED)


@pytest.fixture
def git_ready(git):
    """Initialized GitStore with one initial commit."""
    git.init()
    return git


class TestInit:
    def test_not_initialized_by_default(self, git, tmp_path):
        assert not git.is_initialized()
        assert not (tmp_path / ".git").is_dir()

    def test_init_creates_git_dir(self, git, tmp_path):
        assert git.init()
        assert (tmp_path / ".git").is_dir()

    def test_init_idempotent(self, git_ready):
        assert not git_ready.init()

    def test_init_creates_gitignore(self, git_ready):
        gi = git_ready._workspace / ".gitignore"
        assert gi.exists()
        content = gi.read_text(encoding="utf-8")
        for f in TRACKED:
            assert f"!{f}" in content

    def test_init_touches_tracked_files(self, git_ready):
        for f in TRACKED:
            assert (git_ready._workspace / f).exists()

    def test_init_makes_initial_commit(self, git_ready):
        commits = git_ready.log()
        assert len(commits) == 1
        assert "init" in commits[0].message

    def test_init_can_skip_seeding_missing_files(self, tmp_path):
        git = GitStore(tmp_path, tracked_files=["PROFILE.md"], seed_missing_files=False)

        assert git.init()
        assert not (tmp_path / "PROFILE.md").exists()
        assert len(git.log()) == 1

    def test_failed_baseline_can_retry_without_a_half_initialized_repo(self, git, monkeypatch):
        from dulwich import porcelain

        with monkeypatch.context() as m:

            def fail(*args, **kwargs):
                raise OSError("disk full")

            m.setattr(porcelain, "commit", fail)
            assert not git.init()
        assert not git.is_initialized()
        assert not (git._workspace / ".gitignore").exists()
        assert git.init()
        assert len(git.log()) == 1

    def test_seedless_init_preserves_ignore_and_only_versions_named_files(self, tmp_path):
        from dulwich.repo import Repo

        (tmp_path / "memory").mkdir()
        memory = tmp_path / "memory/MEMORY.md"
        memory.write_text("baseline")
        (tmp_path / "memory/history.jsonl").write_text("private turns")
        ignore = tmp_path / ".gitignore"
        ignore.write_text("memory/\n")
        git = GitStore(tmp_path, tracked_files=TRACKED, seed_missing_files=False)
        assert git.init()
        with Repo(str(tmp_path)) as repo:
            assert set(repo.open_index()) == {b"memory/MEMORY.md"}
        assert not (tmp_path / "USER.md").exists()
        memory.write_text("next")
        assert git.auto_commit("update")
        assert ignore.read_text() == "memory/\n"

    @pytest.mark.parametrize("redirected", [".git", ".gitignore", "memory"])
    def test_refuses_redirected_git_and_memory_paths(self, tmp_path, redirected):
        workspace = tmp_path / "persona"
        workspace.mkdir()
        outside = tmp_path / "outside"
        is_dir = redirected != ".gitignore"
        if is_dir:
            outside.mkdir()
        else:
            outside.write_text("custom")
        (workspace / redirected).symlink_to(outside, target_is_directory=is_dir)
        git = GitStore(workspace, tracked_files=TRACKED, seed_missing_files=False)

        assert not git.init()
        assert not git.is_initialized()
        if is_dir:
            assert list(outside.iterdir()) == []
        else:
            assert outside.read_text() == "custom"


class TestBuildGitignore:
    def test_subdirectory_dirs(self, git):
        content = git._build_gitignore()
        assert "!memory/\n" in content
        for f in TRACKED:
            assert f"!{f}\n" in content
        assert content.startswith("/*\n")

    def test_root_level_files_no_dir_entries(self, tmp_path):
        gs = GitStore(tmp_path, tracked_files=["a.md", "b.md"])
        content = gs._build_gitignore()
        assert "!a.md\n" in content
        assert "!b.md\n" in content
        dir_lines = [
            line for line in content.split("\n") if line.startswith("!") and line.endswith("/")
        ]
        assert dir_lines == []


class TestAutoCommit:
    def test_returns_none_when_not_initialized(self, git):
        assert git.auto_commit("test") is None

    def test_auto_commit_tracks_only_selected_paths_on_a_user_initialized_branch(self, tmp_path):
        from dulwich.repo import Repo

        git = GitStore(tmp_path, tracked_files=["SOUL.md"], seed_missing_files=False)
        (tmp_path / "draft.txt").write_text("already staged by user")
        with Repo.init(str(tmp_path)) as repo:
            git._stage(repo, ["draft.txt"])
        assert git.auto_commit("nothing to add", strict=True) is None
        (tmp_path / "SOUL.md").write_text("initial memory")
        assert git.auto_commit("first memory commit", strict=True)
        with Repo(str(tmp_path)) as repo:
            head = repo[repo.head()]
            assert head.parents == []
            assert set(repo[head.tree]) == {b"SOUL.md"}
            assert b"draft.txt" in repo.open_index()

    def test_commits_file_change(self, git_ready):
        (git_ready._workspace / "SOUL.md").write_text("updated", encoding="utf-8")
        sha = git_ready.auto_commit("update soul")
        assert sha is not None
        assert len(sha) == 8

    def test_commit_returns_real_git_object_id(self, git_ready):
        from dulwich.repo import Repo

        (git_ready._workspace / "SOUL.md").write_text("changed", encoding="utf-8")
        sha = git_ready.auto_commit("real id")

        with Repo(str(git_ready._workspace)) as repo:
            expected = repo.refs[b"HEAD"].decode()[:8]
        assert sha == expected
        assert git_ready._resolve_sha(expected) is not None

    def test_returns_none_when_no_changes(self, git_ready):
        assert git_ready.auto_commit("no change") is None

    def test_commit_appears_in_log(self, git_ready):
        ws = git_ready._workspace
        (ws / "SOUL.md").write_text("v2", encoding="utf-8")
        sha = git_ready.auto_commit("update soul")
        commits = git_ready.log()
        assert len(commits) == 2
        assert commits[0].sha == sha

    def test_commits_same_size_rewrite_with_unchanged_mtime(self, git_ready):
        path = git_ready._workspace / "SOUL.md"
        path.write_text("v1", encoding="utf-8")
        git_ready.auto_commit("v1")
        previous_stat = path.stat()

        path.write_text("v2", encoding="utf-8")
        os.utime(path, ns=(previous_stat.st_atime_ns, previous_stat.st_mtime_ns))

        assert git_ready.auto_commit("v2") is not None
        assert [commit.message for commit in git_ready.log()[:2]] == ["v2", "v1"]

    def test_auto_commit_does_not_stage_unrelated_files(self, git_ready):
        workspace = git_ready._workspace
        unrelated = workspace / "notes.txt"
        unrelated.write_text("private notes", encoding="utf-8")
        (workspace / "SOUL.md").write_text("changed", encoding="utf-8")

        assert git_ready.auto_commit("tracked only") is not None

        from dulwich.repo import Repo

        with Repo(str(workspace)) as repo:
            head = repo[repo.refs[b"HEAD"]]
            tree = repo[head.tree]
        assert b"notes.txt" not in tree

    def test_does_not_create_empty_commits(self, git_ready):
        git_ready.auto_commit("nothing 1")
        git_ready.auto_commit("nothing 2")
        assert len(git_ready.log()) == 1  # only init commit

    def test_commits_new_tracked_file_after_seedless_init(self, tmp_path):
        git = GitStore(tmp_path, tracked_files=["PROFILE.md"], seed_missing_files=False)
        git.init()

        (tmp_path / "PROFILE.md").write_text("profile", encoding="utf-8")
        sha = git.auto_commit("add profile")

        assert sha is not None
        assert len(git.log()) == 2

    def test_strict_commit_leaves_other_staged_files_out_of_head(self, git_ready):
        from dulwich.repo import Repo

        ws = git_ready._workspace
        (ws / "notes.txt").write_text("user's staged file")
        (ws / "USER.md").write_text("user's staged edits")
        with Repo(str(ws)) as repo:
            git_ready._stage(repo, ["notes.txt", "USER.md"])
            staged_user = repo.open_index()[b"USER.md"].sha
        (ws / "SOUL.md").write_text("Dream edit")
        sha = git_ready.auto_commit("Dream", paths=["SOUL.md"], strict=True)
        assert sha
        assert git_ready.auto_commit("no change", paths=["SOUL.md"], strict=True) is None
        with Repo(str(ws)) as repo:
            tree = repo[repo[repo.head()].tree]
            assert b"notes.txt" not in tree
            assert tree[b"USER.md"][1] != staged_user
            assert repo.open_index()[b"USER.md"].sha == staged_user
            assert b"notes.txt" in repo.open_index()

    def test_strict_commit_failure_restores_index_and_leaves_head(self, git_ready, monkeypatch):
        from dulwich.refs import DiskRefsContainer
        from dulwich.repo import Repo

        ws = git_ready._workspace
        (ws / "SOUL.md").write_text("user's staged copy")
        with Repo(str(ws)) as repo:
            git_ready._stage(repo, ["SOUL.md"])
            original = repo.open_index()[b"SOUL.md"].sha
            head = repo.head()
        (ws / "SOUL.md").write_text("Dream draft")
        monkeypatch.setattr(DiskRefsContainer, "set_if_equals", lambda *args, **kwargs: False)
        with pytest.raises(RuntimeError, match="Git memory commit failed"):
            git_ready.auto_commit("failed", paths=["SOUL.md"], strict=True)
        with Repo(str(ws)) as repo:
            assert repo.head() == head
            assert repo.open_index()[b"SOUL.md"].sha == original


class TestLog:
    def test_empty_when_not_initialized(self, git):
        assert git.log() == []

    def test_newest_first(self, git_ready):
        ws = git_ready._workspace
        for i in range(3):
            (ws / "SOUL.md").write_text(f"v{i}", encoding="utf-8")
            git_ready.auto_commit(f"commit {i}")

        commits = git_ready.log()
        assert len(commits) == 4  # init + 3
        assert "commit 2" in commits[0].message
        assert "init" in commits[-1].message

    def test_max_entries(self, git_ready):
        ws = git_ready._workspace
        for i in range(10):
            (ws / "SOUL.md").write_text(f"v{i}", encoding="utf-8")
            git_ready.auto_commit(f"c{i}")
        assert len(git_ready.log(max_entries=3)) == 3

    def test_commit_info_fields(self, git_ready):
        c = git_ready.log()[0]
        assert isinstance(c, CommitInfo)
        assert len(c.sha) == 8
        assert c.timestamp
        assert c.message


class TestDiffCommits:
    def test_empty_when_not_initialized(self, git):
        assert git.diff_commits("a", "b") == ""

    def test_diff_between_two_commits(self, git_ready):
        ws = git_ready._workspace
        (ws / "SOUL.md").write_text("original", encoding="utf-8")
        git_ready.auto_commit("v1")
        (ws / "SOUL.md").write_text("modified", encoding="utf-8")
        git_ready.auto_commit("v2")

        commits = git_ready.log()
        diff = git_ready.diff_commits(commits[1].sha, commits[0].sha)
        assert "modified" in diff

    def test_invalid_sha_returns_empty(self, git_ready):
        assert git_ready.diff_commits("deadbeef", "cafebabe") == ""


class TestFindCommit:
    def test_finds_by_prefix(self, git_ready):
        ws = git_ready._workspace
        (ws / "SOUL.md").write_text("v2", encoding="utf-8")
        sha = git_ready.auto_commit("v2")
        found = git_ready.find_commit(sha[:4])
        assert found is not None
        assert found.sha == sha

    def test_returns_none_for_unknown(self, git_ready):
        assert git_ready.find_commit("deadbeef") is None


class TestShowCommitDiff:
    def test_returns_commit_with_diff(self, git_ready):
        ws = git_ready._workspace
        (ws / "SOUL.md").write_text("content", encoding="utf-8")
        sha = git_ready.auto_commit("add content")
        result = git_ready.show_commit_diff(sha)
        assert result is not None
        commit, diff = result
        assert commit.sha == sha
        assert "content" in diff

    def test_first_commit_has_empty_diff(self, git_ready):
        init_sha = git_ready.log()[-1].sha
        result = git_ready.show_commit_diff(init_sha)
        assert result is not None
        _, diff = result
        assert diff == ""

    def test_returns_none_for_unknown(self, git_ready):
        assert git_ready.show_commit_diff("deadbeef") is None


class TestCommitInfoFormat:
    def test_format_with_diff(self):
        from hahobot.utils.gitstore import CommitInfo

        c = CommitInfo(
            sha="abcd1234", message="test commit\nsecond line", timestamp="2026-04-02 12:00"
        )
        result = c.format(diff="some diff")
        assert "test commit" in result
        assert "`abcd1234`" in result
        assert "some diff" in result

    def test_format_without_diff(self):
        from hahobot.utils.gitstore import CommitInfo

        c = CommitInfo(sha="abcd1234", message="test", timestamp="2026-04-02 12:00")
        result = c.format()
        assert "(no file changes)" in result


class TestRevert:
    def test_returns_none_when_not_initialized(self, git):
        assert git.revert("abc") is None

    def test_undoes_commit_changes(self, git_ready):
        """revert(sha) should undo the given commit by restoring to its parent."""
        ws = git_ready._workspace
        (ws / "SOUL.md").write_text("v2 content", encoding="utf-8")
        git_ready.auto_commit("v2")

        commits = git_ready.log()
        # commits[0] = v2 (HEAD), commits[1] = init
        # Revert v2 → restore to init's state (empty SOUL.md)
        new_sha = git_ready.revert(commits[0].sha)
        assert new_sha is not None
        assert (ws / "SOUL.md").read_text(encoding="utf-8") == ""

    def test_root_commit_returns_none(self, git_ready):
        """Cannot revert the root commit (no parent to restore to)."""
        commits = git_ready.log()
        assert len(commits) == 1
        assert git_ready.revert(commits[0].sha) is None

    def test_invalid_sha_returns_none(self, git_ready):
        assert git_ready.revert("deadbeef") is None

    def test_seedless_revert_removes_addition_from_disk_index_and_commit(self, tmp_path):
        from dulwich.repo import Repo

        git = GitStore(
            tmp_path, tracked_files=["PROFILE.md", "INSIGHTS.md"], seed_missing_files=False
        )
        assert git.init()
        profile = tmp_path / "PROFILE.md"
        profile.write_text("first addition")
        added = git.auto_commit("add profile")
        assert added
        insights = tmp_path / "INSIGHTS.md"
        insights.write_text("uncommitted user draft")

        undone = git.revert(added)
        assert undone
        assert not profile.exists()
        assert insights.read_text() == "uncommitted user draft"
        with Repo(str(tmp_path)) as repo:
            root_commit = repo[repo[repo.refs[b"HEAD"]].parents[0]].parents[0]
            assert repo[repo.refs[b"HEAD"]].tree == repo[root_commit].tree
            assert b"PROFILE.md" not in repo.open_index()
            assert b"INSIGHTS.md" not in repo.open_index()
        assert "deleted file" in git.diff_commits(added, undone)


class TestMemoryStoreGitProperty:
    def test_git_property_exposes_gitstore(self, tmp_path):
        from hahobot.agent.memory import MemoryStore

        store = MemoryStore(tmp_path)
        assert isinstance(store.git, GitStore)

    def test_git_property_is_same_object(self, tmp_path):
        from hahobot.agent.memory import MemoryStore

        store = MemoryStore(tmp_path)
        assert store.git is store._git

    def test_cached_persona_cannot_initialize_git_after_directory_is_redirected(self, tmp_path):
        from hahobot.agent.context import ContextBuilder

        workspace = tmp_path / "work"
        persona = workspace / "personas/coder"
        persona.mkdir(parents=True)
        store = ContextBuilder(workspace).memory_store("coder")
        outside = tmp_path / "outside"
        persona.rename(outside)
        persona.symlink_to(outside, target_is_directory=True)
        with pytest.raises(ValueError, match="Invalid persona workspace"):
            _ = store.git
        assert not (outside / ".git").exists()
        assert not (workspace / ".git").exists()
