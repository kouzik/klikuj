from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import APP_TIMEZONE

TZ = ZoneInfo(APP_TIMEZONE)

WEEKDAYS = ["pondělí", "úterý", "středa", "čtvrtek", "pátek", "sobota", "neděle"]
WEEKDAYS_SHORT = ["po", "út", "st", "čt", "pá", "so", "ne"]


def now_local() -> datetime:
    return datetime.now(TZ)


def today() -> date:
    return now_local().date()


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_iso(s: str) -> datetime:
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TZ)


def fmt_date(d: date) -> str:
    return f"{d.day}.\u00a0{d.month}."  # non-breaking space so the date doesn't wrap


def day_label(d: date, ref: date) -> str:
    offset = (ref - d).days
    if offset == 0:
        return "dnes"
    if offset == 1:
        return "včera"
    if offset == 2:
        return "předevčírem"
    return f"{WEEKDAYS_SHORT[d.weekday()]} {fmt_date(d)}"


def rel_time(dt: datetime, ref: datetime | None = None) -> str:
    ref = ref or now_local()
    diff = ref - dt
    secs = diff.total_seconds()
    if secs < 60:
        return "právě teď"
    if secs < 3600:
        return f"před {int(secs // 60)} min"
    if dt.date() == ref.date():
        return f"dnes {dt:%H:%M}"
    if dt.date() == ref.date() - timedelta(days=1):
        return f"včera {dt:%H:%M}"
    return f"{fmt_date(dt.date())} {dt:%H:%M}"
