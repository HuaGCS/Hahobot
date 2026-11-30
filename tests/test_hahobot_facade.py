"""Tests for the Hahobot programmatic facade."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hahobot.hahobot import Hahobot, RunResult


def _write_config(tmp_path: Path, overrides: dict | None = None) -> Path:
    data = {
        "providers": {"openrouter": {"apiKey": "sk-test-key"}},
        "agents": {"defaults": {"model": "openai/gpt-4.1"}},
    }
    if overrides:
        data.update(overrides)
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(data))
    return config_path


def test_from_config_missing_file():
    with pytest.raises(FileNotFoundError):
        Hahobot.from_config("/nonexistent/config.json")


def test_from_config_creates_instance(tmp_path):
    config_path = _write_config(tmp_path)
    bot = Hahobot.from_config(config_path, workspace=tmp_path)
    assert bot._loop is not None
    assert bot._loop.workspace == tmp_path


def test_from_config_default_path():
    from hahobot.config.schema import Config

    with (
        patch("hahobot.config.loader.load_config") as mock_load,
        patch("hahobot.hahobot._make_provider") as mock_prov,
    ):
        mock_load.return_value = Config()
        mock_prov.return_value = MagicMock()
        mock_prov.return_value.get_default_model.return_value = "test"
        mock_prov.return_value.generation.max_tokens = 4096
        Hahobot.from_config()
        mock_load.assert_called_once_with(None)


@pytest.mark.asyncio
async def test_run_returns_result(tmp_path):
    config_path = _write_config(tmp_path)
    bot = Hahobot.from_config(config_path, workspace=tmp_path)

    from hahobot.bus.events import OutboundMessage

    mock_response = OutboundMessage(channel="cli", chat_id="direct", content="Hello back!")
    bot._loop.process_direct = AsyncMock(return_value=mock_response)

    result = await bot.run("hi")

    assert isinstance(result, RunResult)
    assert result.content == "Hello back!"
    bot._loop.process_direct.assert_awaited_once_with("hi", session_key="sdk:default")


@pytest.mark.asyncio
async def test_async_context_closes_background_services(tmp_path):
    config_path = _write_config(tmp_path)
    bot = Hahobot.from_config(config_path, workspace=tmp_path)
    bot._loop.close_mcp = AsyncMock()

    async with bot as active:
        assert active is bot

    bot._loop.close_mcp.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_run_with_hooks(tmp_path):
    from hahobot.agent.hook import AgentHook, AgentHookContext
    from hahobot.bus.events import OutboundMessage

    config_path = _write_config(tmp_path)
    bot = Hahobot.from_config(config_path, workspace=tmp_path)

    class TestHook(AgentHook):
        async def before_iteration(self, context: AgentHookContext) -> None:
            pass

    mock_response = OutboundMessage(channel="cli", chat_id="direct", content="done")
    bot._loop.process_direct = AsyncMock(return_value=mock_response)

    result = await bot.run("hi", hooks=[TestHook()])

    assert result.content == "done"
    assert bot._loop._extra_hooks == []


@pytest.mark.asyncio
async def test_run_hooks_restored_on_error(tmp_path):
    config_path = _write_config(tmp_path)
    bot = Hahobot.from_config(config_path, workspace=tmp_path)

    from hahobot.agent.hook import AgentHook

    bot._loop.process_direct = AsyncMock(side_effect=RuntimeError("boom"))
    original_hooks = bot._loop._extra_hooks

    with pytest.raises(RuntimeError):
        await bot.run("hi", hooks=[AgentHook()])

    assert bot._loop._extra_hooks is original_hooks


@pytest.mark.asyncio
async def test_run_none_response(tmp_path):
    config_path = _write_config(tmp_path)
    bot = Hahobot.from_config(config_path, workspace=tmp_path)
    bot._loop.process_direct = AsyncMock(return_value=None)

    result = await bot.run("hi")
    assert result.content == ""


def test_workspace_override(tmp_path):
    config_path = _write_config(tmp_path)
    custom_ws = tmp_path / "custom_workspace"
    custom_ws.mkdir()

    bot = Hahobot.from_config(config_path, workspace=custom_ws)
    assert bot._loop.workspace == custom_ws


def test_sdk_make_provider_uses_github_copilot_backend():
    from hahobot.config.schema import Config
    from hahobot.hahobot import _make_provider

    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "provider": "github-copilot",
                    "model": "github-copilot/gpt-4.1",
                }
            }
        }
    )

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI"):
        provider = _make_provider(config)

    assert provider.__class__.__name__ == "GitHubCopilotProvider"


@pytest.mark.asyncio
async def test_run_custom_session_key(tmp_path):
    from hahobot.bus.events import OutboundMessage

    config_path = _write_config(tmp_path)
    bot = Hahobot.from_config(config_path, workspace=tmp_path)

    mock_response = OutboundMessage(channel="cli", chat_id="direct", content="ok")
    bot._loop.process_direct = AsyncMock(return_value=mock_response)

    await bot.run("hi", session_key="user-alice")
    bot._loop.process_direct.assert_awaited_once_with("hi", session_key="user-alice")


def test_import_from_top_level():
    import hahobot
    import nanobot

    assert hahobot.ExternalHookBridge is nanobot.ExternalHookBridge
    assert hahobot.Hahobot is Hahobot
    assert hahobot.RunResult is RunResult


def test_sdk_configures_the_shared_runtime(tmp_path):
    config = _write_config(
        tmp_path,
        {
            "agents": {
                "defaults": {
                    "model": "openai/gpt-4.1",
                    "subagent": {"models": {"research": "test-model"}},
                    "contextBlockLimit": 17,
                    "maxToolResultChars": 321,
                    "providerRetryMode": "persistent",
                }
            },
            "tools": {"web": {"enable": False}},
        },
    )
    loop = Hahobot.from_config(config, workspace=tmp_path)._loop
    assert loop.subagent_config.models == {"research": "test-model"}
    assert loop.context_block_limit == 17
    assert loop.max_tool_result_chars == 321
    assert loop.provider_retry_mode == "persistent"
    assert not loop.web_enabled


def test_sdk_missing_credential_names_its_target(tmp_path):
    config = _write_config(
        tmp_path,
        {
            "providers": {},
            "agents": {"defaults": {"provider": "openai", "model": "gpt-4.1"}},
        },
    )
    with pytest.raises(ValueError, match="No API key configured for 'openai'"):
        Hahobot.from_config(config, workspace=tmp_path)


async def test_run_returns_only_this_turn_and_actual_tool_messages(tmp_path):
    from hahobot.providers.base import LLMResponse, ToolCallRequest

    (tmp_path / "note.txt").write_text("read from disk")
    async with Hahobot.from_config(_write_config(tmp_path), workspace=tmp_path) as bot:
        bot._loop.provider.chat_with_retry = AsyncMock(
            side_effect=[
                LLMResponse(content="First reply"),
                LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCallRequest(
                            id="call_1",
                            name="read_file",
                            arguments={"path": str(tmp_path / "note.txt")},
                        )
                    ],
                ),
                LLMResponse(content="Second reply"),
            ]
        )
        await bot.run("First input")
        result = await bot.run("Read the note")
    assert result.content == "Second reply"
    assert result.tools_used == ["read_file"]
    assert [m["role"] for m in result.messages] == ["user", "assistant", "tool", "assistant"]
    assert result.messages[0]["content"] == "Read the note"
    assert result.messages[1]["tool_calls"][0]["function"]["name"] == "read_file"
    assert "read from disk" in result.messages[2]["content"]
    assert result.messages[3]["content"] == result.content


async def test_message_tool_delivery_keeps_sdk_turn_details(tmp_path):
    from hahobot.providers.base import LLMResponse, ToolCallRequest

    async with Hahobot.from_config(_write_config(tmp_path), workspace=tmp_path) as bot:
        sent = AsyncMock()
        bot._loop.tools.get("message").set_send_callback(sent)
        bot._loop.provider.chat_with_retry = AsyncMock(
            side_effect=[
                LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCallRequest(id="notify", name="message", arguments={"content": "once"})
                    ],
                ),
                LLMResponse(content="done"),
            ]
        )
        result = await bot.run("Send the notice")
    sent.assert_awaited_once()
    assert result.content == ""
    assert result.tools_used == ["message"]
    assert [m["role"] for m in result.messages] == ["user", "assistant", "tool", "assistant"]
