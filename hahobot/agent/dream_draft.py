"""Stage one Dream's file edits privately and publish a completed batch."""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from typing import Any

from hahobot.agent.memory_store import MemoryStore
from hahobot.agent.skill_proposals import (
    is_proposal_file,
    proposed_skills_dir,
    publish_proposed_skill,
)
from hahobot.agent.tools.base import Tool
from hahobot.agent.tools.filesystem import EditFileTool, ReadFileTool, WriteFileTool
from hahobot.agent.tools.registry import ToolRegistry
from hahobot.utils.gitstore import PERSONA_MEMORY_FILES
from hahobot.utils.helpers import _write_text_atomic
from hahobot.utils.memory_lock import persona_write_lock


class _DreamTools(ToolRegistry):
    """Expose the prompt's relative paths only, including for read_file."""

    def prepare_call(
        self, name: str, params: dict[str, Any]
    ) -> tuple[Tool | None, dict[str, Any], str | None]:
        tool, cast, error = super().prepare_call(name, params)
        if not error:
            path = Path(cast["path"])
            if path.as_posix() not in PERSONA_MEMORY_FILES and not is_proposal_file(path):
                error = "Error: expected a Dream memory file or skills/proposed/<slug>/SKILL.md"
        return tool, cast, error


def _read_optional(path: Path) -> bytes | None:
    try:
        if path.is_file():
            return path.read_bytes()
        if path.exists():
            raise ValueError(f"not a regular memory file: {path}")
    except FileNotFoundError:
        pass
    return None


def _restore(path: Path, before: bytes | None) -> None:
    if before is None:
        path.unlink()
    else:
        _write_text_atomic(path, before.decode("utf-8"), newline="")


class DreamDraft:
    """The Phase 1 prompt and Phase 2 tools share one snapshot of the five memory files."""

    def __init__(self, store: MemoryStore, directory: Path):
        self.store = store
        self.directory = directory
        self.original: dict[str, bytes | None] = {}
        for name in PERSONA_MEMORY_FILES:
            content = _read_optional(self._live_path(name))
            self.original[name] = content
            if content is not None:
                path = directory / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(content)
        self.tools = _DreamTools()
        for tool in (ReadFileTool, EditFileTool, WriteFileTool):
            self.tools.register(tool(workspace=directory, allowed_dir=directory))

    def _live_path(self, name: str) -> Path:
        root = self.store.root_workspace
        path = self.store.workspace / name
        if path.resolve() != root.resolve() / path.relative_to(root):
            raise ValueError(f"symlink in Dream memory path: {path}")
        return path

    def text(self, name: str) -> str:
        return (
            (self.original[name] or b"").decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        )

    def publish(self, last_cursor: int, batch: list[dict[str, Any]]) -> None:
        """Check the inputs again under short write locks. A stale batch remains retryable."""
        changes = {}
        for name, before in self.original.items():
            content = _read_optional(self.directory / name)
            if content != before and content is not None:
                changes[name] = content.decode("utf-8")
        proposals = sorted(proposed_skills_dir(self.directory).glob("*/SKILL.md"))
        store = self.store
        with ExitStack() as locks:
            # Every persona publishes proposals at the root. Always acquire that lock first.
            if proposals and store.root_workspace != store.workspace:
                locks.enter_context(persona_write_lock(store.root_workspace))
            locks.enter_context(persona_write_lock(store.workspace))
            if store.get_last_dream_cursor() != last_cursor or any(
                _read_optional(self._live_path(name)) != before
                for name, before in self.original.items()
            ):
                raise ValueError("Dream inputs changed during reflection")

            # Initialize a persona's Git baseline before replacing any file in it.
            git = store.git if changes else None
            if (
                git is not None
                and store.workspace != store.root_workspace
                and not git.is_initialized()
            ):
                raise OSError("persona Git history unavailable")
            with ExitStack() as undo:
                for file in proposals:
                    slug = file.parent.name
                    published = publish_proposed_skill(
                        store.root_workspace, slug, file.read_bytes().decode("utf-8")
                    )
                    undo.callback(published.parent.rmdir)
                    undo.callback(published.unlink)
                for name, content in changes.items():
                    path = self._live_path(name)
                    _write_text_atomic(path, content, newline="")
                    undo.callback(_restore, path, self.original[name])
                cursor_path = store._dream_cursor_file
                old_cursor = _read_optional(cursor_path)
                store.set_last_dream_cursor(batch[-1]["cursor"])
                undo.callback(_restore, cursor_path, old_cursor)
                if git is not None and git.is_initialized():
                    git.auto_commit(
                        f"dream: {batch[-1]['timestamp']}, {len(changes)} change(s)",
                        paths=list(changes),
                        strict=True,
                    )
                undo.pop_all()
