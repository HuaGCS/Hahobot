"""`serve` and `gateway` CLI commands."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path

import typer
from loguru import logger

from hahobot import __logo__, __version__
from hahobot.cli.commands import runtime
from hahobot.cli.commands._app import app
from hahobot.cli.commands.interactive import console
from hahobot.config.paths import is_default_workspace

_GATEWAY_CLOSE_TIMEOUT_S = 5.0
_CONFIG_POLL_SECONDS = 1.0


async def _close_gateway_step(name: str, close: Callable[[], Awaitable[object]]) -> None:
    """Give each owner its own deadline, including owners slow to acknowledge cancellation."""
    future = None
    try:
        future = asyncio.ensure_future(close())
        done, _ = await asyncio.wait((future,), timeout=_GATEWAY_CLOSE_TIMEOUT_S)
        if done:
            future.result()
        else:
            logger.warning("Gateway shutdown timed out closing {}", name)
    except (Exception, asyncio.CancelledError) as exc:
        logger.warning("Gateway shutdown failed closing {}: {}", name, type(exc).__name__)
    finally:
        if future is not None and not future.done():
            future.cancel()
            future.add_done_callback(lambda f: None if f.cancelled() else f.exception())


@app.command()
def serve(
    port: int | None = typer.Option(None, "--port", "-p", help="API server port"),
    host: str | None = typer.Option(None, "--host", "-H", help="Bind address"),
    timeout: float | None = typer.Option(
        None, "--timeout", "-t", help="Per-request timeout (seconds)"
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show hahobot runtime logs"),
    workspace: str | None = typer.Option(None, "--workspace", "-w", help="Workspace directory"),
    config: str | None = typer.Option(None, "--config", "-c", help="Path to config file"),
):
    """Start the OpenAI-compatible API server (/v1/chat/completions)."""
    try:
        from aiohttp import web  # noqa: F401
    except ImportError:
        console.print("[red]aiohttp is required. Install with: pip install -e '.[api]'[/red]")
        raise typer.Exit(1) from None

    from loguru import logger

    from hahobot.api.server import create_app
    from hahobot.bootstrap import build_agent_loop
    from hahobot.bus.queue import MessageBus
    from hahobot.config.loader import get_config_path
    from hahobot.session.manager import SessionManager

    if verbose:
        logger.enable("hahobot")
    else:
        logger.disable("hahobot")

    runtime_config = runtime._load_runtime_config(config, workspace)
    runtime_config_path = Path(config).expanduser().resolve() if config else get_config_path()
    api_cfg = runtime_config.api
    host = host if host is not None else api_cfg.host
    port = port if port is not None else api_cfg.port
    timeout = timeout if timeout is not None else api_cfg.timeout
    runtime.sync_workspace_templates(runtime_config.workspace_path)
    bus = MessageBus(outbound_enabled=False)
    provider = runtime._make_provider(runtime_config)
    session_manager = SessionManager(runtime_config.workspace_path)
    agent_loop = build_agent_loop(
        runtime_config,
        bus=bus,
        provider=provider,
        config_path=runtime_config_path,
        session_manager=session_manager,
    )

    model_name = runtime_config.agents.defaults.model
    console.print(f"{__logo__} Starting OpenAI-compatible API server")
    console.print(f"  [cyan]Endpoint[/cyan] : http://{host}:{port}/v1/chat/completions")
    console.print(f"  [cyan]Model[/cyan]    : {model_name}")
    console.print("  [cyan]Session[/cyan]  : api:default")
    console.print(f"  [cyan]Timeout[/cyan]  : {timeout}s")
    auth_key = (api_cfg.auth_key or "").strip()
    if host in {"0.0.0.0", "::"}:
        if not auth_key:
            console.print(
                "[red]Error:[/red] API is bound to all interfaces "
                f"({host}) but api.authKey is not set. Set api.authKey in config "
                "to prevent unauthenticated network access."
            )
            raise typer.Exit(1)
        console.print(
            "[yellow]Warning:[/yellow] API is bound to all interfaces "
            "(authentication required). Only do this behind a trusted network "
            "boundary, firewall, or reverse proxy."
        )
    console.print()
    if runtime_config.a2a.enabled:
        console.print(f"  [cyan]A2A[/cyan]      : http://{host}:{port}/.well-known/agent-card.json")

    api_app = create_app(
        agent_loop,
        model_name=model_name,
        request_timeout=timeout,
        host=host,
        port=port,
        a2a_config=runtime_config.a2a,
        auth_key=auth_key,
    )

    async def on_startup(_app):
        await agent_loop._connect_mcp()

    async def on_cleanup(_app):
        await agent_loop.close_mcp()

    api_app.on_startup.append(on_startup)
    api_app.on_cleanup.append(on_cleanup)

    web.run_app(api_app, host=host, port=port, print=lambda msg: logger.info(msg))


@app.command()
def gateway(
    port: int | None = typer.Option(None, "--port", "-p", help="Gateway port"),
    workspace: str | None = typer.Option(None, "--workspace", "-w", help="Workspace directory"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose output"),
    config: str | None = typer.Option(None, "--config", "-c", help="Path to config file"),
):
    """Start the hahobot gateway."""
    from hahobot.bootstrap import build_agent_loop
    from hahobot.bus.events import InboundMessage
    from hahobot.bus.queue import MessageBus
    from hahobot.channels.manager import ChannelManager
    from hahobot.config.loader import get_config_path
    from hahobot.cron.service import CronService
    from hahobot.cron.types import CronJob
    from hahobot.gateway.http import GatewayHttpServer
    from hahobot.gateway.runtime_status import GatewayRuntimeStatusTracker, GatewayStatusHook
    from hahobot.heartbeat.service import HeartbeatService
    from hahobot.session.manager import SessionManager
    from hahobot.star_office import StarOfficeHook, StarOfficePushSettings, StarOfficeStatusTracker
    from hahobot.utils.restart import set_restart_notice_to_env

    if verbose:
        import logging

        logging.basicConfig(level=logging.DEBUG)

    config_arg = config
    config = runtime._load_runtime_config(config_arg, workspace)
    runtime_config_path = (
        Path(config_arg).expanduser().resolve() if config_arg else get_config_path()
    )
    port = port if port is not None else config.gateway.port

    console.print(f"{__logo__} Starting hahobot gateway version {__version__} on port {port}...")
    runtime.sync_workspace_templates(config.workspace_path)
    bus = MessageBus()
    provider = runtime._make_provider(config)
    session_manager = SessionManager(config.workspace_path)
    star_office_tracker = StarOfficeStatusTracker(
        push_settings=StarOfficePushSettings.from_status_config(config.gateway.status)
    )
    runtime_status_tracker = GatewayRuntimeStatusTracker(model=config.agents.defaults.model)

    # Preserve existing single-workspace installs, but keep custom workspaces clean.
    if is_default_workspace(config.workspace_path):
        runtime._migrate_cron_store(config)

    # Create cron service with workspace-scoped store
    cron_store_path = config.workspace_path / "cron" / "jobs.json"
    cron = CronService(cron_store_path, max_sleep_ms=config.gateway.cron.max_sleep_ms)

    # Create agent with cron service
    agent = build_agent_loop(
        config,
        bus=bus,
        provider=provider,
        config_path=runtime_config_path,
        cron_service=cron,
        session_manager=session_manager,
        hooks=[StarOfficeHook(star_office_tracker), GatewayStatusHook(runtime_status_tracker)],
    )
    runtime_status_tracker.set_model(agent.model)

    # Set cron callback (needs agent)
    async def on_cron_job(job: CronJob) -> str | None:
        """Execute a cron job through the agent."""
        # Dream is an internal job — run directly, not through the agent loop.
        if job.id == "dream" and job.payload.kind == "system_event":
            try:
                await agent.run_scheduled_dreams()
                logger.info("Dream cron job completed")
            except Exception:
                logger.exception("Dream cron job failed")
            return None

        from hahobot.agent.tools.cron import CronTool
        from hahobot.utils.evaluator import evaluate_response

        reminder_note = (
            "[Scheduled Task] Timer finished.\n\n"
            f"Task '{job.name}' has been triggered.\n"
            f"Scheduled instruction: {job.payload.message}"
        )

        # Prevent the agent from scheduling new cron jobs during execution
        cron_tool = agent.tools.get("cron")
        cron_token = None
        if isinstance(cron_tool, CronTool):
            cron_token = cron_tool.set_cron_context(True)
        try:
            resp = await agent.process_direct(
                reminder_note,
                session_key=f"cron:{job.id}",
                channel=job.payload.channel or "cli",
                chat_id=job.payload.to or "direct",
            )
        finally:
            if isinstance(cron_tool, CronTool) and cron_token is not None:
                cron_tool.reset_cron_context(cron_token)

        response = resp.content if resp else ""

        if job.payload.deliver and job.payload.to and response:
            should_notify = await evaluate_response(
                response,
                reminder_note,
                provider,
                agent.model,
            )
            if should_notify:
                from hahobot.bus.events import OutboundMessage

                outbound = OutboundMessage(
                    channel=job.payload.channel or "cli",
                    chat_id=job.payload.to,
                    content=response,
                )
                await bus.publish_outbound(outbound)
                await agent._record_proactive_delivery(outbound)
        return response

    cron.on_job = on_cron_job

    # Create channel manager
    channels = ChannelManager(config, bus)

    # WebUI proactive-push wiring: one shared broadcaster feeds both the /app/ws
    # connection registry and a `webui` pseudo-channel injected into the manager,
    # so cron/heartbeat/message-tool output routed to channel="webui" reaches live
    # clients (and is persisted into the webui:<id> session for offline reload).
    webui_broadcaster = None
    if config.gateway.webui.enabled:
        from hahobot.gateway.webui.broadcast import WebUIBroadcaster
        from hahobot.gateway.webui.channel import WebUIChannel

        webui_broadcaster = WebUIBroadcaster()
        channels.channels["webui"] = WebUIChannel(
            webui_broadcaster,
            bus,
            config.workspace_path,
            session_manager,
            record_restart=agent._record_proactive_delivery,
        )

    active_config = config

    async def apply_gateway_config(settings, changing_workspace, apply_agent) -> None:
        nonlocal active_config

        async def apply(target):
            if changing_workspace:
                await cron.rebind_store_async(target.workspace_path / "cron" / "jobs.json")
            cron.apply_runtime_config(target.gateway.cron.max_sleep_ms)
            await apply_agent(target)
            runtime_status_tracker.set_model(agent.model)
            channels.apply_runtime_config(target)
            star_office_tracker.apply_push_settings(
                StarOfficePushSettings.from_status_config(target.gateway.status)
            )
            await heartbeat.apply_runtime_config(
                workspace=target.workspace_path,
                model=agent.model,
                interval_s=target.gateway.heartbeat.interval_s,
                enabled=target.gateway.heartbeat.enabled,
                timezone=target.agents.defaults.timezone,
            )
            http_server.update_runtime_workspace(target.workspace_path)

        runtime.sync_workspace_templates(settings.workspace_path, silent=True)
        if changing_workspace:
            await channels.drain_outbound_for_workspace_switch()
        try:
            await apply(settings)
        except BaseException:
            if changing_workspace:
                await apply(active_config)
            raise
        active_config = settings

    agent.host_config_apply = apply_gateway_config

    async def _reload_runtime_state() -> None:
        """Admin saves and file-mtime changes use the same runtime coordinator."""
        await agent.reload_runtime_config(force=True)

    restart_requested = asyncio.Event()
    restart_origin: tuple[str, str, float, str] | None = None

    async def _restart_runtime_process(msg: InboundMessage | None = None) -> None:
        nonlocal restart_origin
        if restart_requested.is_set():
            return
        if msg is not None:
            workspace = str(agent.workspace.resolve()) if msg.channel == "webui" else ""
            restart_origin = (msg.channel, msg.chat_id, time.time(), workspace)
        restart_requested.set()

    agent.restart_handler = _restart_runtime_process

    def _pick_heartbeat_target() -> tuple[str, str]:
        """Pick a routable channel/chat target for heartbeat-triggered messages."""
        enabled = set(channels.enabled_channels)
        # Prefer the most recently updated non-internal session on an enabled channel.
        for item in session_manager.list_sessions():
            key = item.get("key") or ""
            if ":" not in key:
                continue
            channel, chat_id = key.split(":", 1)
            if channel in {"cli", "system"}:
                continue
            if channel in enabled and chat_id:
                return channel, chat_id
        # Fallback keeps prior behavior but remains explicit.
        return "cli", "direct"

    # Create heartbeat service
    async def on_heartbeat_execute(tasks: str) -> str:
        """Phase 2: execute heartbeat tasks through the full agent loop."""
        channel, chat_id = _pick_heartbeat_target()

        async def _silent(*_args, **_kwargs):
            pass

        resp = await agent.process_direct(
            tasks,
            session_key="heartbeat",
            channel=channel,
            chat_id=chat_id,
            on_progress=_silent,
        )

        # Keep a small tail of heartbeat history so the loop stays bounded
        # without losing all short-term context between runs.
        session = agent.sessions.get_or_create("heartbeat")
        session.retain_recent_legal_suffix(hb_cfg.keep_recent_messages)
        agent.sessions.save(session)

        return resp.content if resp else ""

    async def on_heartbeat_notify(response: str) -> None:
        """Deliver a heartbeat response to the user's channel."""
        from hahobot.bus.events import OutboundMessage

        channel, chat_id = _pick_heartbeat_target()
        if channel == "cli":
            return  # No external channel available to deliver to
        outbound = OutboundMessage(channel=channel, chat_id=chat_id, content=response)
        await bus.publish_outbound(outbound)
        await agent._record_proactive_delivery(outbound)

    hb_cfg = config.gateway.heartbeat
    heartbeat = HeartbeatService(
        workspace=config.workspace_path,
        provider=provider,
        model=agent.model,
        on_execute=on_heartbeat_execute,
        on_notify=on_heartbeat_notify,
        interval_s=hb_cfg.interval_s,
        enabled=hb_cfg.enabled,
        timezone=config.agents.defaults.timezone,
    )

    heartbeat.workspace_gate = getattr(session_manager, "workspace_gate", None)

    http_server = GatewayHttpServer(
        config.gateway.host,
        port,
        config_path=runtime_config_path,
        workspace=config.workspace_path,
        reload_runtime=_reload_runtime_state,
        restart_runtime=_restart_runtime_process,
        star_office_tracker=star_office_tracker,
        runtime_status_tracker=runtime_status_tracker,
        heartbeat_service=heartbeat,
        subagent_manager=agent.subagents,
        agent=agent,
        session_manager=session_manager,
        webui_broadcaster=webui_broadcaster,
        webui_cron_service=cron if config.gateway.webui.enabled else None,
    )

    if channels.enabled_channels:
        console.print(f"[green]✓[/green] Channels enabled: {', '.join(channels.enabled_channels)}")
    else:
        console.print("[yellow]Warning: No channels enabled[/yellow]")

    cron_status = cron.status()
    if cron_status["jobs"] > 0:
        console.print(f"[green]✓[/green] Cron: {cron_status['jobs']} scheduled jobs")

    console.print(f"[green]✓[/green] Heartbeat: every {hb_cfg.interval_s}s")

    # Register Dream system job (always-on, idempotent on restart)
    dream_cfg = config.agents.defaults.dream
    from hahobot.cron.types import CronPayload

    cron.register_system_job(
        CronJob(
            id="dream",
            name="dream",
            schedule=dream_cfg.build_schedule(config.agents.defaults.timezone),
            payload=CronPayload(kind="system_event"),
        )
    )
    console.print(f"[green]✓[/green] Dream: {dream_cfg.describe_schedule()}")

    async def watch_config() -> None:
        # An idle gateway can receive only cron or heartbeat work. Their reads
        # already belong to the old generation and must never initiate its drain.
        while True:
            await asyncio.sleep(_CONFIG_POLL_SECONDS)
            try:
                await agent.reload_runtime_config()
            except Exception as exc:
                logger.warning("Gateway config reload failed: {}", type(exc).__name__)
                await asyncio.sleep(5)

    async def run_services() -> None:
        async with AsyncExitStack() as shutdown:
            # Registered in reverse shutdown order so every owner gets a chance
            # to close even if another cleanup raises.
            shutdown.push_async_callback(
                _close_gateway_step, "status push", star_office_tracker.aclose
            )
            shutdown.push_async_callback(_close_gateway_step, "MCP", agent.close_mcp)
            shutdown.push_async_callback(_close_gateway_step, "channels", channels.stop_all)
            shutdown.push_async_callback(_close_gateway_step, "HTTP server", http_server.stop)
            if webui_broadcaster is not None:
                shutdown.push_async_callback(_close_gateway_step, "WebUI", webui_broadcaster.close)
            shutdown.callback(agent.stop)
            shutdown.callback(cron.stop)
            shutdown.callback(heartbeat.stop)

            await cron.start()
            await heartbeat.start()
            await http_server.start()
            star_office_tracker.publish_current()
            agent_task = asyncio.create_task(agent.run())
            channel_task = asyncio.create_task(channels.start_all())
            watcher = asyncio.create_task(watch_config())
            workers = asyncio.gather(agent_task, channel_task)
            restart = asyncio.create_task(restart_requested.wait())
            try:
                await asyncio.wait((workers, restart), return_when=asyncio.FIRST_COMPLETED)
                if workers.done():
                    await workers
            finally:
                if restart_origin is not None:
                    # Commands have already attempted to enqueue the acknowledgement.
                    # Keep channel workers alive for a bounded delivery window.
                    await _close_gateway_step("outbound restart acknowledgement", bus.outbound.join)
                restart.cancel()
                watcher.cancel()
                agent_task.cancel()
                channel_task.cancel()
                await _close_gateway_step(
                    "workers",
                    lambda: asyncio.gather(
                        restart, watcher, workers, agent_task, channel_task, return_exceptions=True
                    ),
                )

    async def run() -> None:
        try:
            await run_services()
        finally:
            # asyncio.run's final cancellation sweep can itself wait indefinitely.
            if restart_requested.is_set():
                if restart_origin is not None:
                    channel, chat_id, started_at, workspace = restart_origin
                    try:
                        set_restart_notice_to_env(
                            channel=channel,
                            chat_id=chat_id,
                            started_at=started_at,
                            workspace=workspace,
                        )
                    except (OSError, TypeError, ValueError) as exc:
                        logger.warning(
                            "Could not save the restart notification: {}", type(exc).__name__
                        )
                os.execv(sys.executable, [sys.executable, "-m", "hahobot", *sys.argv[1:]])

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        console.print("\nShutting down...")
        return
