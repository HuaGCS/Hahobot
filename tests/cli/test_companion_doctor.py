import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hahobot.cli.commands import app
from hahobot.config.schema import Config

runner = CliRunner()


def _strip_ansi(text: str) -> str:
    ansi_escape = re.compile(r"\x1b\[[0-9;]*m")
    return ansi_escape.sub("", text)


def _write_config(config_path: Path, workspace: Path, patch: dict | None = None) -> Path:
    config = Config()
    config.agents.defaults.workspace = str(workspace)
    payload = config.model_dump(by_alias=True)
    if patch:
        _deep_update(payload, patch)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return config_path


def _deep_update(target: dict, patch: dict) -> None:
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_update(target[key], value)
        else:
            target[key] = value


def _make_persona(workspace: Path, name: str = "Aria") -> Path:
    persona_dir = workspace / "personas" / name
    (persona_dir / ".hahobot").mkdir(parents=True, exist_ok=True)
    (persona_dir / "SOUL.md").write_text("You are Aria.", encoding="utf-8")
    return persona_dir


def test_companion_doctor_reports_missing_persona(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _make_persona(workspace, "Aria")
    config_path = _write_config(tmp_path / "config.json", workspace)

    result = runner.invoke(
        app, ["companion", "doctor", "--config", str(config_path), "--persona", "Missing"]
    )

    output = _strip_ansi(result.stdout)
    assert result.exit_code == 0
    assert "Overall: FAIL" in output
    assert "Requested persona not found: Missing." in output


def test_companion_doctor_reports_empty_heartbeat_file(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _make_persona(workspace)
    (workspace / "HEARTBEAT.md").write_text("", encoding="utf-8")
    config_path = _write_config(tmp_path / "config.json", workspace)

    result = runner.invoke(
        app, ["companion", "doctor", "--config", str(config_path), "--persona", "Aria"]
    )

    output = _strip_ansi(result.stdout)
    assert result.exit_code == 0
    assert "[WARN] heartbeat_file: HEARTBEAT.md is empty." in output


def test_companion_doctor_reports_voice_reply_disabled_as_warn(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _make_persona(workspace)
    config_path = _write_config(
        tmp_path / "config.json",
        workspace,
        patch={
            "channels": {
                "voiceReply": {
                    "enabled": False,
                }
            }
        },
    )

    result = runner.invoke(
        app, ["companion", "doctor", "--config", str(config_path), "--persona", "Aria", "--json"]
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    voice_check = next(check for check in payload["checks"] if check["id"] == "voice_reply")
    assert voice_check["status"] == "warn"


def test_companion_doctor_reports_reference_image_outside_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    persona_dir = _make_persona(workspace)
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"not-a-real-png")
    (persona_dir / ".hahobot" / "st_manifest.json").write_text(
        json.dumps({"reference_image": str(outside)}),
        encoding="utf-8",
    )
    config_path = _write_config(
        tmp_path / "config.json",
        workspace,
        patch={
            "tools": {
                "imageGen": {"enabled": True},
                "restrictToWorkspace": True,
            }
        },
    )

    result = runner.invoke(
        app, ["companion", "doctor", "--config", str(config_path), "--persona", "Aria", "--json"]
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    ref_check = next(check for check in payload["checks"] if check["id"] == "reference_images")
    assert ref_check["status"] == "fail"
    assert "outside the workspace" in ref_check["summary"]


def test_companion_doctor_reports_scene_shortcuts_ready(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    persona_dir = _make_persona(workspace)
    avatar = persona_dir / "avatar.png"
    avatar.write_bytes(b"png")
    (persona_dir / ".hahobot" / "st_manifest.json").write_text(
        json.dumps(
            {
                "reference_image": "avatar.png",
                "scene_prompts": {"comfort": "quiet sofa corner"},
            }
        ),
        encoding="utf-8",
    )
    config_path = _write_config(
        tmp_path / "config.json",
        workspace,
        patch={"tools": {"imageGen": {"enabled": True}}},
    )

    result = runner.invoke(
        app, ["companion", "doctor", "--config", str(config_path), "--persona", "Aria", "--json"]
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    scene_check = next(check for check in payload["checks"] if check["id"] == "scene_shortcuts")
    assert scene_check["status"] == "ok"
    assert "prompt overrides: comfort" in scene_check["detail"]


def test_companion_doctor_json_output_is_stable(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _make_persona(workspace)
    config_path = _write_config(tmp_path / "config.json", workspace)

    result = runner.invoke(
        app, ["companion", "doctor", "--config", str(config_path), "--persona", "Aria", "--json"]
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert set(payload) == {
        "config_path",
        "workspace",
        "requested_persona",
        "persona",
        "overall_status",
        "ok_count",
        "warn_count",
        "fail_count",
        "checks",
    }
    assert payload["persona"] == "Aria"
    assert isinstance(payload["checks"], list)


def test_companion_doctor_success_for_minimal_companion_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    persona_dir = _make_persona(workspace)
    avatar = persona_dir / "avatar.png"
    avatar.write_bytes(b"png")
    (persona_dir / ".hahobot" / "st_manifest.json").write_text(
        json.dumps({"reference_image": "avatar.png"}),
        encoding="utf-8",
    )
    (workspace / "HEARTBEAT.md").write_text("- [ ] check in after work", encoding="utf-8")
    config_path = _write_config(
        tmp_path / "config.json",
        workspace,
        patch={
            "channels": {
                "telegram": {"enabled": True, "token": "123:abc"},
                "voiceReply": {
                    "enabled": True,
                    "provider": "edge",
                    "channels": ["telegram"],
                },
            },
            "tools": {
                "imageGen": {"enabled": True},
            },
        },
    )

    result = runner.invoke(
        app, ["companion", "doctor", "--config", str(config_path), "--persona", "Aria", "--json"]
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["overall_status"] == "ok"
    assert payload["fail_count"] == 0
    assert payload["warn_count"] == 0


def test_companion_doctor_routes_use_persona_provider_and_effective_qq_format(tmp_path):
    from hahobot.cli.companion_doctor import run_companion_doctor

    workspace = tmp_path / "workspace"
    persona = _make_persona(workspace)
    (persona / "VOICE.json").write_text('{"provider":"edge"}')
    cfg = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(workspace)}},
            "gateway": {
                "admin": {"enabled": True, "authKey": "example"},
                "webui": {"enabled": True},
            },
            "channels": {
                "voiceReply": {
                    "enabled": True,
                    "provider": "openai",
                    "channels": ["qq", "webui", "telegram/main"],
                    "responseFormat": "silk",
                    "apiKey": "private-test-key",
                },
                "telegram": {
                    "enabled": True,
                    "instances": [
                        {"name": "main", "token": "test-token"},
                        {"name": "alt", "token": "other-token"},
                    ],
                },
                "qq": {"enabled": True},
            },
        }
    )
    checks = run_companion_doctor(cfg, persona="Aria").checks
    check = next(c for c in checks if c.id == "voice_provider")
    assert check.status == "warn"
    assert "edge voice replies configured for 1/3" in check.summary
    assert "telegram/main" in check.detail and "audio attachment" in check.detail
    assert "QQ requires SILK output" in check.detail and "no automatic voice reply" in check.detail
    assert "private-test-key" not in check.detail

    cfg.channels.voice_reply.channels = ["webui"]
    check = next(
        c for c in run_companion_doctor(cfg, persona="Aria").checks if c.id == "voice_provider"
    )
    assert check.status == "warn" and "0/1" in check.summary
    assert "speech-to-text key missing" in check.detail


def test_doctor_uses_named_personas_heartbeat_file(tmp_path):
    from hahobot.cli.companion_doctor import run_companion_doctor

    workspace = tmp_path / "workspace"
    persona = _make_persona(workspace)
    (workspace / "HEARTBEAT.md").write_text("")
    (persona / "HEARTBEAT.md").write_text("- [ ] say hello")
    cfg = Config()
    cfg.agents.defaults.workspace = str(workspace)
    check = next(
        c for c in run_companion_doctor(cfg, persona="Aria").checks if c.id == "heartbeat_file"
    )
    assert check.status == "ok" and check.detail == str(persona / "HEARTBEAT.md")


def test_doctor_reports_persona_tts_missing_settings_and_inactive_named_route(tmp_path):
    from hahobot.cli.companion_doctor import run_companion_doctor
    from hahobot.companion_capabilities import configured_capabilities

    persona = _make_persona(tmp_path)
    (persona / "VOICE.json").write_text('{"provider":"sovits"}')
    cfg = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path)}},
            "channels": {
                "telegram": {"enabled": True, "instances": [{"name": "main", "token": "fixture"}]},
                "voiceReply": {
                    "enabled": True,
                    "provider": "edge",
                    "channels": ["telegram", "qq/absent"],
                },
            },
        }
    )
    check = next(
        c for c in run_companion_doctor(cfg, persona="Aria").checks if c.id == "voice_provider"
    )
    assert check.status == "fail" and "sovits" in check.summary
    assert "sovitsReferWavPath" in check.fix and "sovitsPromptText" in check.fix
    assert "qq/absent (channel disabled or unknown)" in check.detail
    (persona / "VOICE.json").write_text(
        '{"provider":"sovits","refer_wav_path":"ref.wav","prompt_text":"hello"}'
    )
    rows = configured_capabilities(cfg, tmp_path, "Aria")
    assert not rows.missing_settings
    assert [(row.name, row.synthesizes) for row in rows.routes] == [
        ("telegram/main", True),
        ("qq/absent", False),
    ]


@pytest.mark.parametrize("pool_key", ["", "pool-speech-fixture"])
def test_voice_capabilities_use_same_provider_pool_fallback_as_runtime(tmp_path, pool_key):
    from hahobot.agent.voice_reply import VoiceReplyHandler
    from hahobot.bootstrap import make_provider
    from hahobot.companion_capabilities import configured_capabilities

    cfg = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "provider": "openai",
                    "model": "gpt-4o",
                    "providerPool": {"targets": ["ollama"]},
                }
            },
            "providers": {
                "ollama": {"apiKey": pool_key},
                "openai": {"apiKey": "" if pool_key else "default-speech-fixture"},
            },
            "channels": {
                "telegram": {"enabled": True, "token": "123:dummy"},
                "voiceReply": {"enabled": True, "channels": ["telegram"]},
            },
        }
    )
    voice = VoiceReplyHandler(
        workspace=tmp_path, channels_config=cfg.channels, provider=make_provider(cfg)
    )
    (route,) = configured_capabilities(cfg, tmp_path, None).routes
    assert route.synthesizes is bool(pool_key)
    assert route.synthesizes is voice.enabled_for_channel("telegram")


def test_doctor_distinguishes_enabled_transport_without_login_from_absent_route(tmp_path):
    from hahobot.cli.companion_doctor import run_companion_doctor

    _make_persona(tmp_path)
    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path)}},
            "channels": {
                "voiceReply": {
                    "enabled": True,
                    "channels": ["telegram", "qq", "qq/missing"],
                    "provider": "openai",
                    "apiKey": "private-speech-fixture",
                    "responseFormat": "silk",
                },
                "telegram": {
                    "enabled": True,
                    "instances": [
                        {"name": "ready", "token": "private-tg-fixture"},
                        {"name": "empty"},
                    ],
                },
                "qq": {"enabled": True, "appId": "some-id"},
            },
        }
    )
    report = run_companion_doctor(config, persona="Aria")
    check = next(item for item in report.checks if item.id == "voice_provider")
    assert check.status == "warn" and "1/4" in check.summary
    assert "qq (channel login credentials missing)" in check.detail
    assert "telegram/empty (channel login credentials missing)" in check.detail
    assert "qq/missing (channel disabled or unknown)" in check.detail
    assert "private-tg-fixture" not in check.detail and "private-speech-fixture" not in check.detail
