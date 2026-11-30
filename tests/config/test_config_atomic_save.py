"""Regression tests for crash-safe config writes."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from hahobot.config.loader import load_config, save_config
from hahobot.config.schema import Config
from hahobot.gateway.admin.base import _save_raw_config_data
from hahobot.gateway.admin.constants import _ADMIN_CONFIG_PATH_KEY


@pytest.fixture(params=["main", "admin", "onboard"])
def write_config(request, tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    if request.param == "main":
        return lambda: save_config(Config(), path)
    if request.param == "admin":
        app = web.Application()
        app[_ADMIN_CONFIG_PATH_KEY] = path
        req = make_mocked_request("POST", "/admin/config", app=app)
        return lambda: _save_raw_config_data(req, {"channels": {}})

    from hahobot.cli.commands.runtime import _onboard_plugins

    class SampleChannel:
        @staticmethod
        def default_config():
            return {"enabled": False, "label": "sample"}

    monkeypatch.setattr("hahobot.channels.registry.discover_all", lambda: {"sample": SampleChannel})
    return lambda: _onboard_plugins(path)


def test_save_config_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "config.json"

    save_config(Config(), path)

    assert load_config(path).agents.defaults.model
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="Windows does not expose POSIX file modes")
@pytest.mark.parametrize(("original", "expected"), [(0o644, 0o600), (0o440, 0o400)])
def test_config_writes_cap_existing_mode(tmp_path: Path, write_config, original, expected) -> None:
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(original)

    write_config()

    assert stat.S_IMODE(path.stat().st_mode) == expected


def test_config_writes_preserve_existing_file_when_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_config
) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"existing": true}', encoding="utf-8")
    before = path.read_text(encoding="utf-8")

    def fail_replace(self: Path, target: Path) -> Path:  # noqa: ARG001
        raise OSError("simulated crash before replace")

    monkeypatch.setattr(Path, "replace", fail_replace)

    with pytest.raises(OSError, match="simulated crash"):
        write_config()

    assert path.read_text(encoding="utf-8") == before
    assert json.loads(before) == {"existing": True}
    assert not list(tmp_path.glob(".config.json.*.tmp"))
