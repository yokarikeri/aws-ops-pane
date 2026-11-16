from datetime import UTC, datetime, timedelta, timezone

import pytest

from aws_ops_pane.core import timefmt

MONDAY = datetime(2026, 11, 16, 2, 15, 4, tzinfo=UTC)


def test_default_format_in_utc() -> None:  # I18N-11
    assert timefmt.fmt_dt(MONDAY) == "2026-11-16 Mon 02:15"


def test_display_time_zone() -> None:  # I18N-08
    timefmt.set_timezone("Asia/Tokyo")
    assert timefmt.fmt_dt(MONDAY) == "2026-11-16 Mon 11:15"
    assert timefmt.tz_label() == "JST"


def test_weekday_follows_the_local_date() -> None:  # I18N-11
    timefmt.set_timezone("Asia/Tokyo")
    late_sunday_utc = datetime(2026, 11, 15, 20, 0, tzinfo=UTC)
    assert timefmt.fmt_dt(late_sunday_utc) == "2026-11-16 Mon 05:00"


def test_custom_format_and_escaped_percent() -> None:  # I18N-11
    timefmt.set_datetime_format("%Y/%m/%d %H:%M:%S %Z %%a")
    assert timefmt.fmt_dt(MONDAY) == "2026/11/16 02:15:04 UTC %a"


def test_daylight_saving_time() -> None:  # I18N-08
    timefmt.set_timezone("America/New_York")
    timefmt.set_datetime_format("%H:%M %Z")
    assert timefmt.fmt_dt(datetime(2026, 7, 1, 12, 0, tzinfo=UTC)) == "08:00 EDT"
    assert timefmt.fmt_dt(datetime(2026, 12, 1, 12, 0, tzinfo=UTC)) == "07:00 EST"


def test_to_utc_normalises() -> None:  # I18N-07
    jst = timezone(timedelta(hours=9))
    assert timefmt.to_utc(datetime(2026, 11, 16, 11, 15, tzinfo=jst)) == MONDAY.replace(second=0)
    assert timefmt.to_utc(datetime(2026, 11, 16, 2, 15)).tzinfo is UTC


def test_parse_aws_time() -> None:  # I18N-07
    assert timefmt.parse_aws_time("2026-11-16T02:15:04.000Z") == MONDAY


def test_unknown_time_zone_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown time zone"):
        timefmt.set_timezone("Mars/Olympus")
    assert timefmt.get_timezone() == "UTC"


def test_local_time_zone_resolves() -> None:  # I18N-08
    timefmt.set_timezone("local")
    assert timefmt.fmt_dt(MONDAY)


def test_git_date_has_offset() -> None:
    timefmt.set_timezone("Asia/Tokyo")
    assert timefmt.to_git_date(MONDAY) == "2026-11-16T11:15:04+09:00"
