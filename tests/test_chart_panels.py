"""The panels of the Usage tab's chart: the part of a line that a day shows, the range of a panel, and the
note of a line outside that range."""

from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.dashboard.chart_panels import ChartPanel, fitted_ticks, percents_between, range_note
from yesmerge.dashboard.usage_line import ChartPoint

START = datetime(2026, 12, 10, tzinfo=UTC)
HOUR = timedelta(hours=1)
LINE = [ChartPoint(at=START + hour * HOUR, percent=percent) for hour, percent in ((2, 10), (4, 20), (6, 0))]


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [(3, 5, [10, 15, 20]), (0, 3, [10, 15]), (5, 9, [0, 10]), (0, 2, []), (6, 9, [])],
    ids=["inside", "before-the-line", "after-the-line", "ends-at-its-start", "starts-at-its-end"],
)
def test_the_percentages_of_a_span_hold_the_lines_points_and_its_ends(
    start: int, end: int, expected: list[float]
) -> None:
    assert sorted(set(percents_between(LINE, START + start * HOUR, START + end * HOUR))) == pytest.approx(expected)


@pytest.mark.parametrize(("start", "end", "expected"), [(0, 4, 90), (4, 8, 0)], ids=["the-day-before", "the-day-after"])
def test_a_reset_at_midnight_stretches_the_range_of_neither_day(start: int, end: int, expected: float) -> None:
    line = [ChartPoint(at=START + hour * HOUR, percent=percent) for hour, percent in ((0, 90), (4, 90), (4, 0), (8, 0))]
    assert set(percents_between(line, START + start * HOUR, START + end * HOUR)) == {expected}


def test_a_line_without_a_point_has_no_percentages() -> None:
    assert percents_between([], START, START + HOUR) == []


@pytest.mark.parametrize(
    ("percents", "expected"),
    [
        ([12.1, 16.6], (12, 13, 14, 15, 16, 17)),
        ([12.0], (12, 13, 14, 15, 16, 17)),
        ([6, 12], (6, 8, 10, 12)),
        ([0, 45], (0, 10, 20, 30, 40, 50)),
        ([0, 100], (0, 20, 40, 60, 80, 100)),
        ([99.5, 100], (95, 96, 97, 98, 99, 100)),
        ([103, 105], (100, 101, 102, 103, 104, 105)),
        ([0, 105], (0, 50, 100, 150)),
    ],
    ids=[
        "five-points",
        "flat",
        "even-steps",
        "a-reset",
        "the-whole-week",
        "at-the-top",
        "over-100",
        "a-reset-from-over-100",
    ],
)
def test_a_panel_fits_its_percentages_with_whole_grid_lines(percents: list[float], expected: tuple[int, ...]) -> None:
    assert fitted_ticks(percents) == expected


@pytest.mark.parametrize(
    ("percents", "expected"),
    [
        ([86, 91], "launch limit 86% to 91%, above this range"),
        ([3, 8], "launch limit 3% to 8%, below this range"),
        ([8, 13], None),
    ],
    ids=["above", "below", "partly-inside"],
)
def test_a_note_says_where_a_line_outside_the_range_lies(percents: list[float], expected: str | None) -> None:
    assert range_note("launch limit", percents, (12, 13, 14, 15, 16, 17)) == expected


def test_the_edges_of_a_panel_are_its_lowest_and_highest_grid_lines() -> None:
    panel = ChartPanel(top=20, height=100, ticks=(10, 15, 20), lines=())
    assert (panel.y(20), panel.y(15), panel.y(10)) == (20, 70, 120)
