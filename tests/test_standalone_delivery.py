"""Standalone serve delivers tool-backed replies without a channel dispatcher."""

import json
from functools import partial
from unittest.mock import Mock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from typer.testing import CliRunner

from hahobot.api.server import AGENT_LOOP_KEY
from hahobot.bus.queue import MessageBus
from hahobot.cli.commands import app
from hahobot.config.loader import save_config
from hahobot.config.schema import Config
from hahobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest


class _DirectoryProvider(LLMProvider):
    def __init__(self):
        super().__init__()
        self.replies = 0

    def get_default_model(self):
        return "test-model"

    async def chat(self, messages, **kwargs):
        if messages[-1]["role"] == "tool":
            assert "workspace-probe.txt" in messages[-1]["content"]
            self.replies += 1
            return LLMResponse(content=f"found probe {self.replies}")
        return LLMResponse(
            content=None,
            tool_calls=[ToolCallRequest(f"list-{self.replies}", "list_dir", {"path": "."})],
        )


@pytest.fixture
def serve_app(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "workspace-probe.txt").touch()
    config_path = tmp_path / "config.json"
    config = Config()
    config.agents.defaults.workspace = str(workspace)
    config.agents.defaults.model = "test-model"
    config.api.timeout = config.a2a.timeout = 3
    config.a2a.enabled = True
    save_config(config, config_path)

    # Keep the real CLI assembly; TestServer supplies the listener.
    run_app = Mock()
    monkeypatch.setattr("aiohttp.web.run_app", run_app)
    monkeypatch.setattr("hahobot.config.loader._current_config_path", config_path)
    monkeypatch.setattr("loguru.logger.disable", lambda _: None)
    monkeypatch.setattr(
        "hahobot.cli.commands.runtime._make_provider", lambda _: _DirectoryProvider()
    )
    monkeypatch.setattr("hahobot.bus.queue.MessageBus", partial(MessageBus, outbound_maxsize=1))
    result = CliRunner().invoke(app, ["serve", "--config", str(config_path)])
    assert result.exit_code == 0, result.exception
    return run_app.call_args.args[0]


async def test_serve_tool_turns_finish_on_the_same_http_session_without_outbound_consumer(
    serve_app,
):
    loop = serve_app[AGENT_LOOP_KEY]
    async with TestClient(TestServer(serve_app)) as client:
        for turn in (1, 2):
            prompt = f"list the workspace (turn {turn})"
            response = await client.post(
                "/v1/chat/completions",
                json={"session_id": "repeat", "messages": [{"role": "user", "content": prompt}]},
            )
            assert response.status == 200
            body = await response.json()
            assert body["choices"][0]["message"]["content"] == f"found probe {turn}"
    assert loop.bus.outbound.empty()
    session = loop.sessions.get_or_create("api:repeat")
    assert [m["content"] for m in session.messages if m["role"] == "user"] == [
        "list the workspace (turn 1)",
        "list the workspace (turn 2)",
    ]


async def test_serve_a2a_delivers_tool_turns_via_json_and_sse(serve_app):
    rpc = {
        "jsonrpc": "2.0",
        "id": "list",
        "params": {
            "message": {"contextId": "repeat", "parts": [{"kind": "text", "text": "list files"}]}
        },
    }
    async with TestClient(TestServer(serve_app)) as client:
        response = await client.post("/a2a", json={**rpc, "method": "message/send"})
        task = (await response.json())["result"]
        assert task["status"]["state"] == "completed"
        assert task["artifacts"][0]["parts"][0]["text"] == "found probe 1"
        stream = await client.post("/a2a", json={**rpc, "method": "message/stream"})
        events = [
            json.loads(line[6:])["result"]
            for line in (await stream.text()).splitlines()
            if line.startswith("data: ")
        ]
    assert events[-1]["status"]["state"] == "completed"
    artifacts = [e for e in events if e["kind"] == "artifact-update"]
    assert artifacts[-1]["lastChunk"] is True
    assert "".join(e["artifact"]["parts"][0]["text"] for e in artifacts) == "found probe 2"
    assert serve_app[AGENT_LOOP_KEY].bus.outbound.empty()
