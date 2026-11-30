"""Auto-discovery for channel modules — no hardcoded registry."""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Collection
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from hahobot.channels.base import BaseChannel

_CHANNEL_EXTRAS = frozenset(
    {"dingtalk", "discord", "feishu", "matrix", "mochat", "qq", "wecom", "weixin"}
)
_INTERNAL = frozenset({"base", "feishu_ws", "manager", "registry", "streaming"})


def discover_channel_names() -> list[str]:
    """Return all built-in channel module names by scanning the package (zero imports)."""
    import hahobot.channels as pkg

    return [
        name
        for _, name, ispkg in pkgutil.iter_modules(pkg.__path__)
        if name not in _INTERNAL and not ispkg
    ]


def load_channel_class(module_name: str) -> type[BaseChannel]:
    """Import *module_name* and return the first BaseChannel subclass found."""
    from hahobot.channels.base import BaseChannel as _Base

    mod = importlib.import_module(f"hahobot.channels.{module_name}")
    for attr in dir(mod):
        obj = getattr(mod, attr)
        if isinstance(obj, type) and issubclass(obj, _Base) and obj is not _Base:
            return obj
    raise ImportError(f"No BaseChannel subclass in hahobot.channels.{module_name}")


def discover_plugins(names: Collection[str] | None = None) -> dict[str, type[BaseChannel]]:
    """Discover external channel plugins registered via entry_points."""
    from importlib.metadata import entry_points

    plugins: dict[str, type[BaseChannel]] = {}
    for ep in entry_points(group="hahobot.channels"):
        if names is not None and ep.name not in names:
            continue
        try:
            cls = ep.load()
            plugins[ep.name] = cls
        except Exception as e:
            logger.warning("Failed to load channel plugin '{}': {}", ep.name, e)
    return plugins


def discover_all(names: Collection[str] | None = None) -> dict[str, type[BaseChannel]]:
    """Load selected channels, or enumerate installed channels when names is omitted.

    Built-in channels take priority — an external plugin cannot shadow a built-in name.
    """
    if names is not None and not names:
        return {}

    builtin: dict[str, type[BaseChannel]] = {}
    for modname in discover_channel_names():
        if names is not None and modname not in names:
            continue
        try:
            builtin[modname] = load_channel_class(modname)
        except ImportError as e:
            if names is None:
                logger.debug("Skipping built-in channel '{}': {}", modname, e)
            else:
                logger.warning(
                    "Enabled channel '{}' could not load: {}. Install its dependencies with pip install '{}'.",
                    modname,
                    e,
                    f"hahobot-ai[{modname}]" if modname in _CHANNEL_EXTRAS else "hahobot-ai",
                )

    external = discover_plugins(names)
    shadowed = set(external) & set(builtin)
    if shadowed:
        logger.warning("Plugin(s) shadowed by built-in channels (ignored): {}", shadowed)

    return {**external, **builtin}
