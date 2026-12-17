"""The chart of the Usage tab: the week's percentage over time, the projection to the reset, the
launch limit, the even pace from 0 at the week's start to 100 at the reset, the ChatGPT week's
percentage, the week's percentage of each group of models of the Gemini subscription, the local days
with their rise, the line of now, the merges and the launch blocks as lanes under the dates, and a
tick mark every `TICK_SPACING` hours of each day. The chart shows the whole week, or one day
of the week with a tick mark every hour and one panel per vendor. The chart also places each figure in the units of its SVG
`viewBox`, and gives the readout under the pointer what the readout reads."""

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import get_args

from pydantic import AwareDatetime

from yesmerge.config import UsageSettings
from yesmerge.dashboard.chart_panels import (
    DAY_PANEL_HEIGHTS,
    PACED_VENDOR,
    PANEL_GAP,
    WEEK_TICKS,
    ChartPanel,
    VendorLine,
    fitted_ticks,
    percents_between,
    range_note,
)
from yesmerge.dashboard.usage_line import (
    WHOLE_WEEK,
    ChartPoint,
    RecordedSpend,
    UsageLine,
    claude_line,
    percent_at,
    straight_line,
)
from yesmerge.domain.display import local_clock
from yesmerge.domain.pacing import HOURS_IN_A_WEEK, LAUNCH_MARGIN, launch_limit
from yesmerge.domain.pricing import HOUR
from yesmerge.domain.runner import RELAUNCHES_PER_DAY
from yesmerge.models import FrozenModel
from yesmerge.models.usage import LaunchBlock, LaunchCause, Sample

#: A week with no spend, in week-percent.
EMPTY_WEEK = 0.0
WEEK_LENGTH = HOURS_IN_A_WEEK * HOUR
#: The projection extends the increase of the Claude line over this span, which ends where the line ends.
PROJECTION_SPAN = timedelta(hours=6)
#: The fewest samples of a week that gets a projection, because one sample shows no pace.
_PROJECTED_SAMPLES = 2
#: A day narrower than this shows no date and no rise, so the labels of a short first or last day
#: do not overlap the labels of the day beside it.
LABELED_DAY = timedelta(hours=4)
HOURS_IN_A_DAY = 24
#: The hours between two tick marks under the plot.
TICK_SPACING = 3
#: The local hours of a day that a tick mark marks. Midnight has the day's own line.
TICK_HOURS = tuple(range(TICK_SPACING, HOURS_IN_A_DAY, TICK_SPACING))
#: The local hours of a day that a tick mark marks on the chart of one day.
DAY_TICK_HOURS = tuple(range(1, HOURS_IN_A_DAY))
_CAUSES: tuple[LaunchCause, ...] = get_args(LaunchCause)
#: What a bar on the lane of each cause means, for the legend under the chart.
CAUSE_MEANINGS: dict[LaunchCause, str] = {
    "worker_cap": "the machine already ran as many workers as the worker cap allows",
    "memory": "the machine had too little free memory for one more worker",
    "relaunch_cap": (
        "the runner had already started a new worker on the branch in the last hour, "
        f"or {RELAUNCHES_PER_DAY} times that day"
    ),
    "stale": "the newest usage sample was too old to pace a launch",
    "rate_limited": "a Claude usage reading failed with rate_limited after the newest sample, because the limit was spent",
    "room": "the week's allowance was smaller than the launch margin",
    "pace": "the week's percentage, plus the launch margin, passed the pace line",
    "five_hour": "the five-hour usage reached its ceiling",
    "fable": "the Fable usage reached its ceiling",
    "sign_in": "a worker had failed on its sign-in token, and no sign-in had passed since",
    "offline": "the Mac had no internet, so the pass skipped its network steps",
}


class ChartFrame(FrozenModel):
    """The places of the chart's parts in the units of its SVG `viewBox`: the plot, the
    row of dates under it, and the lanes under the dates, the lane of the merges first and then one
    lane of launch blocks per cause."""

    width: float = 1100.0
    left: float = 86.0
    right: float = 1088.0
    top: float = 24.0
    plot_height: float = 360.0
    date_row: float = 26.0
    lane_height: float = 18.0
    lane_bar_height: float = 12.0
    #: The narrowest bar of a lane, so a block of a few minutes still shows.
    lane_bar_min_width: float = 2.0
    #: The space between a label and the line or the edge that the label names.
    label_gap: float = 6.0
    #: How far the middle of a panel's title lies over the panel.
    title_gap: float = 12.0
    #: The room of the title "Claude" over the top panel, before the day's rise.
    title_width: float = 58.0
    #: The room over and under a panel for the half of a line that lies on the panel's edge.
    line_room: float = 2.0
    #: How far a tick mark reaches under the plot.
    tick_length: float = 6.0
    bottom_margin: float = 4.0
    lanes: int = 0

    @property
    def bottom(self) -> float:
        return self.top + self.plot_height

    @property
    def date_y(self) -> float:
        """The middle of the row of dates."""
        return self.bottom + self.date_row / 2

    @property
    def rise_y(self) -> float:
        """The middle of the row of the days' rises, above the plot."""
        return self.top / 2

    @property
    def lanes_top(self) -> float:
        return self.bottom + self.date_row

    @property
    def height(self) -> float:
        return self.lanes_top + self.lanes * self.lane_height + self.bottom_margin

    def lane_middle_y(self, index: int) -> float:
        return self.lanes_top + (index + 0.5) * self.lane_height

    def lane_bar_y(self, index: int) -> float:
        return self.lane_middle_y(index) - self.lane_bar_height / 2


class Span(FrozenModel):
    """The stretch of time that the plot shows, from its left edge to its right edge."""

    start: AwareDatetime
    end: AwareDatetime


class Week(FrozenModel):
    """The Claude week that holds now, from its start to its reset, or the seven days that end now
    while no Claude sample exists."""

    start: AwareDatetime
    reset: AwareDatetime


class PickedWeek(Week):
    """A week of the week picker. `offset` is 0 for the current week, −1 for the week before, and so on."""

    offset: int

    @property
    def closed(self) -> bool:
        """Every week before the current week is closed, because its reset has passed."""
        return self.offset < 0


class ChartDay(FrozenModel):
    """The part of one local day inside the week, its date, its date as day/month, how far the week's
    percentage rose over the part that the Claude line reaches, and the moments of its tick marks inside
    the part. The rise is None for a day after the end of the line."""

    day: date
    start: AwareDatetime
    end: AwareDatetime
    label: str
    rise: float | None
    ticks: tuple[AwareDatetime, ...]

    @property
    def labeled(self) -> bool:
        return self.end - self.start >= LABELED_DAY

    def moments(self, hours: Sequence[int]) -> tuple[AwareDatetime, ...]:
        """The moments of the local `hours` of the day inside its part of the week."""
        moments = (_local_moment(self.day, hour) for hour in hours)
        return tuple(moment for moment in moments if self.start < moment < self.end)


class HourLabel(FrozenModel):
    """A label under the plot of the chart of one day: a moment of the day and its local hour, such as `06:00`."""

    at: AwareDatetime
    text: str


class BlockSpan(FrozenModel):
    """The part of a launch block inside the week. An open block lasts until now."""

    start: AwareDatetime
    end: AwareDatetime
    reason: str


class BlockLane(FrozenModel):
    cause: LaunchCause
    spans: tuple[BlockSpan, ...]

    @property
    def meaning(self) -> str:
        return CAUSE_MEANINGS[self.cause]


class MergeMark(FrozenModel):
    """The merge of a work item's pull request, and the words that name the item."""

    at: AwareDatetime
    label: str


class GroupLine(FrozenModel):
    """The week's percentage of one group of models of the Gemini subscription, such as
    "Gemini 4 Argon"."""

    group: str
    line: UsageLine


class ChartInput(FrozenModel):
    """What the chart reads. `samples` are the week's Claude samples, `codex_samples` the week's
    Codex samples and `gemini_samples` the week's Gemini samples of every group, each the oldest
    first. `prices` holds the time and the list price of each attribution row of the week."""

    samples: tuple[Sample, ...]
    codex_samples: tuple[Sample, ...]
    gemini_samples: tuple[Sample, ...]
    prices: tuple[tuple[datetime, float], ...]
    week: PickedWeek
    settings: UsageSettings
    blocks: tuple[LaunchBlock, ...]
    merges: tuple[MergeMark, ...]
    now: AwareDatetime


class ReadoutLine(FrozenModel):
    """One vendor's line as the readout reads it, with the edges of its panel and the percentages there."""

    name: str
    points: tuple[tuple[int, float], ...]
    top: float
    bottom: float
    low: int
    high: int


class ChartReadout(FrozenModel):
    """What the readout under the pointer reads: the plot's edges in the units of the SVG `viewBox`,
    the moments at the plot's left and right edges, the vendors' lines with the Claude line first, the
    Claude readings and the projection. Each moment is in milliseconds since the epoch, as a browser counts time.
    `projection` is empty when the chart has none."""

    left: float
    right: float
    top: float
    bottom: float
    start: int
    end: int
    lines: tuple[ReadoutLine, ...]
    readings: tuple[tuple[int, float], ...]
    projection: tuple[tuple[int, float], ...]


class UsageChart(FrozenModel):
    """The Claude line of the week, the projection of the line's last six hours to the reset, and the launch limit: the lower of the pace line and the ceiling of 100 minus the
    reserve, minus the launch margin. A launch is refused once the week's percentage passes the
    limit. `now` is None for a closed week. The
    chart of the whole week shows every day of `days`. The chart of one day shows only that day, as
    `shown_day`, with one panel per vendor, and labels its hours."""

    week: Week
    #: The week, or the day that the chart shows.
    span: Span
    shown_day: ChartDay | None = None
    claude_line: UsageLine
    #: The week's Claude samples, which the readout names beside the line's estimate.
    readings: tuple[ChartPoint, ...]
    #: From the end of the Claude line to the reset, or to the moment the projection reaches 100 or 0. None with
    #: fewer than two samples in the week.
    projection: tuple[ChartPoint, ChartPoint] | None
    launch_limit: tuple[ChartPoint, ...]
    #: The ChatGPT week's percentage, without a point while the week holds no Codex sample.
    codex_line: UsageLine
    #: One line per group of models of the Gemini subscription that YesMerge spent in the week, by
    #: the name of the group.
    gemini_lines: tuple[GroupLine, ...]
    now: AwareDatetime | None
    days: tuple[ChartDay, ...]
    lanes: tuple[BlockLane, ...]
    merges: tuple[MergeMark, ...]
    #: The plots of the chart, from the top down.
    panels: tuple[ChartPanel, ...]
    #: The places of the chart's parts, with the lane of the merges and a lane for each lane of `lanes`.
    frame: ChartFrame

    @property
    def launch_margin(self) -> float:
        """The week-percent that the launch limit keeps below the lower of the pace line and 100 minus
        the reserve."""
        return LAUNCH_MARGIN

    @property
    def even_pace(self) -> tuple[ChartPoint, ChartPoint]:
        """The straight line from 0 at the week's start to 100 at the reset."""
        return ChartPoint(at=self.week.start, percent=0.0), ChartPoint(at=self.week.reset, percent=WHOLE_WEEK)

    @property
    def readout(self) -> ChartReadout:
        frame = self.frame
        return ChartReadout(
            left=frame.left,
            right=frame.right,
            top=frame.top,
            bottom=frame.bottom,
            start=_epoch_milliseconds(self.span.start),
            end=_epoch_milliseconds(self.span.end),
            lines=tuple(
                ReadoutLine(
                    name=line.name,
                    points=_epoch_points(line.line.points),
                    top=panel.top,
                    bottom=panel.bottom,
                    low=panel.low,
                    high=panel.high,
                )
                for panel in self.panels
                for line in panel.lines
            ),
            readings=_epoch_points(self.readings),
            projection=() if self.projection is None else _epoch_points(self.projection),
        )

    def x(self, moment: datetime) -> float:
        frame = self.frame
        share = (moment - self.span.start) / (self.span.end - self.span.start)
        return frame.left + (frame.right - frame.left) * share

    def svg_points(self, points: Sequence[ChartPoint], panel: ChartPanel) -> str:
        return " ".join(f"{coordinate(self.x(point.at))},{coordinate(panel.y(point.percent))}" for point in points)

    @property
    def hour_labels(self) -> tuple[HourLabel, ...]:
        """The labels of the chart of one day under its plot, every `TICK_SPACING` hours. A label names
        the hour alone, without the date, because the chart shows one day."""
        if self.shown_day is None:
            return ()
        return tuple(
            HourLabel(at=moment, text=local_clock(moment, moment)) for moment in self.shown_day.moments(TICK_HOURS)
        )

    def day_chart(self, day: date) -> UsageChart | None:
        """The chart of the part of `day` inside the week, with a tick every hour and one panel per
        vendor. None when the week does not touch `day`."""
        shown = next((chart_day for chart_day in self.days if chart_day.day == day), None)
        if shown is None:
            return None
        hourly = shown.model_copy(update={"ticks": shown.moments(DAY_TICK_HOURS)})
        span = Span(start=shown.start, end=shown.end)
        panels = self._day_panels(span)
        frame = self.frame.model_copy(update={"plot_height": panels[-1].bottom - self.frame.top})
        return self.model_copy(
            update={"span": span, "shown_day": hourly, "days": (hourly,), "panels": panels, "frame": frame}
        )

    def _day_panels(self, span: Span) -> tuple[ChartPanel, ...]:
        """One panel per vendor, each fitted to the percentages that its lines reach in `span`. Claude
        always has a panel, and a vendor whose lines do not reach the span has none. A day after the
        end of the Claude line fits the projection, and a day without one shows the whole range."""
        panels: list[ChartPanel] = []
        top = self.frame.top
        for vendor, height in DAY_PANEL_HEIGHTS.items():
            paced = vendor == PACED_VENDOR
            lines = tuple(line for panel in self.panels for line in panel.lines if line.vendor == vendor)
            percents = [
                percent for line in lines for percent in percents_between(line.line.points, span.start, span.end)
            ]
            if paced:
                percents = (
                    percents or percents_between(self.projection or (), span.start, span.end) or [0.0, WHOLE_WEEK]
                )
            if not percents:
                continue
            ticks = fitted_ticks(percents)
            notes = self._pace_notes(span, ticks) if paced else ()
            panels.append(
                ChartPanel(title=vendor, top=top, height=height, ticks=ticks, lines=lines, paced=paced, notes=notes)
            )
            top += height + PANEL_GAP
        return tuple(panels)

    def _pace_notes(self, span: Span, ticks: Sequence[int]) -> tuple[str, ...]:
        paces = (("launch limit", self.launch_limit), ("even pace", self.even_pace))
        notes = (range_note(name, percents_between(points, span.start, span.end), ticks) for name, points in paces)
        return tuple(note for note in notes if note is not None)


def _epoch_milliseconds(moment: datetime) -> int:
    return round(moment.timestamp() * 1000)


def _epoch_points(points: Sequence[ChartPoint]) -> tuple[tuple[int, float], ...]:
    """The points as a browser reads them, with the percentage to a hundredth, which is finer than the readout's tenth."""
    return tuple((_epoch_milliseconds(point.at), round(point.percent, 2)) for point in points)


def coordinate(value: float) -> str:
    """A coordinate of the chart, to a tenth of a unit of its SVG `viewBox`."""
    return f"{value:.1f}"


def usage_chart(given: ChartInput) -> UsageChart:
    """The chart from the week's samples and prices. A closed week has no projection and no line of now."""
    week, samples = given.week, given.samples
    end = min(given.now, week.reset)
    line = claude_line(samples, RecordedSpend(given.prices), end)
    codex_line = straight_line(given.codex_samples, end)
    gemini_lines = group_lines(given.gemini_samples, end)
    lanes = _lanes(given.blocks, week, given.now)
    frame = ChartFrame(lanes=1 + len(lanes))
    lines = _vendor_lines(line, codex_line, gemini_lines)
    return UsageChart(
        week=week,
        span=Span(start=week.start, end=week.reset),
        claude_line=line,
        readings=tuple(ChartPoint(at=sample.at, percent=sample.seven_day_percent) for sample in samples),
        projection=None if week.closed or len(samples) < _PROJECTED_SAMPLES else projection_of(line.points, week),
        launch_limit=_launch_limit(week, given.settings),
        codex_line=codex_line,
        gemini_lines=gemini_lines,
        now=None if week.closed else given.now,
        days=_days(week, line.points),
        lanes=lanes,
        merges=given.merges,
        panels=(ChartPanel(top=frame.top, height=frame.plot_height, ticks=WEEK_TICKS, lines=lines),),
        frame=frame,
    )


def _vendor_lines(claude: UsageLine, codex: UsageLine, gemini: Sequence[GroupLine]) -> tuple[VendorLine, ...]:
    """The line of each vendor that has one, the Claude line first."""
    lines = (
        VendorLine(
            vendor=PACED_VENDOR,
            name="Claude",
            line_class="week-line",
            hint="the week's percentage, from the Claude readings and the recorded tokens",
            line=claude,
        ),
        VendorLine(
            vendor="Codex",
            name="Codex",
            line_class="codex-line",
            hint="the ChatGPT week's percentage, from the Codex readings",
            line=codex,
        ),
        *(
            VendorLine(
                vendor="Gemini",
                name=group.group,
                line_class=f"gemini-line gemini-line-{index}",
                hint=f"the Gemini week's percentage of the group {group.group}, from the Antigravity readings",
                line=group.line,
            )
            for index, group in enumerate(gemini, start=1)
        ),
    )
    return tuple(line for line in lines if line.line.points)


def group_lines(samples: Sequence[Sample], end: datetime) -> tuple[GroupLine, ...]:
    """The line of each group of models of `samples`, as `straight_line` draws it, by the name of
    the group. A group whose samples all show 0 percent
    gets no line, because YesMerge spent nothing of it. The chart draws no sum of two groups,
    because a sum hides an empty group beside a full one."""
    by_group: dict[str, list[Sample]] = {}
    for sample in samples:
        by_group.setdefault(sample.model_group, []).append(sample)
    return tuple(
        GroupLine(group=group, line=straight_line(group_samples, end))
        for group, group_samples in sorted(by_group.items())
        if any(sample.seven_day_percent > 0 for sample in group_samples)
    )


def projection_of(points: Sequence[ChartPoint], week: Week) -> tuple[ChartPoint, ChartPoint] | None:
    """The increase over the last six hours of the Claude line, extended in a straight line from the
    end of the line to the reset. A rising line stops where it reaches 100, and a falling line stops
    where it reaches 0."""
    start = points[-1]
    oldest = max(points[0].at, start.at - PROJECTION_SPAN)
    if oldest == start.at:
        return None
    per_hour = (start.percent - percent_at(points, oldest)) / ((start.at - oldest) / HOUR)
    at_reset = start.percent + per_hour * ((week.reset - start.at) / HOUR)
    if per_hour > 0 and at_reset > WHOLE_WEEK:
        bound = WHOLE_WEEK
    elif per_hour < 0 and at_reset < EMPTY_WEEK:
        bound = EMPTY_WEEK
    else:
        return start, ChartPoint(at=week.reset, percent=at_reset)
    hours_to_bound = max(0.0, (bound - start.percent) / per_hour)
    return start, ChartPoint(at=start.at + hours_to_bound * HOUR, percent=bound)


def blocked_span(block: LaunchBlock, week: Week, now: datetime) -> tuple[datetime, datetime]:
    """The part of `block` inside the week. An open block lasts until `now`."""
    return max(block.started_at, week.start), min(block.ended_at or now, week.reset)


def _launch_limit(week: Week, settings: UsageSettings) -> tuple[ChartPoint, ...]:
    """The launch limit at each whole hour of the week, drawn at 0 while the limit is negative."""
    return tuple(
        ChartPoint(at=week.start + hours * HOUR, percent=max(0.0, launch_limit(hours, settings)))
        for hours in range(HOURS_IN_A_WEEK + 1)
    )


def _days(week: Week, points: Sequence[ChartPoint]) -> tuple[ChartDay, ...]:
    """Each local day that the week touches, the earliest first."""
    days: list[ChartDay] = []
    day = week.start.astimezone().date()
    while (midnight := _local_moment(day)) < week.reset:
        start, end = max(midnight, week.start), min(_local_moment(day + timedelta(days=1)), week.reset)
        rise = None
        if points and start < points[-1].at:
            rise = percent_at(points, min(end, points[-1].at)) - percent_at(points, start)
        chart_day = ChartDay(day=day, start=start, end=end, label=f"{day.day}/{day.month}", rise=rise, ticks=())
        days.append(chart_day.model_copy(update={"ticks": chart_day.moments(TICK_HOURS)}))
        day += timedelta(days=1)
    return tuple(days)


def _local_moment(day: date, hour: int = 0) -> datetime:
    """`hour` o'clock of `day` in the machine's time zone, with the offset that holds at that moment."""
    return datetime.combine(day, time(hour)).astimezone()


def _lanes(blocks: Sequence[LaunchBlock], week: Week, now: datetime) -> tuple[BlockLane, ...]:
    """A lane for each cause that blocked launches inside the week, in the order of the causes."""
    spans: dict[LaunchCause, list[BlockSpan]] = {}
    for block in blocks:
        start, end = blocked_span(block, week, now)
        if start < end:
            spans.setdefault(block.cause, []).append(BlockSpan(start=start, end=end, reason=block.reason))
    return tuple(BlockLane(cause=cause, spans=tuple(spans[cause])) for cause in _CAUSES if cause in spans)
