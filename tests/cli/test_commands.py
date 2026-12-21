import asyncio
import json
import re
import shutil
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from hahobot.bus.events import OutboundMessage
from hahobot.cli.commands import _make_provider, app
from hahobot.config.loader import load_config
from hahobot.config.schema import Config
from hahobot.cron.types import CronJob, CronPayload
from hahobot.providers.openai_codex_provider import _strip_model_prefix
from hahobot.providers.pool_provider import ProviderPoolProvider
from hahobot.providers.registry import find_by_name


def _strip_ansi(text: str) -> str:
    """Remove ANSI escape codes from CLI output before assertions."""
    ansi_escape = re.compile(r"\x1b\[[0-9;]*m")
    return ansi_escape.sub("", text)


runner = CliRunner()


def test_config_accepts_archive_sqlite_backend() -> None:
    config = Config.model_validate({"memory": {"archive": {"indexBackend": "sqlite"}}})

    assert config.memory.archive.index_backend == "sqlite"


def test_memory_index_rebuild_command(tmp_path):
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config_path.write_text(
        json.dumps({"agents": {"defaults": {"workspace": str(workspace)}}}),
        encoding="utf-8",
    )

    from hahobot.agent.history_archive import HistoryArchiveStore

    store = HistoryArchiveStore(workspace)
    store.write_archive(
        session_key="cli:direct",
        messages=[
            {
                "role": "user",
                "content": "Remember providerPool",
                "timestamp": "2026-03-30T12:00:00",
            }
        ],
        history_entry="[2026-03-30 12:00] providerPool note.",
        source="token_consolidation",
    )

    result = runner.invoke(
        app,
        ["memory", "index", "rebuild", "--config", str(config_path), "--json"],
    )

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["workspace"] == str(workspace)
    assert payload["persona"] == "default"
    assert payload["count"] == 1
    assert (workspace / "memory" / "archive" / "index.sqlite").exists()


class _StopGatewayError(RuntimeError):
    pass


@pytest.fixture
def mock_paths():
    """Mock config/workspace paths for test isolation."""
    with (
        patch("hahobot.config.loader.get_config_path") as mock_cp,
        patch("hahobot.config.loader.find_compatible_config_source", return_value=None),
        patch("hahobot.config.loader.save_config") as mock_sc,
        patch("hahobot.config.loader.load_config") as mock_lc,
        patch("hahobot.cli.commands.runtime.get_workspace_path") as mock_ws,
    ):
        base_dir = Path("./test_onboard_data").resolve()
        if base_dir.exists():
            shutil.rmtree(base_dir)
        base_dir.mkdir()

        config_file = base_dir / "config.json"
        workspace_dir = base_dir / "workspace"

        mock_cp.return_value = config_file
        mock_ws.return_value = workspace_dir
        mock_lc.side_effect = lambda _config_path=None: Config().bind_config_path(
            _config_path or config_file
        )

        def _save_config(config: Config, config_path: Path | None = None):
            target = config_path or config_file
            config.bind_config_path(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(config.model_dump(by_alias=True)), encoding="utf-8")

        mock_sc.side_effect = _save_config

        yield config_file, workspace_dir, mock_ws

        if base_dir.exists():
            shutil.rmtree(base_dir)


def test_onboard_fresh_install(mock_paths):
    """No existing config — should create from scratch."""
    config_file, workspace_dir, mock_ws = mock_paths

    result = runner.invoke(app, ["onboard"])

    assert result.exit_code == 0
    assert "Created config" in result.stdout
    assert "Created workspace" in result.stdout
    assert "hahobot is ready" in result.stdout
    assert config_file.exists()
    assert (workspace_dir / "AGENTS.md").exists()
    assert (workspace_dir / "memory" / "MEMORY.md").exists()
    expected_workspace = workspace_dir
    assert mock_ws.call_args.args == (expected_workspace,)


def test_onboard_existing_config_refresh(mock_paths):
    """Config exists, user declines overwrite — should refresh (load-merge-save)."""
    config_file, workspace_dir, _ = mock_paths
    config_file.write_text('{"existing": true}')

    result = runner.invoke(app, ["onboard"], input="n\n")

    assert result.exit_code == 0
    assert "Config already exists" in result.stdout
    assert config_file.exists()
    assert workspace_dir.exists()
    assert (workspace_dir / "AGENTS.md").exists()


def test_onboard_existing_config_overwrite(mock_paths):
    """Config exists, user confirms overwrite — should reset to defaults."""
    config_file, workspace_dir, _ = mock_paths
    config_file.write_text('{"existing": true}')

    result = runner.invoke(app, ["onboard"], input="y\n")

    assert result.exit_code == 0
    assert "Config already exists" in result.stdout
    assert "Config reset to defaults" in result.stdout
    assert workspace_dir.exists()


def test_onboard_existing_workspace_safe_create(mock_paths):
    """Workspace exists — should not recreate, but still add missing templates."""
    config_file, workspace_dir, _ = mock_paths
    workspace_dir.mkdir(parents=True)
    config_file.write_text("{}")

    result = runner.invoke(app, ["onboard"], input="n\n")

    assert result.exit_code == 0
    assert "Created workspace" not in result.stdout
    assert "Created AGENTS.md" in result.stdout
    assert (workspace_dir / "AGENTS.md").exists()


def test_onboard_help_shows_workspace_and_config_options():
    result = runner.invoke(app, ["onboard", "--help"])

    assert result.exit_code == 0
    stripped_output = _strip_ansi(result.stdout)
    assert "--workspace" in stripped_output
    assert "-w" in stripped_output
    assert "--config" in stripped_output
    assert "-c" in stripped_output
    assert "--wizard" in stripped_output
    assert "--dir" not in stripped_output


def test_onboard_interactive_discard_does_not_save_or_create_workspace(mock_paths, monkeypatch):
    config_file, workspace_dir, _ = mock_paths

    from hahobot.cli.onboard import OnboardResult

    monkeypatch.setattr(
        "hahobot.cli.onboard.run_onboard",
        lambda initial_config: OnboardResult(config=initial_config, should_save=False),
    )

    result = runner.invoke(app, ["onboard", "--wizard"])

    assert result.exit_code == 0
    assert "No changes were saved" in result.stdout
    assert not config_file.exists()
    assert not workspace_dir.exists()


def test_onboard_uses_explicit_config_and_workspace_paths(tmp_path, monkeypatch):
    config_path = tmp_path / "instance" / "config.json"
    workspace_path = tmp_path / "workspace"

    monkeypatch.setattr("hahobot.channels.registry.discover_all", dict)

    result = runner.invoke(
        app,
        ["onboard", "--config", str(config_path), "--workspace", str(workspace_path)],
    )

    assert result.exit_code == 0
    saved = Config.model_validate(json.loads(config_path.read_text(encoding="utf-8")))
    assert saved.workspace_path == workspace_path
    assert (workspace_path / "AGENTS.md").exists()
    stripped_output = _strip_ansi(result.stdout)
    compact_output = stripped_output.replace("\n", "")
    resolved_config = str(config_path.resolve())
    assert resolved_config in compact_output
    assert f"--config {resolved_config}" in compact_output


def test_onboard_explicit_config_uses_matching_default_workspace_when_not_overridden(
    tmp_path, monkeypatch
):
    config_path = tmp_path / "instance" / "config.json"
    expected_workspace = config_path.parent / "workspace"

    monkeypatch.setattr("hahobot.channels.registry.discover_all", dict)

    result = runner.invoke(app, ["onboard", "--config", str(config_path)])

    assert result.exit_code == 0
    saved = load_config(config_path)
    assert saved.agents.defaults.workspace == ""
    assert saved.workspace_path == expected_workspace
    assert (expected_workspace / "AGENTS.md").exists()


def test_onboard_wizard_preserves_explicit_config_in_next_steps(tmp_path, monkeypatch):
    config_path = tmp_path / "instance" / "config.json"
    workspace_path = tmp_path / "workspace"

    from hahobot.cli.onboard import OnboardResult

    monkeypatch.setattr(
        "hahobot.cli.onboard.run_onboard",
        lambda initial_config: OnboardResult(config=initial_config, should_save=True),
    )
    monkeypatch.setattr("hahobot.channels.registry.discover_all", dict)

    result = runner.invoke(
        app,
        ["onboard", "--wizard", "--config", str(config_path), "--workspace", str(workspace_path)],
    )

    assert result.exit_code == 0
    stripped_output = _strip_ansi(result.stdout)
    compact_output = stripped_output.replace("\n", "")
    resolved_config = str(config_path.resolve())
    assert f'hahobot agent -m "Hello!" --config {resolved_config}' in compact_output
    assert f"hahobot gateway --config {resolved_config}" in compact_output


def test_config_matches_github_copilot_codex_with_hyphen_prefix():
    config = Config()
    config.agents.defaults.model = "github-copilot/gpt-5.3-codex"

    assert config.get_provider_name() == "github_copilot"


def test_config_matches_openai_codex_with_hyphen_prefix():
    config = Config()
    config.agents.defaults.model = "openai-codex/gpt-5.1-codex"

    assert config.get_provider_name() == "openai_codex"


def test_config_dump_excludes_oauth_provider_blocks():
    config = Config()

    providers = config.model_dump(by_alias=True)["providers"]

    assert "openaiCodex" not in providers
    assert "githubCopilot" not in providers


def test_config_matches_explicit_ollama_prefix_without_api_key():
    config = Config()
    config.agents.defaults.model = "ollama/llama3.2"

    assert config.get_provider_name() == "ollama"
    assert config.get_api_base() == "http://localhost:11434/v1"


def test_config_explicit_ollama_provider_uses_default_localhost_api_base():
    config = Config()
    config.agents.defaults.provider = "ollama"
    config.agents.defaults.model = "llama3.2"

    assert config.get_provider_name() == "ollama"
    assert config.get_api_base() == "http://localhost:11434/v1"


def test_config_accepts_camel_case_explicit_provider_name_for_coding_plan():
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "provider": "volcengineCodingPlan",
                    "model": "doubao-1-5-pro",
                }
            },
            "providers": {
                "volcengineCodingPlan": {
                    "apiKey": "test-key",
                }
            },
        }
    )

    assert config.get_provider_name() == "volcengine_coding_plan"
    assert config.get_api_base() == "https://ark.cn-beijing.volces.com/api/coding/v3"


def test_find_by_name_accepts_camel_case_and_hyphen_aliases():
    assert find_by_name("volcengineCodingPlan") is not None
    assert find_by_name("volcengineCodingPlan").name == "volcengine_coding_plan"
    assert find_by_name("github-copilot") is not None
    assert find_by_name("github-copilot").name == "github_copilot"


def test_config_auto_detects_ollama_from_local_api_base():
    config = Config.model_validate(
        {
            "agents": {"defaults": {"provider": "auto", "model": "llama3.2"}},
            "providers": {"ollama": {"apiBase": "http://localhost:11434/v1"}},
        }
    )

    assert config.get_provider_name() == "ollama"
    assert config.get_api_base() == "http://localhost:11434/v1"


def test_config_prefers_ollama_over_vllm_when_both_local_providers_configured():
    config = Config.model_validate(
        {
            "agents": {"defaults": {"provider": "auto", "model": "llama3.2"}},
            "providers": {
                "vllm": {"apiBase": "http://localhost:8000"},
                "ollama": {"apiBase": "http://localhost:11434/v1"},
            },
        }
    )

    assert config.get_provider_name() == "ollama"
    assert config.get_api_base() == "http://localhost:11434/v1"


def test_config_falls_back_to_vllm_when_ollama_not_configured():
    config = Config.model_validate(
        {
            "agents": {"defaults": {"provider": "auto", "model": "llama3.2"}},
            "providers": {
                "vllm": {"apiBase": "http://localhost:8000"},
            },
        }
    )

    assert config.get_provider_name() == "vllm"
    assert config.get_api_base() == "http://localhost:8000"


def test_config_accepts_provider_pool_list_shorthand_and_normalizes_names():
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": "gpt-4o-mini",
                    "providerPool": [
                        "github-copilot",
                        {
                            "provider": "volcengineCodingPlan",
                            "model": "doubao-1-5-pro",
                        },
                    ],
                }
            }
        }
    )

    assert config.agents.defaults.provider_pool is not None
    assert config.agents.defaults.provider_pool.strategy == "failover"
    assert config.agents.defaults.provider_pool.targets[0].provider == "github_copilot"
    assert config.agents.defaults.provider_pool.targets[1].provider == "volcengine_coding_plan"
    assert config.agents.defaults.provider_pool.targets[1].model == "doubao-1-5-pro"


def test_config_accepts_provider_pool_round_robin_alias():
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": "gpt-4o-mini",
                    "providerPool": {
                        "strategy": "round-robin",
                        "targets": ["custom", "ollama"],
                    },
                }
            }
        }
    )

    assert config.agents.defaults.provider_pool is not None
    assert config.agents.defaults.provider_pool.strategy == "round_robin"


def test_openai_compat_provider_passes_model_through():
    from hahobot.providers.openai_compat_provider import OpenAICompatProvider

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI"):
        provider = OpenAICompatProvider(default_model="github-copilot/gpt-5.3-codex")

    assert provider.get_default_model() == "github-copilot/gpt-5.3-codex"


def test_make_provider_uses_github_copilot_backend():
    from hahobot.cli.commands import _make_provider
    from hahobot.config.schema import Config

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


def test_github_copilot_provider_strips_prefixed_model_name():
    from hahobot.providers.github_copilot_provider import GitHubCopilotProvider

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI"):
        provider = GitHubCopilotProvider(default_model="github-copilot/gpt-5.1")

    kwargs = provider._build_kwargs(
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        model="github-copilot/gpt-5.1",
        max_tokens=16,
        temperature=0.1,
        reasoning_effort=None,
        tool_choice=None,
    )

    assert kwargs["model"] == "gpt-5.1"


@pytest.mark.asyncio
async def test_github_copilot_provider_refreshes_client_api_key_before_chat():
    from hahobot.providers.github_copilot_provider import GitHubCopilotProvider

    mock_client = MagicMock()
    mock_client.api_key = "no-key"
    mock_client.chat.completions.create = AsyncMock(
        return_value={
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
    )

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI", return_value=mock_client):
        provider = GitHubCopilotProvider(default_model="github-copilot/gpt-4o")

    provider._get_copilot_access_token = AsyncMock(return_value="copilot-access-token")

    response = await provider.chat(
        messages=[{"role": "user", "content": "hi"}],
        model="github-copilot/gpt-4o",
        max_tokens=16,
        temperature=0.1,
    )

    assert response.content == "ok"
    assert provider._client.api_key == "copilot-access-token"
    provider._get_copilot_access_token.assert_awaited_once()
    mock_client.chat.completions.create.assert_awaited_once()


def test_openai_codex_strip_prefix_supports_hyphen_and_underscore():
    assert _strip_model_prefix("openai-codex/gpt-5.1-codex") == "gpt-5.1-codex"
    assert _strip_model_prefix("openai_codex/gpt-5.1-codex") == "gpt-5.1-codex"


def test_make_provider_passes_extra_headers_to_custom_provider():
    config = Config.model_validate(
        {
            "agents": {"defaults": {"provider": "custom", "model": "gpt-4o-mini"}},
            "providers": {
                "custom": {
                    "apiKey": "test-key",
                    "apiBase": "https://example.com/v1",
                    "extraHeaders": {
                        "APP-Code": "demo-app",
                        "x-session-affinity": "sticky-session",
                    },
                }
            },
        }
    )

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_async_openai:
        _make_provider(config)

    kwargs = mock_async_openai.call_args.kwargs
    assert kwargs["api_key"] == "test-key"
    assert kwargs["base_url"] == "https://example.com/v1"
    assert kwargs["default_headers"]["APP-Code"] == "demo-app"
    assert kwargs["default_headers"]["x-session-affinity"] == "sticky-session"


def test_make_provider_builds_provider_pool():
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": "gpt-4o-mini",
                    "providerPool": {
                        "strategy": "roundRobin",
                        "targets": [
                            {
                                "provider": "custom",
                                "model": "gpt-4o-mini",
                            },
                            {
                                "provider": "ollama",
                                "model": "llama3.2",
                            },
                        ],
                    },
                }
            },
            "providers": {
                "custom": {
                    "apiBase": "https://example.com/v1",
                },
                "ollama": {
                    "apiBase": "http://localhost:11434/v1",
                },
            },
        }
    )

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI"):
        provider = _make_provider(config)

    assert isinstance(provider, ProviderPoolProvider)
    assert provider.strategy == "round_robin"
    assert [entry.name for entry in provider.entries] == ["custom", "ollama"]
    assert [entry.model for entry in provider.entries] == ["gpt-4o-mini", "llama3.2"]


@pytest.fixture
def mock_agent_runtime(tmp_path):
    """Mock agent command dependencies for focused CLI tests."""
    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "default-workspace")

    with (
        patch("hahobot.config.loader.load_config", return_value=config) as mock_load_config,
        patch("hahobot.config.loader.resolve_config_env_vars", side_effect=lambda c: c),
        patch("hahobot.cli.commands.runtime.sync_workspace_templates") as mock_sync_templates,
        patch("hahobot.cli.commands.runtime._make_provider", return_value=object()),
        patch("hahobot.cli.commands.interactive._print_agent_response") as mock_print_response,
        patch("hahobot.bus.queue.MessageBus"),
        patch("hahobot.cron.service.CronService"),
        patch("hahobot.agent.loop.AgentLoop") as mock_agent_loop_cls,
    ):
        agent_loop = MagicMock()
        agent_loop.channels_config = None
        agent_loop.process_direct = AsyncMock(
            return_value=OutboundMessage(channel="cli", chat_id="direct", content="mock-response"),
        )
        agent_loop.close_mcp = AsyncMock(return_value=None)
        mock_agent_loop_cls.return_value = agent_loop

        yield {
            "config": config,
            "load_config": mock_load_config,
            "sync_templates": mock_sync_templates,
            "agent_loop_cls": mock_agent_loop_cls,
            "agent_loop": agent_loop,
            "print_response": mock_print_response,
        }


def test_agent_help_shows_workspace_and_config_options(monkeypatch):
    # Force a wide terminal so typer's rich-rendered options panel does not
    # truncate option names. Without this, newer typer/rich versions on CI
    # squeeze the panel and drop "--workspace" from the output entirely.
    monkeypatch.setenv("COLUMNS", "200")
    result = runner.invoke(app, ["agent", "--help"])

    assert result.exit_code == 0
    stripped = _strip_ansi(result.stdout)
    assert "--workspace" in stripped
    assert "-w" in stripped
    assert "--config" in stripped
    assert "-c" in stripped
    assert "--continue" in stripped
    assert "--pick-session" in stripped
    assert "--multiline" in stripped


def test_agent_uses_default_config_when_no_workspace_or_config_flags(mock_agent_runtime):
    result = runner.invoke(app, ["agent", "-m", "hello"])

    assert result.exit_code == 0
    assert mock_agent_runtime["load_config"].call_args.args == (None,)
    assert mock_agent_runtime["sync_templates"].call_args.args == (
        mock_agent_runtime["config"].workspace_path,
    )
    assert mock_agent_runtime["agent_loop_cls"].call_args.kwargs["workspace"] == (
        mock_agent_runtime["config"].workspace_path
    )
    mock_agent_runtime["agent_loop"].process_direct.assert_awaited_once()
    mock_agent_runtime["print_response"].assert_called_once_with(
        "mock-response",
        render_markdown=True,
        metadata={},
    )


@pytest.mark.parametrize("command", ["/stop", "send a notice"])
def test_one_shot_cli_returns_replies_without_channel_delivery(tmp_path, monkeypatch, command):
    from hahobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest

    tool_results = []

    class LocalProvider(LLMProvider):
        def get_default_model(self):
            return "cli-test"

        async def chat(self, messages, **kwargs):
            assert command != "/stop"
            if messages[-1]["role"] == "tool":
                tool_results.append(messages[-1]["content"])
                return LLMResponse(content="Here is the final reply.")
            return LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest("notify", "message", {"content": "notice"})],
            )

    monkeypatch.setenv("HOME", str(tmp_path))
    config_path = _write_instance_config(tmp_path)
    monkeypatch.setattr("hahobot.config.loader._current_config_path", config_path)
    monkeypatch.setattr("loguru.logger.disable", lambda _: None)
    monkeypatch.setattr("hahobot.cli.commands.runtime._make_provider", lambda _: LocalProvider())
    result = runner.invoke(app, ["agent", "-c", str(config_path), "--no-markdown", "-m", command])
    assert result.exit_code == 0, result.exception
    if command == "/stop":
        assert "No active task to stop." in result.stdout
    else:
        assert len(tool_results) == 1
        assert tool_results[0].splitlines()[0] == "Error: Message sending not configured"
        assert "Here is the final reply." in result.stdout


def test_agent_uses_explicit_config_path(mock_agent_runtime, tmp_path: Path):
    config_path = tmp_path / "agent-config.json"
    config_path.write_text("{}")

    result = runner.invoke(app, ["agent", "-m", "hello", "-c", str(config_path)])

    assert result.exit_code == 0
    assert mock_agent_runtime["load_config"].call_args.args == (config_path.resolve(),)


def test_agent_config_sets_active_path(monkeypatch, tmp_path: Path) -> None:
    config_file = tmp_path / "instance" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text("{}")

    config = Config()
    seen: dict[str, Path] = {}

    monkeypatch.setattr(
        "hahobot.config.loader.set_config_path",
        lambda path: seen.__setitem__("config_path", path),
    )
    monkeypatch.setattr("hahobot.config.loader.load_config", lambda _path=None: config)
    monkeypatch.setattr("hahobot.cli.commands.runtime.sync_workspace_templates", lambda _path: None)
    monkeypatch.setattr("hahobot.cli.commands.runtime._make_provider", lambda _config: object())
    monkeypatch.setattr(
        "hahobot.cron.service.CronService",
        lambda _store, **_kwargs: object(),
    )

    class _FakeAgentLoop:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def process_direct(self, *_args, **_kwargs):
            return OutboundMessage(channel="cli", chat_id="direct", content="ok")

        async def _record_proactive_delivery(self, message) -> None:
            seen["recorded_delivery"] = message

        async def close_mcp(self) -> None:
            return None

    monkeypatch.setattr("hahobot.agent.loop.AgentLoop", _FakeAgentLoop)
    monkeypatch.setattr(
        "hahobot.cli.commands.interactive._print_agent_response", lambda *_args, **_kwargs: None
    )

    result = runner.invoke(app, ["agent", "-m", "hello", "-c", str(config_file)])

    assert result.exit_code == 0
    assert seen["config_path"] == config_file.resolve()


def test_agent_uses_workspace_directory_for_cron_store(monkeypatch, tmp_path: Path) -> None:
    config_file = tmp_path / "instance" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text("{}")

    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "agent-workspace")
    config.gateway.cron.max_sleep_ms = 12_345
    seen: dict[str, object] = {}

    monkeypatch.setattr("hahobot.config.loader.set_config_path", lambda _path: None)
    monkeypatch.setattr("hahobot.config.loader.load_config", lambda _path=None: config)
    monkeypatch.setattr("hahobot.cli.commands.runtime.sync_workspace_templates", lambda _path: None)
    monkeypatch.setattr("hahobot.cli.commands.runtime._make_provider", lambda _config: object())

    class _FakeCron:
        def __init__(self, store_path: Path, max_sleep_ms: int = 300_000) -> None:
            seen["cron_store"] = store_path
            seen["cron_max_sleep_ms"] = max_sleep_ms

    class _FakeAgentLoop:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def process_direct(self, *_args, **_kwargs):
            return OutboundMessage(channel="cli", chat_id="direct", content="ok")

        async def close_mcp(self) -> None:
            return None

    monkeypatch.setattr("hahobot.cron.service.CronService", _FakeCron)
    monkeypatch.setattr("hahobot.agent.loop.AgentLoop", _FakeAgentLoop)
    monkeypatch.setattr(
        "hahobot.cli.commands.interactive._print_agent_response", lambda *_args, **_kwargs: None
    )

    result = runner.invoke(app, ["agent", "-m", "hello", "-c", str(config_file)])

    assert result.exit_code == 0
    assert seen["cron_store"] == config.workspace_path / "cron" / "jobs.json"
    assert seen["cron_max_sleep_ms"] == 12_345


def test_agent_workspace_override_does_not_migrate_legacy_cron(monkeypatch, tmp_path: Path) -> None:
    config_file = tmp_path / "instance" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text("{}")

    legacy_dir = tmp_path / "global" / "cron"
    legacy_dir.mkdir(parents=True)
    legacy_file = legacy_dir / "jobs.json"
    legacy_file.write_text('{"jobs": []}')

    override = tmp_path / "override-workspace"
    config = Config()
    seen: dict[str, Path] = {}

    monkeypatch.setattr("hahobot.config.loader.set_config_path", lambda _path: None)
    monkeypatch.setattr("hahobot.config.loader.load_config", lambda _path=None: config)
    monkeypatch.setattr("hahobot.cli.commands.runtime.sync_workspace_templates", lambda _path: None)
    monkeypatch.setattr("hahobot.cli.commands.runtime._make_provider", lambda _config: object())
    monkeypatch.setattr("hahobot.config.paths.get_cron_dir", lambda: legacy_dir)

    class _FakeCron:
        def __init__(self, store_path: Path, **_kwargs) -> None:
            seen["cron_store"] = store_path

    class _FakeAgentLoop:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def process_direct(self, *_args, **_kwargs):
            return OutboundMessage(channel="cli", chat_id="direct", content="ok")

        async def close_mcp(self) -> None:
            return None

    monkeypatch.setattr("hahobot.cron.service.CronService", _FakeCron)
    monkeypatch.setattr("hahobot.agent.loop.AgentLoop", _FakeAgentLoop)
    monkeypatch.setattr(
        "hahobot.cli.commands.interactive._print_agent_response", lambda *_args, **_kwargs: None
    )

    result = runner.invoke(
        app,
        ["agent", "-m", "hello", "-c", str(config_file), "-w", str(override)],
    )

    assert result.exit_code == 0
    assert seen["cron_store"] == override / "cron" / "jobs.json"
    assert legacy_file.exists()
    assert not (override / "cron" / "jobs.json").exists()


def test_agent_custom_config_workspace_does_not_migrate_legacy_cron(
    monkeypatch, tmp_path: Path
) -> None:
    config_file = tmp_path / "instance" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text("{}")

    legacy_dir = tmp_path / "global" / "cron"
    legacy_dir.mkdir(parents=True)
    legacy_file = legacy_dir / "jobs.json"
    legacy_file.write_text('{"jobs": []}')

    custom_workspace = tmp_path / "custom-workspace"
    config = Config()
    config.agents.defaults.workspace = str(custom_workspace)
    seen: dict[str, Path] = {}

    monkeypatch.setattr("hahobot.config.loader.set_config_path", lambda _path: None)
    monkeypatch.setattr("hahobot.config.loader.load_config", lambda _path=None: config)
    monkeypatch.setattr("hahobot.cli.commands.runtime.sync_workspace_templates", lambda _path: None)
    monkeypatch.setattr("hahobot.cli.commands.runtime._make_provider", lambda _config: object())
    monkeypatch.setattr("hahobot.config.paths.get_cron_dir", lambda: legacy_dir)

    class _FakeCron:
        def __init__(self, store_path: Path, **_kwargs) -> None:
            seen["cron_store"] = store_path

    class _FakeAgentLoop:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def process_direct(self, *_args, **_kwargs):
            return OutboundMessage(channel="cli", chat_id="direct", content="ok")

        async def close_mcp(self) -> None:
            return None

    monkeypatch.setattr("hahobot.cron.service.CronService", _FakeCron)
    monkeypatch.setattr("hahobot.agent.loop.AgentLoop", _FakeAgentLoop)
    monkeypatch.setattr(
        "hahobot.cli.commands.interactive._print_agent_response", lambda *_args, **_kwargs: None
    )

    result = runner.invoke(app, ["agent", "-m", "hello", "-c", str(config_file)])

    assert result.exit_code == 0
    assert seen["cron_store"] == custom_workspace / "cron" / "jobs.json"
    assert legacy_file.exists()
    assert not (custom_workspace / "cron" / "jobs.json").exists()


def test_agent_overrides_workspace_path(mock_agent_runtime):
    workspace_path = Path("/tmp/agent-workspace")

    result = runner.invoke(app, ["agent", "-m", "hello", "-w", str(workspace_path)])

    assert result.exit_code == 0
    assert mock_agent_runtime["config"].agents.defaults.workspace == str(workspace_path)
    assert mock_agent_runtime["sync_templates"].call_args.args == (workspace_path,)
    assert mock_agent_runtime["agent_loop_cls"].call_args.kwargs["workspace"] == workspace_path


def test_agent_workspace_override_wins_over_config_workspace(mock_agent_runtime, tmp_path: Path):
    config_path = tmp_path / "agent-config.json"
    config_path.write_text("{}")
    workspace_path = Path("/tmp/agent-workspace")

    result = runner.invoke(
        app,
        ["agent", "-m", "hello", "-c", str(config_path), "-w", str(workspace_path)],
    )

    assert result.exit_code == 0
    assert mock_agent_runtime["load_config"].call_args.args == (config_path.resolve(),)
    assert mock_agent_runtime["config"].agents.defaults.workspace == str(workspace_path)
    assert mock_agent_runtime["sync_templates"].call_args.args == (workspace_path,)
    assert mock_agent_runtime["agent_loop_cls"].call_args.kwargs["workspace"] == workspace_path


def test_agent_interactive_prints_final_streamed_message_without_deltas(monkeypatch, tmp_path):
    """Interactive CLI must not hide a final reply when no stream delta was emitted."""
    config_file = tmp_path / "config.json"
    config_file.write_text("{}", encoding="utf-8")
    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "workspace")
    printed: list[tuple[str, dict | None]] = []
    inputs = iter(["hello", "exit"])

    class _FakeProvider:
        def __init__(self) -> None:
            self.observers = []

        def add_usage_observer(self, observer) -> None:
            self.observers.append(observer)

        def remove_usage_observer(self, observer) -> None:
            self.observers.remove(observer)

        def emit_usage(self, usage: dict[str, int]) -> None:
            for observer in tuple(self.observers):
                observer(usage)

    fake_provider = _FakeProvider()

    class _FakeAgentLoop:
        def __init__(self, *args, **kwargs) -> None:
            self.bus = kwargs["bus"]
            self.provider = kwargs["provider"]
            self.channels_config = None
            self._running = True
            self._usage_totals = {}
            self._usage_turn_count = 0

        async def run(self) -> None:
            while self._running:
                try:
                    msg = await asyncio.wait_for(self.bus.consume_inbound(), timeout=0.05)
                except TimeoutError:
                    continue
                self._usage_totals = {
                    "prompt_tokens": 1200,
                    "completion_tokens": 300,
                    "total_tokens": 1500,
                    "cached_tokens": 400,
                }
                self._usage_turn_count = 1
                self.provider.emit_usage(self._usage_totals)
                await self.bus.publish_outbound(
                    OutboundMessage(
                        channel=msg.channel,
                        chat_id=msg.chat_id,
                        content="fallback reply",
                        metadata={"_streamed": True},
                    )
                )

        def stop(self) -> None:
            self._running = False

        async def close_mcp(self) -> None:
            return None

    async def _fake_read_input(*, multiline: bool = False) -> str:
        assert multiline is False
        return next(inputs)

    monkeypatch.setattr("hahobot.config.loader.set_config_path", lambda _path: None)
    monkeypatch.setattr("hahobot.config.loader.load_config", lambda _path=None: config)
    monkeypatch.setattr("hahobot.config.loader.resolve_config_env_vars", lambda loaded: loaded)
    monkeypatch.setattr("hahobot.cli.commands.runtime.sync_workspace_templates", lambda _path: None)
    monkeypatch.setattr(
        "hahobot.cli.commands.runtime._make_provider", lambda _config: fake_provider
    )
    monkeypatch.setattr("hahobot.cron.service.CronService", lambda *_args, **_kwargs: object())
    monkeypatch.setattr("hahobot.agent.loop.AgentLoop", _FakeAgentLoop)
    monkeypatch.setattr("hahobot.cli.commands.agent_repl.signal.signal", lambda *_args: None)
    monkeypatch.setattr("hahobot.cli.commands.agent_repl._init_prompt_session", lambda: None)
    monkeypatch.setattr(
        "hahobot.cli.commands.agent_repl._read_interactive_input_async",
        _fake_read_input,
    )
    monkeypatch.setattr("hahobot.cli.commands.agent_repl._restore_terminal", lambda: None)
    monkeypatch.setattr(
        "hahobot.cli.commands.interactive._print_agent_response",
        lambda content, **kwargs: printed.append((content, kwargs.get("metadata"))),
    )

    result = runner.invoke(app, ["agent", "-c", str(config_file)])

    assert result.exit_code == 0, result.stdout
    assert printed == [("fallback reply", {})]
    assert result.stdout.count("Session summary") == 1
    assert "Completed agent turns: 1 · Model calls: 1" in result.stdout
    assert "Tokens: 1,200 in / 300 out / 1,500 total (400 cached)" in result.stdout
    assert "Stream: no completed streamed output" in result.stdout
    assert "Exiting, finalizing background work" in result.stdout
    assert fake_provider.observers == []


def test_agent_hints_about_deprecated_memory_window(mock_agent_runtime, tmp_path):
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps({"agents": {"defaults": {"memoryWindow": 42}}}))

    result = runner.invoke(app, ["agent", "-m", "hello", "-c", str(config_file)])

    assert result.exit_code == 0
    assert "memoryWindow" in result.stdout
    assert "no longer used" in result.stdout


def test_agent_passes_web_search_config_to_agent_loop(mock_agent_runtime) -> None:
    mock_agent_runtime["config"].tools.web.search.provider = "searxng"
    mock_agent_runtime["config"].tools.web.search.base_url = "http://localhost:8080"
    mock_agent_runtime["config"].tools.web.search.max_results = 7

    result = runner.invoke(app, ["agent", "-m", "hello"])

    assert result.exit_code == 0
    kwargs = mock_agent_runtime["agent_loop_cls"].call_args.kwargs
    assert kwargs["web_config"].search.provider == "searxng"
    assert kwargs["web_config"].search.base_url == "http://localhost:8080"
    assert kwargs["web_config"].search.max_results == 7


def test_agent_passes_image_gen_config_to_agent_loop(mock_agent_runtime) -> None:
    mock_agent_runtime["config"].tools.image_gen.enabled = True
    mock_agent_runtime["config"].tools.image_gen.api_key = "image-key"

    result = runner.invoke(app, ["agent", "-m", "hello"])

    assert result.exit_code == 0
    kwargs = mock_agent_runtime["agent_loop_cls"].call_args.kwargs
    assert kwargs["image_gen_config"].enabled is True
    assert kwargs["image_gen_config"].api_key == "image-key"


def test_heartbeat_retains_recent_messages_by_default():
    config = Config()

    assert config.gateway.heartbeat.keep_recent_messages == 8


def _write_instance_config(tmp_path: Path) -> Path:
    config_file = tmp_path / "instance" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text("{}")
    return config_file


def _stop_gateway_provider(_config) -> object:
    raise _StopGatewayError("stop")


def _patch_cli_command_runtime(
    monkeypatch,
    config: Config,
    *,
    set_config_path=None,
    sync_templates=None,
    make_provider=None,
    message_bus=None,
    session_manager=None,
    cron_service=None,
    get_cron_dir=None,
) -> None:
    monkeypatch.setattr(
        "hahobot.config.loader.set_config_path",
        set_config_path or (lambda _path: None),
    )
    monkeypatch.setattr("hahobot.config.loader.load_config", lambda _path=None: config)
    monkeypatch.setattr("hahobot.config.loader.resolve_config_env_vars", lambda c: c)
    monkeypatch.setattr(
        "hahobot.cli.commands.runtime.sync_workspace_templates",
        sync_templates or (lambda _path: None),
    )
    monkeypatch.setattr(
        "hahobot.cli.commands.runtime._make_provider",
        make_provider or (lambda _config: object()),
    )

    if message_bus is not None:
        monkeypatch.setattr("hahobot.bus.queue.MessageBus", message_bus)
    if session_manager is not None:
        monkeypatch.setattr("hahobot.session.manager.SessionManager", session_manager)
    if cron_service is not None:
        monkeypatch.setattr("hahobot.cron.service.CronService", cron_service)
    if get_cron_dir is not None:
        monkeypatch.setattr("hahobot.config.paths.get_cron_dir", get_cron_dir)


def _patch_serve_runtime(monkeypatch, config: Config, seen: dict[str, object]) -> None:
    pytest.importorskip("aiohttp")

    class _FakeApiApp:
        def __init__(self) -> None:
            self.on_startup: list[object] = []
            self.on_cleanup: list[object] = []

    class _FakeAgentLoop:
        def __init__(self, **kwargs) -> None:
            seen["workspace"] = kwargs["workspace"]
            seen["config_path"] = kwargs["config_path"]
            seen["memory_config"] = kwargs["memory_config"]

        async def _connect_mcp(self) -> None:
            return None

        async def close_mcp(self) -> None:
            return None

    def _fake_create_app(
        agent_loop,
        model_name: str,
        request_timeout: float,
        host: str = "127.0.0.1",
        port: int = 8900,
        a2a_config=None,
        auth_key: str = "",
    ):
        seen["agent_loop"] = agent_loop
        seen["model_name"] = model_name
        seen["request_timeout"] = request_timeout
        seen["create_app_host"] = host
        seen["create_app_port"] = port
        seen["a2a_config"] = a2a_config
        seen["auth_key"] = auth_key
        return _FakeApiApp()

    def _fake_run_app(api_app, host: str, port: int, print):
        seen["api_app"] = api_app
        seen["host"] = host
        seen["port"] = port

    _patch_cli_command_runtime(
        monkeypatch,
        config,
        session_manager=lambda _workspace: object(),
    )
    monkeypatch.setattr("hahobot.agent.loop.AgentLoop", _FakeAgentLoop)
    monkeypatch.setattr("hahobot.api.server.create_app", _fake_create_app)
    monkeypatch.setattr("aiohttp.web.run_app", _fake_run_app)


def test_gateway_uses_workspace_from_config_by_default(monkeypatch, tmp_path: Path) -> None:
    config_file = _write_instance_config(tmp_path)
    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "config-workspace")
    seen: dict[str, Path] = {}

    _patch_cli_command_runtime(
        monkeypatch,
        config,
        set_config_path=lambda path: seen.__setitem__("config_path", path),
        sync_templates=lambda path: seen.__setitem__("workspace", path),
        make_provider=_stop_gateway_provider,
    )

    result = runner.invoke(app, ["gateway", "--config", str(config_file)])

    assert isinstance(result.exception, _StopGatewayError)
    assert seen["config_path"] == config_file.resolve()
    assert seen["workspace"] == Path(config.agents.defaults.workspace)


def test_gateway_workspace_option_overrides_config(monkeypatch, tmp_path: Path) -> None:
    config_file = _write_instance_config(tmp_path)
    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "config-workspace")
    override = tmp_path / "override-workspace"
    seen: dict[str, Path] = {}

    _patch_cli_command_runtime(
        monkeypatch,
        config,
        sync_templates=lambda path: seen.__setitem__("workspace", path),
        make_provider=_stop_gateway_provider,
    )

    result = runner.invoke(
        app,
        ["gateway", "--config", str(config_file), "--workspace", str(override)],
    )

    assert isinstance(result.exception, _StopGatewayError)
    assert seen["workspace"] == override
    assert config.workspace_path == override


def test_gateway_warns_about_deprecated_memory_window(monkeypatch, tmp_path: Path) -> None:
    config_file = tmp_path / "instance" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text(json.dumps({"agents": {"defaults": {"memoryWindow": 42}}}))

    config = Config()

    monkeypatch.setattr("hahobot.config.loader.set_config_path", lambda _path: None)
    monkeypatch.setattr("hahobot.config.loader.load_config", lambda _path=None: config)
    monkeypatch.setattr("hahobot.cli.commands.runtime.sync_workspace_templates", lambda _path: None)
    monkeypatch.setattr(
        "hahobot.cli.commands.runtime._make_provider",
        lambda _config: (_ for _ in ()).throw(_StopGatewayError("stop")),
    )

    result = runner.invoke(app, ["gateway", "--config", str(config_file)])

    assert isinstance(result.exception, _StopGatewayError)
    assert "memoryWindow" in result.stdout
    assert "contextWindowTokens" in result.stdout


def test_gateway_uses_workspace_directory_for_cron_store(monkeypatch, tmp_path: Path) -> None:
    config_file = _write_instance_config(tmp_path)
    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "config-workspace")
    config.gateway.cron.max_sleep_ms = 54_321
    seen: dict[str, object] = {}

    class _StopCron:
        def __init__(self, store_path: Path, max_sleep_ms: int = 300_000) -> None:
            seen["cron_store"] = store_path
            seen["cron_max_sleep_ms"] = max_sleep_ms
            raise _StopGatewayError("stop")

    _patch_cli_command_runtime(
        monkeypatch,
        config,
        message_bus=lambda: object(),
        session_manager=lambda _workspace: object(),
        cron_service=_StopCron,
    )

    result = runner.invoke(app, ["gateway", "--config", str(config_file)])

    assert isinstance(result.exception, _StopGatewayError)
    assert seen["cron_store"] == config.workspace_path / "cron" / "jobs.json"
    assert seen["cron_max_sleep_ms"] == 54_321


def test_gateway_cron_evaluator_receives_scheduled_reminder_context(
    monkeypatch, tmp_path: Path
) -> None:
    config_file = tmp_path / "instance" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text("{}")

    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "config-workspace")
    provider = object()
    bus = MagicMock()
    bus.publish_outbound = AsyncMock()
    seen: dict[str, object] = {}

    monkeypatch.setattr("hahobot.config.loader.set_config_path", lambda _path: None)
    monkeypatch.setattr("hahobot.config.loader.load_config", lambda _path=None: config)
    monkeypatch.setattr("hahobot.cli.commands.runtime.sync_workspace_templates", lambda _path: None)
    monkeypatch.setattr("hahobot.cli.commands.runtime._make_provider", lambda _config: provider)
    monkeypatch.setattr("hahobot.bus.queue.MessageBus", lambda: bus)
    monkeypatch.setattr("hahobot.session.manager.SessionManager", lambda _workspace: object())

    class _FakeCron:
        def __init__(self, _store_path: Path, **_kwargs) -> None:
            self.on_job = None
            seen["cron"] = self

    class _FakeAgentLoop:
        def __init__(self, *args, **kwargs) -> None:
            self.model = "test-model"
            self.tools = {}

        async def process_direct(self, *_args, **_kwargs):
            return OutboundMessage(
                channel="telegram",
                chat_id="user-1",
                content="Time to stretch.",
            )

        async def _record_proactive_delivery(self, message) -> None:
            seen["recorded_delivery"] = message

        async def close_mcp(self) -> None:
            return None

        async def run(self) -> None:
            return None

        def stop(self) -> None:
            return None

    class _StopAfterCronSetup:
        def __init__(self, *_args, **_kwargs) -> None:
            raise _StopGatewayError("stop")

    async def _capture_evaluate_response(
        response: str,
        task_context: str,
        provider_arg: object,
        model: str,
    ) -> bool:
        seen["response"] = response
        seen["task_context"] = task_context
        seen["provider"] = provider_arg
        seen["model"] = model
        return True

    monkeypatch.setattr("hahobot.cron.service.CronService", _FakeCron)
    monkeypatch.setattr("hahobot.agent.loop.AgentLoop", _FakeAgentLoop)
    monkeypatch.setattr("hahobot.channels.manager.ChannelManager", _StopAfterCronSetup)
    monkeypatch.setattr(
        "hahobot.utils.evaluator.evaluate_response",
        _capture_evaluate_response,
    )

    result = runner.invoke(app, ["gateway", "--config", str(config_file)])

    assert isinstance(result.exception, _StopGatewayError)
    cron = seen["cron"]
    assert isinstance(cron, _FakeCron)
    assert cron.on_job is not None

    job = CronJob(
        id="cron-1",
        name="stretch",
        payload=CronPayload(
            message="Remind me to stretch.",
            deliver=True,
            channel="telegram",
            to="user-1",
        ),
    )

    response = asyncio.run(cron.on_job(job))

    assert response == "Time to stretch."
    assert seen["response"] == "Time to stretch."
    assert seen["provider"] is provider
    assert seen["model"] == "test-model"
    assert seen["task_context"] == (
        "[Scheduled Task] Timer finished.\n\n"
        "Task 'stretch' has been triggered.\n"
        "Scheduled instruction: Remind me to stretch."
    )
    outbound = OutboundMessage(
        channel="telegram",
        chat_id="user-1",
        content="Time to stretch.",
    )
    bus.publish_outbound.assert_awaited_once_with(outbound)
    assert seen["recorded_delivery"] == outbound


def test_gateway_workspace_override_does_not_migrate_legacy_cron(
    monkeypatch, tmp_path: Path
) -> None:
    config_file = _write_instance_config(tmp_path)
    legacy_dir = tmp_path / "global" / "cron"
    legacy_dir.mkdir(parents=True)
    legacy_file = legacy_dir / "jobs.json"
    legacy_file.write_text('{"jobs": []}')

    override = tmp_path / "override-workspace"
    config = Config()
    seen: dict[str, Path] = {}

    class _StopCron:
        def __init__(self, store_path: Path, **_kwargs) -> None:
            seen["cron_store"] = store_path
            raise _StopGatewayError("stop")

    _patch_cli_command_runtime(
        monkeypatch,
        config,
        message_bus=lambda: object(),
        session_manager=lambda _workspace: object(),
        cron_service=_StopCron,
        get_cron_dir=lambda: legacy_dir,
    )

    result = runner.invoke(
        app,
        ["gateway", "--config", str(config_file), "--workspace", str(override)],
    )

    assert isinstance(result.exception, _StopGatewayError)
    assert seen["cron_store"] == override / "cron" / "jobs.json"
    assert legacy_file.exists()
    assert not (override / "cron" / "jobs.json").exists()


def test_gateway_custom_config_workspace_does_not_migrate_legacy_cron(
    monkeypatch, tmp_path: Path
) -> None:
    config_file = _write_instance_config(tmp_path)
    legacy_dir = tmp_path / "global" / "cron"
    legacy_dir.mkdir(parents=True)
    legacy_file = legacy_dir / "jobs.json"
    legacy_file.write_text('{"jobs": []}')

    custom_workspace = tmp_path / "custom-workspace"
    config = Config()
    config.agents.defaults.workspace = str(custom_workspace)
    seen: dict[str, Path] = {}

    class _StopCron:
        def __init__(self, store_path: Path, **_kwargs) -> None:
            seen["cron_store"] = store_path
            raise _StopGatewayError("stop")

    _patch_cli_command_runtime(
        monkeypatch,
        config,
        message_bus=lambda: object(),
        session_manager=lambda _workspace: object(),
        cron_service=_StopCron,
        get_cron_dir=lambda: legacy_dir,
    )

    result = runner.invoke(app, ["gateway", "--config", str(config_file)])

    assert isinstance(result.exception, _StopGatewayError)
    assert seen["cron_store"] == custom_workspace / "cron" / "jobs.json"
    assert legacy_file.exists()
    assert not (custom_workspace / "cron" / "jobs.json").exists()


def test_migrate_cron_store_moves_legacy_file(tmp_path: Path) -> None:
    """Legacy global jobs.json is moved into the workspace on first run."""
    from hahobot.cli.commands import _migrate_cron_store

    legacy_dir = tmp_path / "global" / "cron"
    legacy_dir.mkdir(parents=True)
    legacy_file = legacy_dir / "jobs.json"
    legacy_file.write_text('{"jobs": []}')

    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "workspace")
    workspace_cron = config.workspace_path / "cron" / "jobs.json"

    with patch("hahobot.config.paths.get_cron_dir", return_value=legacy_dir):
        _migrate_cron_store(config)

    assert workspace_cron.exists()
    assert workspace_cron.read_text() == '{"jobs": []}'
    assert not legacy_file.exists()


def test_migrate_cron_store_skips_when_workspace_file_exists(tmp_path: Path) -> None:
    """Migration does not overwrite an existing workspace cron store."""
    from hahobot.cli.commands import _migrate_cron_store

    legacy_dir = tmp_path / "global" / "cron"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "jobs.json").write_text('{"old": true}')

    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "workspace")
    workspace_cron = config.workspace_path / "cron" / "jobs.json"
    workspace_cron.parent.mkdir(parents=True)
    workspace_cron.write_text('{"new": true}')

    with patch("hahobot.config.paths.get_cron_dir", return_value=legacy_dir):
        _migrate_cron_store(config)

    assert workspace_cron.read_text() == '{"new": true}'


def test_gateway_uses_configured_port_when_cli_flag_is_missing(monkeypatch, tmp_path: Path) -> None:
    config_file = _write_instance_config(tmp_path)
    config = Config()
    config.gateway.port = 18791

    _patch_cli_command_runtime(
        monkeypatch,
        config,
        make_provider=_stop_gateway_provider,
    )

    result = runner.invoke(app, ["gateway", "--config", str(config_file)])

    assert isinstance(result.exception, _StopGatewayError)
    assert "port 18791" in result.stdout


def test_gateway_cli_port_overrides_configured_port(monkeypatch, tmp_path: Path) -> None:
    config_file = _write_instance_config(tmp_path)
    config = Config()
    config.gateway.port = 18791

    _patch_cli_command_runtime(
        monkeypatch,
        config,
        make_provider=_stop_gateway_provider,
    )

    result = runner.invoke(app, ["gateway", "--config", str(config_file), "--port", "18792"])

    assert isinstance(result.exception, _StopGatewayError)
    assert "port 18792" in result.stdout


def test_gateway_constructs_http_server_without_public_file_options(
    monkeypatch, tmp_path: Path
) -> None:
    config_file = tmp_path / "instance" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text("{}")

    config = Config()
    seen: dict[str, object] = {}

    monkeypatch.setattr("hahobot.config.loader.set_config_path", lambda _path: None)
    monkeypatch.setattr("hahobot.config.loader.load_config", lambda _path=None: config)
    monkeypatch.setattr("hahobot.cli.commands.runtime.sync_workspace_templates", lambda _path: None)
    monkeypatch.setattr("hahobot.cli.commands.runtime._make_provider", lambda _config: object())
    monkeypatch.setattr("hahobot.bus.queue.MessageBus", lambda: object())
    monkeypatch.setattr("hahobot.session.manager.SessionManager", lambda _workspace: MagicMock())

    class _DummyCronService:
        def __init__(self, _store_path: Path, **_kwargs) -> None:
            pass

    class _DummyAgentLoop:
        def __init__(self, **kwargs) -> None:
            self.model = "test-model"
            self.tools = {}
            self.subagents = None
            seen["agent_kwargs"] = kwargs

    class _DummyChannelManager:
        def __init__(self, _config, _bus) -> None:
            self.enabled_channels = []

    class _CaptureGatewayHttpServer:
        def __init__(
            self,
            host: str,
            port: int,
            *,
            config_path: Path,
            workspace: Path,
            reload_runtime,
            restart_runtime,
            star_office_tracker,
            runtime_status_tracker,
            heartbeat_service,
            subagent_manager=None,
            agent=None,
            session_manager=None,
            webui_broadcaster=None,
            webui_cron_service=None,
        ) -> None:
            seen["host"] = host
            seen["port"] = port
            seen["config_path"] = config_path
            seen["workspace"] = workspace
            seen["reload_runtime"] = reload_runtime
            seen["restart_runtime"] = restart_runtime
            seen["star_office_tracker"] = star_office_tracker
            seen["runtime_status_tracker"] = runtime_status_tracker
            seen["heartbeat_service"] = heartbeat_service
            seen["subagent_manager"] = subagent_manager
            seen["agent"] = agent
            seen["session_manager"] = session_manager
            seen["http_server_ctor"] = True
            raise _StopGatewayError("stop")

    monkeypatch.setattr("hahobot.cron.service.CronService", _DummyCronService)
    monkeypatch.setattr("hahobot.agent.loop.AgentLoop", _DummyAgentLoop)
    monkeypatch.setattr("hahobot.channels.manager.ChannelManager", _DummyChannelManager)
    monkeypatch.setattr("hahobot.gateway.http.GatewayHttpServer", _CaptureGatewayHttpServer)

    result = runner.invoke(app, ["gateway", "--config", str(config_file)])

    assert isinstance(result.exception, _StopGatewayError)
    assert seen["host"] == config.gateway.host
    assert seen["port"] == config.gateway.port
    assert seen["config_path"] == config_file.resolve()
    assert seen["workspace"] == config.bind_config_path(config_file.resolve()).workspace_path
    assert callable(seen["reload_runtime"])
    assert callable(seen["restart_runtime"])
    assert seen["star_office_tracker"] is not None
    assert seen["runtime_status_tracker"] is not None
    assert seen["heartbeat_service"] is not None
    assert seen["http_server_ctor"] is True
    assert "public_files_enabled" not in seen["agent_kwargs"]


@pytest.mark.parametrize("cleanup_failures", [False, True])
def test_admin_restart_drains_gateway_before_replacing_process(
    monkeypatch, tmp_path: Path, cleanup_failures: bool
):
    config_file = _write_instance_config(tmp_path)
    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "workspace")
    config.gateway.webui.enabled = True
    _patch_cli_command_runtime(monkeypatch, config)
    services = {}
    for path, close in (
        ("hahobot.cron.service.CronService", "stop"),
        ("hahobot.heartbeat.service.HeartbeatService", "stop"),
        ("hahobot.star_office.StarOfficeStatusTracker", "aclose"),
        ("hahobot.gateway.webui.broadcast.WebUIBroadcaster", "close"),
        ("hahobot.channels.manager.ChannelManager", "stop_all"),
        ("hahobot.bootstrap.build_agent_loop", "close_mcp"),
        ("hahobot.gateway.http.GatewayHttpServer", "stop"),
    ):
        factory = MagicMock()
        service = factory.return_value
        monkeypatch.setattr(path, factory)
        services[path.rsplit(".", 1)[-1]] = (service, close)
        if close != "stop" or path.endswith("GatewayHttpServer"):
            setattr(service, close, AsyncMock())
        service.start = AsyncMock()
    http = services["GatewayHttpServer"][0]
    agent = services["build_agent_loop"][0]
    channels = services["ChannelManager"][0]
    services["CronService"][0].status.return_value = {"jobs": 0}

    release = asyncio.Event()
    stalled = set()

    async def wait_forever():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if cleanup_failures:
                stalled.add("worker")
                await asyncio.wait_for(release.wait(), 2)
            raise

    agent.run = AsyncMock(side_effect=wait_forever)
    channels.start_all = AsyncMock(side_effect=wait_forever)
    if cleanup_failures:
        monkeypatch.setattr("hahobot.cli.commands.serve._GATEWAY_CLOSE_TIMEOUT_S", 0.03)

        async def slow_close():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                stalled.add("http")
                await asyncio.wait_for(release.wait(), 2)

        http.stop.side_effect = slow_close
        agent.close_mcp.side_effect = RuntimeError("MCP cleanup failed")

    async def request_restart():
        from hahobot.gateway.http import GatewayHttpServer

        restart = GatewayHttpServer.call_args.kwargs["restart_runtime"]
        await restart()
        await restart()

    http.start.side_effect = request_restart

    def fake_exec(_executable, argv):
        release.set()
        assert argv[1:3] == ["-m", "hahobot"]
        agent.stop.assert_called_once()
        for service, method in services.values():
            cleanup = getattr(service, method)
            if isinstance(cleanup, AsyncMock):
                cleanup.assert_awaited_once()
            else:
                cleanup.assert_called_once()

    execv = MagicMock(side_effect=fake_exec)
    monkeypatch.setattr("os.execv", execv)
    result = runner.invoke(app, ["gateway", "--config", str(config_file)])
    assert result.exit_code == 0, result.exception
    execv.assert_called_once()
    if cleanup_failures:
        assert stalled == {"worker", "http"}


@pytest.mark.parametrize(
    ("command", "failure"),
    [
        ("/restart", None),
        ("/restart", "stalled channel"),
        ("/restart", "notice"),
        ("/update", None),
    ],
)
def test_gateway_chat_command_drains_ack_and_hands_off_restart_notice(
    monkeypatch, tmp_path, command, failure
):
    from hahobot.bus.events import InboundMessage
    from hahobot.bus.queue import MessageBus
    from hahobot.channels.base import BaseChannel
    from hahobot.channels.manager import ChannelManager
    from hahobot.gateway.http import GatewayHttpServer
    from hahobot.providers.base import GenerationSettings
    from hahobot.utils.restart import (
        RESTART_NOTIFY_CHANNEL_ENV,
        RESTART_NOTIFY_CHAT_ID_ENV,
        RESTART_STARTED_AT_ENV,
        consume_restart_notice_from_env,
    )

    config_file = _write_instance_config(tmp_path)
    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "workspace")
    config.gateway.heartbeat.enabled = False
    provider = MagicMock()
    provider.generation = GenerationSettings(max_tokens=4096)
    bus = MessageBus()
    _patch_cli_command_runtime(
        monkeypatch, config, message_bus=lambda: bus, make_provider=lambda _: provider
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in (RESTART_NOTIFY_CHANNEL_ENV, RESTART_NOTIFY_CHAT_ID_ENV, RESTART_STARTED_AT_ENV):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr("hahobot.cli.commands.serve._GATEWAY_CLOSE_TIMEOUT_S", 0.15)
    clock = MagicMock()
    clock.time.return_value = 100.0
    monkeypatch.setattr("hahobot.cli.commands.serve.time", clock)
    if failure == "notice":
        monkeypatch.setattr(
            "hahobot.utils.restart.set_restart_notice_to_env", MagicMock(side_effect=OSError)
        )
    update = MagicMock()
    monkeypatch.setattr("hahobot.command.builtin.perform_self_update", update)
    drain_started = asyncio.Event()
    events = []
    join = bus.outbound.join

    async def drain():
        clock.time.return_value = 101.0
        drain_started.set()
        await join()

    monkeypatch.setattr(bus.outbound, "join", drain)

    class Chat(BaseChannel):
        name = "chat"

        async def start(self):
            await self.bus.publish_inbound(InboundMessage("chat", "sender", "room", command))
            await asyncio.Event().wait()

        async def stop(self):
            events.append("channel closed")

        async def send(self, msg):
            if "restarting" in msg.content.lower():
                assert msg.chat_id == "room"
                events.append("sending")
                await drain_started.wait()
                if failure == "stalled channel":
                    await asyncio.Event().wait()
                events.append("ack accepted")

    def setup_channels(manager):
        manager.channels["chat"] = Chat({}, bus)

    monkeypatch.setattr(ChannelManager, "_init_channels", setup_channels)
    monkeypatch.setattr(GatewayHttpServer, "start", AsyncMock())
    http_stop = AsyncMock()
    monkeypatch.setattr(GatewayHttpServer, "stop", http_stop)
    execv = MagicMock(side_effect=lambda *args: events.append("exec"))
    monkeypatch.setattr("os.execv", execv)

    run = asyncio.run

    def guarded_run(coro):
        return run(asyncio.wait_for(coro, 5))

    monkeypatch.setattr(asyncio, "run", guarded_run)
    result = runner.invoke(app, ["gateway", "--config", str(config_file)])
    assert result.exit_code == 0, result.exception
    assert drain_started.is_set()
    expected = ["sending"]
    if failure != "stalled channel":
        expected.append("ack accepted")
    assert events == [*expected, "channel closed", "exec"]
    assert update.call_count == (1 if command == "/update" else 0)
    http_stop.assert_awaited_once()
    execv.assert_called_once()
    notice = consume_restart_notice_from_env()
    if failure == "notice":
        assert notice is None
    else:
        assert notice is not None and (notice.channel, notice.chat_id) == ("chat", "room")
        assert float(notice.started_at_raw) == 100.0


def test_gateway_registers_dream_job_from_config(monkeypatch, tmp_path: Path) -> None:
    config_file = _write_instance_config(tmp_path)
    config = Config()
    config.agents.defaults.dream.interval_h = 4
    config.agents.defaults.dream.model_override = "openrouter/sonnet"
    config.agents.defaults.dream.max_batch_size = 7
    config.agents.defaults.dream.max_iterations = 11
    seen: dict[str, object] = {}

    monkeypatch.setattr("hahobot.config.loader.set_config_path", lambda _path: None)
    monkeypatch.setattr("hahobot.config.loader.load_config", lambda _path=None: config)
    monkeypatch.setattr("hahobot.config.loader.resolve_config_env_vars", lambda c: c)
    monkeypatch.setattr(
        "hahobot.cli.commands.runtime.sync_workspace_templates", lambda _path, silent=False: None
    )
    monkeypatch.setattr("hahobot.cli.commands.runtime._make_provider", lambda _config: object())
    monkeypatch.setattr("hahobot.bus.queue.MessageBus", lambda: object())
    monkeypatch.setattr("hahobot.session.manager.SessionManager", lambda _workspace: MagicMock())

    class _FakeCronService:
        def __init__(self, _store_path: Path, **_kwargs) -> None:
            self.on_job = None

        def apply_runtime_config(self, max_sleep_ms: int) -> None:
            seen["cron_max_sleep_ms"] = max_sleep_ms

        def status(self) -> dict[str, int]:
            return {"jobs": 0}

        def register_system_job(self, job: CronJob) -> None:
            seen["dream_job"] = job
            seen["on_job"] = self.on_job

    class _FakeAgentLoop:
        def __init__(self, **kwargs) -> None:
            self.model = kwargs["model"]
            self.tools = {}
            self.subagents = None
            self.dream_config = kwargs["dream_config"]
            self.run_scheduled_dreams = AsyncMock()
            self.process_direct = AsyncMock(return_value=None)
            seen["agent"] = self

        async def reload_runtime_config(self, _config) -> None:
            return None

        async def close_mcp(self) -> None:
            return None

        async def run(self) -> None:
            return None

        def stop(self) -> None:
            return None

    class _FakeChannelManager:
        def __init__(self, _config, _bus) -> None:
            self.enabled_channels = []

        def apply_runtime_config(self, _config) -> None:
            return None

        async def start_all(self) -> None:
            return None

        async def stop_all(self) -> None:
            return None

    class _FakeHeartbeatService:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def apply_runtime_config(self, **kwargs) -> None:
            return None

        async def start(self) -> None:
            return None

        def stop(self) -> None:
            return None

    class _FakeGatewayHttpServer:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def update_runtime_workspace(self, _workspace: Path) -> None:
            return None

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

    def _stop_asyncio_run(coro) -> None:
        coro.close()
        raise _StopGatewayError("stop")

    monkeypatch.setattr("hahobot.cron.service.CronService", _FakeCronService)
    monkeypatch.setattr("hahobot.agent.loop.AgentLoop", _FakeAgentLoop)
    monkeypatch.setattr("hahobot.channels.manager.ChannelManager", _FakeChannelManager)
    monkeypatch.setattr("hahobot.heartbeat.service.HeartbeatService", _FakeHeartbeatService)
    monkeypatch.setattr("hahobot.gateway.http.GatewayHttpServer", _FakeGatewayHttpServer)
    run_async = asyncio.run
    monkeypatch.setattr("hahobot.cli.commands.asyncio.run", _stop_asyncio_run)

    result = runner.invoke(app, ["gateway", "--config", str(config_file)])

    assert isinstance(result.exception, _StopGatewayError)
    job = seen["dream_job"]
    assert isinstance(job, CronJob)
    assert job.id == "dream"
    assert job.name == "dream"
    assert job.schedule.kind == "every"
    assert job.schedule.every_ms == 4 * 3_600_000
    assert job.payload.kind == "system_event"
    agent = seen["agent"]
    assert agent.dream_config.model_override == "openrouter/sonnet"
    assert agent.dream_config.max_batch_size == 7
    assert agent.dream_config.max_iterations == 11
    assert "Dream: every 4h" in result.stdout

    on_job = seen["on_job"]
    run_async(on_job(job))
    run_async(on_job(CronJob(id="user-task", name="dream", payload=CronPayload(message="hello"))))
    agent.run_scheduled_dreams.assert_awaited_once()
    agent.run_scheduled_dreams.side_effect = RuntimeError("one persona failed")
    with pytest.raises(RuntimeError, match="one persona failed"):
        run_async(on_job(job))
    agent.process_direct.assert_awaited_once()
    assert agent.process_direct.await_args.kwargs["session_key"] == "cron:user-task"


def test_serve_uses_api_config_defaults_and_workspace_override(monkeypatch, tmp_path: Path) -> None:
    config_file = _write_instance_config(tmp_path)
    config = Config()
    config.agents.defaults.workspace = str(tmp_path / "config-workspace")
    config.api.host = "127.0.0.2"
    config.api.port = 18900
    config.api.timeout = 45.0
    override_workspace = tmp_path / "override-workspace"
    seen: dict[str, object] = {}

    _patch_serve_runtime(monkeypatch, config, seen)

    result = runner.invoke(
        app,
        ["serve", "--config", str(config_file), "--workspace", str(override_workspace)],
    )

    assert result.exit_code == 0
    assert seen["workspace"] == override_workspace
    assert seen["config_path"] == config_file.resolve()
    assert seen["memory_config"] is config.memory
    assert seen["host"] == "127.0.0.2"
    assert seen["port"] == 18900
    assert seen["request_timeout"] == 45.0


def test_serve_cli_options_override_api_config(monkeypatch, tmp_path: Path) -> None:
    config_file = _write_instance_config(tmp_path)
    config = Config()
    config.api.host = "127.0.0.2"
    config.api.port = 18900
    config.api.timeout = 45.0
    seen: dict[str, object] = {}

    _patch_serve_runtime(monkeypatch, config, seen)

    result = runner.invoke(
        app,
        [
            "serve",
            "--config",
            str(config_file),
            "--host",
            "127.0.0.1",
            "--port",
            "18901",
            "--timeout",
            "46",
        ],
    )

    assert result.exit_code == 0
    assert seen["host"] == "127.0.0.1"
    assert seen["port"] == 18901
    assert seen["request_timeout"] == 46.0


def test_channels_login_requires_channel_name() -> None:
    result = runner.invoke(app, ["channels", "login"])

    assert result.exit_code == 2
