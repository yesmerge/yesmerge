"""The panels of the chart of the Usage tab. A panel is one plot with its own vertical axis. The chart of
the week has one panel from 0 to 100 percent, with the line of every vendor. The chart of one day has one
panel per vendor, one under the other over one axis of time, and each panel shows only the range of
percentages that its lines reach that day."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from math import ceil, floor
from typing import Literal

from yesmerge.dashboard.usage_line import WHOLE_WEEK, ChartPoint, UsageLine, percent_at
from yesmerge.models import FrozenModel

#: The vendors whose lines the chart draws. A vendor's name is also the title of its panel.
Vendor = Literal["Claude", "Codex", "Gemini"]
#: The vendor whose panel also draws the launch limit, the even pace and the projection, because the
#: pacing rule reads only the Claude week.
PACED_VENDOR: Vendor = "Claude"
#: The height of each vendor's panel on the chart of one day, from the top panel down.
DAY_PANEL_HEIGHTS: dict[Vendor, float] = {PACED_VENDOR: 210.0, "Codex": 120.0, "Gemini": 120.0}
#: The room between two panels, which holds the title of the lower panel.
PANEL_GAP = 36.0
#: The narrowest range of a panel, in week-percent, so a day with little usage draws no steep line.
LEAST_RANGE = 5
#: The spaces between two grid lines of a fitted panel, in week-percent. A panel takes the first
#: space that cuts its range into at most `MOST_STEPS` parts. The last space is for a reading over 100.
TICK_STEPS = (1, 2, 5, 10, 20, 50)
MOST_STEPS = 5
#: The percentages that a grid line and a label mark on the panel of a week.
WEEK_TICKS = (0, 25, 50, 75, 100)


class VendorLine(FrozenModel):
    """A line of a vendor, with its class in the style sheet and the words of its hint. `name` is the
    name of the line in the readout."""

    vendor: Vendor
    name: str
    line_class: str
    hint: str
    line: UsageLine


class ChartPanel(FrozenModel):
    """One plot, from `top` down, whose lowest and highest grid lines are its edges. `notes` say where a
    line of the pacing rule lies that the range of the panel leaves out."""

    title: str = ""
    top: float
    height: float
    ticks: tuple[int, ...]
    lines: tuple[VendorLine, ...]
    paced: bool = True
    notes: tuple[str, ...] = ()

    @property
    def bottom(self) -> float:
        return self.top + self.height

    @property
    def low(self) -> int:
        return self.ticks[0]

    @property
    def high(self) -> int:
        return self.ticks[-1]

    def y(self, percent: float) -> float:
        return self.top + self.height * (self.high - percent) / (self.high - self.low)


def percents_between(points: Sequence[ChartPoint], start: datetime, end: datetime) -> list[float]:
    """The percentages of the line of `points` from `start` until just before `end`: at each point
    between the two moments, and at the two ends of the line's part. A drop at `start` counts at its lower
    end, and a drop at `end` at its upper end. Empty when the line has no such part."""
    if not points or points[-1].at <= start or points[0].at >= end:
        return []
    ends = (max(start, points[0].at), min(end - timedelta.resolution, points[-1].at))
    return [
        *(percent_at(points, moment) for moment in ends),
        *(point.percent for point in points if start < point.at < end),
    ]


def fitted_ticks(percents: Sequence[float]) -> tuple[int, ...]:
    """The grid lines of the smallest range around `percents` that is at least `LEAST_RANGE` wide and
    starts and ends at a grid line."""
    candidates = (_ticks_around(percents, step) for step in TICK_STEPS)
    return next(ticks for ticks in candidates if len(ticks) <= MOST_STEPS + 1)


def _ticks_around(percents: Sequence[float], step: int) -> tuple[int, ...]:
    low = floor(min(percents) / step) * step
    top = ceil(max(percents) / step) * step
    high = max(top, low + ceil(LEAST_RANGE / step) * step)
    above_the_week = max(0, high - max(top, int(WHOLE_WEEK)))
    return tuple(range(low - above_the_week, high - above_the_week + step, step))


def range_note(name: str, percents: Sequence[float], ticks: Sequence[int]) -> str | None:
    """Where the line `name` lies when the range of `ticks` leaves it out, or None when the range shows it."""
    lowest, highest = min(percents), max(percents)
    if ticks[0] <= highest and lowest <= ticks[-1]:
        return None
    side = "above" if lowest > ticks[-1] else "below"
    return f"{name} {lowest:.0f}% to {highest:.0f}%, {side} this range"
