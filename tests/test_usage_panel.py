"""The Usage tab: the chart of a week and of a day, with the launch limit, the lanes and the merges,
the projection, the week list and the view of a closed week. The project is `acme/widget` of
`usage_scene`."""

import html
import re
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import get_args

import pytest
from dashboard_pages import (
    browser_tooltips_of,
    choice_list_of,
    computed_line_of,
    dashboard_client,
    join_builds,
    limit_bars_read_at,
    with_limit_bars,
)
from fastapi.testclient import TestClient
from sample_rows import insert
from usage_scene import (
    CURRENT_HOUR,
    FIRST_DAY,
    FIRST_DAY_BEFORE,
    FULL_DAY,
    HOUR,
    LAST_DAY,
    LAST_DAY_BEFORE,
    NEWEST_SAMPLE_AT,
    NOW,
    ONE_DAY,
    RESET,
    WEEK,
    WEEK_START,
    at,
    local_midnight,
    text_of,
)

from yesmerge.config import load_machine_config
from yesmerge.dashboard import server
from yesmerge.dashboard.chart_panels import PANEL_GAP, fitted_ticks, percents_between
from yesmerge.dashboard.kept_view import KeptView
from yesmerge.dashboard.usage import UsageWeekView, current_week, usage_week_view
from yesmerge.dashboard.usage_chart import (
    CAUSE_MEANINGS,
    DAY_TICK_HOURS,
    LABELED_DAY,
    TICK_HOURS,
    ChartFrame,
    PickedWeek,
    Week,
    coordinate,
    group_lines,
    projection_of,
)
from yesmerge.dashboard.usage_line import ChartPoint, percent_at
from yesmerge.domain.display import local_clock, local_time
from yesmerge.models.usage import ItemTimes, LaunchCause, Sample
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.rows import utc_text
from yesmerge.store.work import every_item_times

#: The limit bars of every tab read the session list, the process table and the memory readings.
pytestmark = pytest.mark.usefixtures("fake_claude", "own_process_table", "machine")


@pytest.fixture
def widget(usage_widget: Path) -> Path:
    return usage_widget


@pytest.fixture
def client(usage_client: TestClient) -> TestClient:
    return usage_client


@pytest.fixture
def view(usage_widget: Path) -> UsageWeekView:
    return usage_week_view(load_machine_config(), 0)


@pytest.fixture
def closed_view(usage_widget: Path) -> UsageWeekView:
    return usage_week_view(load_machine_config(), -1)


def test_the_claude_line_rises_when_the_tokens_were_spent_and_lies_halfway_at_each_new_reading(
    view: UsageWeekView,
) -> None:
    """Each hour spends its tokens at half past, so the line is flat before, and at the next reading's
    level after. Each reading is one point above the reading before it, so the line lies half a point below it."""
    assert view.chart is not None
    points = view.chart.claude_line.points
    for hour in range(1, 30):
        assert percent_at(points, WEEK_START + hour * HOUR) == pytest.approx(hour + 0.5)
        assert percent_at(points, WEEK_START + (hour + 0.5) * HOUR) == pytest.approx(hour + 0.5, abs=0.02)
        assert percent_at(points, WEEK_START + (hour + 0.6) * HOUR) == pytest.approx(hour + 1.5, abs=0.02)
    assert (points[0].at, points[-1].at) == (WEEK_START, view.computed_at)
    assert [(stretch.points[0].at, stretch.estimated) for stretch in view.chart.claude_line.stretches] == [
        (WEEK_START, False),
        (NEWEST_SAMPLE_AT, True),
    ]


def test_the_launch_limit_is_the_lower_of_the_pace_line_and_the_ceiling_less_the_launch_margin(
    view: UsageWeekView,
) -> None:
    """The pace line is twice the even pace, and the ceiling 100 minus a reserve of 20 that shrinks to
    0 at the reset. The launch margin is 0.2."""
    assert view.chart is not None
    limit = {round((point.at - WEEK_START) / HOUR): point.percent for point in view.chart.launch_limit}
    assert len(limit) == 169
    assert limit[0] == 0
    assert limit[42] == pytest.approx(50 - 0.2)
    assert limit[84] == pytest.approx(90 - 0.2)
    assert limit[168] == pytest.approx(100 - 0.2)


def test_the_chart_marks_now_and_puts_the_merges_and_every_block_on_the_lanes_under_the_dates(
    view: UsageWeekView,
) -> None:
    chart = view.chart
    assert chart is not None
    assert chart.now == view.computed_at
    assert [(lane.cause, [(span.start, span.end) for span in lane.spans]) for lane in chart.lanes] == [
        ("memory", [(WEEK_START + 3 * HOUR, WEEK_START + 4 * HOUR)]),
        ("stale", [(WEEK_START, WEEK_START + HOUR)]),
        ("pace", [(WEEK_START + 25 * HOUR, view.computed_at)]),
    ]
    assert [(merge.at, merge.label) for merge in chart.merges] == [(WEEK_START + 21 * HOUR, "#11 tidy/T1")]
    assert chart.frame.lanes == 4


def test_the_days_cover_the_week_and_their_rises_add_up_to_the_weeks_rise(view: UsageWeekView) -> None:
    """The line starts at the first reading, 1, and ends halfway to the newest, 30.5, so the days rose 29.5 points."""
    assert view.chart is not None
    days = view.chart.days
    assert (days[0].start, days[-1].end) == (WEEK_START, RESET)
    assert all(day.end == after.start for day, after in zip(days, days[1:], strict=False))
    first = WEEK_START.astimezone()
    assert days[0].label == f"{first.day}/{first.month}"
    assert sum(day.rise or 0.0 for day in days) == pytest.approx(29.5)
    assert days[-1].rise is None


def test_the_chart_writes_a_falling_day_with_a_minus_sign_and_a_rising_day_with_a_plus_sign(widget: Path) -> None:
    """A newest sample that reads 0% makes the current day fall, and an earlier day still rises."""
    fallen = {"vendor": "claude", "at": utc_text(NEWEST_SAMPLE_AT + (NOW - NEWEST_SAMPLE_AT) / 2), "failed": 0}
    fallen |= {
        "seven_day_percent": 0.0,
        "seven_day_resets_at": utc_text(RESET),
        "window_started_at": utc_text(WEEK_START),
    }
    with open_database() as connection:
        insert(
            connection,
            "usage_samples",
            fallen | {"five_hour_percent": 0.0, "five_hour_resets_at": utc_text(NOW + HOUR)},
        )
    page = html.unescape(dashboard_client(server.create_app()).get("/usage").text)
    chart = usage_week_view(load_machine_config(), 0).chart
    assert chart is not None
    rises = [(day.label, day.rise) for day in chart.days if day.labeled and day.rise is not None]
    assert any(rise < 0 for _, rise in rises)
    assert any(rise > 0 for _, rise in rises)
    for label, rise in rises:
        change = "fell" if rise < 0 else "rose"
        hint = f"the week's percentage {change} {abs(rise):.1f} points on {label}"
        assert f'data-hint="{hint}">{rise:+.1f}%</text>' in page
    assert "+-" not in page


def test_each_day_ticks_every_three_local_hours_inside_its_part_of_the_week(view: UsageWeekView) -> None:
    assert view.chart is not None
    days = view.chart.days
    for day in days:
        assert all(day.start < tick < day.end for tick in day.ticks)
        assert all(tick.astimezone().minute == 0 and tick.astimezone().hour in TICK_HOURS for tick in day.ticks)
    assert all(len(day.ticks) == len(TICK_HOURS) for day in days[1:-1])


def test_the_readout_reads_the_weeks_line_and_projection_in_milliseconds(view: UsageWeekView) -> None:
    chart = view.chart
    assert chart is not None
    assert chart.projection is not None
    readout = chart.readout
    milliseconds = timedelta(milliseconds=1)
    assert (readout.left, readout.right) == (chart.frame.left, chart.frame.right)
    assert (readout.top, readout.bottom) == (chart.frame.top, chart.frame.bottom)
    assert readout.end - readout.start == WEEK / milliseconds
    claude = readout.lines[0]
    assert (claude.name, claude.low, claude.high) == ("Claude", 0, 100)
    assert [percent for _, percent in claude.points] == [round(point.percent, 2) for point in chart.claude_line.points]
    assert claude.points[-1][0] - readout.start == round((view.computed_at - WEEK_START) / milliseconds)
    assert [percent for _, percent in readout.readings] == [*(float(hour + 1) for hour in range(31)), 31.0]
    assert readout.readings[-1][0] - readout.start == round((NEWEST_SAMPLE_AT - WEEK_START) / milliseconds)
    assert [percent for _, percent in readout.projection] == [round(point.percent, 2) for point in chart.projection]


@pytest.mark.parametrize(
    ("hours", "expected"),
    [(-5, 1.0), (0, 1.0), (2.5, 3.5), (30, 31.0), (40, 31.0)],
    ids=["before", "first", "between", "last", "after"],
)
def test_the_percentage_at_a_moment_lies_on_the_line_between_the_points(hours: float, expected: float) -> None:
    points = [ChartPoint(at=WEEK_START + hour * HOUR, percent=hour + 1.0) for hour in range(31)]
    assert percent_at(points, WEEK_START + hours * HOUR) == pytest.approx(expected)


def test_a_week_without_a_point_has_no_percentage() -> None:
    with pytest.raises(ValueError, match="a week without a point has no percentage"):
        percent_at([], WEEK_START)


def test_the_usage_page_draws_the_chart_with_its_marks_and_its_legend(client: TestClient) -> None:
    page = client.get("/usage").text
    # The merges take the first lane under the dates. A diamond's path starts 6 above the middle of the lane.
    assert re.findall(r'class="axis lane-label"[^>]*>([^<]+)</text>', page) == ["merged", "memory", "stale", "pace"]
    assert re.search(rf'class="merge" d="M[\d.]+ {coordinate(ChartFrame().lane_middle_y(0) - 6)} ', page)
    assert 'class="mark' not in page
    for expected in [
        'class="lane lane-memory"',
        'class="lane lane-stale"',
        'class="limit"',
        'class="now"',
        f'class="even-pace" points="86.0,{24.0 + 360.0:.1f} 1088.0,24.0"',
        'class="tick"',
        "data-readout=",
        'class="hover chart-readout"',
        'src="/static/usage.js',
    ]:
        assert expected in page
    assert 'class="codex-line"' not in page
    assert "ChatGPT" not in page
    assert "gemini-line" not in page
    assert "Gemini" not in page
    # The hint bubble of `hint.js` shows the hint of a line or a mark, and no SVG title shows the browser's own tooltip.
    assert 'data-hint="the launch limit"' in page
    assert browser_tooltips_of(page) == []
    text = text_of(page)
    # The chart labels only a day that covers LABELED_DAY of the week, so a week that starts late in
    # a local day shows its first label on the next day.
    first = (WEEK_START + LABELED_DAY).astimezone()
    for expected in [
        f"{first.day}/{first.month}",
        "launch limit: the lower of the pace line and 100 minus the reserve, less the launch margin of 0.20%",
        "the even pace: 0% at the week's start to 100% at the reset",
        "merged: a diamond for each pull request that merged",
        *(
            f"{cause}: a bar for each time launches were blocked because {CAUSE_MEANINGS[cause]}"
            for cause in ("memory", "stale", "pace")
        ),
        "a tick every 3 hours",
    ]:
        assert expected in text
    assert "pace block" not in text
    assert re.search(r"now \d{1,2}:\d{2}", text)


def test_the_legend_has_a_meaning_for_every_cause() -> None:
    assert set(CAUSE_MEANINGS) == set(get_args(LaunchCause))


def codex(connection: Connection, minutes_ago: float, percent: float = 87.0) -> None:
    moment = utc_text(NOW - timedelta(minutes=minutes_ago))
    resets = utc_text(NOW + timedelta(days=2))
    sample = {"vendor": "codex", "at": moment, "failed": 0, "seven_day_percent": percent, "seven_day_resets_at": resets}
    sample |= {"window_started_at": utc_text(NOW - timedelta(days=5)), "five_hour_percent": 85.0}
    insert(connection, "usage_samples", sample | {"five_hour_resets_at": utc_text(NOW + timedelta(minutes=30))})


def test_the_chart_draws_the_codex_weeks_percentage_from_its_readings(widget: Path) -> None:
    with open_database() as connection:
        codex(connection, 20)
    page = dashboard_client(server.create_app()).get("/usage").text
    # One reading 20 minutes ago leaves only the stretch from it to now, without a newer reading.
    assert re.findall(r'class="codex-line[^"]*"', page) == ['class="codex-line estimated"']
    assert "the even pace, with the ChatGPT week's percentage, the projection" in page
    assert "the ChatGPT week's percentage, from each Codex reading" in text_of(page)


def gemini(connection: Connection, group: str, percent: float) -> None:
    """A Gemini sample of `group` 20 minutes ago, whose own week resets in two days."""
    moment, resets = utc_text(NOW - timedelta(minutes=20)), utc_text(NOW + timedelta(days=2))
    sample = {
        "vendor": "gemini",
        "at": moment,
        "failed": 0,
        "seven_day_percent": percent,
        "seven_day_resets_at": resets,
    }
    insert(
        connection,
        "usage_samples",
        sample | {"window_started_at": utc_text(NOW - timedelta(days=5)), "model_group": group},
    )


def test_the_chart_draws_a_line_for_each_gemini_group_that_yesmerge_spent(widget: Path) -> None:
    with open_database() as connection:
        gemini(connection, "Gemini Models", 2.0)
        gemini(connection, "Gemini 4 Argon", 100.0)
        gemini(connection, "Claude and GPT models", 0.0)
    page = html.unescape(dashboard_client(server.create_app()).get("/usage").text)
    hints = re.findall(r'class="gemini-line gemini-line-(\d) estimated" points="[^"]*" data-hint="([^"]*)"', page)
    assert hints == [
        (
            "1",
            "the Gemini week's percentage of the group Gemini 4 Argon, from the Antigravity readings, estimated without a reading",
        ),
        (
            "2",
            "the Gemini week's percentage of the group Gemini Models, from the Antigravity readings, estimated without a reading",
        ),
    ]
    assert "round 1 skips" not in page
    assert "the even pace, with the Gemini week's percentage of each group of models, the projection" in page
    text = text_of(page)
    assert "the Gemini week's percentage of Gemini 4 Argon, from each Antigravity reading" in text
    assert "the Gemini week's percentage of Gemini Models, from each Antigravity reading" in text
    assert "Claude and GPT models" not in page


def test_the_usage_tab_shows_first_the_moment_of_its_oldest_data(widget: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit bars were read 3 hours before the week's view, so the tab names the moment of the limit bars."""
    limits_at = datetime.now(UTC) - 3 * HOUR
    limit_bars_read_at(monkeypatch, limits_at)
    page = with_limit_bars(dashboard_client(server.create_app())).get("/usage").text
    assert computed_line_of(page) == f"computed {local_clock(limits_at, datetime.now(UTC))}"
    assert len(re.findall(r"computed \d", text_of(page))) == 1


@pytest.mark.parametrize("weeks_since_reset", [0, 1], ids=["reset-10-hours-ago", "reset-a-week-and-10-hours-ago"])
def test_the_current_week_moves_on_past_a_reset_that_no_sample_followed(weeks_since_reset: int) -> None:
    week = timedelta(days=7)
    old_reset = CURRENT_HOUR - 10 * HOUR - weeks_since_reset * week
    sample = {"vendor": "claude", "at": utc_text(old_reset - HOUR), "failed": 0, "seven_day_percent": 90.0}
    sample |= {"seven_day_resets_at": utc_text(old_reset), "window_started_at": utc_text(old_reset - week)}
    with open_database() as connection:
        insert(connection, "usage_samples", sample)
        current = current_week(connection, NOW)
    start = old_reset + weeks_since_reset * week
    assert (current.start, current.reset) == (start, start + week)


@pytest.mark.parametrize("jitter", [-0.6, 0.4], ids=["before-the-minute", "after-the-minute"])
def test_the_current_week_starts_and_resets_at_the_nearest_minute_of_the_newest_sample(jitter: float) -> None:
    moved = timedelta(seconds=jitter)
    sample = {"vendor": "claude", "at": utc_text(CURRENT_HOUR - HOUR), "failed": 0, "seven_day_percent": 30.0}
    sample |= {"seven_day_resets_at": utc_text(RESET + moved), "window_started_at": utc_text(WEEK_START + moved)}
    with open_database() as connection:
        insert(connection, "usage_samples", sample)
        current = current_week(connection, NOW)
    assert (current.start, current.reset) == (WEEK_START, RESET)


def a_sample(hours: float, percent: float) -> Sample:
    return Sample(
        at=WEEK_START + hours * HOUR,
        seven_day_percent=percent,
        seven_day_resets_at=RESET,
        window_started_at=WEEK_START,
        five_hour_percent=None,
        five_hour_resets_at=None,
        fable_percent=None,
    )


def group_reading(hours: float, percent: float, group: str) -> Sample:
    return a_sample(hours, percent).model_copy(update={"model_group": group})


@pytest.mark.parametrize(
    ("readings", "expected"),
    [
        ([], []),
        ([group_reading(1, 0, "Claude and GPT models"), group_reading(2, 0, "Claude and GPT models")], []),
        (
            [
                group_reading(1, 50, "Gemini Models"),
                group_reading(1, 0, "Gemini 4 Argon"),
                group_reading(2, 8, "Gemini 4 Argon"),
            ],
            [("Gemini 4 Argon", [(1, 0), (2, 8), (10, 8)]), ("Gemini Models", [(1, 50), (10, 50)])],
        ),
    ],
    ids=["none", "one-group-never-spent", "two-groups-each-on-its-own"],
)
def test_each_gemini_group_that_yesmerge_spent_gets_its_own_line(
    readings: list[Sample], expected: list[tuple[str, list[tuple[float, float]]]]
) -> None:
    lines = group_lines(readings, WEEK_START + 10 * HOUR)
    found = [
        (line.group, [((point.at - WEEK_START) / HOUR, point.percent) for point in line.line.points]) for line in lines
    ]
    assert found == expected


@pytest.mark.parametrize(
    ("line", "end"),
    [
        ([(150, 40), (156, 46), (158, 48)], (RESET, 58.0)),
        ([(140, 50), (152, 70), (158, 100 - 5)], (WEEK_START + 159.2 * HOUR, 100.0)),
        ([(158, 90)], None),
        ([(152, 105), (158, 105)], (RESET, 105.0)),
        ([(152, 70), (158, 40)], (WEEK_START + 166 * HOUR, 0.0)),
        ([(152, 20), (158, 14)], (RESET, 4.0)),
    ],
    ids=["reaches-the-reset", "stops-at-100", "one-point", "flat-above-100", "stops-at-0", "falls-to-the-reset"],
)
def test_the_projection_extends_the_last_6_hours_to_the_reset_and_stops_at_100_or_0(
    line: list[tuple[float, float]], end: tuple[datetime, float] | None
) -> None:
    points = [ChartPoint(at=WEEK_START + hours * HOUR, percent=percent) for hours, percent in line]
    projection = projection_of(points, Week(start=WEEK_START, reset=RESET))
    if end is None:
        assert projection is None
        return
    assert projection is not None
    assert projection[0] == points[-1]
    assert abs(projection[1].at - end[0]) < timedelta(seconds=1)
    assert projection[1].percent == pytest.approx(end[1])


def test_the_week_list_offers_the_current_week_and_the_earlier_week_with_samples(client: TestClient) -> None:
    """The Usage tab lists the weeks in its header."""
    usage = client.get("/usage", params={"week": -1}).text
    earlier_week = f"from {local_time(WEEK_START - WEEK)}"
    assert choice_list_of(usage, "Week") == ({"this week": "/usage", earlier_week: "/usage?week=-1"}, earlier_week)
    assert "week-switch" not in usage


def test_a_closed_week_reads_its_own_samples_and_rows(closed_view: UsageWeekView) -> None:
    assert closed_view.week == PickedWeek(start=WEEK_START - WEEK, reset=WEEK_START, offset=-1)
    assert closed_view.claude_sample is not None
    assert closed_view.claude_sample.seven_day_percent == 69
    assert closed_view.chart is not None
    assert [reading.percent for reading in closed_view.chart.readings] == [float(70 + hour) for hour in range(-30, 0)]
    assert closed_view.chart.claude_line.points[-1].at == WEEK_START
    assert closed_view.chart.projection is None
    assert closed_view.chart.now is None
    # The week holds a memory block, a stale block and no merge. The chart still draws the lane of the
    # merges, empty, above a lane for each block.
    assert [lane.cause for lane in closed_view.chart.lanes] == ["memory", "stale"]
    assert (closed_view.chart.merges, closed_view.chart.frame.lanes) == ((), 3)


def test_the_page_of_a_closed_week_names_its_week_and_draws_no_projection_and_no_now(client: TestClient) -> None:
    scope = f"the week from {local_time(WEEK_START - WEEK)} to the reset at {local_time(WEEK_START)}"
    usage = text_of(client.get("/usage", params={"week": -1}).text)
    assert scope in usage
    for absent in ["the pace of the last 6 hours", "now "]:
        assert absent not in usage


@pytest.mark.parametrize("week", [1, -2, -5], ids=["after-the-current-week", "without-a-sample", "past-the-kept-weeks"])
def test_a_week_the_list_does_not_offer_is_not_found(client: TestClient, week: int) -> None:
    assert client.get("/usage", params={"week": week}).status_code == 404
    assert client.get("/api/usage/passes", params={"week": week}).status_code == 404


@pytest.mark.parametrize("week", [0, -1], ids=["current-week", "closed-week"])
def test_the_poll_of_the_usage_tab_answers_the_count_that_the_page_shows_and_a_build_moves_the_count(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, week: int
) -> None:
    page, poll = "/usage", "/api/usage/passes"
    kept = client.get(poll, params={"week": week}).json()
    assert not kept["updating"]
    assert f'data-passes="{kept["passes"]}"' in client.get(page, params={"week": week}).text
    read_view = KeptView[UsageWeekView].view

    def read_view_and_finish_its_build(self: KeptView[UsageWeekView], max_age: float) -> tuple[int, UsageWeekView]:
        """Each read of a view at zero age starts a build. Finish that build before the next read, so a
        second read of the same view in one poll would start a second build every time."""
        answer = read_view(self, max_age)
        join_builds()
        return answer

    with monkeypatch.context() as zero_age:
        zero_age.setattr(server, "USAGE_SECONDS", 0.0)
        zero_age.setattr(KeptView, "view", read_view_and_finish_its_build)
        client.get(poll, params={"week": week})
    join_builds()
    built = client.get(poll, params={"week": week}).json()
    assert built["passes"] == kept["passes"] + 1
    assert f'data-passes="{built["passes"]}"' in client.get(page, params={"week": week}).text


@pytest.mark.parametrize(("page", "noun"), [("/board", "board"), ("/usage", "usage view")])
def test_each_polled_tab_holds_the_hidden_updating_banner_that_names_its_view(
    client: TestClient, page: str, noun: str
) -> None:
    html = client.get(page).text
    assert f'<div id="updating-banner" role="status" data-noun="{noun}" hidden>' in html
    assert '<script src="/static/poll.js' in html


def test_a_week_after_a_reset_without_a_sample_draws_no_chart_even_with_a_block_in_it() -> None:
    """Once the newest sample's week has reset, the tab shows the next week, which holds no sample
    yet. A launch block that opened in that week has no line to sit on."""
    reset = NOW - HOUR
    sample = {"vendor": "claude", "at": utc_text(reset - 2 * HOUR), "failed": 0, "seven_day_percent": 60.0}
    sample |= {"seven_day_resets_at": utc_text(reset), "window_started_at": utc_text(reset - WEEK)}
    block = {"cause": "stale", "reason": "stale: the week ended", "started_at": utc_text(reset + HOUR / 2)}
    with open_database() as connection:
        insert(connection, "usage_samples", sample | {"five_hour_percent": None, "five_hour_resets_at": None})
        insert(connection, "launch_blocks", block | {"ended_at": None})
    assert usage_week_view(load_machine_config(), 0).chart is None
    page = dashboard_client(server.create_app()).get("/usage")
    assert page.status_code == 200
    assert "No sample yet, so the panel has no week to chart." in text_of(page.text)
    # The step after the last day of the week before leads into this week, which has no day to chart.
    today = NOW.astimezone().date().isoformat()
    redirect = dashboard_client(server.create_app()).get("/usage", params={"day": today}, follow_redirects=False)
    assert redirect.headers["location"] == "/usage"


@pytest.mark.parametrize(
    ("day", "start", "end"),
    [
        (FIRST_DAY, WEEK_START, local_midnight(FIRST_DAY + ONE_DAY)),
        (FULL_DAY, local_midnight(FULL_DAY), local_midnight(FULL_DAY + ONE_DAY)),
        (LAST_DAY, local_midnight(LAST_DAY), RESET),
    ],
    ids=["first-day", "full-day", "day-of-the-reset"],
)
def test_the_chart_of_a_day_spans_the_days_part_of_the_week_with_a_tick_every_hour(  # noqa: PLR0913 -- pytest passes each parametrized value as its own argument
    view: UsageWeekView, day: date, start: datetime, end: datetime
) -> None:
    """The chart of a day keeps the week's lines, which reach past the day's edges, where the plot clips them."""
    assert view.chart is not None
    chart = view.chart.day_chart(day)
    assert chart is not None
    assert chart.shown_day is not None
    assert (chart.span.start, chart.span.end) == (start, end)
    assert chart.days == (chart.shown_day,)
    assert (chart.x(start), chart.x(end)) == (chart.frame.left, chart.frame.right)
    assert chart.claude_line == view.chart.claude_line
    ticks = [tick.astimezone() for tick in chart.shown_day.ticks]
    assert all(start < tick < end and tick.minute == 0 for tick in ticks)
    assert [tick.hour for tick in ticks] == [hour for hour in DAY_TICK_HOURS if start < local_hour(day, hour) < end]
    assert [label.text for label in chart.hour_labels] == [
        label.at.astimezone().strftime("%H:%M") for label in chart.hour_labels
    ]
    assert [label.at.astimezone().hour for label in chart.hour_labels] == [
        tick.hour for tick in ticks if tick.hour in TICK_HOURS
    ]
    milliseconds = timedelta(milliseconds=1)
    assert chart.readout.end - chart.readout.start == round((end - start) / milliseconds)


def test_the_chart_of_a_day_has_a_panel_per_vendor_over_one_axis_of_time(widget: Path) -> None:
    """Each panel keeps its vendor's lines of the week. Its range holds every percentage of the day. The page
    names each panel, and gives each line a dot for the readout."""
    with open_database() as connection:
        codex(connection, 20)
        gemini(connection, "Gemini Models", 2.0)
    today = NOW.astimezone().date()
    week_chart = usage_week_view(load_machine_config(), 0).chart
    assert week_chart is not None
    chart = week_chart.day_chart(today)
    assert chart is not None
    assert [panel.title for panel in chart.panels] == ["Claude", "Codex", "Gemini"]
    for above, below in pairwise(chart.panels):
        assert below.top == above.bottom + PANEL_GAP
    assert (chart.frame.top, chart.frame.bottom) == (chart.panels[0].top, chart.panels[-1].bottom)
    for panel in chart.panels:
        (line,) = panel.lines
        shown = percents_between(line.line.points, chart.span.start, chart.span.end)
        assert panel.low <= min(shown) <= max(shown) <= panel.high
        assert panel.paced is (panel.title == "Claude")
    page = dashboard_client(server.create_app()).get("/usage", params={"day": today.isoformat()}).text
    assert re.findall(r'class="axis panel-title"[^>]*>([^<]+)</text>', page) == ["Claude", "Codex", "Gemini"]
    notes = re.findall(r'class="axis panel-note"[^>]*>([^<]+)</text>', page)
    assert notes == (["; ".join(chart.panels[0].notes)] if chart.panels[0].notes else [])
    assert page.count('class="hover hover-dot"') == len(chart.readout.lines) == len(chart.panels)


def test_the_claude_panel_of_a_day_notes_the_launch_limit_of_that_day_above_its_range(view: UsageWeekView) -> None:
    """The fixture's Claude line ends near 31%, and the limit of the test rises from 50% to 90% over the week."""
    assert view.chart is not None
    limit = (ChartPoint(at=WEEK_START, percent=50.0), ChartPoint(at=RESET, percent=90.0))
    chart = view.chart.model_copy(update={"launch_limit": limit}).day_chart(FULL_DAY)
    assert chart is not None
    lowest, highest = percent_at(limit, chart.span.start), percent_at(limit, chart.span.end)
    assert chart.panels[0].notes[0] == f"launch limit {lowest:.0f}% to {highest:.0f}%, above this range"


def test_a_day_after_the_line_has_only_the_claude_panel_and_fits_the_projection(view: UsageWeekView) -> None:
    """The projection of the fixture reaches 100 before the last day, whose panel then shows the whole range."""
    assert view.chart is not None
    assert view.chart.projection is not None
    chart = view.chart.day_chart(LAST_DAY)
    assert chart is not None
    (panel,) = chart.panels
    assert panel.title == "Claude"
    projected = percents_between(view.chart.projection, chart.span.start, chart.span.end)
    assert panel.ticks == fitted_ticks(projected or [0, 100])


def local_hour(day: date, hour: int) -> datetime:
    return datetime.combine(day, datetime.min.time().replace(hour=hour)).astimezone()


def test_the_week_chart_shows_no_single_day_and_a_day_outside_the_week_has_no_chart(view: UsageWeekView) -> None:
    assert view.chart is not None
    assert view.chart.shown_day is None
    assert view.chart.hour_labels == ()
    assert view.chart.day_chart(FIRST_DAY - ONE_DAY) is None


def step_links(page: str) -> dict[str, str]:
    """The words and the address of each link of the day steps."""
    steps = re.search(r'<nav class="day-steps"[^>]*>(.*?)</nav>', page, re.DOTALL)
    assert steps is not None
    links = re.findall(r'<a href="([^"]*)"[^>]*>([^<]*)</a>', steps[1])
    return {html.unescape(words): html.unescape(url) for url, words in links}


def test_the_week_links_each_labeled_date_to_the_chart_of_its_day(client: TestClient) -> None:
    """The week before ends at the current week's start, so its last day is labeled only when that start lies
    at least `LABELED_DAY` after the local midnight. The test runs at any hour, so it expects the last labeled day."""
    page = client.get("/usage", params={"week": -1}).text
    links = [html.unescape(link) for link in re.findall(r'<a class="day-link" href="([^"]*)"', page)]
    last_labeled = (
        LAST_DAY_BEFORE if WEEK_START - local_midnight(LAST_DAY_BEFORE) >= LABELED_DAY else LAST_DAY_BEFORE - ONE_DAY
    )
    assert links[-1] == f"/usage?week=-1&day={last_labeled}"
    assert all(link.startswith("/usage?week=-1&day=") for link in links)
    assert "day-steps" not in page
    assert "click a date to see that day" in text_of(page)


def test_the_page_of_a_day_shows_the_steps_the_hour_labels_and_both_scopes(client: TestClient) -> None:
    """The full day of the week before lies before today, so a label that named the date beside the hour
    would fail the check of the labels."""
    day = FIRST_DAY_BEFORE + ONE_DAY
    page = client.get("/usage", params={"week": -1, "day": day.isoformat()}).text
    assert step_links(page) == {
        "‹ the day before": f"/usage?week=-1&day={FIRST_DAY_BEFORE}",
        "the day after ›": f"/usage?week=-1&day={day + ONE_DAY}",
        "the whole week": "/usage?week=-1",
    }
    assert 'data-key="ArrowLeft"' in page
    assert 'data-key="ArrowRight"' in page
    assert re.findall(r'class="axis hour"[^>]*>([^<]+)</text>', page) == [f"{hour:02d}:00" for hour in TICK_HOURS]
    assert 'class="day-link"' not in page
    assert 'clip-path="url(#usage-plot-span)"' in page
    text = text_of(page)
    shown = f"{local_time(local_midnight(day))} to {local_time(local_midnight(day + ONE_DAY))}"
    assert f"the chart shows {day.day}/{day.month}; the parts under the chart show {shown}" in text
    assert "a tick every hour and an hour label every 3 hours" in text
    # The plot draws the line of the reset only on the day of the reset, and the legend names it only there.
    assert "the solid line marks the reset" not in text
    reset_day = text_of(client.get("/usage", params={"week": -1, "day": LAST_DAY_BEFORE.isoformat()}).text)
    assert f"the solid line marks the reset, {local_time(WEEK_START)}" in reset_day
    assert 'class="period-chip"' not in page


@pytest.mark.parametrize(
    ("week", "day", "expected"),
    [
        (
            0,
            FIRST_DAY,
            {"‹ the day before": f"/usage?week=-1&day={LAST_DAY_BEFORE}", "the day after ›": f"/usage?day={FULL_DAY}"},
        ),
        (
            -1,
            LAST_DAY_BEFORE,
            {
                "‹ the day before": f"/usage?week=-1&day={LAST_DAY_BEFORE - ONE_DAY}",
                "the day after ›": f"/usage?day={FIRST_DAY}",
            },
        ),
        (0, LAST_DAY, {"‹ the day before": f"/usage?day={LAST_DAY - ONE_DAY}"}),
        (-1, FIRST_DAY_BEFORE, {"the day after ›": f"/usage?week=-1&day={FIRST_DAY_BEFORE + ONE_DAY}"}),
    ],
    ids=[
        "back-into-the-week-before",
        "on-into-the-current-week",
        "no-week-after-the-current",
        "no-offered-week-before",
    ],
)
def test_a_step_past_the_edge_of_the_week_goes_to_the_week_beside_it_when_the_list_offers_it(  # noqa: PLR0913 -- pytest passes each parametrized value as its own argument
    client: TestClient, week: int, day: date, expected: dict[str, str]
) -> None:
    page = client.get("/usage", params={"week": week, "day": day.isoformat()}).text
    steps = step_links(page)
    assert steps.pop("the whole week") == ("/usage" if week == 0 else f"/usage?week={week}")
    assert steps == expected


@pytest.mark.parametrize(
    ("day", "status"),
    [((FIRST_DAY - ONE_DAY).isoformat(), 404), ("not-a-day", 422)],
    ids=["outside-the-week", "not-a-date"],
)
def test_a_day_outside_the_week_is_not_found_and_a_value_that_is_no_date_is_refused(
    client: TestClient, day: str, status: int
) -> None:
    assert client.get("/usage", params={"day": day}).status_code == status


def test_a_work_item_that_the_runner_adds_after_the_read_of_the_work_items_leaves_the_merges_as_they_were(
    widget: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner adds a merged work item after the chart read the work items and before it read their
    times. The chart leaves the new item out until its next build."""
    read_times = every_item_times

    def times_after_a_new_item(connection: Connection) -> list[ItemTimes]:
        insert(
            connection,
            "work_items",
            {"id": 3, "project_id": 1, "branch": "backlog/7", "pr_number": 12, "started_at": at(28)},
        )
        merge = {"work_item_id": 3, "evaluated_head": "h3", "stage": 4, "merge_sha": "m3", "merged_at": at(29)}
        insert(connection, "deliveries", merge)
        return read_times(connection)

    monkeypatch.setattr("yesmerge.dashboard.usage.every_item_times", times_after_a_new_item)
    chart = usage_week_view(load_machine_config(), 0).chart
    assert chart is not None
    assert [mark.label for mark in chart.merges] == ["#11 tidy/T1"]
