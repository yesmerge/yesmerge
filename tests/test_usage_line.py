"""The lines of the usage chart: the Claude line, which the recorded tokens shape between the readings,
and the line of a vendor without recorded tokens."""

from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.dashboard.usage_line import RecordedSpend, UsageLine, claude_line, percent_at, straight_line
from yesmerge.models.usage import Sample

HOUR = timedelta(hours=1)
WEEK_START = datetime(2026, 12, 9, 22, tzinfo=UTC)
RESET = WEEK_START + timedelta(weeks=1)


def reading(hours: float, percent: float, reset: datetime = RESET) -> Sample:
    return Sample(
        at=WEEK_START + hours * HOUR,
        seven_day_percent=percent,
        seven_day_resets_at=reset,
        window_started_at=WEEK_START,
        five_hour_percent=None,
        five_hour_resets_at=None,
        fable_percent=None,
    )


def spend(*prices: tuple[float, float]) -> RecordedSpend:
    return RecordedSpend((WEEK_START + hours * HOUR, dollars) for hours, dollars in prices)


def percents(line: UsageLine, *hours: float) -> list[float]:
    return [round(percent_at(line.points, WEEK_START + hour * HOUR), 2) for hour in hours]


def shape(line: UsageLine) -> list[tuple[float, float]]:
    return [((point.at - WEEK_START) / HOUR, round(point.percent, 2)) for point in line.points]


def test_a_night_without_tokens_stays_flat_and_the_rise_falls_on_the_hours_that_spent_them() -> None:
    """The case of 2026-12-13: no reading from midnight to 6:00, and a rise that the morning spent."""
    line = claude_line([reading(0, 12), reading(7, 14)], spend((0.5, 5), (6.5, 15)), WEEK_START + 7 * HOUR)
    assert percents(line, 0, 1, 3, 6, 6.6, 7) == [12, 12.5, 12.5, 12.5, 14, 14]


def test_a_rise_beyond_the_worth_of_the_tokens_runs_partly_straight() -> None:
    """The week spends $10 for each of its 10 points, $95 of them in the first hour. The last 6 points
    come with only $5, so the tokens explain half a point, and the other 5.5 points run straight."""
    line = claude_line([reading(0, 0), reading(1, 4), reading(5, 10)], spend((0, 95), (4, 5)), WEEK_START + 5 * HOUR)
    assert percents(line, 1, 2, 3, 4, 5) == [4, 5.38, 6.75, 8.12, 10]


def test_a_rise_without_tokens_runs_straight() -> None:
    line = claude_line([reading(0, 10), reading(4, 14)], spend(), WEEK_START + 4 * HOUR)
    assert percents(line, 0, 1, 2, 4) == [10, 11, 12, 14]


def test_a_fresh_rise_of_one_point_lies_halfway_and_repeated_readings_hold_the_line_half_a_point_above() -> None:
    """The first half point costs $10. The readings then repeat 1% while $30 more are spent."""
    samples = [reading(0, 0), reading(1, 1), reading(2, 1), reading(3, 1)]
    line = claude_line(samples, spend((0, 10), (1, 5), (2, 25)), WEEK_START + 3 * HOUR)
    assert percents(line, 1, 1.5, 2.5, 3) == [0.5, 0.75, 1.5, 1.5]


def test_a_repeated_reading_keeps_a_later_rise_out_of_its_hours() -> None:
    line = claude_line([reading(0, 0), reading(1, 0), reading(2, 10)], spend(), WEEK_START + 2 * HOUR)
    assert percents(line, 0, 1, 1.5, 2) == [0, 0, 5, 10]


def test_after_the_newest_reading_the_line_goes_on_by_the_tokens_and_stops_at_the_whole_week() -> None:
    samples = [reading(0, 88), reading(1, 98)]
    assert percents(claude_line(samples, spend((0, 10), (2, 1)), WEEK_START + 3 * HOUR), 1, 1.9, 3) == [98, 98, 99]
    assert percents(claude_line(samples, spend((0, 10), (2, 50)), WEEK_START + 3 * HOUR), 1, 1.9, 3) == [98, 98, 100]


def test_a_fall_of_the_readings_runs_between_the_two_readings_around_it() -> None:
    """The case of 2026-11-15, when the percentage fell from 91 to 50 between two readings."""
    samples = [reading(0, 89), reading(1, 91), reading(5, 91), reading(5.1, 50)]
    line = claude_line(samples, spend((0, 10), (3, 10)), WEEK_START + 5.1 * HOUR)
    assert percents(line, 1, 5, 5.1) == [91, 91, 50]


def test_the_tokens_inside_a_gap_do_not_time_a_fall() -> None:
    samples = [reading(0, 90), reading(1, 91), reading(2, 91), reading(5, 50)]
    line = claude_line(samples, spend((0, 10), (3, 10)), WEEK_START + 5 * HOUR)
    assert percents(line, 2, 3, 4.9, 5) == [91, 91, 91, 50]


def test_a_week_without_a_reading_has_no_line() -> None:
    assert claude_line([], spend((1, 5)), RESET) == UsageLine()
    assert straight_line([], RESET) == UsageLine()


def test_the_line_is_an_estimate_over_an_hour_without_a_reading_and_after_the_newest_reading() -> None:
    samples = [reading(0, 1), reading(1, 2), reading(4, 3), reading(4.5, 4)]
    for line in (
        claude_line(samples, spend((0, 5), (2, 5)), WEEK_START + 5 * HOUR),
        straight_line(samples, WEEK_START + 5 * HOUR),
    ):
        edges = [
            ((part.points[0].at - WEEK_START) / HOUR, (part.points[-1].at - WEEK_START) / HOUR, part.estimated)
            for part in line.stretches
        ]
        assert edges == [(0, 1, False), (1, 4, True), (4, 4.5, False), (4.5, 5, True)]


@pytest.mark.parametrize(
    ("samples", "expected"),
    [
        ([reading(1, 10), reading(1.5, 12), reading(5, 30)], [(1, 10), (1.5, 12), (5, 30), (10, 30)]),
        (
            [reading(1, 10, WEEK_START + 4 * HOUR), reading(6, 2)],
            [(1, 10), (4, 10), (4, 0), (6, 2), (10, 2)],
        ),
        ([reading(1, 10, WEEK_START)], [(1, 10), (1, 10), (1, 0), (10, 0)]),
    ],
    ids=["straight-between-readings", "zero-after-its-reset", "reset-before-the-reading"],
)
def test_the_line_of_another_vendor_runs_straight_and_drops_to_0_at_its_own_reset(
    samples: list[Sample], expected: list[tuple[float, float]]
) -> None:
    assert shape(straight_line(samples, WEEK_START + 10 * HOUR)) == expected
