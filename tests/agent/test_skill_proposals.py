"""Tests for the Dream-proposed skill review helpers."""

from __future__ import annotations

from pathlib import Path

import pytest

from hahobot.agent.skill_proposals import (
    active_skill_dir,
    approve_proposed_skill,
    list_proposed_skills,
    proposed_skills_dir,
    reject_proposed_skill,
)


def _seed_proposal(workspace: Path, name: str, body: str) -> Path:
    folder = proposed_skills_dir(workspace) / name
    folder.mkdir(parents=True, exist_ok=True)
    skill_file = folder / "SKILL.md"
    skill_file.write_text(body, encoding="utf-8")
    return skill_file


def test_list_returns_empty_when_dir_missing(tmp_path: Path) -> None:
    assert list_proposed_skills(tmp_path) == []


def test_list_picks_up_proposed_skill_with_frontmatter(tmp_path: Path) -> None:
    body = (
        "---\n"
        "name: image-extract\n"
        "description: Extract text from images via vision + OCR pipeline\n"
        "---\n"
        "## Steps\n"
        "1. Call image_gen to caption the image.\n"
        "2. Pipe to OCR tool.\n"
    )
    _seed_proposal(tmp_path, "image-extract", body)
    proposals = list_proposed_skills(tmp_path)
    assert len(proposals) == 1
    assert proposals[0].name == "image-extract"
    assert proposals[0].description == "Extract text from images via vision + OCR pipeline"
    assert "## Steps" in proposals[0].body_preview


def test_list_skips_folder_without_skill_file(tmp_path: Path) -> None:
    (proposed_skills_dir(tmp_path) / "empty").mkdir(parents=True)
    assert list_proposed_skills(tmp_path) == []


def test_list_rejects_invalid_skill_names(tmp_path: Path) -> None:
    _seed_proposal(tmp_path, "ok-name", "---\nname: ok-name\n---\nbody")
    bad = proposed_skills_dir(tmp_path) / "../escape"
    bad.parent.mkdir(parents=True, exist_ok=True)
    # Symlink-style escape isn't possible without OS support; just confirm
    # underscored garbage like a leading dot is filtered.
    (proposed_skills_dir(tmp_path) / ".hidden").mkdir()
    proposals = list_proposed_skills(tmp_path)
    assert {p.name for p in proposals} == {"ok-name"}


def test_approve_moves_folder_into_active_skills(tmp_path: Path) -> None:
    _seed_proposal(tmp_path, "image-extract", "---\nname: image-extract\n---\nbody")
    target = approve_proposed_skill(tmp_path, "image-extract")
    assert target == active_skill_dir(tmp_path, "image-extract")
    assert (target / "SKILL.md").is_file()
    assert not (proposed_skills_dir(tmp_path) / "image-extract").exists()


def test_approve_refuses_on_name_collision(tmp_path: Path) -> None:
    _seed_proposal(tmp_path, "image-extract", "---\nname: image-extract\n---\nbody")
    active = active_skill_dir(tmp_path, "image-extract")
    active.mkdir(parents=True)
    (active / "SKILL.md").write_text("existing skill", encoding="utf-8")

    with pytest.raises(ValueError, match="already exists"):
        approve_proposed_skill(tmp_path, "image-extract")
    # Original proposal remains untouched
    assert (proposed_skills_dir(tmp_path) / "image-extract" / "SKILL.md").is_file()


def test_approve_rejects_unknown_skill(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no proposed skill"):
        approve_proposed_skill(tmp_path, "nope")


def test_approve_rejects_invalid_name(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="invalid skill name"):
        approve_proposed_skill(tmp_path, "../escape")


def test_reject_deletes_proposal_folder(tmp_path: Path) -> None:
    folder = _seed_proposal(tmp_path, "image-extract", "---\nname: image-extract\n---\nbody").parent
    removed = reject_proposed_skill(tmp_path, "image-extract")
    assert removed == folder
    assert not folder.exists()


def test_reject_rejects_unknown_skill(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no proposed skill"):
        reject_proposed_skill(tmp_path, "nope")


def test_reject_rejects_invalid_name(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="invalid skill name"):
        reject_proposed_skill(tmp_path, "../escape")


@pytest.mark.parametrize("link", ["skills", "proposed", "example", "SKILL.md"])
def test_review_refuses_proposals_through_symlinks(tmp_path, link):
    workspace = tmp_path / "workspace"
    external = tmp_path / "outside"
    rel = Path("skills/proposed/example/SKILL.md")
    index = rel.parts.index(link)
    target = workspace.joinpath(*rel.parts[: index + 1])
    target.parent.mkdir(parents=True)
    if link == "SKILL.md":
        external.write_text("private")
    else:
        external.mkdir()
        secret = external.joinpath(*rel.parts[index + 1 :])
        secret.parent.mkdir(parents=True, exist_ok=True)
        secret.write_text("private")
    target.symlink_to(external, target_is_directory=external.is_dir())

    assert list_proposed_skills(workspace) == []
    for action in (approve_proposed_skill, reject_proposed_skill):
        with pytest.raises(ValueError, match="symlink"):
            action(workspace, "example")
    assert (workspace / rel).read_text() == "private"


@pytest.mark.parametrize("action", [approve_proposed_skill, reject_proposed_skill])
def test_existing_legacy_persona_proposal_can_be_reviewed_at_root(tmp_path, action):
    existing = _seed_proposal(tmp_path / "personas/chef", "menu", "old proposal")
    invalid = _seed_proposal(tmp_path / "personas/.hidden", "hidden", "hidden")
    assert [p.path for p in list_proposed_skills(tmp_path)] == [existing]
    result = action(tmp_path, "menu")
    if action is approve_proposed_skill:
        assert result == active_skill_dir(tmp_path, "menu")
        assert (result / "SKILL.md").read_text() == "old proposal"
    assert invalid.exists() and not existing.exists()


def test_ambiguous_legacy_proposal_actions_refuse_to_select_a_persona(tmp_path):
    from hahobot.agent.skill_proposals import publish_proposed_skill

    first = _seed_proposal(tmp_path / "personas/chef", "menu", "first")
    with pytest.raises(ValueError, match="already exists"):
        publish_proposed_skill(tmp_path, "menu", "new")
    second = _seed_proposal(tmp_path, "menu", "second")
    for action in (approve_proposed_skill, reject_proposed_skill):
        with pytest.raises(ValueError, match="multiple proposals"):
            action(tmp_path, "menu")
    assert {p.path for p in list_proposed_skills(tmp_path)} == {first, second}
    assert first.read_text() == "first" and second.read_text() == "second"


def test_unsafe_legacy_review_root_is_ignored_for_other_personas(tmp_path):
    from hahobot.agent.skill_proposals import publish_proposed_skill

    workspace = tmp_path / "workspace"
    external = tmp_path / "external-skills"
    external.mkdir()
    private = _seed_proposal(external, "foreign", "private")
    child = workspace / "personas/old"
    child.mkdir(parents=True)
    (child / "skills").symlink_to(external / "skills", target_is_directory=True)
    publish_proposed_skill(workspace, "menu", "root candidate")
    assert [p.name for p in list_proposed_skills(workspace)] == ["menu"]
    assert (approve_proposed_skill(workspace, "menu") / "SKILL.md").read_text() == "root candidate"
    with pytest.raises(ValueError, match="no proposed skill"):
        reject_proposed_skill(workspace, "foreign")
    assert private.read_text() == "private"
