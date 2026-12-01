"""Minimal HTTP server for gateway health checks."""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path

from aiohttp import web
from loguru import logger

from hahobot.agent.i18n import text as i18n_text
from hahobot.agent.memory_metadata import load_persona_memory_layer_status
from hahobot.agent.personas import DEFAULT_PERSONA
from hahobot.config.loader import load_runtime_config
from hahobot.gateway.admin import register_admin_routes, update_admin_runtime_workspace
from hahobot.gateway.admin.base import (
    _admin_language,
    _require_admin_auth,
    _require_admin_enabled,
    _set_lang_cookie,
)
from hahobot.gateway.admin.constants import _ADMIN_WORKSPACE_KEY
from hahobot.gateway.admin.security import _require_csrf
from hahobot.gateway.runtime_status import GatewayRuntimeSnapshot, GatewayRuntimeStatusTracker
from hahobot.gateway.webui import register_webui_routes
from hahobot.gateway.webui.app import _WEBUI_BROADCASTER_KEY, _require_webui_auth
from hahobot.heartbeat.service import HeartbeatService, HeartbeatStatusSnapshot
from hahobot.star_office import StarOfficeStatusTracker
from hahobot.utils.html_templates import render_html_template

_STAR_OFFICE_TRACKER_KEY = web.AppKey("star_office_tracker", object)
_RUNTIME_STATUS_TRACKER_KEY = web.AppKey("runtime_status_tracker", object)
_HEARTBEAT_SERVICE_KEY = web.AppKey("heartbeat_service", object)


def _status_tracker(app: web.Application) -> StarOfficeStatusTracker | None:
    tracker = app.get(_STAR_OFFICE_TRACKER_KEY)
    return tracker if isinstance(tracker, StarOfficeStatusTracker) else None


def _runtime_status_tracker(app: web.Application) -> GatewayRuntimeStatusTracker | None:
    tracker = app.get(_RUNTIME_STATUS_TRACKER_KEY)
    return tracker if isinstance(tracker, GatewayRuntimeStatusTracker) else None


def _heartbeat_service(app: web.Application) -> HeartbeatService | None:
    service = app.get(_HEARTBEAT_SERVICE_KEY)
    return service if isinstance(service, HeartbeatService) else None


def _is_authorized(request: web.Request, auth_key: str) -> bool:
    if not auth_key:
        return True
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return False
    token = auth_header.removeprefix("Bearer ").strip()
    return hmac.compare_digest(token, auth_key)


def _wants_html(request: web.Request) -> bool:
    format_arg = request.query.get("format", "").strip().lower()
    if format_arg == "html":
        return True
    if format_arg == "json":
        return False

    accept = request.headers.get("Accept", "").lower()
    return "text/html" in accept and "application/json" not in accept


def _default_heartbeat_snapshot() -> HeartbeatStatusSnapshot:
    return HeartbeatStatusSnapshot(
        enabled=False,
        running=False,
        model="",
        interval_s=0,
        last_status="unavailable",
        last_detail="",
        last_checked_at=None,
        last_checked_at_ms=None,
    )


def _status_badge_class(status: str) -> str:
    normalized = (status or "").strip().lower()
    if normalized in {"ok", "idle", "running"}:
        return "badge ok"
    if normalized in {"checking", "skipped"}:
        return "badge warn"
    return "badge err"


def _render_status_page(
    *,
    workspace: Path | None,
    runtime_snapshot: GatewayRuntimeSnapshot,
    heartbeat_snapshot: HeartbeatStatusSnapshot,
    language: str,
    admin_enabled: bool = False,
    webui_enabled: bool = False,
) -> str:
    t = partial(i18n_text, language)
    task = runtime_snapshot.recent_task
    memory = (
        load_persona_memory_layer_status(workspace, task.persona if task else DEFAULT_PERSONA)
        if workspace is not None
        else None
    )

    def status_label(prefix: str, value: str) -> str:
        if not value:
            return t("status_unknown")
        try:
            return t(f"status_{prefix}_{value}")
        except KeyError:
            return value

    return render_html_template(
        "gateway/status.html",
        t=t,
        lang=language,
        runtime=runtime_snapshot,
        heartbeat=heartbeat_snapshot,
        task=task,
        memory=memory,
        badge_class=_status_badge_class,
        task_status_text=status_label("task", task.status) if task else "",
        heartbeat_status_text=status_label("heartbeat", heartbeat_snapshot.last_status),
        admin_enabled=admin_enabled,
        webui_enabled=webui_enabled,
    )


@web.middleware
async def _protect_browser_posts(request: web.Request, handler) -> web.StreamResponse:
    if request.method == "POST" and request.match_info.http_exception is None:
        path = request.path
        if path.startswith("/admin/"):
            if path == "/admin/login":
                _require_admin_enabled(request)
            else:
                _require_admin_auth(request)
            await _require_csrf(request, login=path == "/admin/login")
        elif path.startswith("/app/"):
            upload = path == "/app/transcribe"
            _require_webui_auth(request, api=upload)
            await _require_csrf(request, header_only=upload)
    return await handler(request)


async def _browser_response_headers(request: web.Request, response: web.StreamResponse) -> None:
    # on_response_prepare also runs for HTTP exceptions, files and WS upgrades.
    path = request.path
    if path in {"/app", "/admin", "/status"} or path.startswith(("/admin/", "/app/")):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
    if path.startswith("/app/media/"):
        response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"


def create_http_app(
    *,
    config_path: Path | None = None,
    workspace: Path | None = None,
    reload_runtime: Callable[[], Awaitable[None]] | None = None,
    restart_runtime: Callable[[], Awaitable[None]] | None = None,
    star_office_tracker: StarOfficeStatusTracker | None = None,
    runtime_status_tracker: GatewayRuntimeStatusTracker | None = None,
    heartbeat_service: HeartbeatService | None = None,
    subagent_manager: object | None = None,
    agent: object | None = None,
    session_manager: object | None = None,
    webui_broadcaster: object | None = None,
    webui_cron_service: object | None = None,
) -> web.Application:
    """Create the gateway HTTP app."""
    app = web.Application(middlewares=[_protect_browser_posts])
    app.on_response_prepare.append(_browser_response_headers)
    if config_path is not None and star_office_tracker is None:
        star_office_tracker = StarOfficeStatusTracker()
    if config_path is not None and runtime_status_tracker is None:
        runtime_status_tracker = GatewayRuntimeStatusTracker()
    if star_office_tracker is not None:
        app[_STAR_OFFICE_TRACKER_KEY] = star_office_tracker
    if runtime_status_tracker is not None:
        app[_RUNTIME_STATUS_TRACKER_KEY] = runtime_status_tracker
    if heartbeat_service is not None:
        app[_HEARTBEAT_SERVICE_KEY] = heartbeat_service

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def status(request: web.Request) -> web.Response:
        if config_path is None:
            raise web.HTTPNotFound()

        config = load_runtime_config(config_path)
        status_cfg = config.gateway.status
        if not status_cfg.enabled:
            raise web.HTTPNotFound()
        if not _is_authorized(request, status_cfg.auth_key):
            return web.json_response(
                {"error": "unauthorized"},
                status=401,
                headers={"WWW-Authenticate": 'Bearer realm="hahobot-status"'},
            )

        tracker = _status_tracker(request.app)
        star_snapshot = (
            tracker.snapshot() if tracker is not None else StarOfficeStatusTracker().snapshot()
        )
        if _wants_html(request):
            runtime_tracker = _runtime_status_tracker(request.app) or GatewayRuntimeStatusTracker()
            heartbeat_snapshot = (
                _heartbeat_service(request.app).snapshot()
                if _heartbeat_service(request.app) is not None
                else _default_heartbeat_snapshot()
            )
            holder = request.app.get(_ADMIN_WORKSPACE_KEY)
            html = _render_status_page(
                workspace=holder.path if holder is not None else None,
                runtime_snapshot=runtime_tracker.snapshot(star_snapshot),
                heartbeat_snapshot=heartbeat_snapshot,
                language=_admin_language(request),
                admin_enabled=config.gateway.admin.enabled,
                webui_enabled=config.gateway.webui.enabled,
            )
            response = web.Response(text=html, content_type="text/html")
            _set_lang_cookie(response, request)
            return response
        payload = star_snapshot.to_payload()
        return web.json_response(payload)

    app.router.add_get("/healthz", health)
    if config_path is not None:
        app.router.add_get("/status", status)
    if config_path is not None and workspace is not None:
        register_admin_routes(
            app,
            config_path=config_path,
            workspace=workspace,
            reload_runtime=reload_runtime,
            restart_runtime=restart_runtime,
            subagent_manager=subagent_manager,
        )
        # WebUI shares the admin config/workspace/auth wiring; routes no-op at
        # request time unless gateway.webui + gateway.admin are enabled.
        register_webui_routes(
            app,
            agent=agent,
            session_manager=session_manager,
            broadcaster=webui_broadcaster,
            cron_service=webui_cron_service,
        )
    return app


class GatewayHttpServer:
    """Small aiohttp server exposing health checks."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        config_path: Path | None = None,
        workspace: Path | None = None,
        reload_runtime: Callable[[], Awaitable[None]] | None = None,
        restart_runtime: Callable[[], Awaitable[None]] | None = None,
        star_office_tracker: StarOfficeStatusTracker | None = None,
        runtime_status_tracker: GatewayRuntimeStatusTracker | None = None,
        heartbeat_service: HeartbeatService | None = None,
        subagent_manager: object | None = None,
        agent: object | None = None,
        session_manager: object | None = None,
        webui_broadcaster: object | None = None,
        webui_cron_service: object | None = None,
    ):
        self.host = host
        self.port = port
        self._app = create_http_app(
            config_path=config_path,
            workspace=workspace,
            reload_runtime=reload_runtime,
            restart_runtime=restart_runtime,
            star_office_tracker=star_office_tracker,
            runtime_status_tracker=runtime_status_tracker,
            heartbeat_service=heartbeat_service,
            subagent_manager=subagent_manager,
            agent=agent,
            session_manager=session_manager,
            webui_broadcaster=webui_broadcaster,
            webui_cron_service=webui_cron_service,
        )
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    def update_runtime_workspace(self, workspace: Path) -> None:
        """Publish the new root and retire WebUI connections from the drained workspace."""
        previous = self._app.get(_ADMIN_WORKSPACE_KEY)
        if previous is None:
            return
        broadcaster = self._app.get(_WEBUI_BROADCASTER_KEY)
        if broadcaster is not None and previous.path.resolve() != workspace.resolve():
            broadcaster.reset_workspace()
        update_admin_runtime_workspace(self._app, workspace)

    async def start(self) -> None:
        """Start serving the HTTP routes."""
        self._runner = web.AppRunner(self._app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host=self.host, port=self.port)
        await self._site.start()
        logger.info(
            "Gateway HTTP server listening on {}:{} (/healthz, optional /status, optional /admin)",
            self.host,
            self.port,
        )

    async def stop(self) -> None:
        """Stop the HTTP server."""
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
            self._site = None
