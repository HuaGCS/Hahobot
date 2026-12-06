"""Helpers for the Dream-proposed skill workflow.

Dream may use its filesystem tools to write candidate skills under
``<workspace>/skills/proposed/<slug>/SKILL.md``. Those proposals sit outside
the active skill discovery surface (``SkillsLoader`` walks ``skills/`` one
level deep, so ``proposed/`` itself is silently skipped because it has no
``SKILL.md``). An admin reviews each proposal and either approves it — which
moves the folder to ``skills/<slug>/`` and makes it discoverable on the next
``list_skills`` call — or rejects it, which deletes the proposal folder.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from hahobot.agent.personas import DEFAULT_PERSONA, list_personas, personas_root
from hahobot.utils.helpers import _write_text_atomic
from hahobot.utils.memory_lock import persona_write_lock

_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PROPOSED_DIRNAME = "proposed"
_SKILLS_DIRNAME = "skills"
_SKILL_FILENAME = "SKILL.md"
_DESCRIPTION_PREVIEW_CHARS = 240


@dataclass(frozen=True)
class ProposedSkill:
    """One Dream-proposed skill awaiting review."""

    name: str
    path: Path
    description: str
    body_preview: str


def proposed_skills_dir(workspace: Path) -> Path:
    """Return the directory where Dream stages proposed skills."""
    return workspace / _SKILLS_DIRNAME / _PROPOSED_DIRNAME


def active_skill_dir(workspace: Path, name: str) -> Path:
    """Return where an approved skill lives in the workspace."""
    return workspace / _SKILLS_DIRNAME / name


def _is_valid_skill_name(name: str) -> bool:
    return bool(_SKILL_NAME_RE.fullmatch(name))


def is_proposal_file(path: Path) -> bool:
    """Recognize the single, relative file layout shared by Dream and Admin."""
    parts = path.parts
    return (
        len(parts) == 4
        and parts[:2] == (_SKILLS_DIRNAME, _PROPOSED_DIRNAME)
        and _is_valid_skill_name(parts[2])
        and parts[2] != _PROPOSED_DIRNAME
        and parts[3] == _SKILL_FILENAME
    )


def _at_original_path(workspace: Path, path: Path) -> bool:
    try:
        return path.resolve() == workspace.resolve() / path.relative_to(workspace)
    except (OSError, RuntimeError):
        return False


def _proposal_roots(workspace: Path) -> Iterator[Path]:
    """Older Dreams used the active persona's own skills/proposed/ directory."""
    yield workspace
    personas = personas_root(workspace)
    if _at_original_path(workspace, personas):
        for name in list_personas(workspace):
            child = personas / name
            if name != DEFAULT_PERSONA and _at_original_path(workspace, proposed_skills_dir(child)):
                yield child


def _proposal_file(workspace: Path, base: Path, name: str) -> Path:
    if not _is_valid_skill_name(name) or name == _PROPOSED_DIRNAME:
        raise ValueError(f"invalid skill name: {name!r}")
    file = proposed_skills_dir(base) / name / _SKILL_FILENAME
    if not _at_original_path(workspace, file):
        raise ValueError(f"symlink in proposed skill path: {name!r}")
    return file


def _existing_proposals(workspace: Path, name: str) -> Iterator[Path]:
    for base in _proposal_roots(workspace):
        file = _proposal_file(workspace, base, name)
        if file.parent.exists():
            yield file


def _unique_proposal(workspace: Path, name: str) -> Path:
    files = list(_existing_proposals(workspace, name))
    if not files:
        raise ValueError(f"no proposed skill named {name!r}")
    if len(files) > 1:
        raise ValueError(f"multiple proposals named {name!r}; rename the conflicting folders first")
    return files[0]


def publish_proposed_skill(workspace: Path, name: str, content: str) -> Path:
    """Create one reviewable proposal. Concurrent Dreams cannot replace a pending skill."""
    with persona_write_lock(workspace):
        file = _proposal_file(workspace, workspace, name)
        active = active_skill_dir(workspace, name)
        if active.exists() or active.is_symlink() or any(_existing_proposals(workspace, name)):
            raise ValueError(f"skill {name!r} already exists")
        file.parent.mkdir(parents=True, exist_ok=False)
        try:
            _write_text_atomic(file, content, newline="")
        except BaseException:
            file.parent.rmdir()
            raise
        return file


def _extract_description(text: str) -> str:
    """Pull `description:` from YAML frontmatter, falling back to the first line."""
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            frontmatter = text[3:end]
            for line in frontmatter.splitlines():
                if ":" not in line:
                    continue
                key, _, value = line.partition(":")
                if key.strip().lower() == "description":
                    return value.strip().strip("\"'")
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("---"):
            return stripped
    return ""


def _extract_body_preview(text: str) -> str:
    """Strip the YAML frontmatter and return a clipped body preview."""
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            body = text[end + 4 :]
    cleaned = body.strip()
    if len(cleaned) <= _DESCRIPTION_PREVIEW_CHARS:
        return cleaned
    return cleaned[: _DESCRIPTION_PREVIEW_CHARS - 3].rstrip() + "..."


def list_proposed_skills(workspace: Path) -> list[ProposedSkill]:
    """List Dream-proposed skills in the workspace, sorted by name."""
    proposals: list[ProposedSkill] = []
    if not workspace.is_dir():
        return proposals
    with persona_write_lock(workspace):
        for base in _proposal_roots(workspace):
            proposed = proposed_skills_dir(base)
            if not _at_original_path(workspace, proposed) or not proposed.is_dir():
                continue
            for folder in sorted(proposed.iterdir()):
                try:
                    file = _proposal_file(workspace, base, folder.name)
                    if not file.is_file():
                        continue
                    text = file.read_text(encoding="utf-8")
                except (OSError, ValueError, RuntimeError):
                    continue
                proposals.append(
                    ProposedSkill(
                        folder.name, file, _extract_description(text), _extract_body_preview(text)
                    )
                )
    return sorted(proposals, key=lambda item: item.name)


def approve_proposed_skill(workspace: Path, name: str) -> Path:
    """Promote ``proposed/<name>/`` to ``skills/<name>/`` and return the new path.

    Raises ``ValueError`` for an invalid name, a missing proposal, or a name
    collision with an already-active skill.
    """
    with persona_write_lock(workspace):
        file = _unique_proposal(workspace, name)
        if not file.is_file():
            raise ValueError(f"no proposed skill named {name!r}")
        target = active_skill_dir(workspace, name)
        if target.exists() or target.is_symlink():
            raise ValueError(f"skill {name!r} already exists; rename the proposal first")
        if any(path.is_symlink() for path in file.parent.rglob("*")):
            raise ValueError(f"symlink in proposed skill folder: {name!r}")
        target.parent.mkdir(exist_ok=True)
        file.parent.rename(target)
        return target


def reject_proposed_skill(workspace: Path, name: str) -> Path:
    """Delete ``proposed/<name>/`` and return the path that was removed."""
    with persona_write_lock(workspace):
        source = _unique_proposal(workspace, name).parent
        if not source.is_dir():
            raise ValueError(f"proposed skill path {source} is not a directory")
        shutil.rmtree(source)
        return source
