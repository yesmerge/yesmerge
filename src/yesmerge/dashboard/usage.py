"""The week view of the Usage tab: the chart of a week with its launch limit, its lanes and its
merges, and the weeks of the week list. Nothing here is stored. Every figure comes from the
samples, the attribution rows, the launch blocks and the work rows when the view is computed."""

import math
from datetime import UTC, datetime, timedelta

from pydantic import AwareDatetime

from yesmerge.config import MachineConfig
from yesmerge.dashboard.usage_chart import (
    WEEK_LENGTH,
    ChartInput,
    MergeMark,
    PickedWeek,
    UsageChart,
    Week,
    usage_chart,
)
from yesmerge.domain.display import nearest_minute
from yesmerge.domain.pricing import dollars_of
from yesmerge.models import FrozenModel
from yesmerge.models.usage import Sample
from yesmerge.models.work import WorkItem
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.usage import attributions_between, launch_blocks_between, newest_sample, samples_between
from yesmerge.store.work import every_item_times, every_work_item


class Period(FrozenModel):
    """The stretch of time that the tables and the strips read, from `start` up to `end`."""

    start: AwareDatetime
    end: AwareDatetime

    def holds(self, moment: datetime) -> bool:
        return self.start <= moment < self.end

    def part_of(self, started_at: datetime, ended_at: datetime) -> timedelta:
        """The time from `started_at` to `ended_at` that lies inside the period."""
        return max(min(ended_at, self.end) - max(started_at, self.start), timedelta())


class UsageWeekView(FrozenModel):
    """The chart of one week and the weeks that the week list offers."""

    computed_at: AwareDatetime
    week: PickedWeek
    #: The newest Claude sample: of the week for a closed week, and of every sample for the current
    #: week. None without such a sample.
    claude_sample: Sample | None
    #: None for a week without a Claude sample.
    chart: UsageChart | None
    #: The weeks that the week list offers, the newest first.
    weeks: tuple[PickedWeek, ...]


def usage_week_view(config: MachineConfig, offset: int) -> UsageWeekView:
    """The chart of the week `offset` weeks from the current week, over every project, at now."""
    now = datetime.now(UTC)
    with open_database() as connection:
        week = week_of(connection, now, offset)
        samples = samples_between(connection, "claude", week.start, week.reset)
        claude_sample = (samples[-1] if samples else None) if week.closed else newest_sample(connection, "claude")
        rows = attributions_between(connection, week.start, week.reset)
        chart_input = ChartInput(
            samples=tuple(samples),
            codex_samples=tuple(samples_between(connection, "codex", week.start, week.reset)),
            gemini_samples=tuple(samples_between(connection, "gemini", week.start, week.reset)),
            prices=tuple(
                (row.at, dollars) for row in rows if (dollars := dollars_of(row.model, row.counts)) is not None
            ),
            week=week,
            settings=config.usage,
            blocks=tuple(launch_blocks_between(connection, week.start, week.reset)),
            merges=_merges(connection, week),
            now=now,
        )
        weeks = offered_weeks(connection, now, config.usage.weeks_kept)
    return UsageWeekView(
        computed_at=now,
        week=week,
        claude_sample=claude_sample,
        chart=usage_chart(chart_input) if samples else None,
        weeks=weeks,
    )


def current_week(connection: Connection, now: datetime) -> Week:
    """The week of the newest Claude sample, moved on by whole weeks while its reset lies at or
    before `now`. The endpoint moves the week's start and reset by up to a second between samples,
    so the week starts at the minute nearest the sample's start and resets at the minute nearest
    the sample's reset. Without a sample, the seven days that end at `now`."""
    sample = newest_sample(connection, "claude")
    if sample is None:
        return Week(start=now - WEEK_LENGTH, reset=now)
    start, reset = nearest_minute(sample.window_started_at), nearest_minute(sample.seven_day_resets_at)
    while reset <= now:
        start, reset = reset, reset + WEEK_LENGTH
    return Week(start=start, reset=reset)


def week_of(connection: Connection, now: datetime, offset: int) -> PickedWeek:
    """The current week moved `offset` whole weeks."""
    return _moved(current_week(connection, now), offset)


def offered_weeks(connection: Connection, now: datetime, weeks_kept: int) -> tuple[PickedWeek, ...]:
    """The weeks that the week picker offers, the newest first: the current week, and each of the
    `weeks_kept` minus one weeks before it that holds a Claude sample. Each earlier week is the
    current week moved back by whole weeks, as `current_week` moves on by whole weeks. A reset that
    the endpoint moved would make an earlier week differ from the week that its samples name. The
    samples name their week with up to a second of jitter, so the picker does not group them by it."""
    current = current_week(connection, now)
    oldest = current.start - (weeks_kept - 1) * WEEK_LENGTH
    earlier = {
        math.floor((sample.at - current.start) / WEEK_LENGTH)
        for sample in samples_between(connection, "claude", oldest, current.start)
    }
    return tuple(_moved(current, offset) for offset in sorted({0, *earlier}, reverse=True))


def _moved(week: Week, offset: int) -> PickedWeek:
    shift = offset * WEEK_LENGTH
    return PickedWeek(start=week.start + shift, reset=week.reset + shift, offset=offset)


def percent_text(percent: float | None) -> str:
    return "no rate yet" if percent is None else f"{percent:.2f}%"


def _merges(connection: Connection, week: Week) -> tuple[MergeMark, ...]:
    """The merge of each work item whose pull request merged in the week, the earliest first, from
    the merge time of the item's merged delivery."""
    # Read the work items before their times. The runner can add a work item between two reads, and no
    # command deletes one, so the later read of the times holds every item of the earlier read.
    items = every_work_item(connection)
    merged_at = {times.work_item_id: times.merged_at for times in every_item_times(connection)}
    merged = sorted(
        (at, item) for item in items if (at := merged_at[item.id]) is not None and week.start <= at < week.reset
    )
    return tuple(MergeMark(at=at, label=_item_label(item)) for at, item in merged)


def _item_label(item: WorkItem) -> str:
    return item.branch if item.pr_number is None else f"#{item.pr_number} {item.branch}"
