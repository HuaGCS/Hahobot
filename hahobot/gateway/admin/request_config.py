"""Per-request snapshot of the active gateway configuration."""

from aiohttp import web

from hahobot.config.loader import load_runtime_config
from hahobot.config.schema import Config
from hahobot.gateway.admin.constants import _ADMIN_CONFIG_PATH_KEY

_REQUEST_CONFIG_KEY = "admin_runtime_config"


def _load_current_config(request: web.Request) -> Config:
    if _REQUEST_CONFIG_KEY not in request:
        request[_REQUEST_CONFIG_KEY] = load_runtime_config(request.app[_ADMIN_CONFIG_PATH_KEY])
    return request[_REQUEST_CONFIG_KEY]
