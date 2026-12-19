"""The skip of a round-1 reviewer run whose vendor's week is full, or whose five-hour window reached
its ceiling. Round 1 leaves out such a run, so that the run does not end with a usage limit. Round 1
skips no Codex run at the pace line, because the Codex round-1 runs fit the week, as
the dated report `2026-11-27-codex-week-spend.md` in the maintainer's private repository measured. The
human dropped the pace line of the Gemini round-1 runs too, on 2026-11-27, without a
measure of the Gemini week. The reserve of the week stays for round 1, as `yesmerge.domain.later_reviewer` says, so the ceiling of a later round's
reviewer limits no round-1 run."""

from datetime import datetime, timedelta

from yesmerge.config import UsageSettings
from yesmerge.domain.pacing import SampleReading, at_five_hour_ceiling, five_hour_reason, stale_reason
from yesmerge.models.usage import Sample

#: The week-percent of a full week.
FULL_WEEK = 100.0


def round1_skip_reason(week: Sample | None, now: datetime, settings: UsageSettings) -> str | None:
    """Why round 1 skips the run of a vendor whose newest sample is `week`, or None when the run
    starts. Round 1 skips the run while the five-hour window holds `five_hour_ceiling` or more
    before its reset, also in a sample that is old or of a week that ended. Round 1 skips the run
    also once the week is full. A missing sample skips no run. For the full week, a sample older
    than `stale_sample_minutes` and a sample of a week that ended skip no run either."""
    if week is None:
        return None
    if at_five_hour_ceiling(week, now, settings):
        return f"its {five_hour_reason(week, now, settings)}"
    if stale_reason(SampleReading(sample=week, failure=None, settings=settings, now=now)):
        return None
    used = week.seven_day_percent
    if used < FULL_WEEK:
        return None
    age = int((now - week.at) / timedelta(minutes=1))
    return f"its week is at {used:g}% in a sample {age} minutes old, at or over a full week of {FULL_WEEK:.1f}%"
