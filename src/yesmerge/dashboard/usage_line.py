"""The lines of the usage chart: a vendor's percentage of its week over time, from the readings that
`usage_samples` holds. Claude reads its week in whole percents, and no reading comes while the
runner waits for work. So the tokens of the attribution rows shape the Claude line between the
readings, and the readings set its level. The rows miss the usage outside Claude Code on this
machine, such as a chat on a phone. So the tokens explain a rise only up to their worth at the
week's own rate, and the rest of the rise runs in a straight line. Every other vendor has no such
rows, so its line runs straight from reading to reading."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from itertools import accumulate, groupby, pairwise

from pydantic import AwareDatetime

from yesmerge.models import FrozenModel
from yesmerge.models.usage import Sample

#: The whole weekly budget, in week-percent.
WHOLE_WEEK = 100.0
#: A stretch without a reading longer than this is an estimate, which the chart draws faint and dashed.
LONGEST_MEASURED_GAP = timedelta(hours=1)
#: The line reads the list price of the tokens in steps of this length.
SPEND_STEP = timedelta(minutes=5)
#: Claude's readings are whole percents, one such step apart. So a reading stands for the percentages
#: up to half a step around it.
READING_STEP = 1.0


class ChartPoint(FrozenModel):
    at: AwareDatetime
    percent: float


class Gap(FrozenModel):
    """A stretch of a line without a reading."""

    start: AwareDatetime
    end: AwareDatetime


class LineStretch(FrozenModel):
    """A part of a line whose points all lie in a gap, or all outside every gap."""

    points: tuple[ChartPoint, ...]
    estimated: bool


class UsageLine(FrozenModel):
    """The points of a line, the oldest first, and the gaps that the line crosses."""

    points: tuple[ChartPoint, ...] = ()
    gaps: tuple[Gap, ...] = ()

    @property
    def stretches(self) -> tuple[LineStretch, ...]:
        """The line cut at the edges of its gaps. Two stretches side by side share the point of the cut."""
        parts = [(estimated, list(pairs)) for estimated, pairs in groupby(pairwise(self.points), self._in_a_gap)]
        return tuple(
            LineStretch(points=(pairs[0][0], *(after for _, after in pairs)), estimated=estimated)
            for estimated, pairs in parts
        )

    def _in_a_gap(self, pair: tuple[ChartPoint, ChartPoint]) -> bool:
        before, after = pair
        return any(gap.start <= before.at and after.at <= gap.end for gap in self.gaps)


class RecordedSpend:
    """The list price of the tokens of the attribution rows, added up over time. Inside a step of
    `SPEND_STEP`, the price rises evenly."""

    def __init__(self, prices: Iterable[tuple[datetime, float]]) -> None:
        by_step: defaultdict[datetime, float] = defaultdict(float)
        for at, dollars in prices:
            by_step[_step_of(at)] += dollars
        steps: Mapping[datetime, float] = dict(sorted(by_step.items()))
        self._starts = list(steps)
        self._dollars = list(steps.values())
        self._before = [0.0, *accumulate(self._dollars)]

    def until(self, moment: datetime) -> float:
        """The dollars of the rows up to `moment`."""
        index = bisect_left(self._starts, moment)
        if index == 0:
            return 0.0
        share = min(1.0, (moment - self._starts[index - 1]) / SPEND_STEP)
        return self._before[index - 1] + share * self._dollars[index - 1]

    def between(self, start: datetime, end: datetime) -> float:
        return self.until(end) - self.until(start)

    def edges(self) -> set[datetime]:
        """The moments at which the slope of the spend can change."""
        return {edge for start in self._starts for edge in (start, start + SPEND_STEP)}


def claude_line(samples: Sequence[Sample], spend: RecordedSpend, end: datetime) -> UsageLine:
    """The Claude line of a week from its samples, the oldest first, up to `end`."""
    if not samples:
        return UsageLine()
    curve = _ClaudeCurve(samples, spend)
    edges = {edge for edge in spend.edges() if samples[0].at < edge < end}
    moments = (edges | {sample.at for sample in samples} | {end}) - {anchor.at for anchor in curve.anchors}
    points = [*curve.anchors, *(ChartPoint(at=moment, percent=curve.percent(moment)) for moment in moments)]
    return UsageLine(points=tuple(sorted(points, key=lambda point: point.at)), gaps=_gaps(samples, end))


def straight_line(samples: Sequence[Sample], end: datetime) -> UsageLine:
    """The line of a vendor without attribution rows, straight from reading to reading. Once a
    reading's own reset passes before the next reading, or when it passed before the reading, the
    percentage holds until the reset and is 0 from then on. The newest reading holds until `end`."""
    points: list[ChartPoint] = []
    next_times = [*(later.at for later in samples[1:]), end]
    for sample, next_at in zip(samples, next_times, strict=False):
        points.append(ChartPoint(at=sample.at, percent=sample.seven_day_percent))
        reset = max(sample.at, sample.seven_day_resets_at)
        if reset < next_at:
            points += [ChartPoint(at=reset, percent=sample.seven_day_percent), ChartPoint(at=reset, percent=0.0)]
    if points and points[-1].at < end:
        points.append(ChartPoint(at=end, percent=points[-1].percent))
    return UsageLine(points=tuple(points), gaps=_gaps(samples, end))


def percent_at(points: Sequence[ChartPoint], moment: datetime) -> float:
    """The week's percentage at `moment`, on the straight line between the points around it. Before
    the first point, the first point's percentage, and after the last point, the last point's."""
    if not points:
        raise ValueError("a week without a point has no percentage")
    index = bisect_right([point.at for point in points], moment)
    if index == 0:
        return points[0].percent
    if index == len(points):
        return points[-1].percent
    before, after = points[index - 1], points[index]
    share = (moment - before.at) / (after.at - before.at)
    return before.percent + (after.percent - before.percent) * share


def _step_of(moment: datetime) -> datetime:
    """The start of the step of `SPEND_STEP` that holds `moment`."""
    epoch = datetime.fromtimestamp(0, UTC)
    return epoch + (moment - epoch) // SPEND_STEP * SPEND_STEP


def _anchors(samples: Sequence[Sample]) -> list[ChartPoint]:
    """The moments at which the samples fix the curve. When the samples rise one step with no gap
    between them, the week has just passed the middle of the step, so that anchor lies there. At any
    other change, the two samples around it are anchors at their own percentage, so no part of the
    change falls on the samples that repeat the old percentage. A fall, such as after a raised limit,
    gets one more anchor, so that the curve holds and then drops at the sample that fell."""
    anchors = [_point(samples[0])]
    for before, after in pairwise(samples):
        rise = after.seven_day_percent - before.seven_day_percent
        if 0 < rise <= READING_STEP and after.at - before.at <= LONGEST_MEASURED_GAP:
            anchors.append(ChartPoint(at=after.at, percent=after.seven_day_percent - rise / 2))
        elif rise != 0:
            repeated = [_point(before)] if anchors[-1].at < before.at else []
            held = [ChartPoint(at=after.at, percent=before.seven_day_percent)] if rise < 0 else []
            anchors += [*repeated, *held, _point(after)]
    return anchors


def _point(sample: Sample) -> ChartPoint:
    return ChartPoint(at=sample.at, percent=sample.seven_day_percent)


class _ClaudeCurve:
    """Claude's percentage at each moment of the week. The curve passes the anchors of the samples.
    After the newest sample, the curve goes on by the tokens alone."""

    def __init__(self, samples: Sequence[Sample], spend: RecordedSpend) -> None:
        self.anchors = _anchors(samples)
        self._times = [anchor.at for anchor in self.anchors]
        self._newest = samples[-1]
        self._spend = spend
        rise = sum(max(0.0, after.percent - before.percent) for before, after in pairwise(self.anchors))
        dollars = spend.between(self._times[0], self._times[-1])
        #: The week-percent of one dollar of recorded list price. 0 while the week holds no rise or no price.
        self._rate = rise / dollars if dollars > 0 else 0.0

    def percent(self, moment: datetime) -> float:
        index = bisect_right(self._times, moment)
        if index == len(self.anchors):
            return self._after_the_anchors(moment)
        return self._between(self.anchors[index - 1], self.anchors[index], moment)

    def _between(self, before: ChartPoint, after: ChartPoint, moment: datetime) -> float:
        """The percentage at `moment` between two anchors. The tokens shape the part of the rise that
        they are worth, and the rest of the rise runs in a straight line."""
        rise = after.percent - before.percent
        elapsed = (moment - before.at) / (after.at - before.at)
        dollars = self._spend.between(before.at, after.at)
        explained = min(rise, dollars * self._rate)
        spent = self._spend.between(before.at, moment) / dollars if dollars > 0 else 0.0
        return before.percent + explained * spent + (rise - explained) * elapsed

    def _after_the_anchors(self, moment: datetime) -> float:
        """The percentage at `moment`, at or after the last anchor. Up to the newest sample, the
        samples repeat one percentage, so the curve stays within half a step above it."""
        last, newest = self.anchors[-1], self._newest
        repeated = last.percent + self._rate * self._spend.between(last.at, min(moment, newest.at))
        later = self._rate * self._spend.between(newest.at, max(moment, newest.at))
        estimate = min(newest.seven_day_percent + READING_STEP / 2, repeated) + later
        return max(last.percent, min(WHOLE_WEEK, estimate))


def _gaps(samples: Sequence[Sample], end: datetime) -> tuple[Gap, ...]:
    """Each stretch between two samples longer than `LONGEST_MEASURED_GAP`, and the stretch from the
    newest sample to `end`."""
    gaps = [
        Gap(start=before.at, end=after.at)
        for before, after in pairwise(samples)
        if after.at - before.at > LONGEST_MEASURED_GAP
    ]
    if samples and samples[-1].at < end:
        gaps.append(Gap(start=samples[-1].at, end=end))
    return tuple(gaps)
