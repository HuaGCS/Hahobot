"""Tests for the server-rendered chat WebUI (nanobot-style, admin-shared auth)."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
import pytest_asyncio
from aiohttp import WSServerHandshakeError

from hahobot.config.loader import save_config
from hahobot.config.schema import Config
from hahobot.gateway.admin.base import _build_session_cookie
from hahobot.gateway.http import create_http_app
from hahobot.gateway.webui.app import _workspace_scope
from hahobot.session.manager import SessionManager

try:
    from aiohttp.test_utils import TestClient, TestServer

    HAS_AIOHTTP = True
except ImportError:  # pragma: no cover
    HAS_AIOHTTP = False


AUTH_KEY = "secret-key"


class _StreamingAgent:
    """Minimal AgentLoop stand-in that drives on_progress + on_stream then returns."""

    def __init__(self, reply: str = "Hello", media: list[str] | None = None) -> None:
        self.reply = reply
        self.media = media or []
        self.calls: list[tuple[str, str]] = []

    async def process_direct(
        self,
        content: str,
        *,
        session_key: str,
        channel: str,
        chat_id: str,
        on_progress=None,
        on_stream=None,
        on_stream_end=None,
    ):
        self.calls.append((content, session_key))
        if on_progress is not None:
            await on_progress("thinking", tool_hint=False)
        if on_stream is not None:
            for chunk in ("Hel", "lo"):
                await on_stream(chunk)
        return SimpleNamespace(content=self.reply, media=list(self.media))


class _FakeCron:
    """Records add_job calls for the schedule-form tests."""

    def __init__(self) -> None:
        self.jobs: list[dict] = []

    def add_job(self, **kwargs):
        self.jobs.append(kwargs)
        return SimpleNamespace(id="job1")

    async def run_store_io(self, operation, /, *args, **kwargs):
        return operation(*args, **kwargs)


class _BlockingAgent(_StreamingAgent):
    """Hold one WebUI turn open so reconnect and duplicate-submit state can be asserted."""

    def __init__(self) -> None:
        super().__init__(reply="finished")
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def process_direct(self, content: str, **kwargs):
        self.calls.append((content, kwargs["session_key"]))
        self.started.set()
        await self.release.wait()
        on_stream = kwargs.get("on_stream")
        if on_stream is not None:
            await on_stream("finished")
        return SimpleNamespace(content="finished", media=[])


def _make_app(
    tmp_path: Path,
    *,
    webui_enabled: bool,
    admin_enabled: bool = True,
    agent=None,
    session_manager=None,
    broadcaster=None,
    cron_service=None,
    status_enabled: bool = False,
):
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    config = Config()
    config.gateway.admin.enabled = admin_enabled
    config.gateway.admin.auth_key = AUTH_KEY if admin_enabled else ""
    config.gateway.webui.enabled = webui_enabled
    config.gateway.status.enabled = status_enabled
    save_config(config, config_path)
    return create_http_app(
        config_path=config_path,
        workspace=workspace,
        agent=agent,
        session_manager=session_manager or SessionManager(workspace),
        webui_broadcaster=broadcaster,
        webui_cron_service=cron_service,
    )


def _auth_cookies() -> dict[str, str]:
    return {"hahobot_admin_session": _build_session_cookie(AUTH_KEY), "hahobot_admin_lang": "en"}


def _page_token(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None
    return match[1]


async def _browser_post(client, path, *, data=None, **kwargs):
    cookies = _auth_cookies()
    page = await client.get("/app", cookies=cookies)
    token = _page_token(await page.text())
    if path == "/app/transcribe":
        headers = {"X-CSRF-Token": token, **kwargs.pop("headers", {})}
        return await client.post(path, data=data, headers=headers, cookies=cookies, **kwargs)
    return await client.post(
        path, data={**(data or {}), "csrf_token": token}, cookies=cookies, **kwargs
    )


def _set_checkpoint(tmp_path: Path, session_key: str, cp: dict) -> None:
    sm = SessionManager(tmp_path / "workspace")
    session = sm.get_or_create(session_key)
    session.metadata["working_checkpoint"] = cp
    sm.save(session)


def _make_app_with_groq(tmp_path: Path):
    config_path = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    config = Config()
    config.gateway.admin.enabled = True
    config.gateway.admin.auth_key = AUTH_KEY
    config.gateway.webui.enabled = True
    config.providers.groq.api_key = "groq-key"
    save_config(config, config_path)
    return create_http_app(
        config_path=config_path,
        workspace=workspace,
        agent=_StreamingAgent(),
        session_manager=SessionManager(workspace),
    )


@pytest_asyncio.fixture
async def client_factory():
    clients: list[TestClient] = []

    async def _make(app):
        client = TestClient(TestServer(app))
        await client.start_server()
        clients.append(client)
        return client

    try:
        yield _make
    finally:
        for client in clients:
            await client.close()


@pytest.mark.parametrize("proxy_https", [False, True])
async def test_browser_login_requires_origin_and_nonce_bound_token(
    tmp_path: Path, client_factory, proxy_https
):
    client = await client_factory(_make_app(tmp_path, webui_enabled=True))
    url = client.make_url("/")
    headers = {"X-Forwarded-Proto": "https"} if proxy_https else {}
    origin = str(url.with_scheme("https" if proxy_https else "http").origin())
    page = await client.get("/admin/login", headers=headers)
    nonce = page.cookies["hahobot_login_nonce"]
    assert bool(nonce["secure"]) is proxy_https
    token = _page_token(await page.text())
    form = {"csrf_token": token, "auth_key": AUTH_KEY}
    for fields, cookies, source in (
        ({"auth_key": AUTH_KEY}, {}, origin),
        (form, {"hahobot_login_nonce": "unrelated"}, origin),
        (form, {}, "https://other.example"),
    ):
        denied = await client.post(
            "/admin/login",
            data=fields,
            cookies={"hahobot_login_nonce": nonce.value, **cookies},
            headers={**headers, "Origin": source},
            allow_redirects=False,
        )
        assert denied.status == 403
        assert "hahobot_admin_session" not in denied.cookies

    accepted = await client.post(
        "/admin/login",
        data=form,
        cookies={"hahobot_login_nonce": nonce.value},
        headers={**headers, "Origin": origin},
        allow_redirects=False,
    )
    assert accepted.status == 302
    session = accepted.cookies["hahobot_admin_session"]
    assert session["httponly"] and session["samesite"] == "Strict"
    assert bool(session["secure"]) is proxy_https
    assert bool(accepted.cookies["hahobot_admin_lang"]["secure"]) is proxy_https
    assert all(
        accepted.cookies[name]["max-age"] == "0"
        for name in ("hahobot_login_nonce", "nanobot_admin_session", "nanobot_admin_lang")
    )


async def test_gateway_shutdown_closes_open_chat_socket(tmp_path: Path, client_factory):
    from aiohttp import WSCloseCode, WSMsgType

    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    ws = await client.ws_connect("/app/ws", headers={"Cookie": _cookie_header()})
    await ws.receive_json()
    shutdown = asyncio.create_task(app.shutdown())
    closing = await ws.receive(timeout=2)
    assert closing.type == WSMsgType.CLOSE
    assert closing.data == WSCloseCode.GOING_AWAY
    await ws.close()
    await asyncio.wait_for(shutdown, timeout=2)


async def test_admin_and_webui_post_guard_precedes_route_actions(tmp_path: Path, client_factory):
    cron = _FakeCron()
    client = await client_factory(_make_app(tmp_path, webui_enabled=True, cron_service=cron))
    original = (tmp_path / "config.json").read_bytes()
    cookies = _auth_cookies()
    page = await client.get("/app", cookies=cookies)
    token = _page_token(await page.text())
    for path in (
        "/admin/config",
        "/admin/restart",
        "/admin/weixin/poll",
        "/admin/logout",
        "/admin/personas/new",
        "/admin/subagents/task/cancel",
        "/admin/skills/proposed/skill/approve",
        "/app/session/new",
        "/app/schedule",
        "/app/transcribe",
    ):
        response = await client.post(path, cookies=cookies, allow_redirects=False)
        assert response.status == 403, path
    field_only_upload = await client.post(
        "/app/transcribe", data={"csrf_token": token}, cookies=cookies
    )
    assert field_only_upload.status == 403
    path = "/app/schedule"
    data = {"csrf_token": token, "session": "webui:default", "message": "reminder", "delay": "5"}
    origin = str(client.make_url("/").origin())
    for source, session in (("https://other.example", cookies), (origin, _auth_cookies())):
        response = await client.post(
            path, data=data, cookies=session, headers={"Origin": source}, allow_redirects=False
        )
        assert response.status == 403
    assert cron.jobs == []
    assert (tmp_path / "config.json").read_bytes() == original
    response = await client.post(
        path, data=data, cookies=cookies, headers={"Origin": origin}, allow_redirects=False
    )
    assert response.status == 302
    assert [job["message"] for job in cron.jobs] == ["reminder"]
    page = await client.get("/admin", cookies=cookies)
    logout = await client.post(
        "/admin/logout",
        data={"csrf_token": _page_token(await page.text())},
        cookies=cookies,
        headers={"Origin": origin},
        allow_redirects=False,
    )
    assert logout.status == 302
    assert logout.cookies["hahobot_admin_session"]["max-age"] == "0"


async def test_browser_headers_cover_status_pages_and_errors(tmp_path: Path, client_factory):
    client = await client_factory(_make_app(tmp_path, webui_enabled=True, status_enabled=True))
    for path, status in (
        ("/admin", 302),
        ("/app/settings", 302),
        ("/status", 200),
        ("/app/missing", 404),
    ):
        resp = await client.get(path, allow_redirects=False)
        assert resp.status == status
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["Referrer-Policy"] == "same-origin"


async def test_webui_ws_checks_origin_before_upgrade(tmp_path: Path, client_factory):
    client = await client_factory(_make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent()))
    headers = {"Cookie": _cookie_header()}
    origin = str(client.make_url("/").origin())
    for invalid in ("https://other.example", "null", origin.replace("http:", "https:")):
        with pytest.raises(WSServerHandshakeError) as rejected:
            await client.ws_connect("/app/ws", origin=invalid, headers=headers)
        assert rejected.value.status == 403
        assert rejected.value.headers["X-Frame-Options"] == "DENY"
    async with client.ws_connect("/app/ws", origin=origin, headers=headers) as ws:
        assert (await ws.receive_json())["event"] == "ready"


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_disabled_returns_404(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=False)
    client = await client_factory(app)
    resp = await client.get("/app", cookies=_auth_cookies())
    assert resp.status == 404


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_requires_admin_enabled(tmp_path: Path, client_factory) -> None:
    # WebUI on but admin off → not reachable (auth + settings live in admin).
    app = _make_app(tmp_path, webui_enabled=True, admin_enabled=False)
    client = await client_factory(app)
    resp = await client.get("/app")
    assert resp.status == 404


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_unauthenticated_redirects_to_login(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True)
    client = await client_factory(app)
    resp = await client.get("/app", allow_redirects=False)
    assert resp.status == 302
    assert resp.headers["Location"].startswith("/admin/login")
    assert "next=/app" in resp.headers["Location"]


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_authenticated_renders_shell(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True, status_enabled=True)
    client = await client_factory(app)
    resp = await client.get("/app", cookies=_auth_cookies())
    assert resp.status == 200
    body = await resp.text()
    assert 'href="/admin/assets/webui.css"' in body
    stylesheet = await client.get("/admin/assets/webui.css")
    assert stylesheet.status == 200
    css = await stylesheet.text()
    assert 'data-session="webui:default"' in body
    assert "/app/ws" in body
    assert "Send" in body  # composer send label (en locale)
    assert 'class="lang-menu"' in body
    assert 'class="lang-popover"' in body
    assert 'role="menuitemradio"' in body
    assert "--motion-press: 120ms" in css
    assert "--accent: #0a84ff" in css
    assert ".msg.live" in css
    assert 'wrap.className = "msg " + role + " live"' in body
    assert "@view-transition" not in css
    assert 'href="/status"' in body
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert "@media (hover: hover) and (pointer: fine)" in css


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_settings_requires_auth(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True)
    client = await client_factory(app)
    resp = await client.get("/app/settings", allow_redirects=False)
    assert resp.status == 302
    assert resp.headers["Location"].startswith("/admin/login")


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_settings_disabled_returns_404(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=False)
    client = await client_factory(app)
    resp = await client.get("/app/settings", cookies=_auth_cookies())
    assert resp.status == 404


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_settings_renders_panels_and_links(tmp_path: Path, client_factory) -> None:
    agent = _StreamingAgent()
    agent.model = "openai/gpt-test"
    agent._last_usage = {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}
    app = _make_app(tmp_path, webui_enabled=True, agent=agent)
    client = await client_factory(app)
    resp = await client.get("/app/settings", cookies=_auth_cookies())
    assert resp.status == 200
    body = await resp.text()
    # runtime + token usage panels
    assert "openai/gpt-test" in body
    assert "20" in body  # total tokens
    # admin section cards are linked (folded into Settings)
    for href in ("/admin/config", "/admin/personas", "/admin/skills", "/admin/cron"):
        assert f'href="{href}"' in body
    # memory-layer panel labels
    assert "PROFILE.md" in body and "INSIGHTS.md" in body
    assert 'href="/status"' not in body


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_settings_usage_empty(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    resp = await client.get("/app/settings", cookies=_auth_cookies())
    assert resp.status == 200
    body = await resp.text()
    assert "No usage recorded yet." in body


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_new_session_redirects_with_webui_key(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True)
    client = await client_factory(app)
    resp = await _browser_post(
        client,
        "/app/session/new",
        data={"name": "My Chat"},
        allow_redirects=False,
    )
    assert resp.status == 302
    assert resp.headers["Location"].startswith("/app?session=webui")
    assert "My-Chat" in resp.headers["Location"]


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_temporary_chat_is_process_local_and_can_save_copy(
    tmp_path: Path, client_factory
) -> None:
    from hahobot.gateway.webui.app import _WEBUI_SESSION_MANAGER_KEY
    from hahobot.session.temporary import is_temporary_session_key

    cron = _FakeCron()
    app = _make_app(
        tmp_path,
        webui_enabled=True,
        agent=_StreamingAgent(),
        cron_service=cron,
    )
    client = await client_factory(app)
    created = await _browser_post(
        client,
        "/app/session/new-temporary",
        allow_redirects=False,
    )
    assert created.status == 302
    key = unquote(created.headers["Location"].split("session=", 1)[1])
    assert is_temporary_session_key(key)

    page = await client.get(created.headers["Location"], cookies=_auth_cookies())
    body = await page.text()
    assert "Temporary chat · Messages stay only in this gateway process" in body
    assert 'action="/app/session/new-temporary"' in body
    assert 'action="/app/schedule"' not in body
    assert "Save copy" in body

    sm = app[_WEBUI_SESSION_MANAGER_KEY]
    temporary = sm.get_or_create(key)
    temporary.add_message("user", "scratch")
    sm.save(temporary)
    assert sm._get_session_path(key).exists() is False

    saved = await _browser_post(
        client,
        "/app/session/fork",
        data={"session": key},
        allow_redirects=False,
    )
    saved_key = unquote(saved.headers["Location"].split("session=", 1)[1])
    assert saved_key.startswith("webui:saved-")
    assert sm._get_session_path(saved_key).exists()
    assert sm.get_or_create(saved_key).messages[0]["content"] == "scratch"

    closed = await _browser_post(
        client,
        "/app/session/delete",
        data={"session": key, "current": key},
        allow_redirects=False,
    )
    assert closed.status == 302
    assert sm.list_temporary_sessions() == []


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_temporary_chat_rejects_schedule_post(tmp_path: Path, client_factory) -> None:
    cron = _FakeCron()
    app = _make_app(
        tmp_path,
        webui_enabled=True,
        agent=_StreamingAgent(),
        cron_service=cron,
    )
    client = await client_factory(app)

    response = await _browser_post(
        client,
        "/app/schedule",
        data={
            "session": "webui:__temporary__-manual",
            "delay": "5",
            "message": "must not persist",
        },
        allow_redirects=False,
    )

    assert response.status == 302
    assert cron.jobs == []


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_chat_ws_streams(tmp_path: Path, client_factory) -> None:
    agent = _StreamingAgent(reply="Hello")
    app = _make_app(tmp_path, webui_enabled=True, agent=agent)
    client = await client_factory(app)

    ws = await client.ws_connect("/app/ws", headers={"Cookie": _cookie_header()})
    ready = await ws.receive_json()
    assert ready["event"] == "ready"

    await ws.send_json({"event": "message", "text": "hi", "session": "webui:default"})

    events: list[dict] = []
    while True:
        frame = await ws.receive_json()
        events.append(frame)
        if frame["event"] == "stream_end":
            break

    await ws.close()

    kinds = [e["event"] for e in events]
    assert "delta" in kinds
    assert kinds[-1] == "stream_end"
    streamed = "".join(e.get("text", "") for e in events if e["event"] == "delta")
    assert streamed == "Hello"
    assert events[-1]["text"] == "Hello"
    assert agent.calls == [("hi", "webui:default")]


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_composer_ime_confirmation_preserves_draft(tmp_path, client_factory):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to exercise WebUI keyboard events")
    client = await client_factory(_make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent()))
    body = await (await client.get("/app", cookies=_auth_cookies())).text()
    composer = next(
        js for js in re.findall(r"<script>(.*?)</script>", body, re.S) if "composer-input" in js
    )
    subprocess.run(
        [node, str(Path(__file__).with_name("webui_composer_ime.mjs"))],
        input=composer,
        text=True,
        check=True,
        timeout=10,
    )


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_page_includes_reconnect_and_draft_recovery_contract(
    tmp_path: Path, client_factory
) -> None:
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)

    body = await (await client.get("/app", cookies=_auth_cookies())).text()

    assert "sessionStorage.getItem(DRAFT_KEY)" in body
    assert "sessionStorage.setItem(DRAFT_KEY" in body
    assert "sessionStorage.getItem(PENDING_KEY)" in body
    assert "sessionStorage.setItem(PENDING_KEY" in body
    assert "sessionStorage.removeItem(PENDING_KEY)" in body
    assert "sessionStorage.getItem(PENDING_TEXT_KEY)" in body
    assert "clearSubmittedDraft()" in body
    assert "Math.min(30000, 750 * Math.pow(2, reconnectAttempts))" in body
    assert 'window.addEventListener("online"' in body
    assert 'window.addEventListener("offline"' in body
    assert "request_id: id" in body
    assert "Connection lost. Reconnecting\\u2026 Your draft is preserved." in body
    assert 'id="composer-send" type="button" disabled' in body
    assert 'id="status-line" role="status" aria-live="polite"' in body


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_reconnect_reattaches_to_active_turn_without_duplicate_agent_call(
    tmp_path: Path, client_factory
) -> None:
    agent = _BlockingAgent()
    app = _make_app(tmp_path, webui_enabled=True, agent=agent)
    client = await client_factory(app)
    path = "/app/ws?session=webui:default"
    headers = {"Cookie": _cookie_header()}

    first = await client.ws_connect(path, headers=headers)
    first_ready = await first.receive_json()
    assert first_ready == {"event": "ready", "active_turn": None, "completed_request_id": None}
    await first.send_json(
        {
            "event": "message",
            "text": "one turn",
            "request_id": "req-1",
            "display_user": True,
        }
    )
    accepted = await first.receive_json()
    assert accepted["event"] == "accepted"
    assert accepted["request_id"] == "req-1"
    await asyncio.wait_for(agent.started.wait(), timeout=1)
    await first.close()

    second = await client.ws_connect(path, headers=headers)
    ready = await second.receive_json()
    assert ready["event"] == "ready"
    assert ready["active_turn"] == {
        "request_id": "req-1",
        "text": "one turn",
        "display_user": True,
    }
    await second.send_json(
        {
            "event": "message",
            "text": "one turn",
            "request_id": "req-1",
            "display_user": True,
        }
    )
    duplicate_receipt = await second.receive_json()
    assert duplicate_receipt["event"] == "accepted"
    assert agent.calls == [("one turn", "webui:default")]

    agent.release.set()
    terminal = None
    while terminal is None:
        frame = await asyncio.wait_for(second.receive_json(), timeout=2)
        if frame["event"] == "stream_end":
            terminal = frame
    assert terminal["request_id"] == "req-1"
    assert terminal["text"] == "finished"
    assert agent.calls == [("one turn", "webui:default")]
    await second.close()

    third = await client.ws_connect(path, headers=headers)
    ready = await third.receive_json()
    assert ready["active_turn"] is None
    assert ready["completed_request_id"] == "req-1"
    await third.send_json(
        {
            "event": "message",
            "text": "one turn",
            "request_id": "req-1",
            "display_user": True,
        }
    )
    completed = await third.receive_json()
    assert completed == {"event": "completed", "request_id": "req-1"}
    assert agent.calls == [("one turn", "webui:default")]
    await third.close()


@pytest.mark.asyncio
async def test_webui_broadcaster_close_cancels_detached_turn() -> None:
    from hahobot.gateway.webui.broadcast import WebUIBroadcaster

    broadcaster = WebUIBroadcaster()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def detached_turn() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    assert broadcaster.begin_turn(
        "webui:default",
        request_id="req-close",
        text="still running",
        display_user=True,
    )
    task = asyncio.create_task(detached_turn())
    broadcaster.track_turn_task("webui:default", task)
    await started.wait()

    await broadcaster.close()

    assert task.cancelled()
    assert cancelled.is_set()
    assert broadcaster.turn_active("webui:default") is False
    assert (
        broadcaster.begin_turn(
            "webui:default",
            request_id="req-after-close",
            text="too late",
            display_user=True,
        )
        is False
    )


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_chat_ws_rejects_unauthenticated(tmp_path: Path, client_factory) -> None:
    agent = _StreamingAgent()
    app = _make_app(tmp_path, webui_enabled=True, agent=agent)
    client = await client_factory(app)
    with pytest.raises(WSServerHandshakeError) as exc:
        await client.ws_connect("/app/ws")
    assert exc.value.status == 401


def _cookie_header() -> str:
    return "; ".join(f"{k}={v}" for k, v in _auth_cookies().items())


# --- Phase 4a: working-checkpoint panel -----------------------------------


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_checkpoint_panel_renders(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    _set_checkpoint(
        tmp_path,
        "webui:default",
        {"goal": "Ship the feature", "current_step": "Writing tests", "next_step": "Run CI"},
    )
    client = await client_factory(app)
    resp = await client.get("/app", cookies=_auth_cookies())
    body = await resp.text()
    assert 'id="checkpoint-panel"' in body
    assert "Ship the feature" in body
    assert "Writing tests" in body
    assert "Run CI" in body


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_checkpoint_panel_hidden_without_checkpoint(
    tmp_path: Path, client_factory
) -> None:
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    resp = await client.get("/app", cookies=_auth_cookies())
    body = await resp.text()
    # panel element exists but is hidden when there is no checkpoint
    assert 'id="checkpoint-panel"' in body
    assert "hidden" in body.split('id="checkpoint-panel"', 1)[1][:80]


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_ws_stream_end_includes_checkpoint(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    _set_checkpoint(tmp_path, "webui:default", {"goal": "G", "next_step": "N"})
    client = await client_factory(app)
    ws = await client.ws_connect("/app/ws", headers={"Cookie": _cookie_header()})
    await ws.receive_json()  # ready
    await ws.send_json({"event": "message", "text": "hi", "session": "webui:default"})
    end = None
    while True:
        frame = await ws.receive_json()
        if frame["event"] == "stream_end":
            end = frame
            break
    await ws.close()
    assert end["checkpoint"]["goal"] == "G"
    assert end["checkpoint"]["next_step"] == "N"


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_ws_emits_live_checkpoint_during_turn(tmp_path: Path, client_factory) -> None:
    # The panel must refresh mid-turn (on progress) rather than only at stream_end.
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    _set_checkpoint(tmp_path, "webui:default", {"goal": "G", "current_step": "working"})
    client = await client_factory(app)
    ws = await client.ws_connect("/app/ws", headers={"Cookie": _cookie_header()})
    await ws.receive_json()  # ready
    await ws.send_json({"event": "message", "text": "hi", "session": "webui:default"})
    events = []
    while True:
        frame = await ws.receive_json()
        events.append(frame)
        if frame["event"] == "stream_end":
            break
    await ws.close()
    kinds = [e["event"] for e in events]
    # a live checkpoint frame arrived before the turn ended
    assert "checkpoint" in kinds
    assert kinds.index("checkpoint") < kinds.index("stream_end")
    live = next(e for e in events if e["event"] == "checkpoint")
    assert live["checkpoint"]["goal"] == "G"


# --- Phase 4c: session forking --------------------------------------------


@pytest.mark.parametrize(
    ("action", "key"),
    [
        ("delete", "webui:blocked"),
        ("clear", "webui:blocked"),
        ("fork", "webui:blocked"),
        ("fork", "webui:__temporary__-blocked"),
    ],
)
async def test_webui_mutation_settles_accepted_turn(
    tmp_path, client_factory, monkeypatch, action, key
):
    """Exercise the real socket, HTTP form, turn locks, persistence and temporary save-copy."""
    from unittest.mock import AsyncMock, MagicMock

    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.queue import MessageBus
    from hahobot.gateway.webui.broadcast import WebUIBroadcaster
    from hahobot.providers.base import GenerationSettings, LLMResponse
    from hahobot.session.temporary import is_temporary_session_key

    workspace = tmp_path / "workspace"
    sm = SessionManager(workspace)
    sm.legacy_sessions_dir = tmp_path / "legacy-sessions"
    model_entered, finish_model, mutation_entered = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    provider = MagicMock()
    provider.generation = GenerationSettings(max_tokens=0)
    provider.estimate_prompt_tokens.return_value = (64, "test")

    async def reply(**_):
        model_entered.set()
        await finish_model.wait()
        return LLMResponse(content="final reply")

    provider.chat_stream_with_retry = AsyncMock(side_effect=reply)
    agent = AgentLoop(MessageBus(), provider, workspace, model="local-test", session_manager=sm)
    b = WebUIBroadcaster()
    wait_for_turn = b.wait_for_turn

    async def observed_wait(session_key):
        mutation_entered.set()
        await wait_for_turn(session_key)

    monkeypatch.setattr(b, "wait_for_turn", observed_wait)
    app = _make_app(tmp_path, webui_enabled=True, agent=agent, session_manager=sm, broadcaster=b)
    client = await client_factory(app)
    ws = await client.ws_connect(f"/app/ws?session={key}", headers={"Cookie": _cookie_header()})
    async with asyncio.timeout(10):
        try:
            assert (await ws.receive_json())["event"] == "ready"
            # Even a turn accepted before process_direct takes its transcript lock owns its place.
            async with sm.get_turn_lock(key):
                await ws.send_json({"event": "message", "text": "question", "request_id": "r"})
                assert (await ws.receive_json())["event"] == "accepted"
                mutation = asyncio.create_task(
                    _browser_post(
                        client,
                        f"/app/session/{action}",
                        data={"session": key},
                        allow_redirects=False,
                    )
                )
                await mutation_entered.wait()
                assert not model_entered.is_set() and not mutation.done()
            await model_entered.wait()
            assert not mutation.done()
            finish_model.set()
            result = await mutation
            assert result.status == 302
            while (frame := await ws.receive_json())["event"] != "stream_end":
                assert frame["event"] != "error"
            assert frame["request_id"] == "r"
        finally:
            finish_model.set()
            await ws.close()
            await agent.close_mcp()

    disk = SessionManager(workspace)
    if action == "delete":
        assert not disk._get_session_path(key).exists()
        assert key not in sm._cache
    elif action == "clear":
        assert not disk.get_or_create(key).messages
        assert "working_checkpoint" not in disk.get_or_create(key).metadata
    else:
        fork_key = unquote(result.headers["Location"].split("session=")[1])
        assert fork_key != key
        fork = disk.get_or_create(fork_key)
        assert [m["content"] for m in fork.messages] == ["question", "final reply"]
        assert (
            "runtime_checkpoint" not in fork.metadata and "pending_user_turn" not in fork.metadata
        )
        if is_temporary_session_key(key):
            assert fork_key.startswith("webui:saved-")
            assert not disk._get_session_path(key).exists()
    assert b.completed_request_id(key) == "r"


@pytest.mark.parametrize("scoped", [False, True])
async def test_webui_handshake_during_partial_workspace_publication(
    tmp_path, client_factory, scoped
):
    from contextlib import asynccontextmanager

    from hahobot.gateway.http import GatewayHttpServer

    a, other = tmp_path / "a", tmp_path / "b"
    sm = SessionManager(a)
    handshake = asyncio.Event()

    class ObservedAgent(_StreamingAgent):
        @asynccontextmanager
        async def workspace_operation(self):
            handshake.set()
            async with sm.workspace_gate.use():
                yield

    config = Config()
    config.gateway.admin.enabled, config.gateway.admin.auth_key = True, AUTH_KEY
    config.gateway.webui.enabled = True
    path = tmp_path / "config.json"
    save_config(config, path)
    agent = ObservedAgent()
    server = GatewayHttpServer(
        "127.0.0.1", 0, config_path=path, workspace=a, agent=agent, session_manager=sm
    )
    client = await client_factory(server._app)
    url = "/app/ws?session=webui:same"
    if scoped:
        url += f"&workspace={_workspace_scope(a)}"
    async with asyncio.timeout(5):
        async with sm.workspace_gate.switch():
            sm.rebind_workspace(other)
            # The old HTTP view is still visible while SessionManager already points to B.
            ws = await client.ws_connect(url, headers={"Cookie": _cookie_header()})
            await ws.send_json({"event": "message", "text": "from A", "request_id": "A"})
            await handshake.wait()
            server.update_runtime_workspace(other)
        frame = await ws.receive_json()
        assert frame == {"event": "workspace_changed"}
        await ws.close()
    assert not agent.calls
    assert sm.list_sessions() == []


async def test_webui_workspace_change_expires_old_scope(tmp_path, client_factory):
    from hahobot.gateway.http import GatewayHttpServer
    from hahobot.gateway.webui.broadcast import WebUIBroadcaster

    a, other = tmp_path / "a", tmp_path / "b"
    config = Config()
    config.gateway.admin.enabled, config.gateway.admin.auth_key = True, AUTH_KEY
    config.gateway.webui.enabled = True
    path = tmp_path / "config.json"
    save_config(config, path)
    sm, b, cron = SessionManager(a), WebUIBroadcaster(), _FakeCron()
    for workspace in (a, other):
        (workspace / "out").mkdir(parents=True)
        (workspace / "out" / "report.png").write_bytes(workspace.name.encode())
    old_session = sm.get_or_create("webui:same")
    old_session.add_message("assistant", "old image", media=[str(a / "out" / "report.png")])
    sm.save(old_session)
    server = GatewayHttpServer(
        "127.0.0.1",
        0,
        config_path=path,
        workspace=a,
        agent=_StreamingAgent(),
        session_manager=sm,
        webui_broadcaster=b,
        webui_cron_service=cron,
    )
    client = await client_factory(server._app)
    cookies = _auth_cookies()
    page = await client.get("/app", cookies=cookies)
    body = await page.text()
    scope = re.search(r'data-workspace="([^"]+)"', body)[1]
    old_page = await client.get("/app?session=webui:same", cookies=cookies)
    old_media = re.search(r'src="(/app/media/report[^"]+)"', await old_page.text())[1]
    assert await (await client.get(old_media, cookies=cookies)).read() == b"a"
    csrf = _page_token(body)
    ws = await client.ws_connect(
        f"/app/ws?session=webui:same&workspace={scope}", headers={"Cookie": _cookie_header()}
    )
    assert (await ws.receive_json())["event"] == "ready"
    await ws.send_json({"event": "message", "text": "hello", "request_id": "A"})
    while (await ws.receive_json())["event"] != "stream_end":
        pass
    assert b.completed_request_id("webui:same") == "A"
    async with sm.workspace_gate.switch():
        sm.rebind_workspace(other)
        server.update_runtime_workspace(other)
    assert b.completed_request_id("webui:same") is None
    assert (await client.get(old_media, cookies=cookies)).status == 409
    # Legacy links use the active workspace; a scoped A link cannot serve B's file.
    assert await (await client.get("/app/media/report.png", cookies=cookies)).read() == b"b"
    assert (await ws.receive_json())["event"] == "workspace_changed"
    await ws.close()
    current = sm.get_or_create("webui:same")
    current.add_message("user", "belongs to B")
    sm.save(current)
    for route in [
        "/app/session/clear",
        "/app/session/delete",
        "/app/session/fork",
        "/app/session/new-temporary",
        "/app/schedule",
    ]:
        result = await client.post(
            route,
            data={
                "workspace": scope,
                "csrf_token": csrf,
                "session": "webui:same",
                "message": "must not schedule in B",
                "delay": "2",
            },
            cookies=cookies,
            allow_redirects=False,
        )
        assert result.status == 409
    assert sm.get_or_create("webui:same").messages[0]["content"] == "belongs to B"
    assert not cron.jobs and not sm.list_temporary_sessions()


async def test_webui_new_session_waits_for_workspace_before_validating_scope(
    tmp_path, client_factory
):
    from contextlib import asynccontextmanager

    from hahobot.gateway.admin import update_admin_runtime_workspace

    a, b = tmp_path / "workspace", tmp_path / "new-workspace"
    sm = SessionManager(a)
    entered = asyncio.Event()

    class ObservedAgent(_StreamingAgent):
        @asynccontextmanager
        async def workspace_operation(self):
            entered.set()
            async with sm.workspace_gate.use():
                yield

    app = _make_app(tmp_path, webui_enabled=True, agent=ObservedAgent(), session_manager=sm)
    client = await client_factory(app)
    cookies = _auth_cookies()
    token = _page_token(await (await client.get("/app", cookies=cookies)).text())
    entered.clear()
    async with asyncio.timeout(3):
        async with sm.workspace_gate.switch():
            sm.rebind_workspace(b)
            create = asyncio.create_task(
                client.post(
                    "/app/session/new",
                    data={
                        "name": "old-view",
                        "workspace": _workspace_scope(a),
                        "csrf_token": token,
                    },
                    cookies=cookies,
                    allow_redirects=False,
                )
            )
            await entered.wait()
            assert not create.done()
            update_admin_runtime_workspace(app, b)
        assert (await create).status == 409


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_fork_copies_conversation(tmp_path: Path, client_factory) -> None:
    # seed a source session with messages + persona metadata
    sm = SessionManager(tmp_path / "workspace")
    src = sm.get_or_create("webui:default")
    src.add_message("user", "hello")
    src.add_message("assistant", "hi there")
    src.metadata["persona"] = "Aria"
    sm.save(src)

    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    resp = await _browser_post(
        client,
        "/app/session/fork",
        data={"session": "webui:default"},
        allow_redirects=False,
    )
    assert resp.status == 302
    location = resp.headers["Location"]
    assert location.startswith(
        ("/app?session=webui%3Adefault-fork-", "/app?session=webui:default-fork-")
    )

    # the forked session on disk carries a copy of the messages + persona
    fork_key = location.split("session=", 1)[1].replace("%3A", ":")
    reader = SessionManager(tmp_path / "workspace")
    fork = reader.get_or_create(fork_key)
    roles = [m["role"] for m in fork.messages]
    assert roles == ["user", "assistant"]
    assert fork.metadata.get("persona") == "Aria"
    # source is untouched
    assert len(reader.get_or_create("webui:default").messages) == 2


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_chat_renders_fork_button(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    resp = await client.get("/app", cookies=_auth_cookies())
    body = await resp.text()
    assert 'action="/app/session/fork"' in body
    assert 'id="scroll-latest"' in body


async def test_webui_delete_confirmation_quotes_localized_text(
    tmp_path, client_factory, monkeypatch
):
    from hahobot.gateway.webui import app as webui

    app = _make_app(tmp_path, webui_enabled=True)
    sm = SessionManager(tmp_path / "workspace")
    sm.save(sm.get_or_create("webui:example"))
    original = webui._t
    label = """Delete the team's "notes"?"""
    monkeypatch.setattr(
        webui, "_t", lambda req, key: label if key == "webui_delete_confirm" else original(req, key)
    )
    client = await client_factory(app)
    page = await client.get("/app", cookies=_auth_cookies())
    match = re.search(r"""onsubmit='return confirm\((.*?)\);'""", await page.text())
    assert match and json.loads(unescape(match[1])) == label


# --- Phase 4b: voice input (transcription) --------------------------------


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_transcribe_not_configured(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    from aiohttp import FormData

    form = FormData()
    form.add_field("audio", b"fakeaudio", filename="v.webm", content_type="audio/webm")
    resp = await _browser_post(client, "/app/transcribe", data=form)
    assert resp.status == 503
    body = await resp.json()
    assert body["error"] == "transcription_not_configured"


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "audio_size, trailing, expected_status", [(8192, "", 200), (8193, "", 413), (8192, "x", 413)]
)
async def test_webui_transcribe_size_limit(
    tmp_path: Path,
    client_factory,
    monkeypatch,
    audio_size: int,
    trailing: str,
    expected_status: int,
) -> None:
    from hahobot.gateway.webui import app as webui

    audio = b"a" * audio_size
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(webui, "_MAX_TRANSCRIPTION_BYTES", 8192)
    monkeypatch.setattr(webui.tempfile, "tempdir", str(uploads))
    transcribed = []

    async def _fake_transcribe(self, file_path):
        transcribed.append(Path(file_path).read_bytes())
        return "hello from voice"

    monkeypatch.setattr(
        "hahobot.providers.transcription.GroqTranscriptionProvider.transcribe",
        _fake_transcribe,
    )
    app = _make_app_with_groq(tmp_path)
    client = await client_factory(app)
    from aiohttp import FormData

    form = FormData()
    form.add_field("audio", audio, filename="v.webm", content_type="audio/webm")
    if trailing:
        form.add_field("note", trailing)
    resp = await _browser_post(client, "/app/transcribe", data=form)
    assert resp.status == expected_status
    assert list(uploads.iterdir()) == []
    if expected_status == 200:
        assert await resp.json() == {"text": "hello from voice"}
        assert transcribed == [audio]
    else:
        assert await resp.json() == {"error": "upload_too_large"}
        assert transcribed == []


@pytest.mark.parametrize(
    "case", ["content_length", "chunked_preamble", "chunked_epilogue", "parts"]
)
async def test_transcribe_limits_multipart_framing(tmp_path, client_factory, monkeypatch, case):
    from unittest.mock import AsyncMock

    from hahobot.gateway.webui import app as webui

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(webui.tempfile, "tempdir", str(uploads))
    monkeypatch.setattr(webui, "_MAX_TRANSCRIPTION_FORM_BYTES", 512)
    monkeypatch.setattr(webui, "_MAX_TRANSCRIPTION_PARTS", 2)
    transcribe = AsyncMock()
    monkeypatch.setattr(
        "hahobot.providers.transcription.GroqTranscriptionProvider.transcribe", transcribe
    )
    client = await client_factory(_make_app_with_groq(tmp_path))
    audio = b'--voice\r\nContent-Disposition: form-data; name="audio"\r\n\r\ntest\r\n'
    empty = b'--voice\r\nContent-Disposition: form-data; name="note"\r\n\r\n\r\n'
    end = b"--voice--\r\n"
    notes = b"voice memo\r\n" * 60
    if case == "content_length":

        def unexpected_reader(*args):
            pytest.fail("declared oversized body reached multipart parsing")

        monkeypatch.setattr(webui, "_AudioFormReader", unexpected_reader)
        body = notes + audio + end
    elif case == "parts":
        body = audio + empty * 2 + end
    else:

        async def chunks():
            if case == "chunked_preamble":
                yield notes
            yield audio + end
            if case == "chunked_epilogue":
                # MultipartReader only consumes two epilogue lines after the last boundary.
                yield b"one\r\ntwo\r\n"
                await asyncio.sleep(0)
                yield notes

        body = chunks()
    resp = await _browser_post(
        client,
        "/app/transcribe",
        data=body,
        headers={"Content-Type": "multipart/form-data; boundary=voice"},
    )
    assert resp.status == 413
    assert await resp.json() == {"error": "upload_too_large"}
    transcribe.assert_not_awaited()
    assert list(uploads.iterdir()) == []


async def test_transcribe_accepts_full_audio_budget_with_form_headers(
    tmp_path, client_factory, monkeypatch
):
    from aiohttp import FormData

    sizes = []

    async def transcribe(self, file_path):
        sizes.append(Path(file_path).stat().st_size)
        return "voice"

    monkeypatch.setattr(
        "hahobot.providers.transcription.GroqTranscriptionProvider.transcribe", transcribe
    )
    client = await client_factory(_make_app_with_groq(tmp_path))
    form = FormData()
    size = 25 * 1024 * 1024
    form.add_field("audio", b"a" * size, filename="test.webm", content_type="audio/webm")
    resp = await _browser_post(client, "/app/transcribe", data=form)
    assert resp.status == 200 and await resp.json() == {"text": "voice"}
    assert sizes == [size]


@pytest.mark.parametrize("error", ["http", "runtime", "assertion"])
async def test_transcribe_multipart_parser_errors_are_client_errors(
    tmp_path, client_factory, monkeypatch, error
):
    from aiohttp import FormData, MultipartReader
    from aiohttp.http_exceptions import HttpProcessingError

    from hahobot.gateway.webui import app as webui

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(webui.tempfile, "tempdir", str(uploads))
    original_next = MultipartReader.next

    async def read_part(reader):
        if list(uploads.rglob("audio.webm")):
            errors = {
                "http": HttpProcessingError,
                "runtime": RuntimeError,
                "assertion": AssertionError,
            }
            raise errors[error]()
        return await original_next(reader)

    monkeypatch.setattr(MultipartReader, "next", read_part)
    client = await client_factory(_make_app_with_groq(tmp_path))
    form = FormData()
    form.add_field("audio", b"memo", filename="audio.webm")
    resp = await _browser_post(client, "/app/transcribe", data=form)
    assert resp.status == 400
    assert await resp.json() == {"error": "invalid_multipart"}
    assert list(uploads.iterdir()) == []


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_transcribe_requires_auth(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    resp = await client.post("/app/transcribe", data={"x": "1"}, allow_redirects=False)
    assert resp.status == 401
    assert await resp.json() == {"error": "unauthorized"}


# --- admin chrome unified with the WebUI topbar ---------------------------


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_admin_shows_webui_topbar_when_enabled(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True, status_enabled=True)
    client = await client_factory(app)
    resp = await client.get("/admin", cookies=_auth_cookies())
    assert resp.status == 200
    body = await resp.text()
    assert 'href="/admin/assets/admin.css"' in body
    stylesheet = await client.get("/admin/assets/admin.css")
    assert stylesheet.status == 200
    css = await stylesheet.text()
    assert '<div class="webui-topbar">' in body
    assert 'href="/app"' in body
    assert 'href="/app/settings"' in body
    assert "--ease-out: cubic-bezier(0.23, 1, 0.32, 1)" in css
    assert "--accent: #0a84ff" in css
    assert "backdrop-filter: blur(28px)" in css
    assert 'href="/status"' in body
    assert "@media (prefers-reduced-transparency: reduce)" in css


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_admin_no_topbar_when_webui_disabled(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=False, admin_enabled=True)
    client = await client_factory(app)
    resp = await client.get("/admin", cookies=_auth_cookies())
    assert resp.status == 200
    body = await resp.text()
    assert '<div class="webui-topbar">' not in body


# --- Phase 3: persona selector + inline media -----------------------------


def test_media_url_for_maps_and_rejects(tmp_path: Path) -> None:
    from hahobot.gateway.webui.app import _media_url_for

    root = tmp_path / "workspace" / "out"
    root.mkdir(parents=True)
    inside = root / "image_gen" / "pic.png"
    inside.parent.mkdir(parents=True)
    inside.write_bytes(b"x")

    assert (
        _media_url_for(str(inside), root)
        == f"/app/media/image_gen/pic.png?workspace={_workspace_scope(root.parent)}"
    )
    # remote URLs pass through
    assert _media_url_for("https://cdn.example.com/x.png", root) == "https://cdn.example.com/x.png"
    # files outside workspace/out are rejected
    outside = tmp_path / "workspace" / "secret.txt"
    outside.write_text("nope")
    assert _media_url_for(str(outside), root) is None
    assert _media_url_for("", root) is None


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_chat_renders_persona_selector(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    resp = await client.get("/app", cookies=_auth_cookies())
    body = await resp.text()
    assert 'id="persona-select"' in body
    assert "<option" in body


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_ws_stream_end_includes_media(tmp_path: Path, client_factory) -> None:
    workspace = tmp_path / "workspace"
    media_file = workspace / "out" / "image_gen" / "pic.png"
    media_file.parent.mkdir(parents=True)
    media_file.write_bytes(b"img")
    agent = _StreamingAgent(reply="here", media=[str(media_file)])
    app = _make_app(tmp_path, webui_enabled=True, agent=agent)
    client = await client_factory(app)

    ws = await client.ws_connect("/app/ws", headers={"Cookie": _cookie_header()})
    await ws.receive_json()  # ready
    await ws.send_json({"event": "message", "text": "draw", "session": "webui:default"})
    end = None
    while True:
        frame = await ws.receive_json()
        if frame["event"] == "stream_end":
            end = frame
            break
    await ws.close()
    assert end["media"] == [f"/app/media/image_gen/pic.png?workspace={_workspace_scope(workspace)}"]


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_refresh_renders_persisted_media(tmp_path: Path, client_factory) -> None:
    workspace = tmp_path / "workspace"
    image = workspace / "out" / "image_gen" / "saved image.png"
    document = workspace / "out" / "reports" / "result.pdf"
    outside = workspace / "secret.png"
    image.parent.mkdir(parents=True)
    document.parent.mkdir(parents=True)
    image.write_bytes(b"img")
    document.write_bytes(b"pdf")
    outside.write_bytes(b"secret")

    # Proactive/message-tool deliveries persist media on assistant messages. A
    # media-only row must survive the same refresh path as a row with text.
    sm = SessionManager(workspace)
    session = sm.get_or_create("webui:default")
    session.add_message(
        "assistant",
        "",
        media=[
            str(image),
            str(document),
            str(workspace / "out" / "diagram.svg"),
            "https://cdn.example.com/remote.webp?sig=1",
            "https://cdn.example.com/archive.zip",
            str(outside),
            "javascript:alert(1)",
        ],
    )
    sm.save(session)

    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    resp = await client.get("/app", cookies=_auth_cookies())
    assert resp.status == 200
    body = await resp.text()

    scope = _workspace_scope(workspace)
    assert f'src="/app/media/image_gen/saved%20image.png?workspace={scope}"' in body
    assert 'src="https://cdn.example.com/remote.webp?sig=1"' in body
    assert f'href="/app/media/reports/result.pdf?workspace={scope}"' in body
    assert ">result.pdf</a>" in body
    assert f'href="/app/media/diagram.svg?workspace={scope}"' in body
    assert f'src="/app/media/diagram.svg?workspace={scope}"' not in body
    assert 'href="https://cdn.example.com/archive.zip"' in body
    assert ">archive.zip</a>" in body
    assert "secret.png" not in body
    assert "javascript:alert" not in body


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_media_serves_and_guards(tmp_path: Path, client_factory) -> None:
    workspace = tmp_path / "workspace"
    (workspace / "out").mkdir(parents=True)
    (workspace / "out" / "pic.png").write_bytes(b"imgdata")
    (workspace / "secret.txt").write_text("top secret")
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)

    ok = await client.get("/app/media/pic.png", cookies=_auth_cookies())
    assert ok.status == 200
    assert await ok.read() == b"imgdata"
    assert ok.content_type == "image/png"
    assert "Content-Disposition" not in ok.headers
    assert ok.headers["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert ok.headers["X-Content-Type-Options"] == "nosniff"

    for extension in ("SVG", "html", "htm", "xml", "js", "pdf"):
        name = f"example.{extension}"
        (workspace / "out" / name).write_bytes(b"ordinary fixture")
        download = await client.get(f"/app/media/{name}", cookies=_auth_cookies())
        assert download.status == 200
        assert await download.read() == b"ordinary fixture"
        assert download.headers["Content-Disposition"] == "attachment"
        assert download.content_type == "application/octet-stream"
        assert download.headers["Content-Security-Policy"] == ok.headers["Content-Security-Policy"]
        assert download.headers["X-Content-Type-Options"] == "nosniff"

    missing = await client.get("/app/media/nope.png", cookies=_auth_cookies())
    assert missing.status == 404
    assert missing.headers["Content-Security-Policy"] == ok.headers["Content-Security-Policy"]

    # path traversal outside workspace/out is rejected
    traversal = await client.get("/app/media/../secret.txt", cookies=_auth_cookies())
    assert traversal.status == 404

    unauth = await client.get("/app/media/pic.png")
    assert unauth.status == 401


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_media_disabled_returns_404(tmp_path: Path, client_factory) -> None:
    app = _make_app(tmp_path, webui_enabled=False, agent=_StreamingAgent())
    client = await client_factory(app)
    resp = await client.get("/app/media/pic.png", cookies=_auth_cookies())
    assert resp.status == 404


# --- WebUI proactive push (broadcaster + webui pseudo-channel) -------------


@pytest.mark.asyncio
async def test_broadcaster_register_and_scope() -> None:
    from hahobot.gateway.webui.broadcast import WebUIBroadcaster, WebUIConnection

    b = WebUIBroadcaster()
    a1 = WebUIConnection("webui:default")
    a2 = WebUIConnection("webui:default")
    other = WebUIConnection("webui:other")
    b.register(a1)
    b.register(a2)
    b.register(other)
    assert b.connection_count("webui:default") == 2

    n = await b.broadcast("webui:default", {"event": "push", "text": "hi"})
    assert n == 2
    assert a1.queue.get_nowait()["text"] == "hi"
    assert a2.queue.get_nowait()["text"] == "hi"
    assert other.queue.empty()  # scoped to the target session only

    b.unregister(a1)
    assert b.connection_count("webui:default") == 1
    # broadcasting to a session with no connections is a no-op
    assert await b.broadcast("webui:nobody", {"event": "push"}) == 0


@pytest.mark.asyncio
async def test_webui_channel_send_maps_frame(tmp_path: Path) -> None:
    from hahobot.bus.events import OutboundMessage
    from hahobot.gateway.webui.broadcast import WebUIBroadcaster, WebUIConnection
    from hahobot.gateway.webui.channel import WebUIChannel

    workspace = tmp_path / "workspace"
    (workspace / "out").mkdir(parents=True)
    media_file = workspace / "out" / "pic.png"
    media_file.write_bytes(b"x")

    b = WebUIBroadcaster()
    conn = WebUIConnection("webui:default")
    b.register(conn)
    ch = WebUIChannel(b, bus=None, workspace=workspace)
    await ch.send(
        OutboundMessage(
            channel="webui", chat_id="default", content="reminder", media=[str(media_file)]
        )
    )
    frame = conn.queue.get_nowait()
    assert frame["event"] == "push"
    assert frame["text"] == "reminder"
    assert frame["media"] == [f"/app/media/pic.png?workspace={_workspace_scope(workspace)}"]
    # No session manager wired → no checkpoint attached (must not raise).
    assert frame["checkpoint"] is None


@pytest.mark.asyncio
async def test_webui_channel_push_carries_checkpoint(tmp_path: Path) -> None:
    from hahobot.bus.events import OutboundMessage
    from hahobot.gateway.webui.broadcast import WebUIBroadcaster, WebUIConnection
    from hahobot.gateway.webui.channel import WebUIChannel

    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    sm = SessionManager(workspace)
    session = sm.get_or_create("webui:default")
    session.metadata["working_checkpoint"] = {"goal": "cron goal", "current_step": "reminding"}
    sm.save(session)

    b = WebUIBroadcaster()
    conn = WebUIConnection("webui:default")
    b.register(conn)
    ch = WebUIChannel(b, bus=None, workspace=workspace, session_manager=sm)
    await ch.send(OutboundMessage(channel="webui", chat_id="default", content="ping"))
    frame = conn.queue.get_nowait()
    assert frame["event"] == "push"
    assert frame["checkpoint"]["goal"] == "cron goal"


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_ws_receives_proactive_push(tmp_path: Path, client_factory) -> None:
    from hahobot.bus.events import OutboundMessage
    from hahobot.gateway.webui.broadcast import WebUIBroadcaster
    from hahobot.gateway.webui.channel import WebUIChannel

    broadcaster = WebUIBroadcaster()
    sm = SessionManager(tmp_path / "workspace")
    app = _make_app(
        tmp_path,
        webui_enabled=True,
        agent=_StreamingAgent(),
        broadcaster=broadcaster,
        session_manager=sm,
    )
    client = await client_factory(app)

    ws = await client.ws_connect(
        "/app/ws?session=webui:default", headers={"Cookie": _cookie_header()}
    )
    assert (await ws.receive_json())["event"] == "ready"

    # a proactive delivery routed through the webui pseudo-channel reaches the client
    ch = WebUIChannel(broadcaster, bus=None, workspace=tmp_path / "workspace")
    ping = OutboundMessage(
        channel="webui",
        chat_id="default",
        content="scheduled ping",
        metadata={"proactive_persona": "Aria"},
    )
    await ch.send(ping)

    frame = await ws.receive_json()
    assert frame["event"] == "push"
    assert frame["text"] == "scheduled ping"
    assert frame["author"] == "Aria"
    session = sm.get_or_create("webui:default")
    session.add_visible_reply(ping, persona="Aria", delivered_event="proactive_message")
    sm.save(session)
    sm.invalidate(session.key)
    page = await (await client.get("/app", cookies=_auth_cookies())).text()
    assert '<small class="message-author">Aria</small>scheduled ping' in page

    # a push to a different session is not delivered to this client
    await ch.send(OutboundMessage(channel="webui", chat_id="other", content="not for you"))
    await ws.send_json({"event": "message", "text": "hi", "session": "webui:default"})
    seen = []
    while True:
        f = await ws.receive_json()
        seen.append(f)
        if f["event"] == "stream_end":
            break
    await ws.close()
    assert all(f.get("text") != "not for you" for f in seen)


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_push_offline_no_client(tmp_path: Path) -> None:
    # No connected client: broadcast is a no-op and must not raise.
    from hahobot.bus.events import OutboundMessage
    from hahobot.gateway.webui.broadcast import WebUIBroadcaster
    from hahobot.gateway.webui.channel import WebUIChannel

    b = WebUIBroadcaster()
    ch = WebUIChannel(b, bus=None, workspace=tmp_path / "workspace")
    await ch.send(OutboundMessage(channel="webui", chat_id="default", content="ping"))
    assert b.connection_count("webui:default") == 0


async def test_restart_notice_returns_to_saved_webui_history(tmp_path):
    from unittest.mock import MagicMock

    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.queue import MessageBus
    from hahobot.channels.manager import ChannelManager
    from hahobot.gateway.webui.broadcast import WebUIBroadcaster
    from hahobot.gateway.webui.channel import WebUIChannel
    from hahobot.utils.restart import RestartNotice

    root = tmp_path / "workspace"
    sessions = SessionManager(root)
    origin = sessions.get_or_create("webui:saved")
    origin.add_message("user", "hello")
    sessions.save(origin)
    bus = MessageBus()
    agent = AgentLoop(bus=bus, provider=MagicMock(), workspace=root, session_manager=sessions)
    manager = ChannelManager(Config(), bus)
    channel = WebUIChannel(
        WebUIBroadcaster(), bus, root, sessions, record_restart=agent._record_proactive_delivery
    )
    manager.channels["webui"] = channel
    owner = asyncio.create_task(channel.start())
    try:
        async with asyncio.timeout(2):
            for chat, workspace in (
                ("saved", tmp_path / "previous"),
                ("deleted", root),
                ("__temporary__-old", root),
                ("saved", root),
            ):
                await manager._send_restart_notice_when_started(
                    RestartNotice("webui", chat, "", str(workspace)), timeout_s=1, poll_s=0.01
                )
            # A pending startup notice cannot land in B, even if B has the same chat ID.
            new_root = tmp_path / "next"
            new_store = SessionManager(new_root)
            existing = new_store.get_or_create("webui:saved")
            existing.add_message("user", "different conversation")
            new_store.save(existing)
            async with sessions.workspace_gate.switch():
                pending = asyncio.create_task(
                    manager._send_restart_notice_when_started(
                        RestartNotice("webui", "saved", "", str(root))
                    )
                )
                await asyncio.sleep(0)
                assert not pending.done()
                sessions.rebind_workspace(new_root)
                channel._workspace = new_root
            await pending
            assert [m["content"] for m in sessions.get_or_create("webui:saved").messages] == [
                "different conversation"
            ]
    finally:
        await channel.stop()
        await owner
        await agent.close_mcp()
    assert not channel.is_running
    assert not sessions.list_temporary_sessions()
    restored = SessionManager(root)
    assert restored.file_revision("webui:deleted") is None
    assert [m["content"] for m in restored.get_or_create("webui:saved").messages] == [
        "hello",
        "Restart completed.",
    ]


@pytest.mark.asyncio
async def test_proactive_push_routes_through_channel_manager(tmp_path: Path) -> None:
    """End-to-end: bus -> ChannelManager._dispatch_outbound -> WebUIChannel -> client."""
    import asyncio
    import contextlib

    from hahobot.bus.events import OutboundMessage
    from hahobot.bus.queue import MessageBus
    from hahobot.channels.manager import ChannelManager
    from hahobot.gateway.webui.broadcast import WebUIBroadcaster, WebUIConnection
    from hahobot.gateway.webui.channel import WebUIChannel

    bus = MessageBus()
    manager = ChannelManager(Config(), bus)
    broadcaster = WebUIBroadcaster()
    conn = WebUIConnection("webui:default")
    broadcaster.register(conn)
    manager.channels["webui"] = WebUIChannel(broadcaster, bus, tmp_path / "workspace")

    old_file = tmp_path / "workspace" / "out" / "old.png"
    new_file = tmp_path / "new" / "out" / "new.png"
    for file in (old_file, new_file):
        file.parent.mkdir(parents=True)
        file.write_bytes(b"image")
    updated = Config()
    updated.agents.defaults.workspace = str(tmp_path / "new")
    manager.apply_runtime_config(updated)

    task = asyncio.create_task(manager._dispatch_outbound())
    try:
        await bus.publish_outbound(
            OutboundMessage(
                channel="webui",
                chat_id="default",
                content="scheduled ping",
                media=[str(old_file), str(new_file)],
            )
        )
        frame = await asyncio.wait_for(conn.queue.get(), timeout=2.0)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert frame["event"] == "push"
    assert frame["text"] == "scheduled ping"
    assert frame["media"] == [
        f"/app/media/new.png?workspace={_workspace_scope(new_file.parent.parent)}"
    ]


# --- schedule form (reminder → cron → webui push) -------------------------


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_schedule_form_shown_only_with_cron(tmp_path: Path, client_factory) -> None:
    # no cron service → no form
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    body = await (await client.get("/app", cookies=_auth_cookies())).text()
    assert 'action="/app/schedule"' not in body


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_schedule_creates_bound_reminder(tmp_path: Path, client_factory) -> None:
    from hahobot.session.origin import TurnOrigin

    cron = _FakeCron()
    sessions = SessionManager(tmp_path / "workspace")
    sessions.get_or_create("webui:default").metadata.update(persona="Aria", language="zh")
    app = _make_app(
        tmp_path,
        webui_enabled=True,
        agent=_StreamingAgent(),
        cron_service=cron,
        session_manager=sessions,
    )
    client = await client_factory(app)

    body = await (await client.get("/app", cookies=_auth_cookies())).text()
    assert 'action="/app/schedule"' in body

    resp = await _browser_post(
        client,
        "/app/schedule",
        data={"session": "webui:default", "delay": "5", "message": "stand up"},
        allow_redirects=False,
    )
    assert resp.status == 302
    assert len(cron.jobs) == 1
    job = cron.jobs[0]
    assert job["channel"] == "webui"
    assert job["origin"] == TurnOrigin("webui:default", "webui", "default", "Aria", "zh", "private")
    assert job["to"] == "default"
    assert job["deliver"] is True
    assert job["message"] == "stand up"
    assert job["delete_after_run"] is True
    assert job["schedule"].kind == "at"
    assert job["schedule"].at_ms > 0


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_schedule_ignores_bad_input(tmp_path: Path, client_factory) -> None:
    cron = _FakeCron()
    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent(), cron_service=cron)
    client = await client_factory(app)
    # empty message / non-positive delay → no job created, still redirects
    for data in (
        {"session": "webui:default", "delay": "5", "message": ""},
        {"session": "webui:default", "delay": "0", "message": "x"},
    ):
        resp = await _browser_post(client, "/app/schedule", data=data, allow_redirects=False)
        assert resp.status == 302
    assert cron.jobs == []


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_session_delete_removes_and_stays_on_current(
    tmp_path: Path, client_factory
) -> None:
    sm = SessionManager(tmp_path / "workspace")
    for key in ("webui:default", "webui:other"):
        s = sm.get_or_create(key)
        s.add_message("user", "hi")
        sm.save(s)

    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    resp = await _browser_post(
        client,
        "/app/session/delete",
        data={"session": "webui:other", "current": "webui:default"},
        allow_redirects=False,
    )
    assert resp.status == 302
    # Deleting a non-active conversation keeps you on the current one.
    assert resp.headers["Location"] in (
        "/app?session=webui%3Adefault",
        "/app?session=webui:default",
    )
    reader = SessionManager(tmp_path / "workspace")
    keys = {s["key"] for s in reader.list_sessions()}
    assert "webui:other" not in keys
    assert "webui:default" in keys


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_session_delete_current_falls_back_to_default(
    tmp_path: Path, client_factory
) -> None:
    sm = SessionManager(tmp_path / "workspace")
    s = sm.get_or_create("webui:foo")
    s.add_message("user", "hi")
    sm.save(s)

    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    resp = await _browser_post(
        client,
        "/app/session/delete",
        data={"session": "webui:foo", "current": "webui:foo"},
        allow_redirects=False,
    )
    assert resp.status == 302
    # Deleting the conversation you are viewing drops back to the default one.
    assert resp.headers["Location"] in (
        "/app?session=webui%3Adefault",
        "/app?session=webui:default",
    )


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_webui_shell_renders_delete_and_processing_indicator(
    tmp_path: Path, client_factory
) -> None:
    sm = SessionManager(tmp_path / "workspace")
    seeded = sm.get_or_create("webui:default")
    seeded.add_message("user", "hi")
    sm.save(seeded)

    app = _make_app(tmp_path, webui_enabled=True, agent=_StreamingAgent())
    client = await client_factory(app)
    resp = await client.get("/app", cookies=_auth_cookies())
    assert resp.status == 200
    body = await resp.text()
    # per-conversation delete control
    assert 'action="/app/session/delete"' in body
    assert "session-delete-btn" in body
    assert "Delete conversation" in body
    # processing / thinking indicator wiring
    assert "showThinking" in body
    assert 'class="typing"' in body
    # tojson unicode-escapes the ellipsis, so match the ASCII prefix.
    assert "Processing" in body


async def test_public_login_assets_are_allowlisted_and_revalidated(tmp_path, client_factory):
    app = _make_app(tmp_path, webui_enabled=False)
    client = await client_factory(app)
    login = await client.get("/admin/login")
    assert 'href="/admin/assets/admin.css"' in await login.text()
    url = "/admin/assets/model-picker.js"
    js = await client.get(url)
    assert js.status == 200 and js.headers["Content-Type"] == "text/javascript; charset=utf-8"
    assert "data-fetch-models" in await js.text()
    css_resp = await client.get("/admin/assets/admin.css")
    assert css_resp.headers["Content-Type"] == "text/css; charset=utf-8"
    assert css_resp.headers["X-Content-Type-Options"] == "nosniff"
    css = await css_resp.text()
    assert "color-scheme: light dark" in css
    assert "@media (prefers-color-scheme: light)" in css
    tabs = await (await client.get("/admin/assets/config-tabs.js")).text()
    assert 'classList.add("tabs-enabled")' in tabs
    assert js.headers["X-Content-Type-Options"] == "nosniff"
    assert "must-revalidate" in js.headers["Cache-Control"]
    cached = await client.get(url, headers={"If-None-Match": js.headers["ETag"]})
    assert cached.status == 304 and not await cached.read()
    assert (await client.get("/admin/assets/config.html")).status == 404
    disabled = await client_factory(_make_app(tmp_path, webui_enabled=False, admin_enabled=False))
    assert (await disabled.get(url)).status == 404


async def test_webui_private_memory_commands_retain_last_turn_receipt(tmp_path, client_factory):
    from unittest.mock import AsyncMock, MagicMock

    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.queue import MessageBus
    from hahobot.providers.base import GenerationSettings, LLMResponse

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    provider = MagicMock()
    provider.generation = GenerationSettings()
    provider.get_default_model.return_value = "test"
    provider.chat_with_retry = AsyncMock(return_value=LLMResponse(content="ok"))
    provider.chat_stream_with_retry = provider.chat_with_retry
    loop = AgentLoop(bus=MessageBus(), provider=provider, workspace=workspace, model="test")
    store = loop.context.memory
    store.write_memory("The test port is 5432.")
    app = _make_app(tmp_path, webui_enabled=True, agent=loop, session_manager=loop.sessions)
    client = await client_factory(app)
    async with client.ws_connect("/app/ws", headers={"Cookie": _cookie_header()}) as ws:
        assert (await ws.receive_json())["event"] == "ready"

        async def send(line):
            await ws.send_json({"event": "message", "text": line, "session": "webui:default"})
            while True:
                frame = await ws.receive_json(timeout=5)
                assert frame["event"] != "error", frame
                if frame["event"] == "stream_end":
                    return frame["text"]

        assert await send("test port") == "ok"
        fragment_id = store.list_memory_fragments()[0]["id"]
        assert fragment_id in await send("/memory inspect")
        assert fragment_id in await send(f"/memory forget {fragment_id}")
        # A correction changes future recall; the receipt describes the earlier model input.
        assert fragment_id in await send("/memory inspect")
        assert fragment_id not in await send("/memory list")
    assert provider.chat_with_retry.await_count == 1


async def test_chat_and_admin_show_effective_companion_capabilities_without_exposing_keys(
    tmp_path, client_factory
):
    from hahobot.config.loader import load_config

    workspace = tmp_path / "workspace"
    persona = workspace / "personas/Aria"
    persona.mkdir(parents=True)
    (persona / "VOICE.json").write_text('{"provider":"edge"}')
    sm = SessionManager(workspace)
    session = sm.get_or_create("webui:show")
    session.metadata["persona"] = "Aria"
    sm.save(session)
    app = _make_app(tmp_path, webui_enabled=True, session_manager=sm)
    config_path = tmp_path / "config.json"
    config = load_config(config_path)
    config.providers.groq.api_key = "private-transcription-fixture"
    config.channels.qq.enabled = True
    config.channels.voice_reply.enabled = True
    config.channels.voice_reply.channels = ["qq", "webui"]
    config.channels.voice_reply.response_format = "silk"
    config.channels.voice_reply.api_key = "private-voice-fixture"
    save_config(config, config_path)
    client = await client_factory(app)
    for path in ("/app?session=webui:show", "/admin/personas/Aria"):
        resp = await client.get(path, cookies=_auth_cookies())
        assert resp.status == 200
        html = unescape(await resp.text())
        assert "QQ requires SILK output" in html
        assert (
            "webui · Voice input: speech to text · Voice reply: text; no automatic voice reply · Images: inline raster preview"
            in html
        )
        assert "private-transcription-fixture" not in html and "private-voice-fixture" not in html


@pytest.mark.asyncio
async def test_webui_scene_request_persists_one_picture_and_caption_on_refresh(
    tmp_path, client_factory
):
    from unittest.mock import AsyncMock, MagicMock

    from hahobot.agent.loop import AgentLoop
    from hahobot.agent.tools.image_gen import ImageGenTool
    from hahobot.bus.queue import MessageBus

    workspace = tmp_path / "workspace"
    (workspace / "personas/Aria").mkdir(parents=True)
    image = workspace / "out/image_gen/daily.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"fixture-image")
    provider = MagicMock()
    provider.get_default_model.return_value = "test-model"
    loop = AgentLoop(bus=MessageBus(), provider=provider, workspace=workspace)
    tool = ImageGenTool(workspace=workspace)
    tool.execute = AsyncMock(return_value=f"File path: {image}")
    loop.tools.register(tool)
    session = loop.sessions.get_or_create("webui:default")
    session.metadata["persona"] = "Aria"
    loop.sessions.save(session)
    client = await client_factory(
        _make_app(tmp_path, webui_enabled=True, agent=loop, session_manager=loop.sessions)
    )

    payload = {
        "event": "message",
        "text": "/scene daily",
        "session": session.key,
        "request_id": "scene-one",
    }
    async with client.ws_connect("/app/ws", headers={"Cookie": _cookie_header()}) as ws:
        assert (await ws.receive_json())["event"] == "ready"
        await ws.send_json(payload)
        assert (await ws.receive_json())["event"] == "accepted"
        terminal = await ws.receive_json()
        assert terminal["event"] == "stream_end" and terminal["request_id"] == "scene-one"
        url = f"/app/media/image_gen/daily.png?workspace={_workspace_scope(workspace)}"
        assert terminal["media"] == [url]
        await ws.send_json(payload)
        assert (await ws.receive_json())["event"] == "completed"
    tool.execute.assert_awaited_once()

    refreshed = await client_factory(
        _make_app(tmp_path, webui_enabled=True, session_manager=SessionManager(workspace))
    )
    html = await (await refreshed.get("/app", cookies=_auth_cookies())).text()
    assert html.count(f'src="{url}"') == 1
    assert html.count(terminal["text"]) == 1
    assert html.count("/scene daily") == 1
    assert await (await refreshed.get(url, cookies=_auth_cookies())).read() == b"fixture-image"
    await loop.close_mcp()
