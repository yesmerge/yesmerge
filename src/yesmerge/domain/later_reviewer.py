"""The reviewer of a review round after round 1, which `yesmerge review launch` picks.
The strong Codex model reviews while the Codex week stays under both the pace line and the ceiling,
and the Codex five-hour window stays under its ceiling. Once the week reaches the lower of the two
lines, or the five-hour window reaches its ceiling, the strong Claude model reviews at extra-high
effort. The week's ceiling keeps the reserve of the week for the fast Codex model of round 1."""

from datetime import datetime, timedelta

from yesmerge.config import UsageSettings
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE
from yesmerge.domain.pacing import at_five_hour_ceiling, five_hour_reason, pace_line, week_reserve
from yesmerge.domain.vendors import VENDORS
from yesmerge.models import FrozenModel
from yesmerge.models.reviews import Vendor
from yesmerge.models.usage import Sample


class LaterReviewer(FrozenModel):
    """The vendor, the model and the effort of a later round's reviewer, and the reason for the choice.
    The Codex reviewer runs at the effort of its role."""

    vendor: Vendor
    model: str
    effort: str | None
    reason: str


def later_reviewer(codex_week: Sample | None, now: datetime, settings: UsageSettings) -> LaterReviewer:
    """The strong Codex model while the week of the newest Codex sample stays under the lower of two
    lines, and the strong Claude model at extra-high effort once the week reaches it. The pace line is
    `burst_multiple` times the even pace. The ceiling is 100 minus the reserve of `reserve_share`.
    Without a sample, the strong Codex model reviews. While the sample's five-hour window holds
    `five_hour_ceiling` or more before its reset, the strong Claude model reviews, also after the
    sample's week ended. After the week ended, the strong Codex model reviews in every other case. A
    week that ended between two runner passes holds no Codex use yet."""
    if codex_week is None:
        return _reviewer("codex", "no Codex sample exists yet")
    if at_five_hour_ceiling(codex_week, now, settings):
        return _reviewer("claude", f"the Codex {five_hour_reason(codex_week, now, settings)}")
    if now >= codex_week.seven_day_resets_at:
        ended = f"{codex_week.seven_day_resets_at:%Y-%m-%d %H:%M} UTC"
        return _reviewer("codex", f"the Codex week of the newest sample ended at {ended}")
    pace = pace_line(codex_week, now, settings.burst_multiple)
    ceiling = 100 - week_reserve(codex_week, now, settings.reserve_share)
    used = codex_week.seven_day_percent
    age = f"in a sample {int((now - codex_week.at) / timedelta(minutes=1))} minutes old"
    lines = f"the pace line of {pace:.1f}% and the ceiling of {ceiling:.1f}%"
    if used < min(pace, ceiling):
        return _reviewer("codex", f"the Codex week is at {used:g}% {age}, under both {lines}")
    return _reviewer("claude", f"the Codex week is at {used:g}% {age}, at or over the lower of {lines}")


def named_later_reviewer(vendor: Vendor) -> LaterReviewer:
    """The later-round reviewer of `vendor`, for a substitute and for the targeted third round, which
    name their vendor."""
    return _reviewer(vendor, f"the caller named the vendor {vendor}")


def _reviewer(vendor: Vendor, reason: str) -> LaterReviewer:
    rules = VENDORS[vendor]
    effort = rules.later_effort or EFFORT_OF_ROLE[rules.later_role]
    return LaterReviewer(vendor=vendor, model=MODEL_OF_ROLE[rules.later_role], effort=effort, reason=reason)
