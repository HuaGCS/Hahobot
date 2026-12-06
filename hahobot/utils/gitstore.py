"""Git-backed version control for memory files, using dulwich."""

from __future__ import annotations

import io
import shutil
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from loguru import logger

from hahobot.utils.helpers import _write_text_atomic
from hahobot.utils.memory_lock import persona_write_lock

PERSONA_MEMORY_FILES = ("SOUL.md", "USER.md", "PROFILE.md", "INSIGHTS.md", "memory/MEMORY.md")


@dataclass
class CommitInfo:
    sha: str  # Short SHA (8 chars)
    message: str
    timestamp: str  # Formatted datetime

    def format(self, diff: str = "") -> str:
        """Format this commit for display, optionally with a diff."""
        header = f"## {self.message.splitlines()[0]}\n`{self.sha}` — {self.timestamp}\n"
        if diff:
            return f"{header}\n```diff\n{diff}\n```"
        return f"{header}\n(no file changes)"


class GitStore:
    """Git-backed version control for memory files."""

    def __init__(
        self,
        workspace: Path,
        tracked_files: Sequence[str],
        *,
        seed_missing_files: bool = True,
    ):
        self._workspace = workspace
        self._tracked_files = list(tracked_files)
        self._seed_missing_files = seed_missing_files

    def is_initialized(self) -> bool:
        """Check if the git repo has been initialized."""
        git_dir = self._workspace / ".git"
        return not git_dir.is_symlink() and git_dir.is_dir()

    def _checked_path(self, relative: str) -> Path:
        """Never stage, create or restore through redirected persona paths."""
        root = self._workspace.resolve()
        path = self._workspace / relative
        if (
            Path(relative).is_absolute()
            or ".." in Path(relative).parts
            or path.resolve() != root / relative
            or (path.exists() and not path.is_file())
        ):
            raise ValueError(f"Expected a regular workspace file: {relative}")
        return path

    @staticmethod
    def _stage(repo, paths: list[str]) -> None:
        # Stage only these files (including deletions), independently of any
        # existing user .gitignore. Dulwich 0.22 exposes stage on Repo itself.
        worktree = repo.get_worktree() if hasattr(repo, "get_worktree") else repo
        worktree.stage(paths)

    # -- init ------------------------------------------------------------------

    def init(self, *, bootstrap_unborn: bool = False) -> bool:
        """Initialize a git repo if not already initialized.

        Creates .gitignore and makes an initial commit.
        Returns True if a new repo was created, False if already exists.
        """
        git_dir = self._workspace / ".git"
        if git_dir.exists() or git_dir.is_symlink():
            if bootstrap_unborn and self.is_initialized():
                from dulwich.repo import Repo

                with persona_write_lock(self._workspace), Repo(str(self._workspace)) as repo:
                    self._record_changes(
                        repo, self._tracked_files, "init: hahobot memory store", baseline=True
                    )
            return False

        try:
            from dulwich import porcelain

            files = [self._checked_path(rel) for rel in self._tracked_files]
            gitignore = self._checked_path(".gitignore")
            self._workspace.mkdir(exist_ok=True)
            # Publish .git only after a complete baseline exists. A failed init
            # can be retried without treating a partially built repo as ready.
            with TemporaryDirectory(dir=self._workspace, prefix=".dream-git-") as scratch:
                directory = Path(scratch)
                staged = list(self._tracked_files)
                for path in files:
                    if self._seed_missing_files and not path.exists():
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.touch()
                    if path.exists():
                        copy = directory / path.relative_to(self._workspace)
                        copy.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(path, copy)
                create_ignore = not gitignore.exists()
                if create_ignore:
                    (directory / ".gitignore").write_text(self._build_gitignore(), encoding="utf-8")
                    staged.append(".gitignore")
                with porcelain.init(scratch) as repo:
                    self._stage(repo, staged)
                    porcelain.commit(
                        repo,
                        message=b"init: hahobot memory store",
                        author=b"hahobot <hahobot@dream>",
                        committer=b"hahobot <hahobot@dream>",
                    )
                if create_ignore:
                    try:
                        with gitignore.open("x", encoding="utf-8") as handle:
                            handle.write(self._build_gitignore())
                    except FileExistsError:
                        pass
                (directory / ".git").rename(git_dir)
            logger.info("Git store initialized at {}", self._workspace)
            return True
        except Exception:
            logger.warning("Git store init failed for {}", self._workspace)
            return False

    # -- daily operations ------------------------------------------------------

    def auto_commit(
        self, message: str, *, paths: list[str] | None = None, strict: bool = False
    ) -> str | None:
        """Commit selected memory paths, returning None for an unchanged tree.

        In strict mode a storage failure raises so the caller can roll back its writes.
        """
        try:
            from dulwich.repo import Repo

            if not self.is_initialized():
                raise OSError("memory repository is unavailable")
            paths = self._tracked_files if paths is None else paths
            with persona_write_lock(self._workspace), Repo(str(self._workspace)) as repo:
                return self._record_changes(repo, paths, message)
        except Exception as exc:
            if strict:
                raise RuntimeError(f"Git memory commit failed: {message}") from exc
            logger.warning("Git auto-commit failed: {}", message)
            return None

    def _record_changes(
        self, repo, paths: list[str], message: str, *, baseline: bool = False
    ) -> str | None:
        _, head = repo.refs.follow(b"HEAD")
        if baseline and head is not None:
            return None
        for path in paths:
            if path not in self._tracked_files:
                raise ValueError(f"Untracked memory path: {path}")
            self._checked_path(path)
        old_index = repo.open_index()
        # Explicit staging rehashes even same-size rewrites with unchanged mtime.
        self._stage(repo, paths)
        try:
            sha = self._commit_staged_files(repo, head, paths, message, baseline=baseline)
        except Exception:
            old_index.write()
            raise
        if sha is None:
            # Preserve a user's previously staged version even on a no-op.
            old_index.write()
        return sha

    @staticmethod
    def _commit_staged_files(
        repo, head: bytes | None, paths: list[str], message: str, *, baseline: bool
    ) -> str | None:
        from dulwich.index import cleanup_mode, commit_tree
        from dulwich.object_store import iter_tree_contents
        from dulwich.objects import Commit

        # Build from HEAD rather than the whole index. Other staged files belong
        # to the user and must remain staged after a Dream commit.
        base = repo[head].tree if head is not None else None
        blobs = {
            entry.path: (entry.sha, entry.mode)
            for entry in iter_tree_contents(repo.object_store, base)
        }
        index = repo.open_index()
        for name in paths:
            path = name.encode()
            if path in index:
                entry = index[path]
                blobs[path] = (entry.sha, cleanup_mode(entry.mode))
            else:
                blobs.pop(path, None)
        tree = commit_tree(
            repo.object_store, ((path, sha, mode) for path, (sha, mode) in blobs.items())
        )
        if tree == base or (head is None and not blobs and not baseline):
            return None

        commit = Commit()
        commit.tree = tree
        commit.parents = [head] if head is not None else []
        commit.author = commit.committer = b"hahobot <hahobot@dream>"
        commit.author_time = commit.commit_time = int(time.time())
        commit.author_timezone = commit.commit_timezone = 0
        commit.message = message.encode("utf-8")
        repo.object_store.add_object(commit)
        if head is None:
            updated = repo.refs.add_if_new(b"HEAD", commit.id, message=commit.message)
        else:
            updated = repo.refs.set_if_equals(b"HEAD", head, commit.id, message=commit.message)
        if not updated:
            raise OSError("memory repository HEAD changed during commit")
        return commit.id.decode()[:8]

    # -- internal helpers ------------------------------------------------------

    def _resolve_sha(self, short_sha: str) -> bytes | None:
        """Resolve a short SHA prefix to the full SHA bytes."""
        try:
            from dulwich.repo import Repo

            with Repo(str(self._workspace)) as repo:
                try:
                    sha = repo.refs[b"HEAD"]
                except KeyError:
                    return None

                while sha:
                    if sha.decode().startswith(short_sha):
                        return sha
                    commit = repo[sha]
                    if commit.type_name != b"commit":
                        break
                    sha = commit.parents[0] if commit.parents else None
            return None
        except Exception:
            return None

    def _build_gitignore(self) -> str:
        """Generate .gitignore content from tracked files."""
        dirs: set[str] = set()
        for f in self._tracked_files:
            parent = str(Path(f).parent)
            if parent != ".":
                dirs.add(parent)
        lines = ["/*"]
        for d in sorted(dirs):
            lines.append(f"!{d}/")
        for f in self._tracked_files:
            lines.append(f"!{f}")
        lines.append("!.gitignore")
        return "\n".join(lines) + "\n"

    # -- query -----------------------------------------------------------------

    def log(self, max_entries: int = 20) -> list[CommitInfo]:
        """Return simplified commit log."""
        if not self.is_initialized():
            return []

        try:
            from dulwich.repo import Repo

            entries: list[CommitInfo] = []
            with Repo(str(self._workspace)) as repo:
                try:
                    head = repo.refs[b"HEAD"]
                except KeyError:
                    return []

                sha = head
                while sha and len(entries) < max_entries:
                    commit = repo[sha]
                    if commit.type_name != b"commit":
                        break
                    ts = time.strftime(
                        "%Y-%m-%d %H:%M",
                        time.localtime(commit.commit_time),
                    )
                    msg = commit.message.decode("utf-8", errors="replace").strip()
                    entries.append(
                        CommitInfo(
                            sha=sha.decode()[:8],
                            message=msg,
                            timestamp=ts,
                        )
                    )
                    sha = commit.parents[0] if commit.parents else None

            return entries
        except Exception:
            logger.warning("Git log failed")
            return []

    def diff_commits(self, sha1: str, sha2: str) -> str:
        """Show diff between two commits."""
        if not self.is_initialized():
            return ""

        try:
            from dulwich import porcelain

            full1 = self._resolve_sha(sha1)
            full2 = self._resolve_sha(sha2)
            if not full1 or not full2:
                return ""

            out = io.BytesIO()
            porcelain.diff(
                str(self._workspace),
                commit=full1,
                commit2=full2,
                outstream=out,
            )
            return out.getvalue().decode("utf-8", errors="replace")
        except Exception:
            logger.warning("Git diff_commits failed")
            return ""

    def find_commit(self, short_sha: str, max_entries: int = 20) -> CommitInfo | None:
        """Find a commit by short SHA prefix match."""
        for c in self.log(max_entries=max_entries):
            if c.sha.startswith(short_sha):
                return c
        return None

    def show_commit_diff(
        self, short_sha: str, max_entries: int = 20
    ) -> tuple[CommitInfo, str] | None:
        """Find a commit and return it with its diff vs the parent."""
        commits = self.log(max_entries=max_entries)
        for i, c in enumerate(commits):
            if c.sha.startswith(short_sha):
                if i + 1 < len(commits):
                    diff = self.diff_commits(commits[i + 1].sha, c.sha)
                else:
                    diff = ""
                return c, diff
        return None

    # -- restore ---------------------------------------------------------------

    def revert(self, commit: str) -> str | None:
        """Revert (undo) the changes introduced by the given commit.

        Restores all tracked memory files to the state at the commit's parent,
        then creates a new commit recording the revert.

        Returns the new commit SHA, or None on failure.
        """
        if not self.is_initialized():
            return None

        try:
            from dulwich.repo import Repo

            full_sha = self._resolve_sha(commit)
            if not full_sha:
                logger.warning("Git revert: SHA not found: {}", commit)
                return None

            with persona_write_lock(self._workspace), Repo(str(self._workspace)) as repo:
                commit_obj = repo[full_sha]
                if commit_obj.type_name != b"commit":
                    return None

                if not commit_obj.parents:
                    logger.warning("Git revert: cannot revert root commit {}", commit)
                    return None

                # Use the parent's tree — this undoes the commit's changes
                parent_obj = repo[commit_obj.parents[0]]
                tree = repo[parent_obj.tree]

                index = repo.open_index()
                files = {rel: self._checked_path(rel) for rel in self._tracked_files}
                restored: list[str] = []
                for filepath, dest in files.items():
                    content = self._read_blob_from_tree(repo, tree, filepath)
                    if content is not None:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        _write_text_atomic(dest, content, newline="")
                        restored.append(filepath)
                    elif filepath.encode() in index:
                        dest.unlink(missing_ok=True)
                        restored.append(filepath)

                if not restored:
                    return None
                return self.auto_commit(f"revert: undo {commit}", paths=restored)
        except Exception:
            logger.warning("Git revert failed for {}", commit)
            return None

    @staticmethod
    def _read_blob_from_tree(repo, tree, filepath: str) -> str | None:
        """Read a blob's content from a tree object by walking path parts."""
        parts = Path(filepath).parts
        current = tree
        for part in parts:
            try:
                entry = current[part.encode()]
            except KeyError:
                return None
            obj = repo[entry[1]]
            if obj.type_name == b"blob":
                return obj.data.decode("utf-8", errors="replace")
            if obj.type_name == b"tree":
                current = obj
            else:
                return None
        return None
