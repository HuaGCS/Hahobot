"""Serve packaged browser assets shared by gateway pages."""

from pathlib import Path

from aiohttp import web

from hahobot.gateway.admin.base import _require_admin_enabled

_ASSETS = Path(__file__).resolve().parents[2] / "templates" / "gateway" / "assets"
_PUBLIC_FILES = {
    "admin.css": "text/css; charset=utf-8",
    "webui.css": "text/css; charset=utf-8",
    "command-browser.js": "text/javascript; charset=utf-8",
    "config-provider-add.js": "text/javascript; charset=utf-8",
    "config-tabs.js": "text/javascript; charset=utf-8",
    "model-picker.js": "text/javascript; charset=utf-8",
    "provider-pool-editor.js": "text/javascript; charset=utf-8",
    "scene-map-editor.js": "text/javascript; charset=utf-8",
}


async def admin_asset(request: web.Request) -> web.FileResponse:
    """The login page also uses these static files before authentication."""
    _require_admin_enabled(request)
    name = request.match_info["name"]
    if name not in _PUBLIC_FILES:
        raise web.HTTPNotFound()
    # FileResponse handles ETag, Last-Modified, HEAD and conditional GET.
    return web.FileResponse(
        _ASSETS / name,
        headers={
            "Content-Type": _PUBLIC_FILES[name],
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "public, max-age=0, must-revalidate",
        },
    )
