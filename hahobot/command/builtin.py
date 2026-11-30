"""Built-in slash command handlers."""

from __future__ import annotations

import asyncio
import os
import sys

from hahobot import __version__
from hahobot.agent.i18n import text
from hahobot.agent.memory_metadata import (
    format_status_memory_layers,
    load_persona_memory_layer_status,
)
from hahobot.bus.events import OutboundMessage
from hahobot.command.router import CommandContext, CommandRouter
from hahobot.session.temporary import is_temporary_session_key
from hahobot.utils.helpers import build_status_content
from hahobot.utils.restart import set_restart_notice_to_env
from hahobot.utils.self_update import (
    SelfUpdateError,
    format_self_update_check,
    inspect_self_update,
    perform_self_update,
)


async def cmd_stop(ctx: CommandContext) -> OutboundMessage:
    """Cancel all active tasks and subagents for the session."""
    loop = ctx.loop
    msg = ctx.msg
    tasks = loop._active_tasks.pop(ctx.key, [])
    cancelled = sum(1 for t in tasks if not t.done() and t.cancel())
    for t in tasks:
        try:
            await t
        except (asyncio.CancelledError, Exception):
            pass
    sub_cancelled = await loop.subagents.cancel_by_session(ctx.key)
    total = cancelled + sub_cancelled
    content = f"Stopped {total} task(s)." if total else "No active task to stop."
    return OutboundMessage(
        channel=msg.channel, chat_id=msg.chat_id, content=content, metadata=dict(msg.metadata or {})
    )


_JOBS_USAGE = (
    "Usage:\n"
    "  /jobs                       — list this session's running subagents\n"
    "  /jobs inject <id> <message> — push a system message into a running task\n"
    "  /jobs cancel <id>           — cancel one running task"
)


def _format_jobs_listing(rows: list[dict[str, str]]) -> str:
    if not rows:
        return "No running subagents in this session."
    lines = [f"{len(rows)} running subagent(s):"]
    for row in rows:
        task_id = row.get("task_id", "?")
        label = row.get("label", "")
        mode = row.get("mode", "?")
        model = row.get("model", "?")
        lines.append(f"  • [{task_id}] {label}  (mode={mode}, model={model})")
    return "\n".join(lines)


async def cmd_jobs(ctx: CommandContext) -> OutboundMessage:
    """List / inject / cancel subagents in the current session."""
    loop = ctx.loop
    msg = ctx.msg
    manager = getattr(loop, "subagents", None)

    def _reply(text: str) -> OutboundMessage:
        return OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=text,
            metadata=dict(msg.metadata or {}),
        )

    if manager is None:
        return _reply("Subagent runtime is not attached to this loop.")

    args = (ctx.args or "").strip()
    if not args:
        snapshot = manager.running_tasks_snapshot(session_key=ctx.key)
        return _reply(_format_jobs_listing(snapshot))

    tokens = args.split(maxsplit=2)
    sub = tokens[0].lower()
    if sub in {"list", "ls"}:
        snapshot = manager.running_tasks_snapshot(session_key=ctx.key)
        return _reply(_format_jobs_listing(snapshot))

    def _owns_task(task_id: str) -> bool:
        return any(
            entry.get("task_id") == task_id
            for entry in manager.running_tasks_snapshot(session_key=ctx.key)
        )

    if sub == "cancel":
        if len(tokens) < 2:
            return _reply(_JOBS_USAGE)
        task_id = tokens[1].strip()
        if not _owns_task(task_id):
            return _reply(f"No running subagent {task_id!r} in this session.")
        ok = await manager.cancel_task(task_id)
        return _reply(
            f"Cancelled task {task_id}." if ok else f"Task {task_id} was no longer running."
        )

    if sub == "inject":
        if len(tokens) < 3 or not tokens[2].strip():
            return _reply(_JOBS_USAGE)
        task_id = tokens[1].strip()
        message_body = tokens[2].strip()
        if not _owns_task(task_id):
            return _reply(f"No running subagent {task_id!r} in this session.")
        ok = manager.inject_message(task_id, message_body)
        return _reply(
            f"Queued injection for task {task_id}; the next LLM call will see it."
            if ok
            else f"Task {task_id} was no longer running."
        )

    return _reply(_JOBS_USAGE)


async def cmd_restart(ctx: CommandContext) -> OutboundMessage:
    """Restart the process in-place via os.execv."""
    msg = ctx.msg
    set_restart_notice_to_env(channel=msg.channel, chat_id=msg.chat_id)

    async def _do_restart():
        await asyncio.sleep(1)
        os.execv(sys.executable, [sys.executable, "-m", "hahobot"] + sys.argv[1:])

    asyncio.create_task(_do_restart())
    return OutboundMessage(
        channel=msg.channel,
        chat_id=msg.chat_id,
        content="Restarting...",
        metadata=dict(msg.metadata or {}),
    )


async def cmd_update(ctx: CommandContext) -> OutboundMessage:
    """Synchronize the current checkout, refresh dependencies, and restart."""
    from hahobot.agent.i18n import text

    loop = ctx.loop
    msg = ctx.msg
    session = ctx.session or loop.sessions.get_or_create(ctx.key)
    language = loop._get_session_language(session)
    tokens = [part for part in ctx.args.strip().split() if part]
    mode = tokens[0].lower() if tokens else ""

    if mode not in {"", "check", "force", "bridge"} or len(tokens) > 1:
        usage = text(language, "update_usage")
        invalid = tokens[0] if tokens else ctx.args.strip()
        content = text(language, "update_unknown_subcommand", name=invalid or "?", usage=usage)
        return OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=content,
            metadata={**dict(msg.metadata or {}), "render_as": "text"},
        )

    if mode == "check":
        result = await asyncio.to_thread(
            inspect_self_update,
            channels_config=loop.channels_config,
            language=language,
        )
        return OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=format_self_update_check(result, language=language),
            metadata={**dict(msg.metadata or {}), "render_as": "text"},
        )

    force = mode == "force"
    bridge_only = mode == "bridge"
    started_key = (
        "updating_bridge_started"
        if bridge_only
        else ("updating_force_started" if force else "updating_started")
    )
    completed_key = (
        "update_bridge_completed_restarting" if bridge_only else ("update_completed_restarting")
    )

    async def _run_update() -> None:
        try:
            await asyncio.to_thread(
                perform_self_update,
                channels_config=loop.channels_config,
                language=language,
                force=force,
                bridge_only=bridge_only,
            )
        except SelfUpdateError as exc:
            content = text(language, "update_failed", error=str(exc))
            await loop.bus.publish_outbound(
                OutboundMessage(
                    channel=msg.channel,
                    chat_id=msg.chat_id,
                    content=content,
                    metadata=dict(msg.metadata or {}),
                )
            )
            return
        except Exception as exc:
            content = text(language, "update_failed", error=str(exc))
            await loop.bus.publish_outbound(
                OutboundMessage(
                    channel=msg.channel,
                    chat_id=msg.chat_id,
                    content=content,
                    metadata=dict(msg.metadata or {}),
                )
            )
            return

        await loop.bus.publish_outbound(
            OutboundMessage(
                channel=msg.channel,
                chat_id=msg.chat_id,
                content=text(language, completed_key),
                metadata=dict(msg.metadata or {}),
            )
        )
        set_restart_notice_to_env(channel=msg.channel, chat_id=msg.chat_id)
        await asyncio.sleep(1)
        os.execv(sys.executable, [sys.executable, "-m", "hahobot"] + sys.argv[1:])

    loop._schedule_background(_run_update())
    return OutboundMessage(
        channel=msg.channel,
        chat_id=msg.chat_id,
        content=text(language, started_key),
        metadata=dict(msg.metadata or {}),
    )


async def cmd_status(ctx: CommandContext) -> OutboundMessage:
    """Build an outbound status message for a session."""
    loop = ctx.loop
    session = ctx.session or loop.sessions.get_or_create(ctx.key)
    ctx_est = 0
    try:
        ctx_est, _ = loop.consolidator.estimate_session_prompt_tokens(session)
    except Exception:
        pass
    if ctx_est <= 0:
        ctx_est = loop._last_usage.get("prompt_tokens", 0)

    memory_layers_text: str | None = None
    try:
        persona = loop._get_session_persona(session)
        memory_layers_text = format_status_memory_layers(
            load_persona_memory_layer_status(loop.workspace, persona)
        )
    except Exception:
        pass

    # Fetch web search provider usage (best-effort, never blocks the response)
    search_usage_text: str | None = None
    try:
        from hahobot.utils.searchusage import fetch_search_usage

        web_cfg = getattr(loop, "web_config", None)
        search_cfg = getattr(web_cfg, "search", None) if web_cfg else None
        if search_cfg is not None:
            provider = getattr(search_cfg, "provider", "duckduckgo")
            api_key = getattr(search_cfg, "api_key", "") or None
            usage = await fetch_search_usage(provider=provider, api_key=api_key)
            search_usage_text = usage.format()
    except Exception:
        pass  # Never let usage fetch break /status
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=build_status_content(
            version=__version__,
            model=loop.model,
            start_time=loop._start_time,
            last_usage=loop._last_usage,
            context_window_tokens=loop.context_window_tokens,
            session_msg_count=len(session.get_history(max_messages=0)),
            context_tokens_estimate=ctx_est,
            memory_layers_text=memory_layers_text,
            search_usage_text=search_usage_text,
        ),
        metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
    )


async def cmd_new(ctx: CommandContext) -> OutboundMessage:
    """Start a fresh session."""
    loop = ctx.loop
    session = ctx.session or loop.sessions.get_or_create(ctx.key)
    snapshot = session.messages[session.last_consolidated :]
    session.clear()
    loop.sessions.save(session)
    loop.sessions.invalidate(session.key)
    if snapshot and not is_temporary_session_key(session.key):
        loop._schedule_background(
            loop.memory_consolidator.archive_messages(
                session,
                snapshot,
                source="new_session",
            )
        )
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content="New session started.",
        metadata=dict(ctx.msg.metadata or {}),
    )


_DREAM_USAGE = (
    "Usage:\n"
    "  /dream                  — run a Dream consolidation now\n"
    "  /dream log [sha]        — show what the latest (or given) Dream changed\n"
    "  /dream restore [sha]    — list recent versions, or restore the given one"
)


async def cmd_dream(ctx: CommandContext) -> OutboundMessage:
    """Top-level /dream dispatcher: empty → run, log/restore → subcommand."""
    args = (ctx.args or "").strip()
    if not args:
        return await _cmd_dream_run(ctx)
    tokens = args.split(maxsplit=1)
    sub = tokens[0].lower()
    rest = tokens[1] if len(tokens) > 1 else ""
    if sub == "log":
        ctx.args = rest
        return await cmd_dream_log(ctx)
    if sub == "restore":
        ctx.args = rest
        return await cmd_dream_restore(ctx)
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=_DREAM_USAGE,
        metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
    )


def _dream_store(ctx: CommandContext):
    session = ctx.session or ctx.loop.sessions.get_or_create(ctx.key)
    return ctx.loop.context.memory_store(ctx.loop._get_session_persona(session))


def _dream_reply(ctx: CommandContext, message_key: str, **values) -> OutboundMessage:
    session = ctx.session or ctx.loop.sessions.get_or_create(ctx.key)
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=text(ctx.loop._get_session_language(session), message_key, **values),
        metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
    )


async def _cmd_dream_run(ctx: CommandContext) -> OutboundMessage:
    """Manually trigger a Dream consolidation run."""
    import time

    if is_temporary_session_key(ctx.key):
        return _dream_reply(ctx, "dream_temporary")
    task = ctx.loop.start_dream(_dream_store(ctx))
    if task is None:
        return _dream_reply(ctx, "dream_busy")

    async def report():
        t0 = time.monotonic()
        try:
            did_work = await task
            response = (
                _dream_reply(ctx, "dream_completed", elapsed=time.monotonic() - t0)
                if did_work
                else _dream_reply(ctx, "dream_empty")
            )
        except Exception as exc:
            response = _dream_reply(ctx, "dream_failed", elapsed=time.monotonic() - t0, error=exc)
        await ctx.loop.bus.publish_outbound(response)

    ctx.loop._schedule_background(report())
    return _dream_reply(ctx, "dream_started")


def _extract_changed_files(diff: str) -> list[str]:
    """Extract changed file paths from a unified diff."""
    files: list[str] = []
    seen: set[str] = set()
    for line in diff.splitlines():
        if not line.startswith("diff --git "):
            continue
        parts = line.split()
        if len(parts) < 4:
            continue
        path = parts[3]
        if path.startswith("b/"):
            path = path[2:]
        if path in seen:
            continue
        seen.add(path)
        files.append(path)
    return files


def _format_changed_files(diff: str) -> str:
    files = _extract_changed_files(diff)
    if not files:
        return "No tracked memory files changed."
    return ", ".join(f"`{path}`" for path in files)


def _format_dream_log_content(commit, diff: str, *, requested_sha: str | None = None) -> str:
    files_line = _format_changed_files(diff)
    lines = [
        "## Dream Update",
        "",
        "Here is the selected Dream memory change."
        if requested_sha
        else "Here is the latest Dream memory change.",
        "",
        f"- Commit: `{commit.sha}`",
        f"- Time: {commit.timestamp}",
        f"- Changed files: {files_line}",
    ]
    if diff:
        lines.extend(
            [
                "",
                f"Use `/dream-restore {commit.sha}` to undo this change.",
                "",
                "```diff",
                diff.rstrip(),
                "```",
            ]
        )
    else:
        lines.extend(
            [
                "",
                "Dream recorded this version, but there is no file diff to display.",
            ]
        )
    return "\n".join(lines)


def _format_dream_restore_list(commits: list) -> str:
    lines = [
        "## Dream Restore",
        "",
        "Choose a Dream memory version to restore. Latest first:",
        "",
    ]
    for c in commits:
        lines.append(f"- `{c.sha}` {c.timestamp} - {c.message.splitlines()[0]}")
    lines.extend(
        [
            "",
            "Preview a version with `/dream-log <sha>` before restoring it.",
            "Restore a version with `/dream-restore <sha>`.",
        ]
    )
    return "\n".join(lines)


async def cmd_dream_log(ctx: CommandContext) -> OutboundMessage:
    """Show what the last Dream changed.

    Default: diff of the latest commit (HEAD~1 vs HEAD).
    With /dream-log <sha>: diff of that specific commit.
    """
    store = _dream_store(ctx)
    git = store.git

    if not git.is_initialized():
        if store.get_last_dream_cursor() == 0:
            msg = "Dream has not run yet. Run `/dream`, or wait for the next scheduled Dream cycle."
        else:
            msg = "Dream history is not available because memory versioning is not initialized."
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content=msg,
            metadata={"render_as": "text"},
        )

    args = ctx.args.strip()

    if args:
        # Show diff of a specific commit
        sha = args.split()[0]
        result = git.show_commit_diff(sha)
        if not result:
            content = (
                f"Couldn't find Dream change `{sha}`.\n\n"
                "Use `/dream-restore` to list recent versions, "
                "or `/dream-log` to inspect the latest one."
            )
        else:
            commit, diff = result
            content = _format_dream_log_content(commit, diff, requested_sha=sha)
    else:
        # Default: show the latest commit's diff
        commits = git.log(max_entries=1)
        result = git.show_commit_diff(commits[0].sha) if commits else None
        if result:
            commit, diff = result
            content = _format_dream_log_content(commit, diff)
        else:
            content = "Dream memory has no saved versions yet."

    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=content,
        metadata={"render_as": "text"},
    )


async def cmd_dream_restore(ctx: CommandContext) -> OutboundMessage:
    """Restore memory files from a previous dream commit.

    Usage:
        /dream-restore          — list recent commits
        /dream-restore <sha>    — revert a specific commit
    """
    args = ctx.args.strip()
    if args and is_temporary_session_key(ctx.key):
        return _dream_reply(ctx, "dream_temporary")
    store = _dream_store(ctx)
    if args and ctx.loop.dream_running(store):
        return _dream_reply(ctx, "dream_busy")
    git = store.git
    if not git.is_initialized():
        return OutboundMessage(
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
            content="Dream history is not available because memory versioning is not initialized.",
        )

    if not args:
        # Show recent commits for the user to pick
        commits = git.log(max_entries=10)
        if not commits:
            content = "Dream memory has no saved versions to restore yet."
        else:
            content = _format_dream_restore_list(commits)
    else:
        sha = args.split()[0]
        result = git.show_commit_diff(sha)
        changed_files = _format_changed_files(result[1]) if result else "the tracked memory files"
        new_sha = git.revert(sha)
        if new_sha:
            content = (
                f"Restored Dream memory to the state before `{sha}`.\n\n"
                f"- New safety commit: `{new_sha}`\n"
                f"- Restored files: {changed_files}\n\n"
                f"Use `/dream-log {new_sha}` to inspect the restore diff."
            )
        else:
            content = (
                f"Couldn't restore Dream change `{sha}`.\n\n"
                "It may not exist, or it may be the first saved version with no earlier state to restore."
            )
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=content,
        metadata={"render_as": "text"},
    )


async def cmd_help(ctx: CommandContext) -> OutboundMessage:
    """Return available slash commands."""
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=build_help_text(),
        metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
    )


def build_help_text() -> str:
    """Build canonical help text shared across channels."""
    from hahobot.agent.i18n import help_lines

    return "\n".join(help_lines("en"))


def register_builtin_commands(router: CommandRouter) -> None:
    """Register the default set of slash commands."""
    router.priority("/stop", cmd_stop)
    router.priority("/restart", cmd_restart)
    router.priority("/status", cmd_status)
    router.exact("/new", cmd_new)
    router.exact("/status", cmd_status)
    router.exact("/dream", cmd_dream)
    router.exact("/dream-log", cmd_dream_log)
    router.prefix("/dream-log ", cmd_dream_log)
    router.exact("/dream-restore", cmd_dream_restore)
    router.prefix("/dream-restore ", cmd_dream_restore)
    router.exact("/help", cmd_help)
