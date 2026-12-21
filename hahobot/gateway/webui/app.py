"""Routes and chat WebSocket for the server-rendered WebUI.

The WebUI reuses the admin login session (see ``hahobot.gateway.admin.base``) and
the running ``AgentLoop`` / ``SessionManager`` injected by the gateway command. It
drives chat turns through ``agent.process_direct(..., on_stream=..., on_progress=...)``
and reuses the ``ready`` / ``delta`` / ``stream_end`` frame shape from the WebSocket
channel so behavior stays consistent across surfaces.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import tempfile
import time
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote
from weakref import WeakSet

from aiohttp import BodyPartReader, MultipartReader, StreamReader, WSCloseCode, WSMsgType, web
from aiohttp.http_exceptions import HttpProcessingError
from loguru import logger

from hahobot.agent.memory_metadata import load_persona_memory_layer_status
from hahobot.agent.personas import DEFAULT_PERSONA, list_personas
from hahobot.agent.working_checkpoint import normalize_working_checkpoint
from hahobot.companion_capabilities import (
    channel_capabilities,
    configured_capabilities,
    describe_capability,
)
from hahobot.gateway.admin.base import (
    _admin_language,
    _current_config_path,
    _is_authenticated,
    _language_switch,
    _load_current_config,
    _markup,
    _redirect,
    _runtime_workspace,
    _set_lang_cookie,
    _t,
)
from hahobot.gateway.admin.security import _csrf_field, _csrf_token, _require_same_origin
from hahobot.gateway.webui.broadcast import WebUIBroadcaster, WebUIConnection
from hahobot.session.temporary import (
    TEMPORARY_WEBUI_CHAT_PREFIX,
    TEMPORARY_WEBUI_SESSION_PREFIX,
    is_temporary_session_key,
)
from hahobot.utils.html_templates import render_html_template

_WEBUI_AGENT_KEY = web.AppKey("webui_agent", object)
_WEBUI_SESSION_MANAGER_KEY = web.AppKey("webui_session_manager", object)
_WEBUI_BROADCASTER_KEY = web.AppKey("webui_broadcaster", object)
_WEBUI_SOCKETS_KEY = web.AppKey("webui_sockets", WeakSet)
_WEBUI_CRON_KEY = web.AppKey("webui_cron_service", object)

_WEBUI_SESSION_PREFIX = "webui:"
_DEFAULT_WEBUI_SESSION = "webui:default"
_MAX_WS_MSG_BYTES = 4 * 1024 * 1024
_MAX_TRANSCRIPTION_BYTES = 25 * 1024 * 1024
_MAX_TRANSCRIPTION_FORM_BYTES = _MAX_TRANSCRIPTION_BYTES + 64 * 1024
_MAX_TRANSCRIPTION_PARTS = 16
_SESSION_ID_RE = re.compile(r"[^A-Za-z0-9_.-]+")


# --- config / auth guards -------------------------------------------------


def _webui_enabled(request: web.Request) -> bool:
    try:
        cfg = _load_current_config(request)
        return bool(cfg.gateway.webui.enabled and cfg.gateway.admin.enabled)
    except Exception:
        return False


def _require_webui(request: web.Request) -> None:
    if not _webui_enabled(request):
        raise web.HTTPNotFound()


def _require_webui_auth(request: web.Request, *, api: bool = False) -> None:
    _require_webui(request)
    if _is_authenticated(request):
        return
    if api:
        raise web.HTTPUnauthorized(
            text='{"error": "unauthorized"}', content_type="application/json"
        )
    destination = quote(str(request.rel_url), safe="/?=&")
    raise _redirect(request, f"/admin/login?next={destination}")


def _agent(request: web.Request):
    return request.app.get(_WEBUI_AGENT_KEY)


def _session_manager(request: web.Request):
    return request.app.get(_WEBUI_SESSION_MANAGER_KEY)


def _workspace_operation(request: web.Request):
    agent = _agent(request)
    if operation := getattr(agent, "workspace_operation", None):
        return operation()
    sm = _session_manager(request)
    return sm.workspace_gate.use() if sm is not None else nullcontext()


def _workspace_scope(workspace: Path) -> str:
    """Bind a rendered view to its workspace without exposing a filesystem path in URLs."""
    return hashlib.sha256(bytes(workspace.resolve())).hexdigest()


def _require_workspace_scope(request: web.Request, scope: object) -> None:
    if scope is not None and scope != _workspace_scope(_runtime_workspace(request)):
        raise web.HTTPConflict(text=_t(request, "webui_workspace_changed"))


def _broadcaster(request: web.Request) -> WebUIBroadcaster | None:
    value = request.app.get(_WEBUI_BROADCASTER_KEY)
    return value if isinstance(value, WebUIBroadcaster) else None


def _cron_service(request: web.Request):
    return request.app.get(_WEBUI_CRON_KEY)


# --- session helpers ------------------------------------------------------


def _normalize_session_key(raw: str | None) -> str:
    """Coerce any input to a safe ``webui:<id>`` key.

    Chat is restricted to ``webui:*`` sessions so a WebUI message can never be
    injected into a live channel session (e.g. a Telegram conversation).
    """
    value = (raw or "").strip()
    if not value:
        return _DEFAULT_WEBUI_SESSION
    ident = value.split(":", 1)[1] if ":" in value else value
    ident = _SESSION_ID_RE.sub("-", ident).strip("-") or "default"
    return f"{_WEBUI_SESSION_PREFIX}{ident}"


def _list_webui_sessions(request: web.Request) -> list[dict[str, Any]]:
    sm = _session_manager(request)
    if sm is None:
        return []
    items = [
        s for s in sm.list_sessions() if str(s.get("key", "")).startswith(_WEBUI_SESSION_PREFIX)
    ]
    list_temporary = getattr(sm, "list_temporary_sessions", None)
    if callable(list_temporary):
        items.extend(list_temporary())
    items.sort(key=lambda s: str(s.get("updated_at") or ""), reverse=True)
    return items


def _conversation_messages(request: web.Request, session_key: str) -> list[dict[str, Any]]:
    sm = _session_manager(request)
    if sm is None:
        return []
    session = sm.get_or_create(session_key)
    media_root = _media_root(request)
    out: list[dict[str, Any]] = []
    for message in session.messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role not in ("user", "assistant"):
            continue
        raw_content = message.get("content")
        content = raw_content.strip() if isinstance(raw_content, str) else ""
        raw_media = message.get("media")
        media = _media_view_items(raw_media if isinstance(raw_media, list) else None, media_root)
        if not content and not media:
            continue
        out.append(
            {
                "role": role,
                "author": (
                    message.get("persona")
                    if role == "assistant" and message.get("delivered_event") == "proactive_message"
                    else None
                ),
                "content": content,
                "timestamp": str(message.get("timestamp") or ""),
                "media": media,
            }
        )
    return out


def _current_persona(request: web.Request, session_key: str) -> str:
    sm = _session_manager(request)
    if sm is None:
        return DEFAULT_PERSONA
    session = sm.get_or_create(session_key)
    return session.metadata.get("persona") or DEFAULT_PERSONA


def _working_checkpoint(request: web.Request, session_key: str) -> dict[str, Any] | None:
    sm = _session_manager(request)
    if sm is None:
        return None
    session = sm.get_or_create(session_key)
    return normalize_working_checkpoint(session.metadata.get("working_checkpoint"))


# --- media (delivery artifacts under workspace/out) ------------------------


def _media_root(request: web.Request) -> Path:
    return _runtime_workspace(request) / "out"


def _media_url_for(raw: str, root: Path) -> str | None:
    """Map an OutboundMessage media entry to a browser-fetchable URL.

    Remote URLs pass through; local files are exposed only when they live under
    ``workspace/out`` (the delivery-artifact root), as a ``/app/media/<rel>`` URL.
    """
    value = (raw or "").strip()
    if not value:
        return None
    if value.startswith(("http://", "https://")):
        return value
    try:
        resolved = Path(value).resolve()
        rel = resolved.relative_to(root.resolve())
    except (ValueError, OSError):
        return None
    parts = "/".join(quote(part) for part in rel.parts)
    return f"/app/media/{parts}?workspace={_workspace_scope(root.parent)}"


def _media_urls(media: list[str] | None, root: Path) -> list[str]:
    if not media:
        return []
    urls: list[str] = []
    for item in media:
        url = _media_url_for(str(item), root)
        if url:
            urls.append(url)
    return urls


_IMAGE_MEDIA_RE = re.compile(r"\.(?:png|jpe?g|gif|webp|bmp)$", re.IGNORECASE)


def _media_view_items(media: list[str] | None, root: Path) -> list[dict[str, Any]]:
    """Prepare persisted media for the initial server-rendered conversation.

    URL filtering stays centralized in :func:`_media_urls`; the image/file split
    intentionally mirrors the live WebUI's ``renderMedia`` implementation.
    """
    items: list[dict[str, Any]] = []
    for url in _media_urls(media, root):
        path_without_query = url.split("?", 1)[0]
        items.append(
            {
                "url": url,
                "is_image": bool(_IMAGE_MEDIA_RE.search(path_without_query)),
                "label": path_without_query.rsplit("/", 1)[-1],
            }
        )
    return items


async def webui_media(request: web.Request) -> web.StreamResponse:
    _require_webui(request)
    if not _is_authenticated(request):
        raise web.HTTPUnauthorized()
    async with _workspace_operation(request):
        _require_workspace_scope(request, request.query.get("workspace"))
        return _serve_media(request)


def _serve_media(request: web.Request) -> web.StreamResponse:
    name = request.match_info.get("name", "")
    root = _media_root(request).resolve()
    try:
        target = (root / name).resolve()
        target.relative_to(root)  # reject path traversal outside workspace/out
    except (ValueError, OSError):
        raise web.HTTPNotFound() from None
    if not target.is_file():
        raise web.HTTPNotFound()
    headers = {}
    if not _IMAGE_MEDIA_RE.search(target.name):
        headers["Content-Disposition"] = "attachment"
        headers["Content-Type"] = "application/octet-stream"
    return web.FileResponse(target, headers=headers)


# --- voice input (transcription) ------------------------------------------


def _transcription_settings(request: web.Request) -> tuple[str, str, str | None]:
    """Return (provider, api_key, language) for WebUI voice input.

    Reuses the same provider selection as the channel manager: the transcription
    provider + language come from `channels.*`, and the key from `providers.*`.
    """
    cfg = _load_current_config(request)
    channels = cfg.channels
    provider = getattr(channels, "transcription_provider", "groq") or "groq"
    language = getattr(channels, "transcription_language", None) or None
    providers = cfg.providers
    if provider == "openai":
        api_key = getattr(getattr(providers, "openai", None), "api_key", "") or ""
    else:
        api_key = getattr(getattr(providers, "groq", None), "api_key", "") or ""
    return provider, api_key, language


class _LimitedMultipartStream:
    """Check ingress on every parser read, including boundary and header lines."""

    def __init__(self, source: StreamReader):
        self.source = source

    def _check_size(self) -> None:
        # aiohttp counts bytes fed by HTTP, so multipart lookahead/unread stays counted once.
        received = max(self.source.total_bytes, getattr(self.source, "total_raw_bytes", 0))
        if received > _MAX_TRANSCRIPTION_FORM_BYTES:
            raise web.HTTPRequestEntityTooLarge(
                max_size=_MAX_TRANSCRIPTION_FORM_BYTES, actual_size=received
            )

    async def read(self, size: int) -> bytes:
        data = await self.source.read(size)
        self._check_size()
        return data

    async def readline(self) -> bytes:
        try:
            return await self.source.readline()
        finally:
            self._check_size()

    def unread_data(self, data: bytes) -> None:
        self.source.unread_data(data)

    def at_eof(self) -> bool:
        return self.source.at_eof()


class _AudioFormReader(MultipartReader):
    _parts = 0

    async def fetch_next_part(self) -> MultipartReader | BodyPartReader:
        # Include the optional _charset_ part that aiohttp consumes internally.
        self._parts += 1
        if self._parts > _MAX_TRANSCRIPTION_PARTS:
            raise web.HTTPRequestEntityTooLarge(
                max_size=_MAX_TRANSCRIPTION_PARTS, actual_size=self._parts
            )
        return await super().fetch_next_part()


async def _read_audio_upload(request: web.Request, directory: Path) -> Path | None:
    """Bound multipart framing and field bodies while saving only the first audio field."""
    if (
        request.content_length is not None
        and request.content_length > _MAX_TRANSCRIPTION_FORM_BYTES
    ):
        raise web.HTTPRequestEntityTooLarge(
            max_size=_MAX_TRANSCRIPTION_FORM_BYTES, actual_size=request.content_length
        )
    audio = None
    received = 0
    payload = _LimitedMultipartStream(request.content)
    reader = _AudioFormReader(request.headers, cast(StreamReader, payload))
    async for field in reader:
        if not isinstance(field, BodyPartReader):
            raise ValueError("Expected an audio form field")
        output = None
        if audio is None and field.name == "audio":
            suffix = Path(field.filename or "").suffix
            if not re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", suffix):
                suffix = ".webm"
            audio = directory / f"audio{suffix}"
            output = audio.open("wb")
        with output or nullcontext() as handle:
            while chunk := await field.read_chunk():
                received += len(chunk)
                if received > _MAX_TRANSCRIPTION_BYTES:
                    raise web.HTTPRequestEntityTooLarge(
                        max_size=_MAX_TRANSCRIPTION_BYTES, actual_size=received
                    )
                if handle is not None:
                    handle.write(chunk)
    # MultipartReader stops at the final boundary; the HTTP body may still have an epilogue.
    while await payload.read(64 * 1024):
        pass
    return audio


async def webui_transcribe(request: web.Request) -> web.Response:
    _require_webui_auth(request, api=True)
    provider, api_key, language = _transcription_settings(request)
    if not api_key:
        return web.json_response({"error": "transcription_not_configured"}, status=503)
    if request.content_type != "multipart/form-data":
        return web.json_response({"error": "no_audio"}, status=400)

    with tempfile.TemporaryDirectory() as directory:
        try:
            audio = await _read_audio_upload(request, Path(directory))
        except web.HTTPRequestEntityTooLarge:
            return web.json_response({"error": "upload_too_large"}, status=413)
        except (ValueError, RuntimeError, HttpProcessingError, AssertionError):
            # Supported aiohttp versions also use assertions for malformed MIME framing.
            return web.json_response({"error": "invalid_multipart"}, status=400)
        if audio is None:
            return web.json_response({"error": "no_audio"}, status=400)

        try:
            if provider == "openai":
                from hahobot.providers.transcription import OpenAITranscriptionProvider

                engine = OpenAITranscriptionProvider(api_key=api_key, language=language)
            else:
                from hahobot.providers.transcription import GroqTranscriptionProvider

                engine = GroqTranscriptionProvider(api_key=api_key, language=language)
            text = await engine.transcribe(audio)
        except Exception as exc:  # noqa: BLE001 - report failure to the client
            logger.warning("webui transcription failed: {}", exc)
            return web.json_response({"error": "transcription_failed"}, status=502)
    return web.json_response({"text": text or ""})


# --- page + session actions -----------------------------------------------


async def webui_index(request: web.Request) -> web.Response:
    _require_webui_auth(request)
    async with _workspace_operation(request):
        return _render_chat(request)


def _render_chat(request: web.Request) -> web.Response:
    session_key = _normalize_session_key(request.query.get("session"))
    cfg = _load_current_config(request)
    sessions = _list_webui_sessions(request)
    messages = _conversation_messages(request, session_key)
    personas = list_personas(_runtime_workspace(request))
    current_persona = _current_persona(request, session_key)
    checkpoint = _working_checkpoint(request, session_key)
    temporary = is_temporary_session_key(session_key)
    capabilities = list(
        configured_capabilities(cfg, _runtime_workspace(request), current_persona).routes
    )
    webui = next((row for row in capabilities if row.name == "webui"), None)
    if webui is None:
        # The current request is being served by a live WebUI, including during config changes.
        webui = channel_capabilities(
            "webui",
            cfg.channels.voice_reply,
            cfg.channels.voice_reply.provider,
            transcription_configured=bool(_transcription_settings(request)[1]),
        )
        capabilities.append(webui)

    html = render_html_template(
        "gateway/webui/shell.html",
        lang=_admin_language(request),
        csrf_field=_csrf_field(request),
        title=cfg.gateway.webui.title or "Hahobot",
        brand=_t(request, "webui_brand"),
        nav_chat_label=_t(request, "webui_nav_chat"),
        nav_settings_label=_t(request, "webui_nav_settings"),
        nav_status_label=_t(request, "webui_nav_status"),
        status_enabled=cfg.gateway.status.enabled,
        logout_label=_t(request, "admin_nav_logout"),
        language_switch_html=_markup(_language_switch(request)),
        active_session=session_key,
        workspace_scope=_workspace_scope(_runtime_workspace(request)),
        sessions=sessions,
        messages=messages,
        image_media_pattern=_IMAGE_MEDIA_RE.pattern,
        personas=personas,
        current_persona=current_persona,
        persona_label=_t(request, "webui_persona_label"),
        checkpoint=checkpoint,
        checkpoint_heading=_t(request, "webui_checkpoint_heading"),
        checkpoint_goal_label=_t(request, "webui_checkpoint_goal"),
        checkpoint_current_label=_t(request, "webui_checkpoint_current"),
        checkpoint_next_label=_t(request, "webui_checkpoint_next"),
        csrf_token=_csrf_token(request),
        capability_heading=_t(request, "companion_route_heading"),
        capability_descriptions=[
            describe_capability(row, _admin_language(request)) for row in capabilities
        ],
        mic_available=webui.voice_input == "transcribe",
        mic_label=_t(
            request,
            "webui_mic_label" if webui.voice_input == "transcribe" else "companion_input_needs_key",
        ),
        mic_recording=_t(request, "webui_mic_recording"),
        mic_transcribing=_t(request, "webui_mic_transcribing"),
        mic_error=_t(request, "webui_mic_error"),
        can_schedule=_cron_service(request) is not None and not temporary,
        schedule_label=_t(request, "webui_schedule_label"),
        schedule_delay_label=_t(request, "webui_schedule_delay"),
        schedule_message_label=_t(request, "webui_schedule_message"),
        schedule_submit=_t(request, "webui_schedule_submit"),
        default_session=_DEFAULT_WEBUI_SESSION,
        sessions_heading=_t(request, "webui_sessions_heading"),
        new_session_label=_t(request, "webui_new_session"),
        new_session_placeholder=_t(request, "webui_new_session_placeholder"),
        temporary=temporary,
        temporary_label=_t(request, "webui_temporary_session"),
        temporary_new_label=_t(request, "webui_new_temporary_session"),
        temporary_notice=_t(request, "webui_temporary_notice"),
        temporary_close_label=_t(request, "webui_close_temporary_session"),
        temporary_save_label=_t(request, "webui_save_temporary_copy"),
        clear_label=_t(request, "webui_clear_session"),
        fork_label=_t(request, "webui_fork_session"),
        delete_label=_t(request, "webui_delete_session"),
        delete_confirm=_t(request, "webui_delete_confirm"),
        empty_conversation=_t(request, "webui_empty_conversation"),
        composer_placeholder=_t(request, "webui_composer_placeholder"),
        send_label=_t(request, "webui_send"),
        connecting_label=_t(request, "webui_connecting"),
        reconnecting_label=_t(request, "webui_reconnecting"),
        offline_label=_t(request, "webui_offline"),
        busy_label=_t(request, "webui_busy"),
        processing_label=_t(request, "webui_processing"),
        scroll_latest_label=_t(request, "webui_scroll_latest"),
        config_path=str(_current_config_path(request)),
        workspace=str(_runtime_workspace(request)),
    )
    response = web.Response(text=html, content_type="text/html")
    _set_lang_cookie(response, request)
    return response


def _token_usage(request: web.Request) -> dict[str, int]:
    agent = _agent(request)
    usage = getattr(agent, "_last_usage", None) if agent is not None else None
    if not isinstance(usage, dict):
        return {}
    out: dict[str, int] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, int) and value > 0:
            out[key] = value
    if "total_tokens" not in out and ("prompt_tokens" in out or "completion_tokens" in out):
        out["total_tokens"] = out.get("prompt_tokens", 0) + out.get("completion_tokens", 0)
    return out


async def webui_settings(request: web.Request) -> web.Response:
    _require_webui_auth(request)
    async with _workspace_operation(request):
        return _render_settings(request)


def _render_settings(request: web.Request) -> web.Response:
    cfg = _load_current_config(request)
    workspace = _runtime_workspace(request)
    agent = _agent(request)

    try:
        memory = load_persona_memory_layer_status(workspace, None)
    except Exception:  # noqa: BLE001 - settings page must not hard-fail on memory read
        memory = None

    sections = [
        ("/admin", _t(request, "admin_nav_overview")),
        ("/admin/config", _t(request, "admin_nav_config")),
        ("/admin/personas", _t(request, "admin_nav_personas")),
        ("/admin/skills", _t(request, "admin_nav_skills")),
        ("/admin/cron", _t(request, "admin_nav_cron")),
        ("/admin/subagents", _t(request, "admin_nav_subagents")),
        ("/admin/commands", _t(request, "admin_nav_commands")),
        ("/admin/weixin", _t(request, "admin_nav_weixin")),
    ]

    html = render_html_template(
        "gateway/webui/settings.html",
        lang=_admin_language(request),
        csrf_field=_csrf_field(request),
        title=cfg.gateway.webui.title or "Hahobot",
        nav_chat_label=_t(request, "webui_nav_chat"),
        nav_settings_label=_t(request, "webui_nav_settings"),
        nav_status_label=_t(request, "webui_nav_status"),
        status_enabled=cfg.gateway.status.enabled,
        logout_label=_t(request, "admin_nav_logout"),
        language_switch_html=_markup(_language_switch(request)),
        settings_heading=_t(request, "webui_settings_heading"),
        runtime_heading=_t(request, "webui_runtime_heading"),
        model_label=_t(request, "webui_model_label"),
        model=getattr(agent, "model", "") or "-",
        config_label=_t(request, "admin_meta_config"),
        config_path=str(_current_config_path(request)),
        workspace_label=_t(request, "admin_meta_workspace"),
        workspace=str(workspace),
        usage_heading=_t(request, "webui_usage_heading"),
        usage_prompt_label=_t(request, "webui_usage_prompt"),
        usage_completion_label=_t(request, "webui_usage_completion"),
        usage_total_label=_t(request, "webui_usage_total"),
        usage_empty=_t(request, "webui_usage_empty"),
        usage=_token_usage(request),
        memory_heading=_t(request, "webui_memory_heading"),
        memory=memory,
        memory_bullets_label=_t(request, "webui_memory_bullets"),
        memory_tagged_label=_t(request, "webui_memory_tagged"),
        memory_verified_label=_t(request, "webui_memory_verified"),
        sections_heading=_t(request, "webui_sections_heading"),
        sections=sections,
    )
    response = web.Response(text=html, content_type="text/html")
    _set_lang_cookie(response, request)
    return response


async def webui_session_new(request: web.Request) -> web.Response:
    _require_webui_auth(request)
    form = await request.post()
    async with _workspace_operation(request):
        _require_workspace_scope(request, form.get("workspace"))
        name = str(form.get("name", "")).strip()
        ident = _SESSION_ID_RE.sub("-", name).strip("-") if name else ""
        if not ident:
            ident = secrets.token_hex(4)
        if ident.startswith(TEMPORARY_WEBUI_CHAT_PREFIX):
            ident = f"session-{ident}"
        key = f"{_WEBUI_SESSION_PREFIX}{ident}"
    raise _redirect(request, f"/app?session={quote(key)}")


async def webui_session_new_temporary(request: web.Request) -> web.Response:
    """Create a process-local conversation that never receives a session file."""
    _require_webui_auth(request)
    key = f"{TEMPORARY_WEBUI_SESSION_PREFIX}{secrets.token_hex(4)}"
    sm = _session_manager(request)
    form = await request.post()
    async with _workspace_operation(request):
        _require_workspace_scope(request, form.get("workspace"))
        if sm is not None:
            sm.get_or_create(key)
    raise _redirect(request, f"/app?session={quote(key)}")


async def webui_session_clear(request: web.Request) -> web.Response:
    _require_webui_auth(request)
    form = await request.post()
    key = _normalize_session_key(str(form.get("session", "")))
    sm = _session_manager(request)
    if sm is not None:
        async with _session_mutation(request, key, form.get("workspace"), destructive=True):
            sm.clear_session(key)
    raise _redirect(request, f"/app?session={quote(key)}")


async def webui_session_delete(request: web.Request) -> web.Response:
    """Delete a webui conversation entirely (file + cache), not just clear it."""
    _require_webui_auth(request)
    form = await request.post()
    key = _normalize_session_key(str(form.get("session", "")))
    current = _normalize_session_key(str(form.get("current", "")))
    sm = _session_manager(request)
    if sm is not None:
        async with _session_mutation(request, key, form.get("workspace"), destructive=True):
            sm.delete_session(key)
    # Stay on the conversation being viewed unless it is the one just deleted,
    # in which case fall back to the default session.
    dest = _DEFAULT_WEBUI_SESSION if key == current else current
    raise _redirect(request, f"/app?session={quote(dest)}")


async def webui_session_fork(request: web.Request) -> web.Response:
    """Branch the current conversation into a new webui session (copy on write)."""
    _require_webui_auth(request)
    form = await request.post()
    source_key = _normalize_session_key(str(form.get("session", "")))
    sm = _session_manager(request)
    if sm is None:
        raise _redirect(request, f"/app?session={quote(source_key)}")

    if is_temporary_session_key(source_key):
        fork_key = f"{_WEBUI_SESSION_PREFIX}saved-{secrets.token_hex(12)}"
    else:
        base_ident = source_key.split(":", 1)[1]
        fork_key = f"{_WEBUI_SESSION_PREFIX}{base_ident}-fork-{secrets.token_hex(12)}"
    async with _session_mutation(request, source_key, form.get("workspace")):
        sm.fork_session(source_key, fork_key)
    raise _redirect(request, f"/app?session={quote(fork_key)}")


@asynccontextmanager
async def _session_mutation(request: web.Request, key: str, scope: object, *, destructive=False):
    """Finish previously accepted turns before taking the transcript and archive locks."""
    sm = _session_manager(request)
    generation = sm.workspace_gate.generation
    broadcaster = _broadcaster(request)
    agent = _agent(request)
    consolidator = getattr(agent, "memory_consolidator", None)
    async with broadcaster.admission_lock(key):
        await broadcaster.wait_for_turn(key)
        async with _workspace_operation(request):
            if generation != sm.workspace_gate.generation:
                raise web.HTTPConflict(text=_t(request, "webui_workspace_changed"))
            _require_workspace_scope(request, scope)
            async with (
                sm.get_turn_lock(key),
                consolidator.get_lock(key) if consolidator is not None else nullcontext(),
            ):
                yield
                if destructive:
                    # Only invalidate work after the synchronous disk mutation succeeds,
                    # and revoke the old generation before allowing a task to resume.
                    if approval_store := getattr(agent, "exec_approval_store", None):
                        approval_store.clear_session(key)
                    if subagents := getattr(agent, "subagents", None):
                        await subagents.cancel_by_session(key)


async def webui_schedule(request: web.Request) -> web.Response:
    """Schedule a one-off reminder that pushes into the current webui session.

    Creates a cron job with ``channel="webui", to=<id>`` so the existing cron
    ``on_job`` path delivers it back through the WebUIChannel (live push) and
    persists it into the ``webui:<id>`` session (offline fallback).
    """
    _require_webui_auth(request)
    cron = _cron_service(request)
    form = await request.post()
    key = _normalize_session_key(str(form.get("session", "")))
    if is_temporary_session_key(key):
        raise _redirect(request, f"/app?session={quote(key)}")
    chat_id = key.split(":", 1)[1]
    message = str(form.get("message", "")).strip()
    try:
        delay_min = float(str(form.get("delay", "")).strip() or "0")
    except ValueError:
        delay_min = 0.0

    if cron is not None and message and delay_min > 0:
        from hahobot.cron.types import CronSchedule
        from hahobot.session.manager import Session
        from hahobot.session.origin import TurnOrigin

        at_ms = int(time.time() * 1000) + int(delay_min * 60_000)
        async with _workspace_operation(request):
            _require_workspace_scope(request, form.get("workspace"))
            sessions = _session_manager(request)
            source = sessions.get_or_create(key) if sessions is not None else Session(key=key)
            origin = TurnOrigin.from_session(source, channel="webui", chat_id=chat_id)
            await cron.run_store_io(
                cron.add_job,
                name="webui-reminder",
                schedule=CronSchedule(kind="at", at_ms=at_ms),
                message=message,
                deliver=True,
                channel="webui",
                to=chat_id,
                delete_after_run=True,
                origin=origin,
            )
    raise _redirect(request, f"/app?session={quote(key)}")


# --- chat WebSocket -------------------------------------------------------


async def webui_chat_ws(request: web.Request) -> web.WebSocketResponse:
    _require_webui(request)
    _require_same_origin(request)
    if not _is_authenticated(request):
        raise web.HTTPUnauthorized()
    agent = _agent(request)
    if agent is None:
        raise web.HTTPServiceUnavailable(text="agent unavailable")

    # The connection is bound to one conversation for its lifetime: the session
    # selected on the page. This is the key proactive pushes (cron/heartbeat) are
    # broadcast under, so it must match the page's `webui:<id>`.
    session_key = _normalize_session_key(request.query.get("session"))
    chat_id = session_key.split(":", 1)[1]

    sm = _session_manager(request)
    generation = sm.workspace_gate.generation if sm is not None else None
    view_scope = request.query.get("workspace")
    bound_scope = _workspace_scope(_runtime_workspace(request))

    def stale_view() -> bool:
        return bound_scope != _workspace_scope(_runtime_workspace(request)) or (
            sm is not None and generation != sm.workspace_gate.generation
        )

    ws = web.WebSocketResponse(heartbeat=25.0, max_msg_size=_MAX_WS_MSG_BYTES)
    await ws.prepare(request)
    # HTTP root and SessionManager generation are published under the switch gate.
    # A handshake begun between those updates cannot claim the destination session.
    async with _workspace_operation(request):
        expired = stale_view() or (view_scope is not None and view_scope != bound_scope)
    if expired:
        await ws.send_json({"event": "workspace_changed"})
        await ws.close(code=WSCloseCode.GOING_AWAY)
        return ws
    sockets = request.app[_WEBUI_SOCKETS_KEY]
    sockets.add(ws)

    broadcaster = _broadcaster(request)
    conn = WebUIConnection(session_key) if broadcaster is not None else None

    async def _emit_local(frame: dict[str, Any]) -> None:
        """Queue a connection-scoped frame such as ready/busy state."""
        if conn is not None:
            conn.enqueue(frame)
        else:
            await ws.send_json(frame)

    async def _emit(frame: dict[str, Any]) -> None:
        """Fan a turn frame to every live view of the bound conversation."""
        if broadcaster is not None:
            await broadcaster.broadcast(session_key, frame)
        else:
            await ws.send_json(frame)

    # Track the last working-checkpoint we pushed so mid-turn refreshes are sent
    # live (as the agent progresses) without re-emitting an unchanged panel.
    cp_cursor: dict[str, str | None] = {"sig": None}

    async def _emit_checkpoint(checkpoint: dict[str, Any] | None) -> None:
        """Push a working-checkpoint frame only when it changed since the last one."""
        sig = json.dumps(checkpoint, sort_keys=True, ensure_ascii=False) if checkpoint else None
        if sig == cp_cursor["sig"]:
            return
        cp_cursor["sig"] = sig
        await _emit({"event": "checkpoint", "checkpoint": checkpoint})

    async def _writer() -> None:
        if conn is None:
            return
        while True:
            frame = await conn.queue.get()
            if frame is None:  # sentinel → shut down
                return
            try:
                await ws.send_json(frame)
                if frame.get("event") == "workspace_changed":
                    await ws.close(code=WSCloseCode.GOING_AWAY)
                    return
            except (ConnectionResetError, RuntimeError):
                return

    async def _run_turn(turn_text: str, turn_request_id: str, display_user: bool) -> None:
        turn_released = False

        async def on_stream(delta: str) -> None:
            if delta:
                await _emit({"event": "delta", "text": delta})

        async def on_progress(hint: str, tool_hint: bool = False) -> None:
            if hint:
                await _emit({"event": "progress", "text": hint, "tool_hint": tool_hint})
            # The in-flight working checkpoint is written to session metadata as
            # the turn advances; surface it live so the panel reflects progress
            # instead of only catching up at stream_end (or on a manual refresh).
            await _emit_checkpoint(_working_checkpoint(request, session_key))

        try:
            await _emit(
                {
                    "event": "accepted",
                    "request_id": turn_request_id,
                    "text": turn_text,
                    "display_user": display_user,
                }
            )
            try:
                resp = await agent.process_direct(
                    turn_text,
                    session_key=session_key,
                    channel="webui",
                    chat_id=chat_id,
                    on_progress=on_progress,
                    on_stream=on_stream,
                )
            except Exception as exc:  # noqa: BLE001 - report failures to the client
                logger.exception("webui chat turn failed")
                if broadcaster is not None:
                    broadcaster.end_turn(session_key)
                    turn_released = True
                await _emit(
                    {
                        "event": "error",
                        "text": str(exc),
                        "request_id": turn_request_id,
                    }
                )
                return

            media = _media_urls(
                getattr(resp, "media", None) if resp else None, _media_root(request)
            )
            final_checkpoint = _working_checkpoint(request, session_key)
            cp_cursor["sig"] = (
                json.dumps(final_checkpoint, sort_keys=True, ensure_ascii=False)
                if final_checkpoint
                else None
            )
            # Publish the completion receipt before the terminal frame.
            # A connection opened in this tiny interval will reload the
            # persisted result instead of attaching to a turn whose final
            # broadcast already happened.
            if broadcaster is not None:
                broadcaster.end_turn(session_key, completed=True)
                turn_released = True
            await _emit(
                {
                    "event": "stream_end",
                    "text": resp.content if resp else "",
                    "media": media,
                    "checkpoint": final_checkpoint,
                    "request_id": turn_request_id,
                }
            )
        finally:
            if broadcaster is not None and not turn_released:
                broadcaster.end_turn(session_key)

    writer_task = asyncio.create_task(_writer()) if conn is not None else None
    if broadcaster is not None and conn is not None:
        broadcaster.register(conn)

    await _emit_local(
        {
            "event": "ready",
            "active_turn": broadcaster.active_turn(session_key)
            if broadcaster is not None
            else None,
            "completed_request_id": (
                broadcaster.completed_request_id(session_key) if broadcaster is not None else None
            ),
        }
    )

    try:
        async for msg in ws:
            if msg.type == WSMsgType.ERROR:
                logger.warning("webui ws connection error: {}", ws.exception())
                continue
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
            except (ValueError, TypeError):
                continue
            if not isinstance(data, dict) or data.get("event") != "message":
                continue
            text = str(data.get("text") or data.get("content") or "").strip()
            if not text:
                continue
            request_id = str(data.get("request_id") or "").strip()[:128]
            if not request_id:
                request_id = secrets.token_hex(12)
            display_user = data.get("display_user") is not False
            async with (
                broadcaster.admission_lock(session_key)
                if broadcaster is not None
                else nullcontext(),
                _workspace_operation(request),
            ):
                if stale_view():
                    await _emit_local({"event": "workspace_changed"})
                    break
                if broadcaster is not None:
                    active_turn = broadcaster.active_turn(session_key)
                    if active_turn is not None and active_turn.get("request_id") == request_id:
                        await _emit_local({"event": "accepted", **active_turn})
                        continue
                    if broadcaster.completed_request_id(session_key) == request_id:
                        await _emit_local({"event": "completed", "request_id": request_id})
                        continue
                turn_claimed = (
                    broadcaster.begin_turn(
                        session_key,
                        request_id=request_id,
                        text=text,
                        display_user=display_user,
                    )
                    if broadcaster is not None
                    else True
                )
                if not turn_claimed:
                    await _emit_local({"event": "busy"})
                    continue
                if sm is not None:
                    turn_task = sm.workspace_gate.spawn(_run_turn(text, request_id, display_user))
                else:
                    turn_task = asyncio.create_task(_run_turn(text, request_id, display_user))
                if broadcaster is not None:
                    broadcaster.track_turn_task(session_key, turn_task)
    finally:
        sockets.discard(ws)
        if broadcaster is not None and conn is not None:
            broadcaster.unregister(conn)
        if conn is not None:
            conn.close()
        if writer_task is not None:
            try:
                await writer_task
            except asyncio.CancelledError:
                pass

    return ws


def register_webui_routes(
    app: web.Application,
    *,
    agent: object | None = None,
    session_manager: object | None = None,
    broadcaster: WebUIBroadcaster | None = None,
    cron_service: object | None = None,
) -> None:
    """Register the WebUI routes on the gateway aiohttp app."""
    if agent is not None:
        app[_WEBUI_AGENT_KEY] = agent
    if session_manager is not None:
        app[_WEBUI_SESSION_MANAGER_KEY] = session_manager
    app[_WEBUI_SOCKETS_KEY] = WeakSet()

    async def _close_websockets(app: web.Application) -> None:
        await asyncio.gather(
            *(ws.close(code=WSCloseCode.GOING_AWAY) for ws in list(app[_WEBUI_SOCKETS_KEY])),
            return_exceptions=True,
        )

    app.on_shutdown.append(_close_websockets)
    active_broadcaster = broadcaster or WebUIBroadcaster()
    app[_WEBUI_BROADCASTER_KEY] = active_broadcaster

    if broadcaster is None:

        async def _close_webui_turns(_app: web.Application) -> None:
            await active_broadcaster.close()

        app.on_cleanup.append(_close_webui_turns)
    if cron_service is not None:
        app[_WEBUI_CRON_KEY] = cron_service
    app.router.add_get("/app", webui_index)
    app.router.add_get("/app/settings", webui_settings)
    app.router.add_get("/app/media/{name:.*}", webui_media)
    app.router.add_post("/app/transcribe", webui_transcribe)
    app.router.add_get("/app/ws", webui_chat_ws)
    app.router.add_post("/app/session/new", webui_session_new)
    app.router.add_post("/app/session/new-temporary", webui_session_new_temporary)
    app.router.add_post("/app/session/clear", webui_session_clear)
    app.router.add_post("/app/session/delete", webui_session_delete)
    app.router.add_post("/app/session/fork", webui_session_fork)
    app.router.add_post("/app/schedule", webui_schedule)
