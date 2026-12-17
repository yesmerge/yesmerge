"""The fallback of a model role whose group of models of the Google plan cannot hold one more run: a run
of `gemini-strong` runs on the model of `gemini-fast` once the week of its group holds less than one run,
or once an earlier launch of the run ended at the usage limit. Also the group of models whose week each
Gemini role spends, as the reading of `agy` names the group."""

from datetime import datetime

from yesmerge.domain.model_roles import MODEL_OF_ROLE, ModelRole
from yesmerge.models.usage import Sample

#: The group of models of the Google plan whose week and five-hour window a run of each Gemini role spends.
#: The reading of `agy` 1.5.14 on 2026-11-22 named Gemini 4 Neon and Gemini 4 Hydrogen as models of the group
#: "Gemini Models".
GROUP_OF_ROLE: dict[ModelRole, str] = {"gemini-fast": "Gemini Models", "gemini-strong": "Gemini Models"}
#: The role whose model runs a run of the key's role when the key's group cannot hold the run.
FALLBACK_OF_ROLE: dict[ModelRole, ModelRole] = {"gemini-strong": "gemini-fast"}
#: The points of the week of its group that one run of each role of `FALLBACK_OF_ROLE` takes at most. In a
#: measurement on 2026-11-22, three Neon reviewer runs took 4.34 points of the week of "Gemini
#: Models" for $4.55 of list price. The largest of the three cost $1.66, so it took about 1.6 points.
RUN_POINTS_OF_ROLE: dict[ModelRole, float] = {"gemini-strong": 1.6}
#: Why a run falls back after an earlier launch of the run that ended at the usage limit.
USAGE_LIMIT_REASON = "an earlier launch of the run ended at the usage limit"


def role_with_fallback(model: str) -> ModelRole | None:
    """The role of `FALLBACK_OF_ROLE` whose model is `model`, or None when no such role names `model`."""
    return next((role for role in FALLBACK_OF_ROLE if MODEL_OF_ROLE[role] == model), None)


def full_week_reason(role: ModelRole, week: Sample | None, now: datetime) -> str | None:
    """Why the week of the group of `role` cannot hold one more run of `role`: the sample `week` of the
    group leaves less than `RUN_POINTS_OF_ROLE` points. None for a missing sample and for a sample of a
    week that ended at or before `now`. An older sample of the same week still counts, because the used
    share of a week only grows until its reset."""
    if week is None or now >= week.seven_day_resets_at:
        return None
    left = 100 - week.seven_day_percent
    run_points = RUN_POINTS_OF_ROLE[role]
    if left >= run_points:
        return None
    return (
        f"the week of {GROUP_OF_ROLE[role]} holds {left:.1f} points in a sample of {week.at:%Y-%m-%d %H:%M} UTC, "
        f"less than the {run_points:.1f} points of one run"
    )
