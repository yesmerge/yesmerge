"""The skip of a round-1 reviewer run whose vendor's week is full, or whose five-hour window reached
its ceiling."""

from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.config import UsageSettings
from yesmerge.domain.round1_pace import round1_skip_reason
from yesmerge.models.usage import Sample

WEEK_START = datetime(2026, 9, 26, 22, 43, tzinfo=UTC)


def week(used: float, hours_passed: float) -> Sample:
    """A sample of `used` percent, taken `hours_passed` hours into its week."""
    return Sample(
        at=WEEK_START + timedelta(hours=hours_passed),
        seven_day_percent=used,
        seven_day_resets_at=WEEK_START + timedelta(weeks=1),
        window_started_at=WEEK_START,
        five_hour_percent=None,
        five_hour_resets_at=None,
        fable_percent=None,
    )


def five_hour(percent: float, hours_passed: float, resets_in: timedelta) -> Sample:
    """A sample of a week at 10%, whose five-hour window holds `percent` and resets `resets_in` after
    the sample."""
    sample = week(10, hours_passed)
    return sample.model_copy(update={"five_hour_percent": percent, "five_hour_resets_at": sample.at + resets_in})


@pytest.mark.parametrize(
    ("sample", "hours_passed", "reason"),
    [
        (None, 24, None),
        (week(57, 31), 31.5, None),
        (week(99, 31), 31.5, None),
        (week(100, 31), 31.5, "its week is at 100% in a sample 30 minutes old, at or over a full week of 100.0%"),
        (week(100, 30), 31.5, None),
        (week(100, 167), 168, None),
        (five_hour(100, 24, timedelta(hours=1)), 24.5, "its five-hour window is at 100% in a sample 30 minutes old, at or over the ceiling of 80%"),
        (five_hour(80, 24, timedelta(hours=1)), 24, "its five-hour window is at 80% in a sample 0 minutes old, at or over the ceiling of 80%"),
        (five_hour(79, 24, timedelta(hours=1)), 24, None),
        (five_hour(100, 24, timedelta(minutes=30)), 24.5, None),
        (five_hour(100, 24, timedelta(hours=3)), 26, "its five-hour window is at 100% in a sample 120 minutes old, at or over the ceiling of 80%"),
        (five_hour(100, 167, timedelta(hours=3)), 168.5, "its five-hour window is at 100% in a sample 90 minutes old, at or over the ceiling of 80%"),
    ],
    ids=[
        "no-sample", "over-the-pace-line", "under-a-full-week", "full-week", "stale-sample", "week-ended",
        "five-hour-over-the-ceiling", "five-hour-at-the-ceiling", "five-hour-under-the-ceiling", "five-hour-window-reset",
        "five-hour-in-an-old-sample", "five-hour-after-the-week-ended",
    ],
)  # fmt: skip
def test_round_1_skips_a_run_at_the_five_hour_ceiling_or_at_a_full_week_of_a_fresh_sample(
    sample: Sample | None, hours_passed: float, reason: str | None
) -> None:
    """Round 1 skips a run only at a full week. At hour 31 of the week the pace line of
    `burst_multiple` 2 stands at 37.5%, which a week at 57% passes without a skip."""
    settings = UsageSettings(burst_multiple=2, reserve_share=0.2, stale_sample_minutes=60, five_hour_ceiling=80)
    now = WEEK_START + timedelta(hours=hours_passed)
    assert round1_skip_reason(sample, now, settings) == reason
