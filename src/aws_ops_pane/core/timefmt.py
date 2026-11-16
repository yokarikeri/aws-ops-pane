"""Time handling: UTC inside, configured time zone on display (docs/specs/06-i18n-timezone.md)."""

import re
from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aws_ops_pane.core.i18n import t

DEFAULT_DATETIME_FORMAT = "%Y-%m-%d %a %H:%M"
LOCAL = "local"

_WEEKDAY_DIRECTIVE = re.compile(r"(?<!%)((?:%%)*)%a")


class _State:
    name: str = "UTC"
    tz: tzinfo = UTC
    fmt: str = DEFAULT_DATETIME_FORMAT


def resolve_timezone(name: str) -> tzinfo:
    """Return the tzinfo for an IANA name or ``"local"``. Raises ValueError if unknown."""
    if name == LOCAL:
        local = datetime.now().astimezone().tzinfo
        return local if local is not None else UTC
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown time zone: {name!r}") from exc


def set_timezone(name: str) -> None:
    _State.tz = resolve_timezone(name)
    _State.name = name


def get_timezone() -> str:
    return _State.name


def check_datetime_format(fmt: str) -> None:
    """Raise ValueError if ``fmt`` is not a usable strftime format."""
    if not fmt:
        raise ValueError("datetime format must not be empty")
    datetime(2000, 1, 1, tzinfo=UTC).strftime(fmt)


def set_datetime_format(fmt: str) -> None:
    check_datetime_format(fmt)
    _State.fmt = fmt


def now_utc() -> datetime:
    return datetime.now(UTC)


def to_utc(dt: datetime) -> datetime:
    """Normalise to an aware UTC datetime. Naive values are taken to be UTC already."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def parse_aws_time(text: str) -> datetime:
    """Parse the ISO 8601 strings some APIs return instead of datetimes."""
    return to_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))


def fmt_dt(dt: datetime) -> str:
    """Format for display in the configured time zone; the weekday follows the UI language."""
    local = to_utc(dt).astimezone(_State.tz)
    weekday = t(f"weekday.{local.weekday()}").replace("%", "%%")
    fmt = _WEEKDAY_DIRECTIVE.sub(lambda match: match.group(1) + weekday, _State.fmt)
    return local.strftime(fmt)


def tz_label() -> str:
    """Short label of the display time zone, e.g. ``JST``."""
    return datetime.now(_State.tz).tzname() or _State.name


def to_git_date(dt: datetime) -> str:
    """ISO 8601 with the display zone's offset, for commit dates."""
    return to_utc(dt).astimezone(_State.tz).isoformat(timespec="seconds")
