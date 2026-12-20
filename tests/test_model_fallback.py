"""The fallback of a model role whose group of models cannot hold one more run."""

from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.domain.model_fallback import full_week_reason, role_with_fallback
from yesmerge.domain.model_roles import MODEL_OF_ROLE
from yesmerge.models.usage import Sample

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
RESET = datetime(2026, 11, 21, 5, 53, 59, tzinfo=UTC)


def gemini_models_week(percent: float, resets_at: datetime = RESET) -> Sample:
    return Sample(
        at=NOW - timedelta(hours=3),
        seven_day_percent=percent,
        seven_day_resets_at=resets_at,
        window_started_at=resets_at - timedelta(weeks=1),
        five_hour_percent=None,
        five_hour_resets_at=None,
        fable_percent=None,
        model_group="Gemini Models",
    )


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (MODEL_OF_ROLE["gemini-strong"], "gemini-strong"),
        (MODEL_OF_ROLE["gemini-fast"], None),
        ("claude-opus-5-5", None),
    ],
    ids=["gemini-strong", "gemini-fast", "claude"],
)
def test_only_the_model_of_a_role_with_a_fallback_has_one(model: str, expected: str | None) -> None:
    assert role_with_fallback(model) == expected


@pytest.mark.parametrize(
    ("week", "full"),
    [
        (None, False),
        (gemini_models_week(98.0), False),
        (gemini_models_week(98.5), True),
        (gemini_models_week(100.0), True),
        (gemini_models_week(100.0, resets_at=NOW), False),
    ],
    ids=["no-sample", "one-run-left", "less-than-one-run-left", "empty", "week-ended"],
)
def test_the_week_of_gemini_models_is_full_with_less_than_one_run_left_in_its_week(
    week: Sample | None, full: bool
) -> None:
    reason = full_week_reason("gemini-strong", week, NOW)
    assert (reason is not None) is full
    if reason is not None:
        assert reason.startswith("the week of Gemini Models holds")
