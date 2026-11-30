"""Config, provider and runtime-bootstrap helpers for CLI commands."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer
from loguru import logger

from hahobot.cli.commands.interactive import console
from hahobot.config.paths import get_workspace_path as get_workspace_path
from hahobot.config.schema import Config
from hahobot.utils.helpers import _write_text_atomic
from hahobot.utils.helpers import sync_workspace_templates as sync_workspace_templates


def _merge_missing_defaults(existing: Any, defaults: Any) -> Any:
    """Recursively fill in missing values from defaults without overwriting user config."""
    if not isinstance(existing, dict) or not isinstance(defaults, dict):
        return existing

    merged = dict(existing)
    for key, value in defaults.items():
        if key not in merged:
            merged[key] = value
        else:
            merged[key] = _merge_missing_defaults(merged[key], value)
    return merged


def _resolve_channel_default_config(channel_cls: Any) -> dict[str, Any] | None:
    """Return a channel's default config if it exposes a valid onboarding payload."""

    default_config = getattr(channel_cls, "default_config", None)
    if not callable(default_config):
        return None
    try:
        payload = default_config()
    except Exception as exc:
        logger.warning("Skipping channel default_config for {}: {}", channel_cls, exc)
        return None
    if payload is None:
        return None
    if not isinstance(payload, dict):
        logger.warning(
            "Skipping channel default_config for {}: expected dict, got {}",
            channel_cls,
            type(payload).__name__,
        )
        return None
    return payload


def _onboard_plugins(config_path: Path) -> None:
    """Inject default config for all discovered channels (built-in + plugins)."""
    import json

    from hahobot.channels.registry import discover_all

    all_channels = discover_all()
    if not all_channels:
        return

    with open(config_path, encoding="utf-8") as f:
        data = json.load(f)

    channels = data.setdefault("channels", {})
    for name, cls in all_channels.items():
        payload = _resolve_channel_default_config(cls)
        if payload is None:
            continue
        if name not in channels:
            channels[name] = payload
        else:
            channels[name] = _merge_missing_defaults(channels[name], payload)

    _write_text_atomic(
        config_path.resolve(), json.dumps(data, indent=2, ensure_ascii=False), mode_mask=0o600
    )


def _make_provider(config: Config):
    from hahobot.bootstrap import make_provider

    try:
        return make_provider(config)
    except ValueError as exc:
        console.print(f"[red]Error: {exc}[/red]")
        raise typer.Exit(1) from None


def _load_runtime_config(
    config: str | None = None,
    workspace: str | None = None,
    *,
    quiet: bool = False,
) -> Config:
    """Load config and optionally override the active workspace."""
    from hahobot.config.loader import load_runtime_config, set_config_path

    config_path = None
    if config:
        config_path = Path(config).expanduser().resolve()
        if not config_path.exists():
            console.print(f"[red]Error: Config file not found: {config_path}[/red]")
            raise typer.Exit(1)
        set_config_path(config_path)
        if not quiet:
            console.print(f"[dim]Using config: {config_path}[/dim]")

    try:
        loaded = load_runtime_config(config_path)
    except ValueError as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1) from None
    loaded.bind_config_path(config_path or loaded._config_path)
    _warn_deprecated_config_keys(config_path, quiet=quiet)
    if workspace:
        loaded.agents.defaults.workspace = workspace
    return loaded


def _warn_deprecated_config_keys(config_path: Path | None, *, quiet: bool = False) -> None:
    """Hint users to remove obsolete keys from their config file."""
    import json

    from hahobot.config.loader import get_config_path

    path = config_path or get_config_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return
    if "memoryWindow" in raw.get("agents", {}).get("defaults", {}):
        if not quiet:
            console.print(
                "[dim]Hint: `memoryWindow` in your config is no longer used "
                "and can be safely removed. Use `contextWindowTokens` to control "
                "prompt context size instead.[/dim]"
            )


def _migrate_cron_store(config: Config) -> None:
    """One-time migration: move legacy global cron store into the workspace."""
    from hahobot.config.paths import get_cron_dir

    legacy_path = get_cron_dir() / "jobs.json"
    new_path = config.workspace_path / "cron" / "jobs.json"
    if legacy_path.is_file() and not new_path.exists():
        new_path.parent.mkdir(parents=True, exist_ok=True)
        import shutil

        shutil.move(str(legacy_path), str(new_path))
