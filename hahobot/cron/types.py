"""Cron types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from hahobot.session.origin import TurnOrigin


def _get_camel_snake(
    data: dict[str, Any],
    camel: str,
    snake: str,
    default: Any = None,
) -> Any:
    """Read the persisted camelCase form with a snake_case compatibility fallback."""
    if camel in data:
        return data[camel]
    return data.get(snake, default)


def _store_int(value: Any, default: int | None = 0) -> int | None:
    """Coerce JSON numerics while treating null/blank like a missing value."""
    if value is None or value == "":
        return default
    return int(value)


def _store_bool(value: Any) -> bool:
    """Read booleans from JSON and older stores with string or integer flags."""
    if value is None or value == "":
        return False
    if isinstance(value, str):
        value = value.strip().lower()
        if value in ("true", "1"):
            return True
        if value in ("false", "0"):
            return False
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError(f"invalid cron boolean: {value!r}")


@dataclass
class CronSchedule:
    """Schedule definition for a cron job."""

    kind: Literal["at", "every", "cron"]
    # For "at": timestamp in ms
    at_ms: int | None = None
    # For "every": interval in ms
    every_ms: int | None = None
    # For "cron": cron expression (e.g. "0 9 * * *")
    expr: str | None = None
    # Timezone for cron expressions
    tz: str | None = None

    @classmethod
    def from_store_dict(cls, data: dict[str, Any]) -> CronSchedule:
        return cls(
            kind=data["kind"],
            at_ms=_store_int(_get_camel_snake(data, "atMs", "at_ms"), None),
            every_ms=_store_int(_get_camel_snake(data, "everyMs", "every_ms"), None),
            expr=data.get("expr"),
            tz=data.get("tz"),
        )


@dataclass
class CronPayload:
    """What to do when the job runs."""

    kind: Literal["system_event", "agent_turn"] = "agent_turn"
    message: str = ""
    # Deliver response to channel
    deliver: bool = False
    channel: str | None = None  # e.g. "whatsapp"
    to: str | None = None  # e.g. phone number

    origin: TurnOrigin | None = None

    def __post_init__(self) -> None:
        if self.origin is not None and (self.channel, self.to) != (
            self.origin.channel,
            self.origin.chat_id,
        ):
            raise ValueError("Cron delivery target differs from the originating conversation")

    @classmethod
    def from_store_dict(cls, data: dict[str, Any]) -> CronPayload:
        origin = None
        if data.get("origin") is not None:
            from hahobot.session.origin import TurnOrigin

            origin = TurnOrigin.from_dict(data["origin"])
        return cls(
            kind=data.get("kind", "agent_turn"),
            message=data.get("message", ""),
            deliver=_store_bool(data.get("deliver", False)),
            channel=data.get("channel"),
            to=data.get("to"),
            origin=origin,
        )


@dataclass
class CronRunRecord:
    """A single execution record for a cron job."""

    run_at_ms: int
    status: Literal["ok", "error", "skipped"]
    duration_ms: int = 0
    error: str | None = None

    @classmethod
    def from_store_dict(cls, data: dict[str, Any]) -> CronRunRecord:
        return cls(
            run_at_ms=_store_int(_get_camel_snake(data, "runAtMs", "run_at_ms", 0)),
            status=data["status"],
            duration_ms=_store_int(_get_camel_snake(data, "durationMs", "duration_ms", 0)),
            error=data.get("error"),
        )


@dataclass
class CronJobState:
    """Runtime state of a job."""

    next_run_at_ms: int | None = None
    last_run_at_ms: int | None = None
    last_status: Literal["ok", "error", "skipped"] | None = None
    last_error: str | None = None
    run_history: list[CronRunRecord] = field(default_factory=list)
    running_token: str | None = None
    running_at_ms: int | None = None
    schedule_revision: int = 0

    @classmethod
    def from_store_dict(cls, data: dict[str, Any]) -> CronJobState:
        history = _get_camel_snake(data, "runHistory", "run_history", []) or []
        run_history: list[CronRunRecord] = []
        if isinstance(history, list):
            for record in history:
                if isinstance(record, CronRunRecord):
                    run_history.append(record)
                elif isinstance(record, dict):
                    try:
                        run_history.append(CronRunRecord.from_store_dict(record))
                    except (KeyError, TypeError, ValueError):
                        continue
        return cls(
            next_run_at_ms=_store_int(
                _get_camel_snake(data, "nextRunAtMs", "next_run_at_ms"), None
            ),
            last_run_at_ms=_store_int(
                _get_camel_snake(data, "lastRunAtMs", "last_run_at_ms"), None
            ),
            last_status=_get_camel_snake(data, "lastStatus", "last_status"),
            last_error=_get_camel_snake(data, "lastError", "last_error"),
            run_history=run_history,
            running_token=_get_camel_snake(data, "runningToken", "running_token"),
            running_at_ms=_store_int(_get_camel_snake(data, "runningAtMs", "running_at_ms"), None),
            schedule_revision=_store_int(
                _get_camel_snake(data, "scheduleRevision", "schedule_revision")
            )
            or 0,
        )


@dataclass
class CronJob:
    """A scheduled job."""

    id: str
    name: str
    enabled: bool = True
    schedule: CronSchedule = field(default_factory=lambda: CronSchedule(kind="every"))
    payload: CronPayload = field(default_factory=CronPayload)
    state: CronJobState = field(default_factory=CronJobState)
    created_at_ms: int = 0
    updated_at_ms: int = 0
    delete_after_run: bool = False

    @classmethod
    def from_dict(cls, kwargs: dict):
        state_kwargs = dict(kwargs.get("state", {}))
        state_kwargs["run_history"] = [
            record if isinstance(record, CronRunRecord) else CronRunRecord(**record)
            for record in state_kwargs.get("run_history", [])
        ]
        kwargs["schedule"] = CronSchedule(**kwargs.get("schedule", {"kind": "every"}))
        kwargs["payload"] = CronPayload.from_store_dict(kwargs.get("payload", {}))
        kwargs["state"] = CronJobState(**state_kwargs)
        return cls(**kwargs)

    @classmethod
    def from_store_dict(cls, data: dict[str, Any]) -> CronJob:
        """Load a job from jobs.json with camelCase and snake_case compatibility."""
        return cls(
            id=data["id"],
            name=data["name"],
            enabled=_store_bool(data.get("enabled", True)),
            schedule=CronSchedule.from_store_dict(data["schedule"]),
            payload=CronPayload.from_store_dict(data.get("payload") or {}),
            state=CronJobState.from_store_dict(data.get("state") or {}),
            created_at_ms=_store_int(_get_camel_snake(data, "createdAtMs", "created_at_ms", 0)),
            updated_at_ms=_store_int(_get_camel_snake(data, "updatedAtMs", "updated_at_ms", 0)),
            delete_after_run=_store_bool(
                _get_camel_snake(data, "deleteAfterRun", "delete_after_run", False)
            ),
        )


@dataclass
class CronStore:
    """Persistent store for cron jobs."""

    version: int = 1
    jobs: list[CronJob] = field(default_factory=list)
