"""Beijing wall-clock time and compatibility with legacy UTC timestamps."""

from datetime import datetime, timedelta, timezone, tzinfo


BEIJING_TZ = timezone(timedelta(hours=8))


def beijing_now() -> datetime:
    return datetime.now(BEIJING_TZ)


def beijing_now_iso(timespec: str = "seconds") -> str:
    return beijing_now().isoformat(timespec=timespec)


def parse_to_beijing(value: object, *, naive_tz: tzinfo = timezone.utc) -> datetime | None:
    """Convert a timestamp. Stored values default to UTC, while local inputs can supply their timezone."""
    try:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str) and value.strip():
            raw = value.strip()
            if raw.endswith(("Z", "z")):
                raw = raw[:-1] + "+00:00"
            parsed = datetime.fromisoformat(raw)
        else:
            return None
        if parsed.utcoffset() is None:
            parsed = parsed.replace(tzinfo=naive_tz)
        return parsed.astimezone(BEIJING_TZ)
    except (TypeError, ValueError, OverflowError):
        return None


def format_beijing_time(value: object, *, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    parsed = parse_to_beijing(value)
    if parsed is None:
        return value if isinstance(value, str) else ""
    return parsed.strftime(fmt)
