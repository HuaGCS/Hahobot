"""Tests for hahobot.agent.skills.SkillsLoader."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from hahobot.agent.context import ContextBuilder
from hahobot.agent.skills import SkillsLoader


def _write_skill(
    base: Path,
    name: str,
    *,
    metadata_json: dict | None = None,
    metadata_key: str = "hahobot",
    body: str = "# Skill\n",
) -> Path:
    """Create ``base / name / SKILL.md`` with optional hahobot metadata JSON."""
    skill_dir = base / name
    skill_dir.mkdir(parents=True)
    lines = ["---"]
    if metadata_json is not None:
        payload = json.dumps({metadata_key: metadata_json}, separators=(",", ":"))
        lines.append(f"metadata: {payload}")
    lines.extend(["---", "", body])
    path = skill_dir / "SKILL.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def test_list_skills_empty_when_skills_dir_missing(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    assert loader.list_skills(filter_unavailable=False) == []


def test_list_skills_empty_when_skills_dir_exists_but_empty(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    (workspace / "skills").mkdir(parents=True)
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    assert loader.list_skills(filter_unavailable=False) == []


def test_list_skills_workspace_entry_shape_and_source(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    skills_root = workspace / "skills"
    skills_root.mkdir(parents=True)
    skill_path = _write_skill(skills_root, "alpha", body="# Alpha")
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    entries = loader.list_skills(filter_unavailable=False)
    assert entries == [
        {"name": "alpha", "path": str(skill_path), "source": "workspace"},
    ]


def test_list_skills_skips_non_directories_and_missing_skill_md(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    skills_root = workspace / "skills"
    skills_root.mkdir(parents=True)
    (skills_root / "not_a_dir.txt").write_text("x", encoding="utf-8")
    (skills_root / "no_skill_md").mkdir()
    ok_path = _write_skill(skills_root, "ok", body="# Ok")
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    entries = loader.list_skills(filter_unavailable=False)
    names = {entry["name"] for entry in entries}
    assert names == {"ok"}
    assert entries[0]["path"] == str(ok_path)


def test_list_skills_workspace_shadows_builtin_same_name(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ws_skills = workspace / "skills"
    ws_skills.mkdir(parents=True)
    ws_path = _write_skill(ws_skills, "dup", body="# Workspace wins")

    builtin = tmp_path / "builtin"
    _write_skill(builtin, "dup", body="# Builtin")

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    entries = loader.list_skills(filter_unavailable=False)
    assert len(entries) == 1
    assert entries[0]["source"] == "workspace"
    assert entries[0]["path"] == str(ws_path)


def test_list_skills_merges_workspace_and_builtin(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ws_skills = workspace / "skills"
    ws_skills.mkdir(parents=True)
    ws_path = _write_skill(ws_skills, "ws_only", body="# W")
    builtin = tmp_path / "builtin"
    bi_path = _write_skill(builtin, "bi_only", body="# B")

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    entries = sorted(loader.list_skills(filter_unavailable=False), key=lambda item: item["name"])
    assert entries == [
        {"name": "bi_only", "path": str(bi_path), "source": "builtin"},
        {"name": "ws_only", "path": str(ws_path), "source": "workspace"},
    ]


def test_list_skills_builtin_omitted_when_dir_missing(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ws_skills = workspace / "skills"
    ws_skills.mkdir(parents=True)
    ws_path = _write_skill(ws_skills, "solo", body="# S")
    missing_builtin = tmp_path / "no_such_builtin"

    loader = SkillsLoader(workspace, builtin_skills_dir=missing_builtin)
    entries = loader.list_skills(filter_unavailable=False)
    assert entries == [{"name": "solo", "path": str(ws_path), "source": "workspace"}]


def test_list_skills_filter_unavailable_excludes_unmet_bin_requirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    skills_root = workspace / "skills"
    skills_root.mkdir(parents=True)
    _write_skill(
        skills_root,
        "needs_bin",
        metadata_json={"requires": {"bins": ["hahobot_test_fake_binary"]}},
    )
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    def fake_which(cmd: str) -> str | None:
        if cmd == "hahobot_test_fake_binary":
            return None
        return "/usr/bin/true"

    monkeypatch.setattr("hahobot.agent.skills.shutil.which", fake_which)

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    assert loader.list_skills(filter_unavailable=True) == []


def test_list_skills_filter_unavailable_includes_when_bin_requirement_met(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    skills_root = workspace / "skills"
    skills_root.mkdir(parents=True)
    skill_path = _write_skill(
        skills_root,
        "has_bin",
        metadata_json={"requires": {"bins": ["hahobot_test_fake_binary"]}},
    )
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    def fake_which(cmd: str) -> str | None:
        if cmd == "hahobot_test_fake_binary":
            return "/fake/hahobot_test_fake_binary"
        return None

    monkeypatch.setattr("hahobot.agent.skills.shutil.which", fake_which)

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    entries = loader.list_skills(filter_unavailable=True)
    assert entries == [
        {"name": "has_bin", "path": str(skill_path), "source": "workspace"},
    ]


def test_list_skills_filter_unavailable_false_keeps_unmet_requirements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    skills_root = workspace / "skills"
    skills_root.mkdir(parents=True)
    skill_path = _write_skill(
        skills_root,
        "blocked",
        metadata_json={"requires": {"bins": ["hahobot_test_fake_binary"]}},
    )
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    monkeypatch.setattr("hahobot.agent.skills.shutil.which", lambda _cmd: None)

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    entries = loader.list_skills(filter_unavailable=False)
    assert entries == [
        {"name": "blocked", "path": str(skill_path), "source": "workspace"},
    ]


def test_list_skills_filter_unavailable_excludes_unmet_env_requirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    skills_root = workspace / "skills"
    skills_root.mkdir(parents=True)
    _write_skill(
        skills_root,
        "needs_env",
        metadata_json={"requires": {"env": ["HAHOBOT_SKILLS_TEST_ENV_VAR"]}},
    )
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    monkeypatch.delenv("HAHOBOT_SKILLS_TEST_ENV_VAR", raising=False)

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    assert loader.list_skills(filter_unavailable=True) == []


def test_malformed_requirement_lists_are_safely_filtered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    skills_root = workspace / "skills"
    skills_root.mkdir(parents=True)
    skill_path = _write_skill(
        skills_root,
        "mixed_requirements",
        metadata_json={
            "requires": {
                "bins": None,
                "env": [None, 7, " ", "HAHOBOT_MISSING_SKILL_ENV"],
            }
        },
    )
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    monkeypatch.delenv("HAHOBOT_MISSING_SKILL_ENV", raising=False)

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)

    assert loader.list_skills(filter_unavailable=True) == []
    assert loader.list_skills(filter_unavailable=False) == [
        {"name": "mixed_requirements", "path": str(skill_path), "source": "workspace"}
    ]
    assert loader._get_missing_requirements(loader._get_skill_meta("mixed_requirements")) == (
        "ENV: HAHOBOT_MISSING_SKILL_ENV"
    )


def test_list_skills_openclaw_metadata_parsed_for_requirements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    skills_root = workspace / "skills"
    skills_root.mkdir(parents=True)
    skill_dir = skills_root / "openclaw_skill"
    skill_dir.mkdir(parents=True)
    skill_path = skill_dir / "SKILL.md"
    oc_payload = json.dumps(
        {"openclaw": {"requires": {"bins": ["hahobot_oc_bin"]}}}, separators=(",", ":")
    )
    skill_path.write_text(
        "\n".join(["---", f"metadata: {oc_payload}", "---", "", "# OC"]),
        encoding="utf-8",
    )
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    monkeypatch.setattr("hahobot.agent.skills.shutil.which", lambda _cmd: None)

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    assert loader.list_skills(filter_unavailable=True) == []

    monkeypatch.setattr(
        "hahobot.agent.skills.shutil.which",
        lambda cmd: "/x" if cmd == "hahobot_oc_bin" else None,
    )
    entries = loader.list_skills(filter_unavailable=True)
    assert entries == [
        {"name": "openclaw_skill", "path": str(skill_path), "source": "workspace"},
    ]


def test_list_skills_legacy_nanobot_metadata_parsed_for_requirements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    skills_root = workspace / "skills"
    skills_root.mkdir(parents=True)
    skill_path = _write_skill(
        skills_root,
        "legacy_meta",
        metadata_json={"requires": {"bins": ["hahobot_test_fake_binary"]}},
        metadata_key="nanobot",
    )
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    monkeypatch.setattr(
        "hahobot.agent.skills.shutil.which",
        lambda cmd: "/x" if cmd == "hahobot_test_fake_binary" else None,
    )

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    entries = loader.list_skills(filter_unavailable=True)
    assert entries == [
        {"name": "legacy_meta", "path": str(skill_path), "source": "workspace"},
    ]


def test_disabled_skills_excluded_from_list(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ws_skills = workspace / "skills"
    ws_skills.mkdir(parents=True)
    _write_skill(ws_skills, "alpha", body="# Alpha")
    beta_path = _write_skill(ws_skills, "beta", body="# Beta")
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin, disabled_skills={"alpha"})
    entries = loader.list_skills(filter_unavailable=False)
    assert len(entries) == 1
    assert entries[0]["name"] == "beta"
    assert entries[0]["path"] == str(beta_path)


def test_disabled_skills_excluded_from_build_skills_summary(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ws_skills = workspace / "skills"
    ws_skills.mkdir(parents=True)
    _write_skill(ws_skills, "alpha", body="# Alpha")
    _write_skill(ws_skills, "beta", body="# Beta")
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin, disabled_skills={"alpha"})
    summary = loader.build_skills_summary()

    assert "alpha" not in summary
    assert "beta" in summary


def test_disabled_skills_excluded_from_get_always_skills(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ws_skills = workspace / "skills"
    ws_skills.mkdir(parents=True)
    _write_skill(ws_skills, "alpha", metadata_json={"always": True}, body="# Alpha")
    _write_skill(ws_skills, "beta", metadata_json={"always": True}, body="# Beta")
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin, disabled_skills={"alpha"})
    always = loader.get_always_skills()

    assert "alpha" not in always
    assert "beta" in always


def test_system_prompt_reads_each_visible_skill_once_per_build(tmp_path: Path, monkeypatch):
    workspace = tmp_path / "ws"
    custom = workspace / "skills"
    builtin = tmp_path / "builtin"
    always = _write_skill(custom, "always", metadata_json={"always": True}, body="always body")
    optional = _write_skill(custom, "ranked", metadata_json={"triggers": ["deploy"]})
    active = _write_skill(builtin, "selected", body="first active body")
    _write_skill(builtin, "ranked", body="shadowed body")
    _write_skill(custom, "disabled", metadata_json={"always": True}, body="disabled body")
    builder = ContextBuilder(workspace)
    builder.skills = SkillsLoader(workspace, builtin, disabled_skills={"disabled"})
    reads: Counter[Path] = Counter()
    read_text = Path.read_text

    def count(path, *args, **kwargs):
        if path.name == "SKILL.md":
            reads[path] += 1
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", count)
    prompt = builder.build_system_prompt(
        skill_names=["selected", "always", "selected"], query="deploy"
    )
    assert reads == {always: 1, optional: 1, active: 1}
    assert prompt.index("always body") < prompt.index("first active body")
    assert prompt.count("### Skill: selected") == 1
    assert "<name>ranked</name>" in prompt
    assert "disabled body" not in prompt and "shadowed body" not in prompt

    active.write_text("next active body", encoding="utf-8")
    optional.unlink()
    reads.clear()
    prompt = builder.build_system_prompt(skill_names=["selected"], query="deploy")
    assert reads == {always: 1, builtin / "ranked/SKILL.md": 1, active: 1}
    assert "next active body" in prompt and "first active body" not in prompt
    assert str(builtin / "ranked/SKILL.md") in prompt


def test_build_skills_summary_prefers_query_matches_and_hides_superseded(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ws_skills = workspace / "skills"
    ws_skills.mkdir(parents=True)
    _write_skill(
        ws_skills,
        "status-fix-v1",
        metadata_json={
            "triggers": ["browser", "status", "page"],
            "tool_tags": ["grep", "read_file"],
        },
        body="# Status Fix V1",
    )
    _write_skill(
        ws_skills,
        "status-fix-v2",
        metadata_json={
            "triggers": ["browser", "status", "page", "regression"],
            "tool_tags": ["grep", "read_file", "exec"],
            "supersedes": ["status-fix-v1"],
            "success_count": 3,
        },
        body="# Status Fix V2",
    )
    _write_skill(
        ws_skills,
        "garden-notes",
        metadata_json={"triggers": ["plants", "watering"]},
        body="# Garden Notes",
    )
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    summary = loader.build_skills_summary(query="browser status page regression", limit=4)

    assert "status-fix-v2" in summary
    assert "browser, status, page, regression" in summary
    assert "grep, read_file, exec" in summary
    assert "status-fix-v1" not in summary
    assert "garden-notes" not in summary


def test_lint_skills_reports_missing_targets_and_overlap(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ws_skills = workspace / "skills"
    ws_skills.mkdir(parents=True)
    _write_skill(
        ws_skills,
        "status-alpha",
        metadata_json={
            "triggers": ["browser", "status"],
            "tool_tags": ["grep", "read_file"],
        },
        body="# Status Alpha",
    )
    _write_skill(
        ws_skills,
        "status-beta",
        metadata_json={
            "triggers": ["browser", "status"],
            "tool_tags": ["grep", "read_file"],
        },
        body="# Status Beta",
    )
    _write_skill(
        ws_skills,
        "cleanup-v2",
        metadata_json={"supersedes": ["cleanup-v1", "ghost-skill"]},
        body="# Cleanup V2",
    )
    _write_skill(ws_skills, "cleanup-v1", body="# Cleanup V1")
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    loader = SkillsLoader(workspace, builtin_skills_dir=builtin)
    report = loader.lint_skills()

    assert "cleanup-v1" in report["superseded"]
    assert {"name": "cleanup-v2", "targets": ["cleanup-v1"]} in report["superseded_by"]
    assert {"name": "cleanup-v2", "targets": ["ghost-skill"]} in report[
        "missing_supersedes_targets"
    ]
    assert any(
        item["left"] == "status-alpha" and item["right"] == "status-beta"
        for item in report["overlaps"]
    )


def test_record_skill_usage_seeds_metadata_for_manual_workspace_skill(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ws_skills = workspace / "skills"
    ws_skills.mkdir(parents=True)
    skill_file = ws_skills / "manual-fix" / "SKILL.md"
    skill_file.parent.mkdir()
    skill_file.write_text("# Manual Fix\n\nUse the manual fix flow.\n", encoding="utf-8")

    loader = SkillsLoader(workspace, builtin_skills_dir=tmp_path / "builtin")
    changed = loader.record_skill_usage("manual-fix", used_on="2026-04-20", success=True)

    assert changed is True
    content = skill_file.read_text(encoding="utf-8")
    assert content.startswith("---\nname: manual-fix\nmetadata: ")
    assert '"last_used":"2026-04-20"' in content
    assert '"success_count":1' in content
    assert "# Manual Fix" in content


def test_set_skill_supersedes_merges_targets_without_duplicates(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ws_skills = workspace / "skills"
    ws_skills.mkdir(parents=True)
    _write_skill(
        ws_skills,
        "cleanup-v2",
        metadata_json={"supersedes": ["cleanup-v1"]},
        body="# Cleanup V2",
    )
    _write_skill(ws_skills, "cleanup-v1", body="# Cleanup V1")
    _write_skill(ws_skills, "cleanup-v0", body="# Cleanup V0")

    loader = SkillsLoader(workspace, builtin_skills_dir=tmp_path / "builtin")
    changed, targets = loader.set_skill_supersedes("cleanup-v2", ["cleanup-v1", "cleanup-v0"]) or (
        None,
        [],
    )

    assert changed is True
    assert targets == ["cleanup-v1", "cleanup-v0"]
    assert loader._get_skill_meta("cleanup-v2")["supersedes"] == ["cleanup-v1", "cleanup-v0"]

    changed_again, same_targets = loader.set_skill_supersedes("cleanup-v2", ["cleanup-v0"]) or (
        None,
        [],
    )
    assert changed_again is False
    assert same_targets == ["cleanup-v1", "cleanup-v0"]


def test_remove_and_clear_skill_supersedes_update_metadata(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ws_skills = workspace / "skills"
    ws_skills.mkdir(parents=True)
    _write_skill(
        ws_skills,
        "cleanup-v2",
        metadata_json={"supersedes": ["cleanup-v1", "ghost-skill", "cleanup-v0"]},
        body="# Cleanup V2",
    )

    loader = SkillsLoader(workspace, builtin_skills_dir=tmp_path / "builtin")
    removed, targets = loader.remove_skill_supersedes(
        "cleanup-v2", ["ghost-skill", "cleanup-v0"]
    ) or (None, [])
    assert removed is True
    assert targets == ["cleanup-v1"]

    unchanged, same_targets = loader.remove_skill_supersedes("cleanup-v2", ["ghost-skill"]) or (
        None,
        [],
    )
    assert unchanged is False
    assert same_targets == ["cleanup-v1"]

    cleared, empty_targets = loader.clear_skill_supersedes("cleanup-v2") or (None, [])
    assert cleared is True
    assert empty_targets == []

    already_clear, still_empty = loader.clear_skill_supersedes("cleanup-v2") or (None, [])
    assert already_clear is False
    assert still_empty == []
