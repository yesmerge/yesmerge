import time
from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.domain.display import local_clock, local_clock_seconds, local_time, span_text, took_text


def test_a_utc_time_prints_in_the_local_zone(jerusalem_time: None) -> None:
    assert local_time(datetime(2026, 9, 24, 12, 0, tzinfo=UTC)) == "2026-09-24 15:00"


def test_a_time_without_a_zone_is_refused() -> None:
    with pytest.raises(ValueError, match="carries no time zone"):
        local_time(datetime(2026, 9, 24, 12, 0))  # noqa: DTZ001 -- the refusal under test


@pytest.mark.parametrize(
    ("now", "text"),
    [
        (datetime(2026, 9, 24, 20, 0, tzinfo=UTC), "15:00"),
        (datetime(2026, 9, 24, 21, 30, tzinfo=UTC), "2026-09-24 15:00"),
    ],
)
def test_the_clock_prints_the_date_only_on_another_local_day(jerusalem_time: None, now: datetime, text: str) -> None:
    """21:30 UTC is already the next day in Jerusalem, three hours ahead."""
    assert local_clock(datetime(2026, 9, 24, 12, 0, tzinfo=UTC), now) == text


@pytest.mark.parametrize(("now", "text"), [(13.24, "took 3.2 s"), (10.0, "took 0.0 s"), (75.06, "took 65.1 s")])
def test_took_text_prints_the_seconds_since_the_start_to_a_tenth(
    monkeypatch: pytest.MonkeyPatch, now: float, text: str
) -> None:
    monkeypatch.setattr(time, "monotonic", lambda: now)
    assert took_text(10.0) == text


@pytest.mark.parametrize(
    ("span", "parts", "text"),
    [
        (timedelta(days=15, hours=7), 1, "15 d"),
        (timedelta(hours=7, minutes=59), 1, "7 h"),
        (timedelta(minutes=12, seconds=59), 1, "12 min"),
        (timedelta(days=4, hours=3, minutes=5), 2, "4 d 3 h"),
        (timedelta(hours=3), 2, "3 h 0 min"),
        (timedelta(minutes=34), 2, "34 min"),
        (timedelta(seconds=30), 1, "0 min"),
        (timedelta(minutes=-5), 2, "0 min"),
    ],
)
def test_a_span_prints_its_largest_units_from_the_first_unit_that_is_not_zero(
    span: timedelta, parts: int, text: str
) -> None:
    assert span_text(span, parts) == text


def test_the_clock_with_seconds_prints_in_the_local_zone(jerusalem_time: None) -> None:
    assert local_clock_seconds(datetime(2026, 9, 24, 12, 0, 7, tzinfo=UTC)) == "15:00:07"
