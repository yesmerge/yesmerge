"""The pacing rule: whether a launch may start against the weekly budget of the Claude subscription,
and the allowance that the runner may still spend this week. Every figure is in week-percent, a
percentage of the whole weekly budget."""

from datetime import datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime

from yesmerge.config import UsageSettings
from yesmerge.domain.pricing import HOUR, is_fable
from yesmerge.models import FrozenModel
from yesmerge.models.usage import FailedRow, Sample

#: A check of the pacing rule, in the order the rule runs them.
PacingCheck = Literal["rate_limited", "room", "pace", "five_hour", "fable"]
HOURS_IN_A_WEEK = 168
#: The week-percent that the checks `room` and `pace` keep free for the launch that they let start.
#: The 21 pace refusals of 2026-11-12 to 2026-11-18 show a typical task of about this size.
LAUNCH_MARGIN = 0.2


class SampleReading(FrozenModel):
    """What `stale_reason` and `rate_limited_refusal` read. `failure` is the newest failed row after
    `sample`, and `rate_limited` the newest failed row of the kind `rate_limited` after `sample`."""

    sample: Sample | None
    failure: FailedRow | None
    rate_limited: FailedRow | None = None
    settings: UsageSettings
    now: AwareDatetime


class PacingInput(SampleReading):
    """What one run of the pacing rule reads."""

    model: str


class PacingRefusal(FrozenModel):
    """The first check that refused, and its reason: the check's name followed by its numbers."""

    check: PacingCheck
    reason: str


class Allowance(FrozenModel):
    """The figures of a fresh sample. The allowance is negative when the week is overspent. The
    pace line is the most week-percent that the pace step lets the week hold now."""

    reserve: float
    allowance: float
    pace_line: float


class PacingResult(FrozenModel):
    """The answer of the pacing rule. When the sample is missing or too old, `allowance` is None and
    `stale_reason` says why. `refusal` is then None too, unless the check `rate_limited` refuses."""

    model: str
    sample: Sample | None
    allowance: Allowance | None
    refusal: PacingRefusal | None
    stale_reason: str | None = None


def pacing_rule(given: PacingInput) -> PacingResult:
    """The allowance and the first refusal of the checks `rate_limited`, `room`, `pace`, `five_hour`
    and `fable`, in that order. A missing or old sample computes no figure, and only the check
    `rate_limited` refuses on it."""
    stale = stale_reason(given)
    rate_limited = rate_limited_refusal(given)
    if stale is not None or given.sample is None:
        return PacingResult(
            model=given.model,
            sample=given.sample,
            allowance=None,
            refusal=rate_limited,
            stale_reason=stale,
        )
    allowance = _allowance(given.sample, given.settings, given.now)
    refusal = (
        rate_limited
        or _room_refusal(allowance)
        or _pace_refusal(given.sample, allowance, given.settings)
        or _limit_refusal(given.sample, given)
    )
    return PacingResult(model=given.model, sample=given.sample, allowance=allowance, refusal=refusal)


def stale_reason(given: SampleReading) -> str | None:
    """Why the sample is stale: no sample, a sample older than `stale_sample_minutes`, or the time
    from the sample's weekly reset until the first sample of the new week. The reason names the
    newest failed row after the sample too. None when the sample is fresh."""
    sample, now = given.sample, given.now
    if sample is None:
        why = "no sample yet"
    elif now >= sample.seven_day_resets_at:
        why = f"the week ended {_minutes(now - sample.seven_day_resets_at)} minutes ago, and no sample of the new week exists"
    elif now - sample.at > timedelta(minutes=given.settings.stale_sample_minutes):
        why = (
            f"the newest sample is {_minutes(now - sample.at)} minutes old, "
            f"over {given.settings.stale_sample_minutes:g} minutes"
        )
    else:
        return None
    if given.failure is not None:
        why += f"; the newest failed row, {given.failure.kind}, was {_minutes(now - given.failure.at)} minutes ago"
    return f"stale: {why}"


def rate_limited_refusal(given: SampleReading) -> PacingRefusal | None:
    """Refuse while a failed row of the kind `rate_limited` follows the sample, because such a row
    says that the subscription's limit is spent. The next sample lifts the refusal."""
    failure = given.rate_limited
    if failure is None:
        return None
    return PacingRefusal(
        check="rate_limited",
        reason=(
            f"rate_limited: a Claude usage reading {_minutes(given.now - failure.at)} minutes ago failed with "
            "rate_limited, and no sample came after it, so the subscription's limit is spent"
        ),
    )


def _allowance(sample: Sample, settings: UsageSettings, now: datetime) -> Allowance:
    reserve = week_reserve(sample, now, settings.reserve_share)
    return Allowance(
        reserve=reserve,
        allowance=100 - sample.seven_day_percent - reserve,
        pace_line=pace_line(sample, now, settings.burst_multiple),
    )


def week_reserve(sample: Sample, now: datetime, share: float) -> float:
    """The week-percent that `share` of the hours left in the sample's week holds back at `now`. The
    reserve falls from `share` times 100 at the start of the week to 0 at its reset."""
    return reserve_with_hours_left((sample.seven_day_resets_at - now) / HOUR, share)


def reserve_with_hours_left(hours_left: float, share: float) -> float:
    """The week-percent that `share` of `hours_left` hours of the week holds back."""
    return share * hours_left / HOURS_IN_A_WEEK * 100


def launch_limit(hours_passed: float, settings: UsageSettings) -> float:
    """The most week-percent at which the `room` and `pace` checks still let a launch start,
    `hours_passed` hours into the week: the lower of the pace line and 100 minus the reserve, less
    `LAUNCH_MARGIN`. A negative limit means that no usage lets a launch start."""
    ceiling = 100 - reserve_with_hours_left(HOURS_IN_A_WEEK - hours_passed, settings.reserve_share)
    return min(pace_line_after_hours(hours_passed, settings.burst_multiple), ceiling) - LAUNCH_MARGIN


def pace_line(sample: Sample, now: datetime, multiple: float) -> float:
    """`multiple` times the even pace of the sample's week at `now`, at most 100. The even pace is
    100 times the hours since the start of the week, divided by the hours of a week."""
    return pace_line_after_hours((now - sample.window_started_at) / HOUR, multiple)


def pace_line_after_hours(hours_passed: float, multiple: float) -> float:
    """`multiple` times the even pace `hours_passed` hours after the start of the week, at most 100."""
    return min(100.0, multiple * 100 * hours_passed / HOURS_IN_A_WEEK)


def _room_refusal(allowance: Allowance) -> PacingRefusal | None:
    """Refuse when the allowance is smaller than `LAUNCH_MARGIN`."""
    if allowance.allowance >= LAUNCH_MARGIN:
        return None
    return PacingRefusal(
        check="room",
        reason=f"room: allowance {allowance.allowance:.2f}%, under the launch margin of {LAUNCH_MARGIN:g}%",
    )


def _pace_refusal(sample: Sample, allowance: Allowance, settings: UsageSettings) -> PacingRefusal | None:
    """Refuse when the week's usage plus `LAUNCH_MARGIN` passes the pace line."""
    projected = sample.seven_day_percent + LAUNCH_MARGIN
    if projected <= allowance.pace_line:
        return None
    return PacingRefusal(
        check="pace",
        reason=(
            f"pace: used {sample.seven_day_percent:g}% + the launch margin {LAUNCH_MARGIN:g}% = {projected:.2f}%, "
            f"over the pace line {allowance.pace_line:.2f}%, {settings.burst_multiple:g} times the even pace"
        ),
    )


def _limit_refusal(sample: Sample, given: PacingInput) -> PacingRefusal | None:
    """Refuse at the five-hour ceiling, and a launch on a Fable model at the Fable ceiling."""
    settings = given.settings
    if at_five_hour_ceiling(sample, given.now, settings):
        return PacingRefusal(
            check="five_hour",
            reason=f"five_hour: five-hour usage {sample.five_hour_percent:g}%, ceiling {settings.five_hour_ceiling:g}%",
        )
    fable = sample.fable_percent
    if is_fable(given.model) and fable is not None and fable >= settings.scoped_ceiling:
        return PacingRefusal(
            check="fable", reason=f"fable: Fable usage {fable:g}%, ceiling {settings.scoped_ceiling:g}%"
        )
    return None


def at_five_hour_ceiling(sample: Sample, now: datetime, settings: UsageSettings) -> bool:
    """Whether the sample's five-hour window holds `five_hour_ceiling` or more at `now`. A window
    without usage holds none, and a window whose reset came before `now` holds none either."""
    percent, resets_at = sample.five_hour_percent, sample.five_hour_resets_at
    if percent is None or (resets_at is not None and now >= resets_at):
        return False
    return percent >= settings.five_hour_ceiling


def five_hour_reason(sample: Sample, now: datetime, settings: UsageSettings) -> str:
    """The text that says that the sample's five-hour window is at its ceiling, with the sample's age
    at `now`."""
    return (
        f"five-hour window is at {sample.five_hour_percent:g}% in a sample {_minutes(now - sample.at)} minutes old, "
        f"at or over the ceiling of {settings.five_hour_ceiling:g}%"
    )


def _minutes(span: timedelta) -> int:
    return int(span / timedelta(minutes=1))
