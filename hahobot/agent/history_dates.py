"""UTC date handling shared by JSONL archives and their derived SQLite index."""

from datetime import UTC, date, datetime, time


def parse_datetime(raw: str | None, *, end_of_day: bool = False) -> datetime | None:
    """Parse YYYY-MM-DD or ISO-ish strings into UTC datetimes."""
    if not isinstance(raw, str):
        return None

    text = raw.strip()
    if not text:
        return None

    if end_of_day:
        try:
            return datetime.combine(date.fromisoformat(text), time.max, tzinfo=UTC)
        except ValueError:
            pass

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        # Older archives also accept omitted zero padding in dates and minutes.
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d %H:%M")
        except ValueError:
            try:
                day = datetime.strptime(text, "%Y-%m-%d").date()
            except ValueError:
                return None
            return datetime.combine(day, time.max if end_of_day else time.min, tzinfo=UTC)

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    try:
        return parsed.astimezone(UTC)
    except OverflowError:
        return None


def entry_datetime(raw: str | None) -> datetime:
    return parse_datetime(raw, end_of_day=False) or datetime.min.replace(tzinfo=UTC)


class InvalidHistoryDateError(ValueError):
    """A supplied history search bound cannot be applied."""


def parse_search_bounds(
    since: str | None, until: str | None
) -> tuple[datetime | None, datetime | None]:
    start = parse_datetime(since)
    end = parse_datetime(until, end_of_day=True)
    for field, raw, bound in (("since", since, start), ("until", until, end)):
        if raw is not None and bound is None:
            raise InvalidHistoryDateError(f"{field} must be a valid calendar date or ISO datetime.")
    if start is not None and end is not None and start > end:
        raise InvalidHistoryDateError("since must be earlier than or equal to until.")
    return start, end
