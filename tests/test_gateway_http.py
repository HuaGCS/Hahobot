import asyncio
import json
import re
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from multidict import MultiDict, MultiDictProxy

import hahobot.gateway.admin as admin_mod
from hahobot.config.loader import load_runtime_config, save_config
from hahobot.config.schema import Config
from hahobot.gateway.admin.security import _request_is_https, _require_same_origin
from hahobot.gateway.http import GatewayHttpServer, create_http_app
from hahobot.gateway.runtime_status import GatewayRuntimeStatusTracker
from hahobot.heartbeat.service import HeartbeatService
from hahobot.session.manager import SessionManager


@pytest.mark.parametrize(
    ("scheme", "peer", "forwarded", "secure"),
    [
        ("https", "192.0.2.1", None, True),
        ("http", "127.0.0.1", "https", True),
        ("http", "::1", "https", True),
        ("http", "::1", "https,http", False),
        ("http", "192.0.2.1", "https", False),
        ("http", "127.0.0.1", None, False),
    ],
)
def test_browser_external_scheme_uses_tls_or_local_proxy(scheme, peer, forwarded, secure):
    headers = {"Host": "dashboard.example:443", "Origin": "https://DASHBOARD.example"}
    if forwarded:
        headers["X-Forwarded-Proto"] = forwarded
    request = make_mocked_request("GET", "/admin", headers=headers).clone(
        scheme=scheme, remote=peer
    )
    assert _request_is_https(request) is secure
    if secure:
        _require_same_origin(request)
    else:
        with pytest.raises(web.HTTPForbidden):
            _require_same_origin(request)


def test_gateway_admin_config_parses_camel_case() -> None:
    config = Config.model_validate(
        {
            "gateway": {
                "admin": {
                    "enabled": True,
                    "authKey": "secret-key",
                }
            }
        }
    )

    assert config.gateway.admin.enabled is True
    assert config.gateway.admin.auth_key == "secret-key"


def test_gateway_status_config_parses_camel_case() -> None:
    config = Config.model_validate(
        {
            "gateway": {
                "status": {
                    "enabled": True,
                    "authKey": "status-secret",
                    "push": {
                        "enabled": True,
                        "mode": "guest",
                        "officeUrl": "https://office.example.com",
                        "joinKey": "join-secret",
                        "agentName": "hahobot-dev",
                        "timeout": 15,
                    },
                }
            }
        }
    )

    assert config.gateway.status.enabled is True
    assert config.gateway.status.auth_key == "status-secret"
    assert config.gateway.status.push.enabled is True
    assert config.gateway.status.push.mode == "guest"
    assert config.gateway.status.push.office_url == "https://office.example.com"
    assert config.gateway.status.push.join_key == "join-secret"
    assert config.gateway.status.push.agent_name == "hahobot-dev"
    assert config.gateway.status.push.timeout == 15


def test_gateway_status_main_push_config_allows_blank_join_key() -> None:
    config = Config.model_validate(
        {
            "gateway": {
                "status": {
                    "push": {
                        "enabled": True,
                        "mode": "main",
                        "officeUrl": "http://127.0.0.1:19000",
                        "timeout": 8,
                    }
                }
            }
        }
    )

    assert config.gateway.status.push.enabled is True
    assert config.gateway.status.push.mode == "main"
    assert config.gateway.status.push.join_key == ""
    assert config.gateway.status.push.office_url == "http://127.0.0.1:19000"


async def _call_route(
    app,
    method: str,
    path: str,
    *,
    cookies: dict[str, str] | None = None,
    data: dict[str, str] | list[tuple[str, str]] | None = None,
    headers: dict[str, str] | None = None,
):
    request_headers = dict(headers or {})
    if cookies:
        request_headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in cookies.items())

    request = make_mocked_request(method, path, headers=request_headers, app=app)
    if data is not None:
        form = MultiDictProxy(MultiDict(data))

        async def _post():
            return form

        request.post = _post  # type: ignore[method-assign]

    match = await app.router.resolve(request)
    match.add_app(app)
    request._match_info = match  # type: ignore[attr-defined]
    try:
        return await match.handler(request)
    except web.HTTPException as exc:
        return exc


@pytest.mark.asyncio
async def test_gateway_health_route_exists() -> None:
    app = create_http_app()
    request = make_mocked_request("GET", "/healthz", app=app)
    match = await app.router.resolve(request)

    assert match.route.resource.canonical == "/healthz"


@pytest.mark.asyncio
async def test_gateway_public_route_is_not_registered() -> None:
    app = create_http_app()
    request = make_mocked_request("GET", "/public/hello.txt", app=app)
    match = await app.router.resolve(request)

    assert match.http_exception.status == 404
    assert [resource.canonical for resource in app.router.resources()] == ["/healthz"]


@pytest.mark.asyncio
async def test_gateway_admin_route_returns_404_when_disabled(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    save_config(Config(), config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    response = await _call_route(app, "GET", "/admin")

    assert response.status == 404


@pytest.mark.asyncio
async def test_gateway_status_route_returns_404_when_disabled(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    save_config(Config(), config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    response = await _call_route(app, "GET", "/status")

    assert response.status == 404


@pytest.mark.asyncio
async def test_gateway_status_route_returns_tracker_snapshot_and_requires_auth(
    tmp_path: Path,
) -> None:
    from hahobot.star_office import StarOfficeStatusTracker

    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.status.enabled = True
    config.gateway.status.auth_key = "status-secret"
    save_config(config, config_path)

    tracker = StarOfficeStatusTracker()
    tracker.update(123, state="executing", detail="Running exec")

    app = create_http_app(
        config_path=config_path,
        workspace=workspace,
        star_office_tracker=tracker,
    )

    denied = await _call_route(app, "GET", "/status")
    assert denied.status == 401

    response = await _call_route(
        app,
        "GET",
        "/status",
        headers={"Authorization": "Bearer status-secret"},
    )
    assert response.status == 200

    payload = json.loads(response.text)
    assert payload["source"] == "hahobot"
    assert payload["state"] == "executing"
    assert payload["detail"] == "Running exec"
    assert payload["activeRuns"] == 1
    assert payload["updatedAt"]
    assert payload["updatedAtMs"] > 0


@pytest.mark.asyncio
async def test_status_only_html_without_workspace_survives_workspace_update(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config()
    config.gateway.status.enabled = True
    config.gateway.status.auth_key = "status-only"
    save_config(config, path)
    server = GatewayHttpServer("127.0.0.1", 0, config_path=path, workspace=None)
    route = "/status?format=html&lang=en"
    assert (await _call_route(server._app, "GET", route)).status == 401
    for update in (False, True):
        if update:
            server.update_runtime_workspace(tmp_path / "new-workspace")
        response = await _call_route(
            server._app, "GET", route, headers={"Authorization": "Bearer status-only"}
        )
        assert response.status == 200 and response.content_type == "text/html"
        assert "Uptime" in response.text
        assert str(tmp_path / "new-workspace") not in response.text
    assert [resource.canonical for resource in server._app.router.resources()] == [
        "/healthz",
        "/status",
    ]


@pytest.mark.asyncio
async def test_gateway_status_route_renders_html_status_page_for_browser_requests(
    tmp_path: Path,
) -> None:
    from hahobot.star_office import StarOfficeStatusTracker

    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    persona_dir = workspace / "personas" / "coder"
    persona_dir.mkdir(parents=True)
    (persona_dir / "PROFILE.md").write_text(
        "- Likes concise replies <!-- hahobot-meta: confidence=high last_verified=2026-04-01 -->\n",
        encoding="utf-8",
    )
    (persona_dir / "INSIGHTS.md").write_text(
        "- Respond best with short review loops <!-- hahobot-meta: confidence=medium -->\n",
        encoding="utf-8",
    )
    config = Config()
    config.gateway.status.enabled = True
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    config.gateway.webui.enabled = True
    save_config(config, config_path)

    star_tracker = StarOfficeStatusTracker()
    runtime_tracker = GatewayRuntimeStatusTracker(model="openrouter/sonnet")
    runtime_tracker.note_task_started(7, "整理最近的待办任务", persona="coder")
    runtime_tracker.note_task_finished(
        7,
        status="ok",
        current_step="Final response delivered",
        next_step="",
        response_preview="已经整理出最新任务清单。",
    )
    heartbeat = HeartbeatService(
        workspace=workspace,
        provider=MagicMock(),
        model="openrouter/sonnet",
        interval_s=600,
        enabled=True,
    )
    heartbeat._running = True
    heartbeat._set_status("ok", "最近一次 heartbeat 检测成功", checked=True)

    app = create_http_app(
        config_path=config_path,
        workspace=workspace,
        star_office_tracker=star_tracker,
        runtime_status_tracker=runtime_tracker,
        heartbeat_service=heartbeat,
    )

    response = await _call_route(
        app,
        "GET",
        "/status?format=html",
        headers={"Accept": "text/html"},
    )

    assert response.status == 200
    assert response.content_type == "text/html"
    assert "运行状态页" in response.text
    assert "正常运行" in response.text
    assert "连续运行时间" in response.text
    assert 'id="status-uptime-kpi"' in response.text
    assert 'data-started-at-ms="' in response.text
    assert "整理最近的待办任务" in response.text
    assert "Persona <code>coder</code>" in response.text
    assert "当前步骤: Final response delivered" in response.text
    assert "下一步: 暂无" in response.text
    assert "当前 Memory Layer" in response.text
    assert "当前 persona <code>coder</code>" in response.text
    assert "PROFILE.md" in response.text
    assert "INSIGHTS.md" in response.text
    assert "1 条带 metadata" in response.text
    assert "1 条带 last_verified" in response.text
    assert "hahobot-meta: confidence=high last_verified=YYYY-MM-DD" in response.text
    assert "openrouter/sonnet" in response.text
    assert "最近一次成功" in response.text
    assert 'href="/app"' in response.text
    assert 'href="/app/settings"' in response.text
    assert 'href="/status"' in response.text

    english = await _call_route(
        app, "GET", "/status?format=html&lang=en", cookies={"hahobot_admin_lang": "zh"}
    )
    assert '<html lang="en">' in english.text
    assert "Uptime" in english.text
    assert "Last check succeeded" in english.text
    assert "Current step: Final response delivered" in english.text
    assert "With metadata: 1" in english.text
    assert "最近一次成功" not in english.text
    assert english.cookies["hahobot_admin_lang"].value == "en"
    remembered = await _call_route(
        app, "GET", "/status?format=html", cookies={"hahobot_admin_lang": "en"}
    )
    assert '<html lang="en">' in remembered.text

    moved_workspace = tmp_path / "new-workspace"
    admin_mod.update_admin_runtime_workspace(app, moved_workspace)
    updated_page = await _call_route(app, "GET", "/status?format=html")
    assert str(moved_workspace) in updated_page.text
    assert str(workspace) not in updated_page.text


@pytest.mark.asyncio
async def test_admin_request_shares_one_config_snapshot_and_picks_up_key_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hahobot.gateway.admin.request_config import _load_current_config
    from hahobot.gateway.admin.security import _build_session_cookie

    path = tmp_path / "config.json"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "original"
    save_config(config, path)
    app = create_http_app(config_path=path, workspace=tmp_path / "workspace")
    loader = MagicMock(wraps=load_runtime_config)
    monkeypatch.setattr("hahobot.gateway.admin.request_config.load_runtime_config", loader)
    cookies = {"hahobot_admin_session": _build_session_cookie("original")}

    page = await _call_route(app, "GET", "/admin", cookies=cookies)
    assert page.status == 200
    loader.assert_called_once_with(path)
    config.gateway.admin.auth_key = "rotated"
    save_config(config, path)
    denied = await _call_route(app, "GET", "/admin", cookies=cookies)
    assert denied.status == 302
    assert loader.call_count == 2

    # A save followed by an inline reload-error page shares the same request.
    # Its form and auth checks must see the newly written configuration.
    request = make_mocked_request("POST", "/admin/config", app=app)
    assert _load_current_config(request).gateway.admin.auth_key == "rotated"
    admin_mod.base._save_raw_config_data(request, {"gateway": {"admin": {"authKey": "new"}}})
    assert _load_current_config(request).gateway.admin.auth_key == "new"


@pytest.mark.asyncio
async def test_gateway_admin_uses_default_chinese_theme_and_visual_config_save(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    reload_calls: list[str] = []
    restart_calls: list[str] = []

    async def _reload_runtime() -> None:
        reload_calls.append("called")

    async def _restart_runtime() -> None:
        restart_calls.append("called")

    app = create_http_app(
        config_path=config_path,
        workspace=workspace,
        reload_runtime=_reload_runtime,
        restart_runtime=_restart_runtime,
    )

    response = await _call_route(app, "GET", "/admin")
    assert response.status == 302
    assert response.headers["Location"].startswith("/admin/login")

    bad_login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "wrong", "next": "/admin"},
    )
    assert bad_login.status == 200
    assert "授权密钥错误" in bad_login.text

    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    assert login.status == 302
    assert login.headers["Location"] == "/admin"
    cookie = login.cookies["hahobot_admin_session"].value

    config_page = await _call_route(
        app,
        "GET",
        "/admin/config",
        cookies={"hahobot_admin_session": cookie},
    )
    assert config_page.status == 200
    assert "配置编辑" in config_page.text
    assert "/admin/commands" in config_page.text
    assert 'name="agents_defaults_model"' in config_page.text
    # Model picker: free-text input + fetch-from-provider datalist button.
    assert "data-model-field" in config_page.text
    assert "data-fetch-models" in config_page.text
    assert 'list="agents_defaults_model__models"' in config_page.text
    assert "获取模型" in config_page.text
    assert 'name="agents_defaults_provider_pool_strategy"' in config_page.text
    assert 'name="agents_defaults_provider_pool_targets_provider"' in config_page.text
    assert 'name="agents_defaults_provider_pool_targets_model"' in config_page.text
    assert 'name="agents_defaults_tool_hint_max_length"' in config_page.text
    assert 'name="providers_openrouter_api_key"' in config_page.text
    assert 'name="providers_custom_extra_headers"' in config_page.text
    assert 'name="providers_ollama_api_base"' in config_page.text
    assert 'name="gateway_status_enabled"' in config_page.text
    assert 'name="gateway_status_auth_key"' in config_page.text
    assert 'name="gateway_status_push_enabled"' in config_page.text
    assert 'name="gateway_status_push_mode"' in config_page.text
    assert 'name="gateway_status_push_office_url"' in config_page.text
    assert 'name="gateway_status_push_join_key"' in config_page.text
    assert 'name="gateway_status_push_agent_name"' in config_page.text
    assert 'name="gateway_status_push_timeout"' in config_page.text
    assert "常用渠道凭据" in config_page.text
    assert 'data-channel-group="whatsapp"' in config_page.text
    assert 'data-channel-group="telegram"' in config_page.text
    assert 'data-channel-group="matrix"' in config_page.text
    assert 'data-channel-group="weixin"' in config_page.text
    assert 'name="channels_whatsapp_bridge_url"' in config_page.text
    assert 'name="channels_whatsapp_bridge_token"' in config_page.text
    assert 'name="channels_telegram_token"' in config_page.text
    assert 'name="channels_telegram_proxy"' in config_page.text
    assert 'name="channels_telegram_stream_edit_interval"' in config_page.text
    assert 'name="channels_discord_proxy"' in config_page.text
    assert 'name="channels_discord_proxy_username"' in config_page.text
    assert 'name="channels_discord_proxy_password"' in config_page.text
    assert 'name="channels_discord_streaming"' in config_page.text
    assert 'name="channels_discord_read_receipt_emoji"' in config_page.text
    assert 'name="channels_discord_working_emoji"' in config_page.text
    assert 'name="channels_discord_working_emoji_delay"' in config_page.text
    assert 'name="channels_matrix_homeserver"' in config_page.text
    assert 'name="channels_weixin_allow_from"' in config_page.text
    assert 'name="channels_weixin_token"' in config_page.text
    assert 'name="channels_weixin_poll_timeout"' in config_page.text
    assert 'name="tools_exec_enable"' in config_page.text
    assert 'name="tools_exec_confirmation_mode"' in config_page.text
    assert 'name="tools_exec_timeout"' in config_page.text
    assert 'name="tools_exec_path_append"' in config_page.text
    assert 'name="tools_exec_allowed_env_keys"' in config_page.text
    assert 'name="tools_exec_sandbox"' in config_page.text
    assert 'data-provider-group="openrouter"' in config_page.text
    assert 'data-provider-group="custom"' in config_page.text
    assert "data-provider-pool-editor" in config_page.text
    assert "data-provider-pool-move-up" in config_page.text
    assert "data-provider-pool-move-down" in config_page.text
    assert 'name="tools_mcp_memorix_enabled"' in config_page.text
    assert 'name="memory_user_backend"' in config_page.text
    assert 'name="memory_user_sqlite_top_k"' in config_page.text
    assert 'name="memory_user_sqlite_max_context_chars"' in config_page.text
    assert 'name="memory_user_sqlite_max_fragment_chars"' in config_page.text
    for field_name in (
        "memory_shared_enabled",
        "memory_shared_provider",
        "memory_shared_base_url",
        "memory_shared_api_key",
        "memory_shared_user_id",
        "memory_shared_agent_id",
        "memory_shared_project_id",
        "memory_shared_device_id",
        "memory_shared_persona_enabled",
        "memory_shared_persona_user_id_prefix",
        "memory_shared_global_write_mode",
        "memory_shared_read_enabled",
        "memory_shared_write_enabled",
        "memory_shared_top_k",
        "memory_shared_max_context_chars",
        "memory_shared_timeout_seconds",
        "memory_shared_write_timeout_seconds",
        "memory_shared_snapshot_refresh_seconds",
    ):
        assert f'name="{field_name}"' in config_page.text
    assert 'action="/admin/memory/migrate-legacy"' in config_page.text
    assert "立即迁移旧片段" in config_page.text
    assert 'name="channels_transcription_provider"' in config_page.text
    assert "tooltip-anchor" in config_page.text
    assert "默认工作区路径" in config_page.text
    assert "工具调用提示的最大显示长度" in config_page.text
    assert "用户记忆" in config_page.text
    assert "共享记忆（Mem0）" in config_page.text
    assert "Memorix MCP" in config_page.text
    assert "Star Office 推送" in config_page.text
    assert "Shell 执行" in config_page.text
    assert "可热重载" in config_page.text
    assert "需重启" in config_page.text
    assert (
        'agents.defaults.workspace</span><span class="pill hot">可热重载</span>' in config_page.text
    )
    assert 'memory.shared.enabled</span><span class="pill hot">可热重载</span>' in config_page.text
    assert (
        'agents.defaults.provider</span><span class="pill restart">需重启</span>'
        in config_page.text
    )
    assert 'href="/admin/assets/admin.css"' in config_page.text

    commands_page = await _call_route(
        app,
        "GET",
        "/admin/commands",
        cookies={"hahobot_admin_session": cookie},
    )
    assert commands_page.status == 200
    assert "命令总览" in commands_page.text
    assert "命令列表" in commands_page.text
    assert "/language" in commands_page.text
    assert "/skill derive" in commands_page.text
    assert "/skill supersede" in commands_page.text
    assert "/skill supersede remove" in commands_page.text
    assert "/skill supersede clear" in commands_page.text
    assert "/skill update" in commands_page.text
    assert "/restart" in commands_page.text
    assert "/update" in commands_page.text
    assert "data-command-browser" in commands_page.text
    assert 'data-command-target="command-help"' in commands_page.text
    assert 'data-command-panel="command-help"' in commands_page.text

    save_resp = await _call_route(
        app,
        "POST",
        "/admin/config",
        cookies={"hahobot_admin_session": cookie},
        data=[
            ("mode", "visual"),
            ("__bool_fields", "tools_mcp_memorix_enabled"),
            ("__bool_fields", "gateway_status_enabled"),
            ("__bool_fields", "gateway_status_push_enabled"),
            ("__bool_fields", "channels_telegram_enabled"),
            ("__bool_fields", "channels_discord_streaming"),
            ("__bool_fields", "channels_weixin_enabled"),
            ("__bool_fields", "tools_exec_enable"),
            ("__bool_fields", "memory_shared_enabled"),
            ("__bool_fields", "memory_shared_persona_enabled"),
            ("__bool_fields", "memory_shared_read_enabled"),
            ("__bool_fields", "memory_shared_write_enabled"),
            ("gateway_status_enabled", "1"),
            ("gateway_status_auth_key", "status-secret"),
            ("gateway_status_push_enabled", "1"),
            ("gateway_status_push_mode", "guest"),
            ("gateway_status_push_office_url", "https://office.example.com"),
            ("gateway_status_push_join_key", "join-secret"),
            ("gateway_status_push_agent_name", "hahobot-dev"),
            ("gateway_status_push_timeout", "12"),
            ("channels_whatsapp_bridge_url", "ws://localhost:3301"),
            ("channels_whatsapp_bridge_token", "wa-bridge-token"),
            ("channels_telegram_enabled", "1"),
            ("channels_telegram_token", "tg-admin-token"),
            ("channels_telegram_proxy", "socks5://127.0.0.1:1080"),
            ("channels_telegram_stream_edit_interval", "0.35"),
            ("channels_discord_proxy", "socks5://127.0.0.1:1090"),
            ("channels_discord_proxy_username", "discord-user"),
            ("channels_discord_proxy_password", "discord-pass"),
            ("channels_discord_streaming", "1"),
            ("channels_discord_read_receipt_emoji", "✅"),
            ("channels_discord_working_emoji", "🛠️"),
            ("channels_discord_working_emoji_delay", "1.5"),
            ("channels_matrix_homeserver", "https://matrix.example.com"),
            ("channels_matrix_user_id", "@hahobot:example.com"),
            ("channels_weixin_enabled", "1"),
            ("channels_weixin_allow_from", "wxid_alpha, wxid_beta"),
            ("channels_weixin_token", "wx-token"),
            ("channels_weixin_route_tag", "blue-route"),
            ("channels_weixin_state_dir", "/tmp/hahobot-weixin"),
            ("channels_weixin_poll_timeout", "42"),
            ("channels_transcription_provider", "openai"),
            ("tools_mcp_memorix_enabled", "1"),
            ("tools_mcp_memorix_type", "streamableHttp"),
            ("tools_mcp_memorix_url", "http://127.0.0.1:3211/mcp"),
            ("tools_mcp_memorix_tool_timeout", "75"),
            ("agents_defaults_model", "openai/gpt-4.1"),
            ("agents_defaults_provider_pool_strategy", "failover"),
            ("agents_defaults_provider_pool_targets_provider", "openrouter"),
            ("agents_defaults_provider_pool_targets_model", "openai/gpt-4.1"),
            ("agents_defaults_provider_pool_targets_provider", "deepseek"),
            ("agents_defaults_provider_pool_targets_model", "deepseek-chat"),
            ("providers_openrouter_api_key", "sk-or-v1-admin"),
            ("providers_openrouter_api_base", "https://openrouter.ai/api/v1"),
            ("providers_deepseek_api_key", "sk-deepseek-admin"),
            ("providers_deepseek_api_base", "https://api.deepseek.com"),
            ("providers_custom_api_key", "custom-admin-key"),
            ("providers_custom_api_base", "https://custom.example.com/v1"),
            ("providers_custom_extra_headers", '{"APP-Code":"admin-demo"}'),
            ("providers_ollama_api_base", "http://localhost:11434/v1"),
            ("providers_vllm_api_base", "http://localhost:8000"),
            ("tools_exec_timeout", "90"),
            ("tools_exec_confirmation_mode", "allow"),
            ("tools_exec_path_append", "/usr/local/bin:/usr/sbin"),
            ("tools_exec_allowed_env_keys", "JAVA_HOME, GOPATH"),
            ("tools_exec_sandbox", "bwrap"),
            ("memory_shared_enabled", "1"),
            ("memory_shared_provider", "mem0"),
            ("memory_shared_base_url", "https://mem0.home.example"),
            ("memory_shared_api_key", "mem0-admin-key"),
            ("memory_shared_user_id", "hua-global-v1"),
            ("memory_shared_agent_id", "hahobot"),
            ("memory_shared_project_id", "HuaGCS/Hahobot"),
            ("memory_shared_device_id", "workstation"),
            ("memory_shared_persona_enabled", "1"),
            ("memory_shared_persona_user_id_prefix", "hua-private"),
            ("memory_shared_global_write_mode", "user_only"),
            ("memory_shared_read_enabled", "1"),
            ("memory_shared_top_k", "12"),
            ("memory_shared_max_context_chars", "6000"),
            ("memory_shared_timeout_seconds", "7.5"),
            ("memory_shared_write_timeout_seconds", "120"),
            ("memory_shared_snapshot_refresh_seconds", "1800"),
            ("channels_voice_reply_provider", "sovits"),
            ("channels_voice_reply_sovits_api_url", "http://127.0.0.1:9880"),
            ("gateway_admin_auth_key", "secret-key"),
        ],
    )
    assert save_resp.status == 302
    assert save_resp.headers["Location"] == "/admin/config?saved=1&reloaded=1"
    assert reload_calls == ["called"]

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["agents"]["defaults"]["model"] == "openai/gpt-4.1"
    assert saved["channels"]["voiceReply"]["provider"] == "sovits"
    assert saved["channels"]["voiceReply"]["sovitsApiUrl"] == "http://127.0.0.1:9880"
    assert saved["tools"]["mcpServers"]["memorix"]["type"] == "streamableHttp"
    assert saved["tools"]["mcpServers"]["memorix"]["command"] == "memorix"
    assert saved["gateway"]["status"]["enabled"] is True
    assert saved["gateway"]["status"]["authKey"] == "status-secret"
    assert saved["gateway"]["status"]["push"]["enabled"] is True
    assert saved["gateway"]["status"]["push"]["mode"] == "guest"
    assert saved["gateway"]["status"]["push"]["officeUrl"] == "https://office.example.com"
    assert saved["gateway"]["status"]["push"]["joinKey"] == "join-secret"
    assert saved["gateway"]["status"]["push"]["agentName"] == "hahobot-dev"
    assert saved["gateway"]["status"]["push"]["timeout"] == 12
    assert saved["channels"]["whatsapp"]["bridgeUrl"] == "ws://localhost:3301"
    assert saved["channels"]["whatsapp"]["bridgeToken"] == "wa-bridge-token"
    assert saved["channels"]["telegram"]["enabled"] is True
    assert saved["channels"]["telegram"]["token"] == "tg-admin-token"
    assert saved["channels"]["telegram"]["proxy"] == "socks5://127.0.0.1:1080"
    assert saved["channels"]["telegram"]["streamEditInterval"] == 0.35
    assert saved["channels"]["discord"]["proxy"] == "socks5://127.0.0.1:1090"
    assert saved["channels"]["discord"]["proxyUsername"] == "discord-user"
    assert saved["channels"]["discord"]["proxyPassword"] == "discord-pass"
    assert saved["channels"]["discord"]["streaming"] is True
    assert saved["channels"]["discord"]["readReceiptEmoji"] == "✅"
    assert saved["channels"]["discord"]["workingEmoji"] == "🛠️"
    assert saved["channels"]["discord"]["workingEmojiDelay"] == 1.5
    assert saved["channels"]["matrix"]["homeserver"] == "https://matrix.example.com"
    assert saved["channels"]["matrix"]["userId"] == "@hahobot:example.com"
    assert saved["channels"]["weixin"]["enabled"] is True
    assert saved["channels"]["weixin"]["allowFrom"] == ["wxid_alpha", "wxid_beta"]
    assert saved["channels"]["weixin"]["token"] == "wx-token"
    assert saved["channels"]["weixin"]["routeTag"] == "blue-route"
    assert saved["channels"]["weixin"]["stateDir"] == "/tmp/hahobot-weixin"
    assert saved["channels"]["weixin"]["pollTimeout"] == 42
    assert saved["channels"]["transcriptionProvider"] == "openai"
    assert saved["tools"]["exec"]["enable"] is False
    assert saved["tools"]["exec"]["timeout"] == 90
    assert saved["tools"]["exec"]["confirmationMode"] == "allow"
    assert saved["tools"]["exec"]["pathAppend"] == "/usr/local/bin:/usr/sbin"
    assert saved["tools"]["exec"]["allowedEnvKeys"] == ["JAVA_HOME", "GOPATH"]
    assert saved["tools"]["exec"]["sandbox"] == "bwrap"
    assert saved["memory"]["shared"] == {
        "enabled": True,
        "provider": "mem0",
        "baseUrl": "https://mem0.home.example",
        "apiKey": "mem0-admin-key",
        "userId": "hua-global-v1",
        "agentId": "hahobot",
        "projectId": "HuaGCS/Hahobot",
        "deviceId": "workstation",
        "personaEnabled": True,
        "personaUserIdPrefix": "hua-private",
        "globalWriteMode": "user_only",
        "readEnabled": True,
        "writeEnabled": False,
        "topK": 12,
        "maxContextChars": 6000,
        "timeoutSeconds": 7.5,
        "writeTimeoutSeconds": 120.0,
        "snapshotRefreshSeconds": 1800,
    }
    assert saved["tools"]["mcpServers"]["memorix"]["args"] == ["serve"]
    assert saved["tools"]["mcpServers"]["memorix"]["url"] == "http://127.0.0.1:3211/mcp"
    assert saved["tools"]["mcpServers"]["memorix"]["toolTimeout"] == 75
    assert saved["providers"]["openrouter"]["apiKey"] == "sk-or-v1-admin"
    assert saved["providers"]["openrouter"]["apiBase"] == "https://openrouter.ai/api/v1"
    assert saved["providers"]["deepseek"]["apiKey"] == "sk-deepseek-admin"
    assert saved["providers"]["deepseek"]["apiBase"] == "https://api.deepseek.com"
    assert saved["providers"]["custom"]["apiKey"] == "custom-admin-key"
    assert saved["providers"]["custom"]["apiBase"] == "https://custom.example.com/v1"
    assert saved["providers"]["custom"]["extraHeaders"] == {"APP-Code": "admin-demo"}
    assert saved["providers"]["ollama"]["apiBase"] == "http://localhost:11434/v1"
    assert saved["providers"]["vllm"]["apiBase"] == "http://localhost:8000"
    assert saved["agents"]["defaults"]["providerPool"]["strategy"] == "failover"
    assert saved["agents"]["defaults"]["providerPool"]["targets"] == [
        {"provider": "openrouter", "model": "openai/gpt-4.1"},
        {"provider": "deepseek", "model": "deepseek-chat"},
    ]

    restart_config_page = await _call_route(
        app,
        "GET",
        "/admin/config",
        cookies={"hahobot_admin_session": cookie},
    )
    assert restart_config_page.status == 200
    assert "配置需要重启生效" in restart_config_page.text
    assert 'action="/admin/restart"' in restart_config_page.text
    assert "providers.openrouter.apiKey" in restart_config_page.text
    assert "channels.telegram.token" in restart_config_page.text
    assert "hahobot gateway --config" in restart_config_page.text

    restart_response = await _call_route(
        app,
        "POST",
        "/admin/restart",
        cookies={"hahobot_admin_session": cookie},
    )
    assert restart_response.status == 200
    assert restart_calls == ["called"]
    assert "正在重启当前 gateway" in restart_response.text
    assert "hahobot gateway --config" in restart_response.text

    overview_page = await _call_route(
        app,
        "GET",
        "/admin",
        cookies={"hahobot_admin_session": cookie},
    )
    assert overview_page.status == 200
    assert "providerPool/failover" in overview_page.text
    assert "openrouter, deepseek" in overview_page.text


@pytest.mark.asyncio
async def test_admin_restart_guidance_distinguishes_serve_and_hot_reload(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin/config"},
    )
    cookie = login.cookies["hahobot_admin_session"].value
    cookies = {"hahobot_admin_session": cookie, "hahobot_admin_lang": "en"}

    serve_data = config.model_dump(mode="json", by_alias=True)
    serve_data["api"]["port"] = config.api.port + 1
    save_serve = await _call_route(
        app,
        "POST",
        "/admin/config",
        cookies=cookies,
        data={"mode": "raw", "config_json": json.dumps(serve_data)},
    )
    assert save_serve.status == 302

    serve_page = await _call_route(app, "GET", "/admin/config", cookies=cookies)
    assert serve_page.status == 200
    assert "Separate serve process" in serve_page.text
    assert "api.port" in serve_page.text
    assert "hahobot serve --config" in serve_page.text
    assert 'action="/admin/restart"' not in serve_page.text

    hot_data = config.model_dump(mode="json", by_alias=True)
    hot_data["agents"]["defaults"]["model"] = "openai/gpt-hot-reload"
    save_hot = await _call_route(
        app,
        "POST",
        "/admin/config",
        cookies=cookies,
        data={"mode": "raw", "config_json": json.dumps(hot_data)},
    )
    assert save_hot.status == 302

    hot_page = await _call_route(app, "GET", "/admin/config", cookies=cookies)
    assert hot_page.status == 200
    assert "Restart required" not in hot_page.text
    assert "Separate serve process" not in hot_page.text


@pytest.mark.asyncio
async def test_gateway_admin_hermes_style_pages_render_sessions_skills_and_cron(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    manager = SessionManager(workspace)
    session = manager.get_or_create("cli:alpha")
    session.metadata["persona"] = "Aria"
    session.add_message("user", "hello admin")
    session.add_message("assistant", "hi there")
    manager.save(session)

    cron_dir = workspace / "cron"
    cron_dir.mkdir(parents=True)
    (cron_dir / "jobs.json").write_text(
        json.dumps(
            {
                "version": 1,
                "jobs": [
                    {
                        "id": "job-1",
                        "name": "daily-check",
                        "enabled": True,
                        "schedule": {
                            "kind": "cron",
                            "expr": "*/15 * * * *",
                            "tz": "Asia/Shanghai",
                        },
                        "payload": {"message": "summarize pending items"},
                        "state": {"nextRunAtMs": 1760000000000},
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        cookies={"hahobot_admin_lang": "en"},
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    assert login.status == 302
    cookie = login.cookies["hahobot_admin_session"].value
    cookies = {"hahobot_admin_session": cookie, "hahobot_admin_lang": "en"}

    overview_page = await _call_route(app, "GET", "/admin", cookies=cookies)
    assert overview_page.status == 200
    assert "Recent Sessions" in overview_page.text
    assert "/admin/sessions" in overview_page.text
    assert "/admin/skills" in overview_page.text
    assert "/admin/cron" in overview_page.text

    sessions_page = await _call_route(app, "GET", "/admin/sessions", cookies=cookies)
    assert sessions_page.status == 200
    assert "Saved Sessions" in sessions_page.text
    assert "cli:alpha" in sessions_page.text
    assert "Aria" in sessions_page.text
    assert "hello admin" in sessions_page.text

    skills_page = await _call_route(app, "GET", "/admin/skills", cookies=cookies)
    assert skills_page.status == 200
    assert "Workspace and Built-in Skills" in skills_page.text
    assert "Built-in skills" in skills_page.text
    assert "llm-wiki" in skills_page.text

    cron_page = await _call_route(app, "GET", "/admin/cron", cookies=cookies)
    assert cron_page.status == 200
    assert "Workspace Cron Store" in cron_page.text
    assert "daily-check" in cron_page.text
    assert "*/15 * * * *" in cron_page.text
    assert "summarize pending items" in cron_page.text


@pytest.mark.asyncio
async def test_gateway_admin_login_sets_hahobot_and_expires_legacy_cookie_names(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)

    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )

    assert login.status == 302
    assert login.cookies["hahobot_admin_session"].value
    assert login.cookies["nanobot_admin_session"]["max-age"] == "0"


@pytest.mark.asyncio
async def test_gateway_admin_language_switch_and_raw_json_editor(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)

    login_page = await _call_route(app, "GET", "/admin/login?lang=en")
    assert login_page.status == 200
    assert "Admin Login" in login_page.text
    assert login_page.cookies["hahobot_admin_lang"].value == "en"

    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        cookies={"hahobot_admin_lang": "en"},
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    assert login.status == 302
    session_cookie = login.cookies["hahobot_admin_session"].value

    config_page = await _call_route(
        app,
        "GET",
        "/admin/config",
        cookies={"hahobot_admin_session": session_cookie, "hahobot_admin_lang": "en"},
    )
    assert config_page.status == 200
    assert "Config Editor" in config_page.text
    assert 'class="lang-menu"' in config_page.text
    assert 'class="lang-trigger"' in config_page.text
    assert 'role="menuitemradio"' in config_page.text
    assert 'aria-checked="true"' in config_page.text
    assert "lang-switch" not in config_page.text
    assert "/admin/commands" in config_page.text
    assert "Advanced JSON editor" in config_page.text
    assert "Default workspace path" in config_page.text
    assert "Maximum visible length for one tool-call hint" in config_page.text
    assert "Common channel credentials" in config_page.text
    assert 'name="agents_defaults_provider_pool_strategy"' in config_page.text
    assert 'name="agents_defaults_provider_pool_targets_provider"' in config_page.text
    assert 'name="agents_defaults_provider_pool_targets_model"' in config_page.text
    assert 'name="agents_defaults_tool_hint_max_length"' in config_page.text
    assert 'name="providers_openrouter_api_key"' in config_page.text
    assert 'name="providers_custom_extra_headers"' in config_page.text
    assert 'name="gateway_status_push_mode"' in config_page.text
    assert 'data-provider-group="openrouter"' in config_page.text
    assert 'data-provider-group="custom"' in config_page.text
    assert 'data-channel-group="telegram"' in config_page.text
    assert 'data-channel-group="weixin"' in config_page.text
    assert 'name="channels_telegram_token"' in config_page.text
    assert 'name="channels_weixin_allow_from"' in config_page.text
    assert "data-provider-pool-move-up" in config_page.text
    assert "data-provider-pool-move-down" in config_page.text
    assert "Memorix MCP" in config_page.text
    assert "User Memory" in config_page.text
    assert 'name="tools_mcp_memorix_enabled"' in config_page.text
    assert 'name="memory_user_backend"' in config_page.text
    assert 'name="memory_user_sqlite_top_k"' in config_page.text
    assert "Hot reload" in config_page.text
    assert "Requires restart" in config_page.text
    assert (
        'agents.defaults.workspace</span><span class="pill hot">Hot reload</span>'
        in config_page.text
    )
    assert (
        'agents.defaults.provider</span><span class="pill restart">Requires restart</span>'
        in config_page.text
    )

    commands_page = await _call_route(
        app,
        "GET",
        "/admin/commands",
        cookies={"hahobot_admin_session": session_cookie, "hahobot_admin_lang": "en"},
    )
    assert commands_page.status == 200
    assert "Command Reference" in commands_page.text
    assert "Command list" in commands_page.text
    assert "/language" in commands_page.text
    assert "/mcp list" in commands_page.text
    assert "Supported forms" in commands_page.text
    assert "data-command-browser" in commands_page.text
    assert 'data-command-target="command-help"' in commands_page.text
    assert 'data-command-panel="command-help"' in commands_page.text

    updated = json.loads(config_path.read_text(encoding="utf-8"))
    updated["agents"]["defaults"]["model"] = "openai/gpt-5-mini"
    updated["gateway"]["host"] = "127.0.0.1"
    save_resp = await _call_route(
        app,
        "POST",
        "/admin/config",
        cookies={"hahobot_admin_session": session_cookie, "hahobot_admin_lang": "en"},
        data={
            "mode": "raw",
            "config_json": json.dumps(updated, ensure_ascii=False, indent=2),
        },
    )
    assert save_resp.status == 302
    assert save_resp.headers["Location"] == "/admin/config?saved=1"

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["agents"]["defaults"]["model"] == "openai/gpt-5-mini"
    assert saved["gateway"]["host"] == "127.0.0.1"


@pytest.mark.parametrize("mode", ["raw", "visual"])
async def test_gateway_admin_edits_keep_env_references_and_reload_resolved_values(
    mode: str, tmp_path: Path, monkeypatch
) -> None:
    path = tmp_path / "config.json"
    monkeypatch.setenv("INSTANCE_KEY", "resolved-for-this-instance")
    monkeypatch.setenv("EFFORT", "medium")
    monkeypatch.setenv("NANOBOT_PROVIDERS__OPENAI__API_KEY", "from-process-only")
    raw = {
        "agents": {"defaults": {"reasoningEffort": "${EFFORT}", "memoryWindow": 20}},
        "gateway": {
            "admin": {"enabled": True, "authKey": "${INSTANCE_KEY}"},
            "status": {"enabled": True, "authKey": "${INSTANCE_KEY}"},
        },
        "api": {"authKey": "${INSTANCE_KEY}"},
        "providers": {"custom": {"apiKey": "${INSTANCE_KEY}"}},
        "tools": {
            "mcpServers": {"memorix": {"headers": {"Authorization": "Bearer ${INSTANCE_KEY}"}}}
        },
    }
    path.write_text(json.dumps(raw))
    reloaded = []

    async def reload():
        reloaded.append(load_runtime_config(path))

    app = create_http_app(config_path=path, workspace=tmp_path, reload_runtime=reload)
    denied = await _call_route(
        app, "GET", "/status", headers={"Authorization": "Bearer ${INSTANCE_KEY}"}
    )
    assert denied.status == 401
    allowed = await _call_route(
        app, "GET", "/status", headers={"Authorization": "Bearer resolved-for-this-instance"}
    )
    assert allowed.status == 200
    login = await _call_route(
        app, "POST", "/admin/login", data={"auth_key": "resolved-for-this-instance"}
    )
    cookies = {"hahobot_admin_session": login.cookies["hahobot_admin_session"].value}
    page = await _call_route(app, "GET", "/admin/config", cookies=cookies)
    assert page.status == 200
    assert 'name="api_auth_key" value="${INSTANCE_KEY}"' in page.text
    assert 'value="${EFFORT}" selected' in page.text
    assert "resolved-for-this-instance" not in page.text
    assert "from-process-only" not in page.text
    assert 'class="card stack restart-card"' not in page.text

    if mode == "raw":
        raw["gateway"]["webui"] = {"title": "edited"}
        form = {"mode": mode, "config_json": json.dumps(raw)}
    else:
        form = {"mode": mode, "gateway_webui_title": "edited"}
    response = await _call_route(app, "POST", "/admin/config", cookies=cookies, data=form)
    assert response.status == 302
    assert len(reloaded) == 1
    runtime = reloaded[0]
    assert runtime.gateway.webui.title == "edited"
    assert runtime.api.auth_key == "resolved-for-this-instance"
    assert runtime.providers.openai.api_key == "from-process-only"
    assert runtime.tools.mcp_servers["memorix"].headers == {
        "Authorization": "Bearer resolved-for-this-instance"
    }
    saved_text = path.read_text()
    assert "resolved-for-this-instance" not in saved_text
    assert "from-process-only" not in saved_text
    saved = json.loads(saved_text)
    assert saved["providers"]["custom"]["apiKey"] == "${INSTANCE_KEY}"
    assert saved["gateway"]["admin"]["authKey"] == "${INSTANCE_KEY}"
    assert saved["tools"]["mcpServers"]["memorix"]["headers"] == {
        "Authorization": "Bearer ${INSTANCE_KEY}"
    }

    # Rotating a restart-required field's effective value changes the startup comparison.
    monkeypatch.setenv("INSTANCE_KEY", "rotated-instance-key")
    login = await _call_route(
        app, "POST", "/admin/login", data={"auth_key": "rotated-instance-key"}
    )
    cookies = {"hahobot_admin_session": login.cookies["hahobot_admin_session"].value}
    page = await _call_route(app, "GET", "/admin/config", cookies=cookies)
    assert "<code>api.authKey</code>" in page.text
    assert 'class="card stack restart-card"' in page.text
    assert "rotated-instance-key" not in page.text

    previous = path.read_bytes()
    monkeypatch.delenv("ABSENT_CONFIG_VALUE", raising=False)
    form = {"mode": "visual", "api_auth_key": "${ABSENT_CONFIG_VALUE}"}
    invalid = await _call_route(app, "POST", "/admin/config", cookies=cookies, data=form)
    assert "ABSENT_CONFIG_VALUE" in invalid.text
    assert path.read_bytes() == previous
    assert len(reloaded) == 1


async def test_gateway_config_raw_editor_for_required_settings_supplied_by_environment(
    tmp_path: Path, monkeypatch
) -> None:
    path = tmp_path / "config.json"
    raw = {
        "gateway": {
            "admin": {"enabled": True, "authKey": "test-key"},
            "status": {"push": {"enabled": True, "officeUrl": "https://office.test"}},
        }
    }
    monkeypatch.setenv("NANOBOT_GATEWAY__STATUS__PUSH__JOIN_KEY", "test-env-join-key")
    path.write_text(json.dumps(raw))
    app = create_http_app(config_path=path, workspace=tmp_path)
    login = await _call_route(app, "POST", "/admin/login", data={"auth_key": "test-key"})
    cookies = {"hahobot_admin_session": login.cookies["hahobot_admin_session"].value}
    page = await _call_route(app, "GET", "/admin/config", cookies=cookies)
    assert page.status == 200
    assert 'name="mode" value="raw"' in page.text
    assert 'name="mode" value="visual"' not in page.text
    assert "test-env-join-key" not in page.text
    raw["gateway"]["webui"] = {"title": "edited"}
    saved = await _call_route(
        app,
        "POST",
        "/admin/config",
        cookies=cookies,
        data={"mode": "raw", "config_json": json.dumps(raw)},
    )
    assert saved.status == 302
    assert json.loads(path.read_text()) == raw
    assert load_runtime_config(path).gateway.status.push.join_key == "test-env-join-key"


@pytest.mark.asyncio
async def test_gateway_admin_accepts_hahobot_cookie_names(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)

    login_page = await _call_route(app, "GET", "/admin/login?lang=en")
    assert login_page.cookies["hahobot_admin_lang"].value == "en"

    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        cookies={"hahobot_admin_lang": "en"},
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    session_cookie = login.cookies["hahobot_admin_session"].value

    config_page = await _call_route(
        app,
        "GET",
        "/admin/config",
        cookies={"hahobot_admin_session": session_cookie, "hahobot_admin_lang": "en"},
    )
    assert config_page.status == 200
    assert "Config Editor" in config_page.text


@pytest.mark.asyncio
async def test_gateway_admin_accepts_legacy_cookie_names(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)

    login_page = await _call_route(app, "GET", "/admin/login?lang=en")
    assert login_page.cookies["nanobot_admin_lang"]["max-age"] == "0"

    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        cookies={"nanobot_admin_lang": "en"},
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    session_cookie = login.cookies["hahobot_admin_session"].value

    config_page = await _call_route(
        app,
        "GET",
        "/admin/config",
        cookies={"nanobot_admin_session": session_cookie, "nanobot_admin_lang": "en"},
    )
    assert config_page.status == 200
    assert "Config Editor" in config_page.text


@pytest.mark.asyncio
async def test_gateway_admin_provider_group_summaries_are_compact_and_safe(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    config.providers.openrouter.api_key = "sk-or-v1-summary"
    config.providers.openrouter.api_base = "https://openrouter.ai/api/v1"
    config.providers.custom.api_key = "custom-summary-key"
    config.providers.custom.api_base = "https://custom.example.com/v1"
    config.providers.custom.extra_headers = {"APP-Code": "demo", "X-Tenant": "team-a"}
    config.providers.ollama.api_base = "http://localhost:11434/v1"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        cookies={"hahobot_admin_lang": "en"},
        data={"auth_key": "secret-key", "next": "/admin/config"},
    )
    assert login.status == 302
    session_cookie = login.cookies["hahobot_admin_session"].value

    config_page = await _call_route(
        app,
        "GET",
        "/admin/config",
        cookies={"hahobot_admin_session": session_cookie, "hahobot_admin_lang": "en"},
    )
    assert config_page.status == 200
    assert 'data-provider-group-meta="openrouter"' in config_page.text
    assert 'data-provider-group-meta="custom"' in config_page.text
    assert 'data-provider-group-meta="ollama"' in config_page.text

    openrouter_summary = re.search(
        r'data-provider-group="openrouter"[^>]*>\s*<summary>(.*?)</summary>',
        config_page.text,
        re.S,
    )
    assert openrouter_summary is not None
    assert "API key" in openrouter_summary.group(1)
    assert "openrouter.ai/api/v1" in openrouter_summary.group(1)
    assert "sk-or-v1-summary" not in openrouter_summary.group(1)

    custom_summary = re.search(
        r'data-provider-group="custom"[^>]*>\s*<summary>(.*?)</summary>',
        config_page.text,
        re.S,
    )
    assert custom_summary is not None
    assert "API key" in custom_summary.group(1)
    assert "custom.example.com/v1" in custom_summary.group(1)
    assert "2 headers" in custom_summary.group(1)
    assert "custom-summary-key" not in custom_summary.group(1)

    ollama_summary = re.search(
        r'data-provider-group="ollama"[^>]*>\s*<summary>(.*?)</summary>',
        config_page.text,
        re.S,
    )
    assert ollama_summary is not None
    assert "localhost:11434/v1" in ollama_summary.group(1)


@pytest.mark.asyncio
async def test_gateway_admin_visual_empty_provider_pool_targets_remove_pool(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config.model_validate(
        {
            "gateway": {"admin": {"enabled": True, "authKey": "secret-key"}},
            "agents": {
                "defaults": {
                    "providerPool": {
                        "strategy": "failover",
                        "targets": [
                            {"provider": "openrouter", "model": "openai/gpt-4o-mini"},
                        ],
                    }
                }
            },
        }
    )
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    save_resp = await _call_route(
        app,
        "POST",
        "/admin/config",
        cookies={"hahobot_admin_session": cookie},
        data=[
            ("mode", "visual"),
            ("agents_defaults_provider_pool_strategy", "failover"),
            ("agents_defaults_provider_pool_targets_provider", ""),
            ("agents_defaults_provider_pool_targets_model", ""),
            ("gateway_admin_auth_key", "secret-key"),
        ],
    )
    assert save_resp.status == 302

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert "providerPool" not in saved["agents"]["defaults"]


@pytest.mark.asyncio
async def test_gateway_admin_visual_provider_pool_row_requires_provider(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    response = await _call_route(
        app,
        "POST",
        "/admin/config",
        cookies={"hahobot_admin_session": cookie},
        data=[
            ("mode", "visual"),
            ("agents_defaults_provider_pool_strategy", "failover"),
            ("agents_defaults_provider_pool_targets_provider", ""),
            ("agents_defaults_provider_pool_targets_model", "deepseek-chat"),
            ("gateway_admin_auth_key", "secret-key"),
        ],
    )

    assert response.status == 200
    assert "providerPool target" in response.text

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert "providerPool" not in saved["agents"]["defaults"]


@pytest.mark.asyncio
async def test_gateway_admin_channel_cards_preserve_multi_instance_config(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config.model_validate(
        {
            "gateway": {"admin": {"enabled": True, "authKey": "secret-key"}},
            "channels": {
                "telegram": {
                    "enabled": True,
                    "instances": [
                        {
                            "name": "primary",
                            "enabled": True,
                            "token": "instance-token",
                            "proxy": "socks5://127.0.0.1:7890",
                        }
                    ],
                }
            },
        }
    )
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        cookies={"hahobot_admin_lang": "en"},
        data={"auth_key": "secret-key", "next": "/admin/config"},
    )
    assert login.status == 302
    cookie = login.cookies["hahobot_admin_session"].value

    config_page = await _call_route(
        app,
        "GET",
        "/admin/config",
        cookies={"hahobot_admin_session": cookie, "hahobot_admin_lang": "en"},
    )
    assert config_page.status == 200
    assert 'data-channel-group="telegram"' in config_page.text
    telegram_group = re.search(
        r'<details class="provider-group" data-channel-group="telegram"[^>]*>(.*?)</details>',
        config_page.text,
        re.S,
    )
    assert telegram_group is not None
    assert "Multi-instance" in telegram_group.group(1)
    assert "channels.telegram.instances" in telegram_group.group(1)
    assert 'name="channels_telegram_token"' not in telegram_group.group(1)
    assert 'name="channels_telegram_stream_edit_interval"' not in telegram_group.group(1)

    save_resp = await _call_route(
        app,
        "POST",
        "/admin/config",
        cookies={"hahobot_admin_session": cookie, "hahobot_admin_lang": "en"},
        data=[
            ("mode", "visual"),
            ("__bool_fields", "channels_telegram_enabled"),
            ("channels_telegram_enabled", "1"),
            ("channels_telegram_token", "should-not-apply"),
            ("channels_telegram_stream_edit_interval", "0.2"),
            ("gateway_admin_auth_key", "secret-key"),
        ],
    )
    assert save_resp.status == 302

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["channels"]["telegram"]["enabled"] is True
    assert "token" not in saved["channels"]["telegram"]
    assert "streamEditInterval" not in saved["channels"]["telegram"]
    assert saved["channels"]["telegram"]["instances"][0]["token"] == "instance-token"
    assert saved["channels"]["telegram"]["instances"][0]["proxy"] == "socks5://127.0.0.1:7890"


@pytest.mark.asyncio
async def test_gateway_admin_subagents_inject_and_cancel(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    from unittest.mock import AsyncMock, MagicMock

    manager = MagicMock()
    manager.running_tasks_snapshot = MagicMock(
        return_value=[
            {
                "task_id": "abc12345",
                "label": "image extract probe",
                "mode": "explore",
                "model": "openai/gpt-4.1-mini",
                "session_key": "cli:direct",
            }
        ]
    )
    manager.pending_injections = MagicMock(return_value=0)
    manager.inject_message = MagicMock(return_value=True)
    manager.cancel_task = AsyncMock(return_value=True)

    from hahobot.gateway.http import create_http_app

    app = create_http_app(
        config_path=config_path,
        workspace=workspace,
        subagent_manager=manager,
    )
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    list_page = await _call_route(
        app,
        "GET",
        "/admin/subagents",
        cookies={"hahobot_admin_session": cookie},
    )
    assert list_page.status == 200
    assert "image extract probe" in list_page.text
    assert "abc12345" in list_page.text
    assert 'action="/admin/subagents/abc12345/inject"' in list_page.text
    assert 'action="/admin/subagents/abc12345/cancel"' in list_page.text

    inject = await _call_route(
        app,
        "POST",
        "/admin/subagents/abc12345/inject",
        cookies={"hahobot_admin_session": cookie},
        data={"content": "Stop the current branch and switch strategy"},
    )
    assert inject.status == 302
    assert inject.headers["Location"] == "/admin/subagents?injected=abc12345"
    manager.inject_message.assert_called_once_with(
        "abc12345",
        "Stop the current branch and switch strategy",
    )

    blank_inject = await _call_route(
        app,
        "POST",
        "/admin/subagents/abc12345/inject",
        cookies={"hahobot_admin_session": cookie},
        data={"content": "   "},
    )
    assert blank_inject.status == 302
    assert blank_inject.headers["Location"] == "/admin/subagents?error=empty_message"

    cancel = await _call_route(
        app,
        "POST",
        "/admin/subagents/abc12345/cancel",
        cookies={"hahobot_admin_session": cookie},
    )
    assert cancel.status == 302
    assert cancel.headers["Location"] == "/admin/subagents?cancelled=abc12345"
    manager.cancel_task.assert_awaited_once_with("abc12345")

    # When no manager is attached, the page still renders a friendly empty state
    bare_app = create_http_app(config_path=config_path, workspace=workspace)
    login2 = await _call_route(
        bare_app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie2 = login2.cookies["hahobot_admin_session"].value
    bare_page = await _call_route(
        bare_app,
        "GET",
        "/admin/subagents",
        cookies={"hahobot_admin_session": cookie2},
    )
    assert bare_page.status == 200
    assert "hahobot gateway" in bare_page.text


@pytest.mark.asyncio
async def test_gateway_admin_skill_proposal_approve_and_reject(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    proposed_root = workspace / "skills" / "proposed"
    for name in ("image-extract", "discard-me"):
        skill_dir = proposed_root / name
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: proposed skill {name}\n---\nbody for {name}\n",
            encoding="utf-8",
        )

    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    list_page = await _call_route(
        app,
        "GET",
        "/admin/skills",
        cookies={"hahobot_admin_session": cookie},
    )
    assert list_page.status == 200
    assert "image-extract" in list_page.text
    assert "discard-me" in list_page.text
    assert "/admin/skills/proposed/image-extract/approve" in list_page.text

    approve = await _call_route(
        app,
        "POST",
        "/admin/skills/proposed/image-extract/approve",
        cookies={"hahobot_admin_session": cookie},
    )
    assert approve.status == 302
    assert approve.headers["Location"] == "/admin/skills?proposed_approved=image-extract"
    assert (workspace / "skills" / "image-extract" / "SKILL.md").is_file()
    assert not (proposed_root / "image-extract").exists()

    reject = await _call_route(
        app,
        "POST",
        "/admin/skills/proposed/discard-me/reject",
        cookies={"hahobot_admin_session": cookie},
    )
    assert reject.status == 302
    assert reject.headers["Location"] == "/admin/skills?proposed_rejected=discard-me"
    assert not (proposed_root / "discard-me").exists()


@pytest.mark.asyncio
async def test_gateway_admin_memory_migrate_legacy_endpoint(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    memory_dir = workspace / "memory"
    memory_dir.mkdir()
    memory_file = memory_dir / "MEMORY.md"
    memory_file.write_text("plain legacy fact one.\n\nplain legacy fact two.\n", encoding="utf-8")

    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    response = await _call_route(
        app,
        "POST",
        "/admin/memory/migrate-legacy",
        cookies={"hahobot_admin_session": cookie},
    )
    assert response.status == 302
    assert response.headers["Location"] == "/admin/config?memory_migrated=2&memory_files=1"

    migrated_text = memory_file.read_text(encoding="utf-8")
    assert "<!-- ts:" in migrated_text
    assert "tag:legacy" in migrated_text
    assert "src:migration" in migrated_text
    assert "plain legacy fact one." in migrated_text

    backups = list(memory_dir.glob("MEMORY.md.bak.*"))
    assert len(backups) == 1
    assert "plain legacy fact one." in backups[0].read_text(encoding="utf-8")

    follow_up = await _call_route(
        app,
        "GET",
        "/admin/config?memory_migrated=2&memory_files=1",
        cookies={"hahobot_admin_session": cookie},
    )
    assert follow_up.status == 200
    assert "2" in follow_up.text  # success banner mentions migrated count


@pytest.mark.asyncio
async def test_gateway_admin_visual_main_push_mode_allows_blank_join_key(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    save_resp = await _call_route(
        app,
        "POST",
        "/admin/config",
        cookies={"hahobot_admin_session": cookie},
        data=[
            ("mode", "visual"),
            ("__bool_fields", "gateway_status_push_enabled"),
            ("gateway_status_push_enabled", "1"),
            ("gateway_status_push_mode", "main"),
            ("gateway_status_push_office_url", "http://127.0.0.1:19000"),
            ("gateway_status_push_join_key", ""),
            ("gateway_status_push_agent_name", "hahobot-main"),
            ("gateway_status_push_timeout", "9"),
            ("gateway_admin_auth_key", "secret-key"),
        ],
    )
    assert save_resp.status == 302

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["gateway"]["status"]["push"]["enabled"] is True
    assert saved["gateway"]["status"]["push"]["mode"] == "main"
    assert saved["gateway"]["status"]["push"]["officeUrl"] == "http://127.0.0.1:19000"
    assert saved["gateway"]["status"]["push"]["joinKey"] == ""
    assert saved["gateway"]["status"]["push"]["agentName"] == "hahobot-main"
    assert saved["gateway"]["status"]["push"]["timeout"] == 9


@pytest.mark.asyncio
async def test_gateway_admin_weixin_login_page_starts_and_renders_pending_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    async def _fake_start(_request, *, force: bool):
        assert force is False
        now = time.time()
        return admin_mod.WeixinAdminLoginSession(
            session_id="weixin-session",
            qrcode_id="qr-1",
            scan_url="weixin://qr/demo",
            qr_image_data_url="data:image/svg+xml;base64,qr-demo",
            poll_base_url="https://ilinkai.weixin.qq.com",
            started_at=now,
            updated_at=now,
        )

    async def _fake_advance(_request, session):
        return session

    monkeypatch.setattr(admin_mod.weixin, "_start_weixin_login_session", _fake_start)
    monkeypatch.setattr(admin_mod.weixin, "_advance_weixin_login_session", _fake_advance)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        cookies={"hahobot_admin_lang": "en"},
        data={"auth_key": "secret-key", "next": "/admin/weixin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    start_resp = await _call_route(
        app,
        "POST",
        "/admin/weixin/start",
        cookies={"hahobot_admin_session": cookie, "hahobot_admin_lang": "en"},
        data={},
    )
    assert start_resp.status == 302
    assert start_resp.headers["Location"] == "/admin/weixin?session=weixin-session"

    page = await _call_route(
        app,
        "GET",
        "/admin/weixin?session=weixin-session",
        cookies={"hahobot_admin_session": cookie, "hahobot_admin_lang": "en"},
    )
    assert page.status == 200
    assert "Weixin QR Login" in page.text
    assert "Saved channel state" in page.text
    assert 'src="data:image/svg+xml;base64,qr-demo"' in page.text
    assert "weixin://qr/demo" in page.text
    assert "Stop polling" in page.text
    assert 'href="/admin/weixin"' in page.text


@pytest.mark.asyncio
async def test_gateway_admin_weixin_login_page_handles_confirm_and_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    async def _fake_advance(_request, session):
        session.status = "confirmed"
        session.bot_id = "bot-123"
        session.user_id = "wx-user"
        return session

    monkeypatch.setattr(admin_mod.weixin, "_advance_weixin_login_session", _fake_advance)

    app = create_http_app(config_path=config_path, workspace=workspace)
    app[admin_mod._ADMIN_WEIXIN_LOGIN_SESSIONS_KEY] = {
        "weixin-session": admin_mod.WeixinAdminLoginSession(
            session_id="weixin-session",
            qrcode_id="qr-1",
            scan_url="weixin://qr/demo",
            qr_image_data_url=None,
            poll_base_url="https://ilinkai.weixin.qq.com",
            started_at=time.time(),
            updated_at=time.time(),
        )
    }

    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        cookies={"hahobot_admin_lang": "en"},
        data={"auth_key": "secret-key", "next": "/admin/weixin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    pending = await _call_route(
        app,
        "GET",
        "/admin/weixin?session=weixin-session",
        cookies={"hahobot_admin_session": cookie, "hahobot_admin_lang": "en"},
    )
    assert pending.status == 200
    assert "Waiting for scan" in pending.text
    assert 'action="/admin/weixin/poll" method="post"' in pending.text
    assert "Check scan status" in pending.text

    polled = await _call_route(
        app,
        "POST",
        "/admin/weixin/poll",
        cookies={"hahobot_admin_session": cookie, "hahobot_admin_lang": "en"},
        data={"session": "weixin-session"},
    )
    assert polled.status == 302
    assert polled.headers["Location"] == "/admin/weixin?session=weixin-session"

    page = await _call_route(
        app,
        "GET",
        "/admin/weixin?session=weixin-session",
        cookies={"hahobot_admin_session": cookie, "hahobot_admin_lang": "en"},
    )
    assert page.status == 200
    assert "Weixin login confirmed" in page.text
    assert "bot-123" in page.text
    assert "wx-user" in page.text

    cancel_resp = await _call_route(
        app,
        "POST",
        "/admin/weixin/cancel",
        cookies={"hahobot_admin_session": cookie, "hahobot_admin_lang": "en"},
        data={"session": "weixin-session"},
    )
    assert cancel_resp.status == 302
    assert cancel_resp.headers["Location"] == "/admin/weixin?cancelled=1"
    assert app[admin_mod._ADMIN_WEIXIN_LOGIN_SESSIONS_KEY] == {}


@pytest.mark.parametrize("end_session", ["cancel", "expire", "prune"])
async def test_weixin_poll_discards_confirmation_after_session_ends(
    tmp_path, monkeypatch, end_session
):
    from hahobot.gateway.admin.security import _build_session_cookie

    config_path = tmp_path / "config.json"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "test-key"
    config.channels.weixin.state_dir = str(tmp_path / "weixin")
    save_config(config, config_path)
    app = create_http_app(config_path=config_path, workspace=tmp_path / "workspace")
    session = admin_mod.WeixinAdminLoginSession(
        "session", "qr", "weixin://qr", None, "https://example.com", time.time(), time.time()
    )
    sessions = app[admin_mod._ADMIN_WEIXIN_LOGIN_SESSIONS_KEY]
    sessions["session"] = session
    cookies = {"hahobot_admin_session": _build_session_cookie("test-key")}
    started, release = asyncio.Event(), asyncio.Event()

    async def confirm(_channel, **_kwargs):
        started.set()
        await release.wait()
        return {"status": "confirmed", "bot_token": "fake-token"}

    monkeypatch.setattr("hahobot.channels.weixin.WeixinChannel._api_get_with_base", confirm)
    poll = asyncio.create_task(
        _call_route(app, "POST", "/admin/weixin/poll", cookies=cookies, data={"session": "session"})
    )
    await asyncio.wait_for(started.wait(), timeout=2)
    if end_session == "cancel":
        await _call_route(
            app, "POST", "/admin/weixin/cancel", cookies=cookies, data={"session": "session"}
        )
    else:
        session.updated_at = 0
        if end_session == "prune":
            await _call_route(
                app, "POST", "/admin/weixin/poll", cookies=cookies, data={"session": "other"}
            )
    release.set()
    await asyncio.wait_for(poll, timeout=2)
    assert session.status == "pending"
    assert ("session" in sessions) == (end_session == "expire")
    assert not (tmp_path / "weixin" / "account.json").exists()


@pytest.mark.parametrize("language", ["zh", "en"])
async def test_persona_editor_round_trips_text_and_scene_attributes(tmp_path, language):
    from lxml import html

    from hahobot.gateway.admin.security import _build_session_cookie

    workspace = tmp_path / "workspace"
    config_path = tmp_path / "config.json"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "test-key"
    save_config(config, config_path)
    persona_root = workspace / "personas" / "Aria"
    manifest = persona_root / ".hahobot" / "st_manifest.json"
    manifest.parent.mkdir(parents=True)
    value = 'Review <draft> with "Ada" & Nino'
    (persona_root / "SOUL.md").write_text(value)
    manifest.write_text(json.dumps({"scene_prompts": {"daily": value}}))

    app = create_http_app(config_path=config_path, workspace=workspace)
    response = await _call_route(
        app,
        "GET",
        "/admin/personas/Aria",
        cookies={
            "hahobot_admin_session": _build_session_cookie("test-key"),
            "hahobot_admin_lang": language,
        },
    )
    assert response.status == 200
    dom = html.fromstring(response.text)
    assert dom.xpath('string(//textarea[@name="soul_md"])') == value
    assert dom.xpath('//input[@name="manifest_scene_prompts_value"]/@value') == [value, ""]
    assert not dom.xpath("//draft")
    forms = dom.xpath('//form[@method="post"]')
    assert forms
    assert all(form.xpath('.//input[@name="csrf_token"]/@value') for form in forms)


@pytest.mark.asyncio
async def test_gateway_admin_persona_editor_updates_files(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    create_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/new",
        cookies={"hahobot_admin_session": cookie},
        data={"name": "Aria"},
    )
    assert create_resp.status == 302
    assert create_resp.headers["Location"].startswith("/admin/personas/Aria")

    persona_page = await _call_route(
        app,
        "GET",
        "/admin/personas/Aria",
        cookies={"hahobot_admin_session": cookie},
    )
    assert persona_page.status == 200
    assert "这里编辑当前角色在 runtime workspace 下的提示词与元数据文件" in persona_page.text
    assert "角色的核心设定、价值观和长期人格基调" in persona_page.text
    assert "角色对用户的默认态度、关系定位和互动边界" in persona_page.text
    assert "可选的长期用户画像" in persona_page.text
    assert "可选的长期协作洞察" in persona_page.text
    assert "迁移预览" in persona_page.text
    assert "当前没有检测到明显需要迁移的旧版“用户画像型”" in persona_page.text
    assert "可选的语音/TTS 覆盖配置" in persona_page.text
    assert "可选的角色元数据" in persona_page.text
    assert "Companion 场景" in persona_page.text
    assert "默认参考图" in persona_page.text
    assert "分场景参考图" in persona_page.text
    assert "场景 Prompt 覆盖" in persona_page.text

    save_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/Aria",
        cookies={"hahobot_admin_session": cookie},
        data=[
            ("soul_md", "# Soul\n\nCalm and observant."),
            ("user_md", "# User\n\nStay close."),
            ("profile_md", "# Profile\n\nPrefers concise technical collaboration."),
            ("insights_md", "# Insights\n\nDo best with short iterative review loops."),
            ("style_md", "# Style\n\nShort replies."),
            ("lore_md", ""),
            ("voice_json", json.dumps({"provider": "edge", "edgeVoice": "zh-CN-XiaoyiNeural"})),
            ("manifest_json", json.dumps({"custom_field": "keep-me"})),
            ("manifest_reference_image", "assets/avatar.png"),
            ("manifest_reference_images_key", "comfort"),
            ("manifest_reference_images_value", "assets/comfort.png"),
            ("manifest_reference_images_key", "rainy_walk"),
            ("manifest_reference_images_value", "assets/rainy.png"),
            ("manifest_scene_prompts_key", "comfort"),
            ("manifest_scene_prompts_value", "Keep it close and quiet."),
            ("manifest_scene_captions_key", "comfort"),
            ("manifest_scene_captions_value", "{persona} stayed nearby."),
            ("manifest_response_filter_tags", "inner, thought"),
        ],
    )
    assert save_resp.status == 302
    assert save_resp.headers["Location"] == "/admin/personas/Aria?saved=updated"

    persona_dir = workspace / "personas" / "Aria"
    assert (persona_dir / "SOUL.md").read_text(
        encoding="utf-8"
    ) == "# Soul\n\nCalm and observant.\n"
    assert (persona_dir / "USER.md").read_text(encoding="utf-8") == "# User\n\nStay close.\n"
    assert (persona_dir / "PROFILE.md").read_text(encoding="utf-8") == (
        "# Profile\n\nPrefers concise technical collaboration.\n"
    )
    assert (persona_dir / "INSIGHTS.md").read_text(encoding="utf-8") == (
        "# Insights\n\nDo best with short iterative review loops.\n"
    )
    assert (persona_dir / "STYLE.md").read_text(encoding="utf-8") == "# Style\n\nShort replies.\n"
    assert not (persona_dir / "LORE.md").exists()
    assert (
        json.loads((persona_dir / "VOICE.json").read_text(encoding="utf-8"))["provider"] == "edge"
    )
    manifest_path = persona_dir / ".hahobot" / "st_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["reference_image"] == "assets/avatar.png"
    assert manifest["reference_images"] == {
        "comfort": "assets/comfort.png",
        "rainy_walk": "assets/rainy.png",
    }
    assert manifest["scene_prompts"] == {"comfort": "Keep it close and quiet."}
    assert manifest["scene_captions"] == {"comfort": "{persona} stayed nearby."}
    assert manifest["response_filter_tags"] == ["inner", "thought"]
    assert manifest["custom_field"] == "keep-me"


@pytest.mark.asyncio
async def test_gateway_admin_persona_invalid_voice_preserves_all_files(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config_path = tmp_path / "config.json"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "test-key"
    save_config(config, config_path)
    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(app, "POST", "/admin/login", data={"auth_key": "test-key"})
    workspace.mkdir(exist_ok=True)
    (workspace / "SOUL.md").write_bytes(b"keep original\r\n")
    (workspace / "STYLE.md").write_bytes(b"keep optional\n")

    resp = await _call_route(
        app,
        "POST",
        "/admin/personas/default",
        cookies={"hahobot_admin_session": login.cookies["hahobot_admin_session"].value},
        data={"soul_md": "changed soul", "voice_json": "[]"},
    )

    assert resp.status == 200
    assert "changed soul" in resp.text
    assert (workspace / "SOUL.md").read_bytes() == b"keep original\r\n"
    assert (workspace / "STYLE.md").read_bytes() == b"keep optional\n"
    assert not (workspace / "USER.md").exists()
    assert not (workspace / "VOICE.json").exists()


def test_persona_file_changes_roll_back_replacements_creations_and_deletions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hahobot.gateway.admin.personas import _save_persona_files

    soul = tmp_path / "SOUL.md"
    soul.write_bytes(b"original\r\n")
    style = tmp_path / "STYLE.md"
    style.write_text("retained style", encoding="utf-8")
    style.chmod(0o600)
    voice = tmp_path / "VOICE.json"
    replace = Path.replace

    def fail_voice_replace(self: Path, target: Path):
        if target == voice:
            raise OSError("simulated write failure")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_voice_replace)
    with pytest.raises(OSError, match="simulated write failure"):
        _save_persona_files(tmp_path, {soul: "new soul", style: "", voice: "{}"})

    assert set(tmp_path.iterdir()) == {soul, style}
    assert soul.read_bytes() == b"original\r\n"
    assert style.read_text(encoding="utf-8") == "retained style"
    if sys.platform != "win32":
        assert style.stat().st_mode & 0o777 == 0o600


@pytest.mark.asyncio
async def test_gateway_admin_persona_scene_editor_shows_validation_error_and_preserves_input(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    config_path = tmp_path / "config.json"

    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    create_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/new",
        cookies={"hahobot_admin_session": cookie},
        data={"name": "Aria"},
    )
    assert create_resp.status == 302

    save_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/Aria",
        cookies={"hahobot_admin_session": cookie},
        data=[
            ("soul_md", "# Soul\n\nCalm and observant."),
            ("user_md", "# User\n\nStay close."),
            ("profile_md", ""),
            ("insights_md", ""),
            ("style_md", ""),
            ("lore_md", ""),
            ("voice_json", ""),
            ("manifest_json", ""),
            ("manifest_reference_image", "assets/avatar.png"),
            ("manifest_reference_images_key", "comfort"),
            ("manifest_scene_prompts_key", "comfort"),
            ("manifest_scene_prompts_value", "Keep it close and quiet."),
            ("manifest_scene_captions_key", ""),
            ("manifest_scene_captions_value", ""),
            ("manifest_response_filter_tags", ""),
        ],
    )

    assert save_resp.status == 200
    assert "场景映射每一行都必须使用 name = value 格式。出错行：1" in save_resp.text
    assert 'name="manifest_reference_image" value="assets/avatar.png"' in save_resp.text
    assert 'name="manifest_reference_images_key" value="comfort"' in save_resp.text


@pytest.mark.asyncio
async def test_gateway_admin_persona_scene_preview_renders_generated_image(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    config_path = tmp_path / "config.json"

    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    config.tools.image_gen.enabled = True
    config.tools.image_gen.api_key = "preview-key"
    save_config(config, config_path)

    async def _fake_execute(self, **kwargs):
        path = self._default_output_dir() / "admin_preview.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\npreview")
        return f"Image generated successfully.\nFile path: {path}\n\nNext step: send it."

    monkeypatch.setattr(admin_mod.ImageGenTool, "execute", _fake_execute)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    create_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/new",
        cookies={"hahobot_admin_session": cookie},
        data={"name": "Aria"},
    )
    assert create_resp.status == 302

    preview_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/Aria/scene-preview",
        cookies={"hahobot_admin_session": cookie},
        data={"scene_name": "daily", "scene_brief": ""},
    )

    assert preview_resp.status == 200
    assert "场景预览" in preview_resp.text
    assert "Aria 给你留了一张日常陪伴的合照。" in preview_resp.text
    assert "admin_preview.png" in preview_resp.text
    assert "data:image/png;base64," in preview_resp.text


@pytest.mark.asyncio
async def test_gateway_admin_persona_scene_template_save_updates_manifest_and_shows_flash(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    config_path = tmp_path / "config.json"

    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    create_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/new",
        cookies={"hahobot_admin_session": cookie},
        data={"name": "Aria"},
    )
    assert create_resp.status == 302

    manifest_path = workspace / "personas" / "Aria" / ".hahobot" / "st_manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(
            {
                "custom_field": "keep-me",
                "scene_prompts": {"daily": "Existing daily prompt."},
                "scene_captions": {"daily": "{persona} kept you company."},
            }
        ),
        encoding="utf-8",
    )

    save_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/Aria/scene-template-save",
        cookies={"hahobot_admin_session": cookie},
        data={
            "scene_name": "comfort",
            "scene_prompt": "Keep it close and quiet.",
            "scene_caption": "{persona} stayed nearby.",
            "preview_scene_name": "daily",
            "preview_scene_brief": "",
        },
    )

    assert save_resp.status == 302
    assert save_resp.headers["Location"] == "/admin/personas/Aria?scene_saved=1&scene=comfort"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["custom_field"] == "keep-me"
    assert manifest["scene_prompts"] == {
        "daily": "Existing daily prompt.",
        "comfort": "Keep it close and quiet.",
    }
    assert manifest["scene_captions"] == {
        "daily": "{persona} kept you company.",
        "comfort": "{persona} stayed nearby.",
    }

    page_resp = await _call_route(
        app,
        "GET",
        "/admin/personas/Aria?scene_saved=1&scene=comfort",
        cookies={"hahobot_admin_session": cookie},
    )
    assert page_resp.status == 200
    assert "场景模板已保存：comfort" in page_resp.text


@pytest.mark.asyncio
async def test_gateway_admin_persona_scene_template_save_invalid_name_preserves_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    config_path = tmp_path / "config.json"

    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    config.tools.image_gen.enabled = True
    config.tools.image_gen.api_key = "preview-key"
    save_config(config, config_path)

    generate = AsyncMock()
    monkeypatch.setattr(admin_mod.ImageGenTool, "execute", generate)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    create_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/new",
        cookies={"hahobot_admin_session": cookie},
        data={"name": "Aria"},
    )
    assert create_resp.status == 302

    save_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/Aria/scene-template-save",
        cookies={"hahobot_admin_session": cookie},
        data={
            "scene_name": "bad name!",
            "scene_prompt": "Keep it close and quiet.",
            "scene_caption": "{persona} stayed nearby.",
            "preview_scene_name": "daily",
            "preview_scene_brief": "",
        },
    )

    assert save_resp.status == 200
    assert (
        "保存场景模板失败：场景名必须以字母或数字开头，只能包含字母、数字、_ 或 -，长度不超过 64。"
        in save_resp.text
    )
    assert 'name="scene_name" value="bad name!"' in save_resp.text
    assert "Keep it close and quiet." in save_resp.text
    assert "{persona} stayed nearby." in save_resp.text
    generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_gateway_admin_persona_migrates_legacy_user_md(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config_path = tmp_path / "config.json"

    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    create_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/new",
        cookies={"hahobot_admin_session": cookie},
        data={"name": "Aria"},
    )
    assert create_resp.status == 302

    persona_dir = workspace / "personas" / "Aria"
    (persona_dir / "USER.md").write_text(
        "# User Profile\n\n"
        "Information about the user to help personalize interactions.\n\n"
        "## Basic Information\n\n"
        "- **Timezone**: UTC+8\n"
        "- **Language**: Chinese\n\n"
        "## Preferences\n\n"
        "### Communication Style\n\n"
        "- [x] Technical\n\n"
        "## Special Instructions\n\n"
        "- Prefer short iterative review loops.\n\n"
        "## Relationship\n\n"
        "- Stay collaborative.\n",
        encoding="utf-8",
    )
    (persona_dir / "PROFILE.md").write_text("# Profile\n\n- Uses Arch Linux.\n", encoding="utf-8")

    preview_page = await _call_route(
        app,
        "GET",
        "/admin/personas/Aria",
        cookies={"hahobot_admin_session": cookie},
    )
    assert preview_page.status == 200
    assert "迁移预览" in preview_page.text
    assert "迁移后文件" in preview_page.text
    assert "迁移后的 USER.md" in preview_page.text
    assert "迁移后的 PROFILE.md" in preview_page.text
    assert "迁移后的 INSIGHTS.md" in preview_page.text
    assert "# Relationship" in preview_page.text
    assert "Uses Arch Linux." in preview_page.text
    assert "Basic Information" in preview_page.text
    assert "Special Instructions" in preview_page.text

    migrate_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/Aria/migrate-user",
        cookies={"hahobot_admin_session": cookie},
    )
    assert migrate_resp.status == 302
    assert (
        migrate_resp.headers["Location"] == "/admin/personas/Aria?migrated=1&profile=2&insights=1"
    )

    assert (persona_dir / "PROFILE.md").read_text(encoding="utf-8") == (
        "# Profile\n\n"
        "- Uses Arch Linux.\n\n"
        "## Basic Information\n\n"
        "- **Timezone**: UTC+8\n"
        "- **Language**: Chinese\n\n"
        "## Preferences\n\n"
        "### Communication Style\n\n"
        "- [x] Technical\n"
    )
    assert (persona_dir / "INSIGHTS.md").read_text(encoding="utf-8") == (
        "## Special Instructions\n\n- Prefer short iterative review loops.\n"
    )
    assert (persona_dir / "USER.md").read_text(encoding="utf-8") == (
        "# Relationship\n\n- Stay collaborative.\n"
    )

    migrated_page = await _call_route(
        app,
        "GET",
        "/admin/personas/Aria?migrated=1&profile=2&insights=1",
        cookies={"hahobot_admin_session": cookie},
    )
    assert migrated_page.status == 200
    assert "迁移完成" in migrated_page.text
    assert "PROFILE.md" in migrated_page.text
    assert "INSIGHTS.md" in migrated_page.text


@pytest.mark.asyncio
async def test_gateway_admin_persona_shows_memory_metadata_summary(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config_path = tmp_path / "config.json"

    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)

    app = create_http_app(config_path=config_path, workspace=workspace)
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    cookie = login.cookies["hahobot_admin_session"].value

    create_resp = await _call_route(
        app,
        "POST",
        "/admin/personas/new",
        cookies={"hahobot_admin_session": cookie},
        data={"name": "Aria"},
    )
    assert create_resp.status == 302

    persona_dir = workspace / "personas" / "Aria"
    (persona_dir / "PROFILE.md").write_text(
        "# Profile\n\n"
        "- Likes concise replies <!-- hahobot-meta: confidence=high last_verified=2026-04-01 -->\n"
        "- Uses Arch Linux <!-- hahobot-meta: confidence=medium -->\n",
        encoding="utf-8",
    )
    (persona_dir / "INSIGHTS.md").write_text(
        "# Insights\n\n"
        "- Prefer short iterative loops <!-- hahobot-meta: confidence=low -->\n"
        "- Reconfirm risky assumptions with the user (verify)\n",
        encoding="utf-8",
    )

    persona_page = await _call_route(
        app,
        "GET",
        "/admin/personas/Aria",
        cookies={"hahobot_admin_session": cookie},
    )
    assert persona_page.status == 200
    assert "画像 / 洞察元信息" in persona_page.text
    assert "PROFILE.md 元信息" in persona_page.text
    assert "INSIGHTS.md 元信息" in persona_page.text
    assert "示例 metadata 写法" in persona_page.text
    assert "hahobot-meta: confidence=high last_verified=2026-04-08" in persona_page.text
    assert re.search(r"已标记条目</span>\s*<strong>2</strong>", persona_page.text)
    assert re.search(r"带 last_verified</span>\s*<strong>1</strong>", persona_page.text)
    assert re.search(r"高置信度</span>\s*<strong>1</strong>", persona_page.text)
    assert re.search(r"中置信度</span>\s*<strong>1</strong>", persona_page.text)
    assert re.search(r"低置信度</span>\s*<strong>1</strong>", persona_page.text)
    assert re.search(r"旧版 \(verify\)</span>\s*<strong>1</strong>", persona_page.text)


async def _admin_login_cookie(app) -> str:
    """Log in with the shared test auth key and return the session cookie value."""
    login = await _call_route(
        app,
        "POST",
        "/admin/login",
        data={"auth_key": "secret-key", "next": "/admin"},
    )
    return login.cookies["hahobot_admin_session"].value


@pytest.mark.asyncio
async def test_admin_config_models_requires_auth(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)
    app = create_http_app(config_path=config_path, workspace=tmp_path / "workspace")

    resp = await _call_route(app, "GET", "/admin/config/models?provider=custom")
    assert resp.status == 302
    assert resp.headers["Location"].startswith("/admin/login")


@pytest.mark.asyncio
async def test_admin_config_models_returns_list(tmp_path: Path, monkeypatch) -> None:
    config_path = tmp_path / "config.json"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)
    app = create_http_app(config_path=config_path, workspace=tmp_path / "workspace")
    cookie = await _admin_login_cookie(app)

    async def _fake_list(cfg, provider_name=None, **kwargs):
        assert provider_name == "custom"
        return ["a-model", "b-model"]

    monkeypatch.setattr("hahobot.providers.model_listing.list_provider_models", _fake_list)
    resp = await _call_route(
        app,
        "GET",
        "/admin/config/models?provider=custom",
        cookies={"hahobot_admin_session": cookie},
    )
    assert resp.status == 200
    body = json.loads(resp.text)
    assert body["provider"] == "custom"
    assert body["models"] == ["a-model", "b-model"]


@pytest.mark.asyncio
async def test_admin_config_models_error_returns_502(tmp_path: Path, monkeypatch) -> None:
    config_path = tmp_path / "config.json"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    save_config(config, config_path)
    app = create_http_app(config_path=config_path, workspace=tmp_path / "workspace")
    cookie = await _admin_login_cookie(app)

    from hahobot.providers.model_listing import ModelListingError

    async def _boom(cfg, provider_name=None, **kwargs):
        raise ModelListingError("no api_base")

    monkeypatch.setattr("hahobot.providers.model_listing.list_provider_models", _boom)
    resp = await _call_route(
        app,
        "GET",
        "/admin/config/models?provider=custom",
        cookies={"hahobot_admin_session": cookie},
    )
    assert resp.status == 502
    assert "no api_base" in json.loads(resp.text)["error"]


@pytest.mark.asyncio
async def test_admin_config_model_picker_lists_configured_providers(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    config.agents.defaults.provider = "custom"
    config.providers.custom.api_base = "http://10.0.1.130:1234/v1"
    config.providers.openrouter.api_key = "or-key"
    save_config(config, config_path)
    app = create_http_app(config_path=config_path, workspace=tmp_path / "workspace")
    cookie = await _admin_login_cookie(app)

    page = await _call_route(
        app,
        "GET",
        "/admin/config",
        cookies={"hahobot_admin_session": cookie},
    )
    assert page.status == 200
    # A provider dropdown lets the operator fetch e.g. OpenRouter's models even
    # though the forced runtime provider is custom.
    assert "data-model-provider" in page.text
    assert '<option value="custom" selected>' in page.text
    assert '<option value="openrouter">' in page.text


@pytest.mark.asyncio
async def test_admin_config_model_picker_default_reflects_auto_resolution(tmp_path: Path) -> None:
    # provider=auto with a local `custom` base + an openrouter key: the dropdown
    # default must reveal where auto actually lands (custom), not just list[0].
    config_path = tmp_path / "config.json"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    config.agents.defaults.provider = "auto"
    config.agents.defaults.model = "deepseek-v4-flash-free"
    config.providers.custom.api_base = "http://10.0.1.130:1234/v1"
    config.providers.custom.api_key = "sk-local"
    config.providers.openrouter.api_key = "or-key"
    save_config(config, config_path)
    app = create_http_app(config_path=config_path, workspace=tmp_path / "workspace")
    cookie = await _admin_login_cookie(app)

    page = await _call_route(app, "GET", "/admin/config", cookies={"hahobot_admin_session": cookie})
    assert page.status == 200
    # auto lands on `custom` here (local base+key), so it is the selected default…
    assert '<option value="custom" selected>' in page.text
    # …but openrouter is still offered so its models can be fetched on demand.
    assert '<option value="openrouter">' in page.text


@pytest.mark.asyncio
async def test_admin_config_tabs_and_provider_add_by_type(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "secret-key"
    config.providers.openrouter.api_key = "or-key"  # configured → visible/open
    save_config(config, config_path)
    app = create_http_app(config_path=config_path, workspace=tmp_path / "workspace")
    cookie = await _admin_login_cookie(app)

    page = await _call_route(app, "GET", "/admin/config", cookies={"hahobot_admin_session": cookie})
    assert page.status == 200
    text = page.text
    assert 'src="/admin/assets/config-tabs.js"' in text
    assert 'class="jump-link"' in text
    # Provider "add by type": an add-select is present and unconfigured providers
    # render hidden while the configured one stays open.
    assert "data-add-provider" in text
    assert 'class="provider-add"' in text
    assert re.search(r'data-provider-group="openrouter"[^>]*\sopen', text)
    assert re.search(r'data-provider-group="openai"[^>]*\shidden', text)


@pytest.mark.asyncio
async def test_config_template_preserves_escaped_path_and_form_values(tmp_path):
    from lxml import html

    config_path = tmp_path / "instance & <local>.json"
    model = 'team/<draft> "a&b"'
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = "local-test"
    config.agents.defaults.model = model
    save_config(config, config_path)
    app = create_http_app(config_path=config_path, workspace=tmp_path)
    login = await _call_route(
        app, "POST", "/admin/login", data={"auth_key": "local-test", "next": "/admin/config"}
    )
    page = await _call_route(
        app,
        "GET",
        "/admin/config",
        cookies={"hahobot_admin_session": login.cookies["hahobot_admin_session"].value},
    )
    assert page.status == 200
    dom = html.fromstring(page.text)
    assert str(config_path) in dom.xpath('//p[@class="muted"]/code/text()')
    assert dom.xpath('//input[@name="agents_defaults_model"]/@value') == [model]
    raw = dom.xpath('//textarea[@name="config_json"]/text()')[0]
    assert json.loads(raw)["agents"]["defaults"]["model"] == model
