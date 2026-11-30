import asyncio
import os
import sys
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from hahobot import bootstrap
from hahobot.bus.events import InboundMessage
from hahobot.cli.commands import agent_repl, app
from hahobot.providers.base import GenerationSettings
from hahobot.utils.restart import (
    RESTART_NOTIFY_CHANNEL_ENV,
    RESTART_NOTIFY_CHAT_ID_ENV,
    RESTART_STARTED_AT_ENV,
)


@pytest.mark.parametrize("interactive", [False, True])
def test_only_interactive_agent_owns_restart(tmp_path, monkeypatch, interactive):
    events = []
    loops = []
    args = ["agent", "--config", str(tmp_path / "config.json")]
    if not interactive:
        args.extend(["-m", "/restart"])
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("hahobot.config.loader._current_config_path", None)
    for name in (RESTART_NOTIFY_CHANNEL_ENV, RESTART_NOTIFY_CHAT_ID_ENV, RESTART_STARTED_AT_ENV):
        # CLI startup consumes these; restore the actual environment after the fake exec.
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(sys, "argv", ["hahobot", *args])
    monkeypatch.setattr(agent_repl.signal, "signal", lambda *_: None)
    monkeypatch.setattr(agent_repl, "_init_prompt_session", lambda: None)

    provider = MagicMock()
    provider.get_default_model.return_value = "test"
    provider.generation = GenerationSettings()
    monkeypatch.setattr(agent_repl.runtime, "_make_provider", lambda _: provider)
    original = bootstrap.build_agent_loop

    def assemble(*args, **kwargs):
        loop = original(*args, **kwargs)
        loops.append(loop)
        close = loop.close_mcp

        async def record_close():
            await close()
            events.append("closed")

        loop.close_mcp = record_close
        return loop

    monkeypatch.setattr(bootstrap, "build_agent_loop", assemble)
    monkeypatch.setattr(
        agent_repl.interactive, "_print_agent_response", lambda text, **_: events.append(text)
    )
    inputs = iter(["/restart"])

    async def input_text(**_):
        if command := next(inputs, None):
            return command
        # A duplicate request cannot replace the first session's completion notice.
        await loops[0].restart_handler(InboundMessage("cli", "other", "other-chat", "/restart"))
        assert RESTART_NOTIFY_CHAT_ID_ENV not in os.environ
        await asyncio.wait_for(asyncio.Event().wait(), 5)
        raise AssertionError("the interactive host did not interrupt its pending prompt")

    monkeypatch.setattr(agent_repl, "_read_interactive_input_async", input_text)

    def execv(binary, argv):
        assert binary == sys.executable
        assert argv == [binary, "-m", "hahobot", *args]
        assert os.environ[RESTART_NOTIFY_CHANNEL_ENV] == "cli"
        assert os.environ[RESTART_NOTIFY_CHAT_ID_ENV] == "direct"
        assert float(os.environ[RESTART_STARTED_AT_ENV]) > 0
        events.append("exec")

    monkeypatch.setattr(os, "execv", execv)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.exception
    if interactive:
        assert events == ["Restarting...", "closed", "exec"]
    else:
        assert loops[0].restart_handler is None
        assert "host" in events[0]
        assert events[1:] == ["closed"]
        assert RESTART_STARTED_AT_ENV not in os.environ
