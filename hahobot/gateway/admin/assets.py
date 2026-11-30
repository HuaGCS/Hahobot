"""Serve packaged browser assets shared by gateway pages."""

from pathlib import Path

from aiohttp import web

from hahobot.gateway.admin.base import _require_admin_enabled

_ASSETS = Path(__file__).resolve().parents[2] / "templates" / "gateway" / "assets"
_PUBLIC_FILES = frozenset(
    {
        "admin.css",
        "webui.css",
        "command-browser.js",
        "config-provider-add.js",
        "config-tabs.js",
        "model-picker.js",
        "provider-pool-editor.js",
        "scene-map-editor.js",
    }
)


async def admin_asset(request: web.Request) -> web.FileResponse:
    """The login page also uses these static files before authentication."""
    _require_admin_enabled(request)
    name = request.match_info["name"]
    if name not in _PUBLIC_FILES:
        raise web.HTTPNotFound()
    # FileResponse handles ETag, Last-Modified, HEAD and conditional GET.
    return web.FileResponse(
        _ASSETS / name,
        headers={"Cache-Control": "public, max-age=0, must-revalidate"},
    )
