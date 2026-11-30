"""Browser request origin, session and form protections shared by Admin and WebUI."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re
import secrets
import time

from aiohttp import web
from markupsafe import Markup
from yarl import URL

from hahobot.config.loader import load_runtime_config
from hahobot.gateway.admin.constants import (
    _ADMIN_CONFIG_PATH_KEY,
    _ADMIN_COOKIE,
    _ADMIN_COOKIE_TTL_S,
    _LEGACY_ADMIN_COOKIE,
)

_FORM_TTL_S = 15 * 60
_LOGIN_CSRF_COOKIE = "hahobot_login_nonce"


def _admin_auth_key(request: web.Request) -> str:
    try:
        return (
            load_runtime_config(request.app[_ADMIN_CONFIG_PATH_KEY]).gateway.admin.auth_key or ""
        ).strip()
    except Exception:
        return ""


def _session_cookie(request: web.Request) -> str:
    return request.cookies.get(_ADMIN_COOKIE) or request.cookies.get(_LEGACY_ADMIN_COOKIE, "")


def _session_signature(auth_key: str, expires_at: int, nonce: str) -> str:
    payload = f"{expires_at}:{nonce}".encode()
    return hmac.new(auth_key.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def _build_session_cookie(auth_key: str) -> str:
    expires_at = int(time.time()) + _ADMIN_COOKIE_TTL_S
    nonce = secrets.token_hex(12)
    signature = _session_signature(auth_key, expires_at, nonce)
    return f"{expires_at}:{nonce}:{signature}"


def _is_authenticated(request: web.Request) -> bool:
    auth_key = _admin_auth_key(request)
    if not auth_key:
        return False

    raw = _session_cookie(request)
    parts = raw.split(":", 2)
    if len(parts) != 3:
        return False

    expires_at_raw, nonce, signature = parts
    try:
        expires_at = int(expires_at_raw)
    except ValueError:
        return False
    if expires_at < int(time.time()):
        return False

    expected = _session_signature(auth_key, expires_at, nonce)
    return signature.isascii() and hmac.compare_digest(signature, expected)


def _form_signature(
    request: web.Request, purpose: str, binding: str, expires_at: int, subject: str | None
) -> str:
    if subject is None:
        subject = _session_cookie(request)
    payload = f"hahobot-admin-form-v1\0{purpose}\0{binding}\0{expires_at}\0{subject}"
    key = _admin_auth_key(request)
    return hmac.new(key.encode(), payload.encode(), hashlib.sha256).hexdigest() if key else ""


def _build_form_token(
    request: web.Request,
    *,
    purpose: str,
    binding: str = "",
    ttl: int = _FORM_TTL_S,
    subject: str | None = None,
) -> str:
    expires_at = int(time.time()) + ttl
    signature = _form_signature(
        request,
        purpose,
        binding,
        expires_at,
        subject,
    )
    return f"{expires_at}.{signature}"


def _is_valid_form_token(
    request: web.Request,
    token: str,
    *,
    purpose: str,
    binding: str = "",
    ttl: int = _FORM_TTL_S,
    subject: str | None = None,
) -> bool:
    expires_raw, _, signature = token.partition(".")
    if not re.fullmatch(r"[0-9]{1,12}", expires_raw) or not re.fullmatch(
        r"[0-9a-f]{64}", signature
    ):
        return False
    expires_at = int(expires_raw)
    now = int(time.time())
    if not now <= expires_at <= now + ttl + 5:
        return False
    expected = _form_signature(
        request,
        purpose,
        binding,
        expires_at,
        subject,
    )
    return hmac.compare_digest(signature, expected)


def _csrf_token(request: web.Request) -> str:
    if "csrf_token" not in request:
        login_nonce = request.get("login_csrf_nonce")
        request["csrf_token"] = _build_form_token(
            request,
            purpose="login" if login_nonce else "browser-post",
            subject=login_nonce,
            ttl=_ADMIN_COOKIE_TTL_S,
        )
    return request["csrf_token"]


def _csrf_field(request: web.Request) -> Markup:
    return Markup('<input type="hidden" name="csrf_token" value="{}">').format(_csrf_token(request))


def _request_is_https(request: web.Request) -> bool:
    if request.secure:
        return True
    # A loopback TLS terminator must overwrite this header and preserve Host.
    if request.headers.getall("X-Forwarded-Proto", []) != ["https"]:
        return False
    try:
        return ipaddress.ip_address(request.remote or "").is_loopback
    except ValueError:
        return False


def _require_same_origin(request: web.Request) -> None:
    origins = request.headers.getall("Origin", [])
    if not origins:
        return
    if len(origins) == 1 and re.fullmatch(r"https?://[^\s/?#@,\\]+", origins[0], re.IGNORECASE):
        try:
            scheme = "https" if _request_is_https(request) else "http"
            expected = URL.build(scheme=scheme, authority=request.host).origin()
            # Yarl URL equality distinguishes an explicit default port. The
            # serialized origins normalize that port as browsers do.
            if str(URL(origins[0]).origin()) == str(expected):
                return
        except ValueError:
            pass
    raise web.HTTPForbidden()


async def _require_csrf(
    request: web.Request, *, login: bool = False, header_only: bool = False
) -> None:
    _require_same_origin(request)
    token = request.headers.get("X-CSRF-Token", "")
    if (
        not token
        and not header_only
        and request.content_type == "application/x-www-form-urlencoded"
    ):
        token = str((await request.post()).get("csrf_token", ""))
    subject = request.cookies.get(_LOGIN_CSRF_COOKIE, "") if login else _session_cookie(request)
    if not subject or not _is_valid_form_token(
        request,
        token,
        purpose="login" if login else "browser-post",
        subject=subject,
        ttl=_ADMIN_COOKIE_TTL_S,
    ):
        raise web.HTTPForbidden()
