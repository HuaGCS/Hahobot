"""Cron tool for scheduling reminders and tasks."""

import time
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from hahobot.agent.tools.base import Tool, tool_parameters
from hahobot.agent.tools.context import bind_tool_context, turn_origin
from hahobot.agent.tools.schema import (
    BooleanSchema,
    IntegerSchema,
    StringSchema,
    tool_parameters_schema,
)
from hahobot.cron.service import CronService
from hahobot.cron.types import CronJob, CronJobState, CronSchedule
from hahobot.session.temporary import is_temporary_webui_target

# Module-level ContextVars so they work correctly across instances and
# concurrent sessions without shared mutable state.
_in_cron_context: ContextVar[bool] = ContextVar("cron_in_context", default=False)
_cron_channel: ContextVar[str] = ContextVar("cron_channel", default="")
_cron_chat_id: ContextVar[str] = ContextVar("cron_chat_id", default="")


@tool_parameters(
    tool_parameters_schema(
        action=StringSchema("Action to perform", enum=["add", "list", "remove"]),
        name=StringSchema(
            "Optional short human-readable label for the job "
            "(e.g., 'weather-monitor', 'daily-standup'). Defaults to first 30 chars of message."
        ),
        message=StringSchema(
            "Instruction for the agent to execute when the job triggers "
            "(e.g., 'Send a reminder to WeChat: xxx' or 'Check system status and report')"
        ),
        every_seconds=IntegerSchema(0, description="Interval in seconds (for recurring tasks)"),
        cron_expr=StringSchema("Cron expression like '0 9 * * *' (for scheduled tasks)"),
        tz=StringSchema(
            "Optional IANA timezone for cron expressions (e.g. 'America/Vancouver'). "
            "When omitted with cron_expr, the tool's default timezone applies."
        ),
        at=StringSchema(
            "ISO datetime for one-time execution (e.g. '2026-02-12T10:30:00'). "
            "Naive values use the tool's default timezone. Use an explicit UTC offset "
            "for a local time that occurs twice during a clock change."
        ),
        deliver=BooleanSchema(
            description="Whether to deliver the execution result to the user channel (default true)",
            default=True,
        ),
        job_id=StringSchema("Job ID (for remove)"),
        required=["action"],
    )
)
class CronTool(Tool):
    """Tool to schedule reminders and recurring tasks."""

    def __init__(self, cron_service: CronService, default_timezone: str = "UTC"):
        self._cron = cron_service
        self._default_timezone = default_timezone

    def set_context(self, channel: str, chat_id: str) -> None:
        """Set the current session context for delivery (via ContextVar)."""
        bind_tool_context(_cron_channel, channel)
        bind_tool_context(_cron_chat_id, chat_id)

    def set_default_timezone(self, timezone: str) -> None:
        """Update the default timezone used for schedule parsing/display."""
        self._default_timezone = timezone

    def set_cron_context(self, active: bool):
        """Mark whether the tool is executing inside a cron job callback."""
        return _in_cron_context.set(active)

    def reset_cron_context(self, token) -> None:
        """Restore previous cron context."""
        _in_cron_context.reset(token)

    @staticmethod
    def _validate_timezone(tz: str) -> str | None:
        from zoneinfo import ZoneInfo

        try:
            ZoneInfo(tz)
        except (KeyError, Exception):
            return f"Error: unknown timezone '{tz}'"
        return None

    def _display_timezone(self, schedule: CronSchedule) -> str:
        """Pick the most human-meaningful timezone for display."""
        return schedule.tz or self._default_timezone

    @staticmethod
    def _format_timestamp(ms: int, tz_name: str) -> str:
        from zoneinfo import ZoneInfo

        dt = datetime.fromtimestamp(ms / 1000, tz=ZoneInfo(tz_name))
        return f"{dt.isoformat()} ({tz_name})"

    @property
    def name(self) -> str:
        return "cron"

    @property
    def description(self) -> str:
        return (
            "Schedule reminders and recurring tasks. Actions: add, list, remove. "
            f"If tz is omitted, cron expressions and naive ISO times default to {self._default_timezone}."
        )

    async def execute(
        self,
        action: str,
        name: str | None = None,
        message: str = "",
        every_seconds: int | None = None,
        cron_expr: str | None = None,
        tz: str | None = None,
        at: str | None = None,
        job_id: str | None = None,
        deliver: bool = True,
        **kwargs: Any,
    ) -> str:
        if action == "add":
            if _in_cron_context.get():
                return "Error: cannot schedule new jobs from within a cron job execution"
            if is_temporary_webui_target(_cron_channel.get(), _cron_chat_id.get()):
                return "Error: temporary WebUI chats cannot own scheduled jobs"
            return await self._cron.run_store_io(
                self._add_job,
                name,
                message,
                every_seconds,
                cron_expr,
                tz,
                at,
                deliver,
            )
        if action == "list":
            return await self._cron.run_store_io(self._list_jobs)
        if action == "remove":
            return await self._cron.run_store_io(self._remove_job, job_id)
        return f"Unknown action: {action}"

    def _add_job(
        self,
        name: str | None,
        message: str,
        every_seconds: int | None,
        cron_expr: str | None,
        tz: str | None,
        at: str | None,
        deliver: bool = True,
    ) -> str:
        if not message:
            return "Error: message is required for add"
        channel = _cron_channel.get()
        chat_id = _cron_chat_id.get()
        if not channel or not chat_id:
            return "Error: no session context (channel/chat_id)"
        if tz and not cron_expr:
            return "Error: tz can only be used with cron_expr"
        if tz:
            if err := self._validate_timezone(tz):
                return err

        schedule_count = sum(value is not None for value in (every_seconds, cron_expr, at))
        if schedule_count != 1:
            return "Error: exactly one of every_seconds, cron_expr, or at is required"

        # Build schedule
        delete_after = False
        if every_seconds is not None:
            if every_seconds <= 0:
                return "Error: every_seconds must be greater than zero"
            schedule = CronSchedule(kind="every", every_ms=every_seconds * 1000)
        elif cron_expr is not None:
            if not cron_expr.strip():
                return "Error: cron_expr must not be empty"
            effective_tz = tz or self._default_timezone
            if err := self._validate_timezone(effective_tz):
                return err
            schedule = CronSchedule(kind="cron", expr=cron_expr, tz=effective_tz)
        elif at:
            from zoneinfo import ZoneInfo

            try:
                dt = datetime.fromisoformat(at)
            except ValueError:
                return f"Error: invalid ISO datetime format '{at}'. Expected format: YYYY-MM-DDTHH:MM:SS"
            if dt.tzinfo is None:
                if err := self._validate_timezone(self._default_timezone):
                    return err
                dt = dt.replace(tzinfo=ZoneInfo(self._default_timezone))
                # ZoneInfo exposes the offsets before and after a clock change via fold.
                before = dt.utcoffset()
                after = dt.replace(fold=1).utcoffset()
                if before != after:
                    if after > before:
                        return (
                            f"Error: local time '{at}' does not exist in {self._default_timezone}"
                        )
                    return (
                        f"Error: local time '{at}' occurs twice in {self._default_timezone}. "
                        "Specify a UTC offset to choose the intended time."
                    )
            at_ms = int(dt.timestamp() * 1000)
            if at_ms <= int(time.time() * 1000):
                return (
                    f"Error: one-time job time '{at}' is not in the future. "
                    "Retry with a future ISO datetime computed from the current time."
                )
            schedule = CronSchedule(kind="at", at_ms=at_ms)
            delete_after = True
        else:
            return "Error: either every_seconds, cron_expr, or at is required"

        job = self._cron.add_job(
            name=name or message[:30],
            schedule=schedule,
            message=message,
            deliver=deliver,
            channel=channel,
            to=chat_id,
            delete_after_run=delete_after,
            origin=turn_origin.get(),
        )
        return f"Created job '{job.name}' (id: {job.id})"

    def _format_timing(self, schedule: CronSchedule) -> str:
        """Format schedule as a human-readable timing string."""
        if schedule.kind == "cron":
            tz = f" ({schedule.tz})" if schedule.tz else ""
            return f"cron: {schedule.expr}{tz}"
        if schedule.kind == "every" and schedule.every_ms:
            ms = schedule.every_ms
            if ms % 3_600_000 == 0:
                return f"every {ms // 3_600_000}h"
            if ms % 60_000 == 0:
                return f"every {ms // 60_000}m"
            if ms % 1000 == 0:
                return f"every {ms // 1000}s"
            return f"every {ms}ms"
        if schedule.kind == "at" and schedule.at_ms:
            return f"at {self._format_timestamp(schedule.at_ms, self._display_timezone(schedule))}"
        return schedule.kind

    def _format_state(self, state: CronJobState, schedule: CronSchedule) -> list[str]:
        """Format job run state as display lines."""
        lines: list[str] = []
        display_tz = self._display_timezone(schedule)
        if state.last_run_at_ms:
            info = (
                f"  Last run: {self._format_timestamp(state.last_run_at_ms, display_tz)}"
                f" — {state.last_status or 'unknown'}"
            )
            if state.last_error:
                info += f" ({state.last_error})"
            lines.append(info)
        if state.next_run_at_ms:
            lines.append(f"  Next run: {self._format_timestamp(state.next_run_at_ms, display_tz)}")
        return lines

    @staticmethod
    def _system_job_purpose(job: CronJob) -> str:
        if job.name == "dream":
            return "Dream memory consolidation for long-term memory."
        return "System-managed internal job."

    def _list_jobs(self) -> str:
        jobs = self._cron.list_jobs()
        if not jobs:
            return "No scheduled jobs."
        lines = []
        for j in jobs:
            timing = self._format_timing(j.schedule)
            parts = [f"- {j.name} (id: {j.id}, {timing})"]
            if j.payload.kind == "system_event":
                parts.append(f"  Purpose: {self._system_job_purpose(j)}")
                parts.append("  Protected: visible for inspection, but cannot be removed.")
            parts.extend(self._format_state(j.state, j.schedule))
            lines.append("\n".join(parts))
        return "Scheduled jobs:\n" + "\n".join(lines)

    def _remove_job(self, job_id: str | None) -> str:
        if not job_id:
            return "Error: job_id is required for remove"
        result = self._cron.remove_job(job_id)
        if result == "removed":
            return f"Removed job {job_id}"
        if result == "protected":
            job = self._cron.get_job(job_id)
            if job and job.name == "dream":
                return (
                    "Cannot remove job `dream`.\n"
                    "This is a system-managed Dream memory consolidation job for long-term memory.\n"
                    "It remains visible so you can inspect it, but it cannot be removed."
                )
            return f"Cannot remove job `{job_id}`.\nThis is a protected system-managed cron job."
        return f"Job {job_id} not found"
