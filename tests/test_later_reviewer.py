"""The reviewer of a round after round 1, and `yesmerge review later-reviewer`, which prints it."""

from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.cli import main
from yesmerge.config import UsageSettings
from yesmerge.domain.later_reviewer import later_reviewer, named_later_reviewer
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE
from yesmerge.domain.vendors import LATER_ROUND_CLAUDE_EFFORT
from yesmerge.models.reviews import Vendor
from yesmerge.models.usage import Sample
from yesmerge.store.connection import open_database
from yesmerge.store.usage import add_usage_row

WEEK_START = datetime(2026, 9, 26, 22, 43, tzinfo=UTC)
SOL = ("codex", MODEL_OF_ROLE["codex-strong"], EFFORT_OF_ROLE["codex-strong"])
OPUS_EXTRA_HIGH = ("claude", MODEL_OF_ROLE["claude-strong"], LATER_ROUND_CLAUDE_EFFORT)


def codex_week(used: float, at: datetime = WEEK_START) -> Sample:
    return Sample(
        at=at,
        seven_day_percent=used,
        seven_day_resets_at=WEEK_START + timedelta(weeks=1),
        window_started_at=WEEK_START,
        five_hour_percent=None,
        five_hour_resets_at=None,
        fable_percent=None,
    )


def five_hour(percent: float, resets_at: datetime) -> Sample:
    """A Codex sample of a week at 10%, whose five-hour window holds `percent` until `resets_at`."""
    return codex_week(10).model_copy(update={"five_hour_percent": percent, "five_hour_resets_at": resets_at})


@pytest.mark.parametrize(
    ("sample", "hours_passed", "expected"),
    [
        (None, 24, SOL),
        (codex_week(28), 24, SOL),
        (codex_week(200 * 24 / 168), 24, OPUS_EXTRA_HIGH),
        (codex_week(57), 31.5, OPUS_EXTRA_HIGH),
        (codex_week(90), 120, SOL),
        (codex_week(95), 120, OPUS_EXTRA_HIGH),
        (codex_week(100), 120, OPUS_EXTRA_HIGH),
        (codex_week(100), 168, SOL),
        (five_hour(100, WEEK_START + timedelta(hours=25)), 24.5, OPUS_EXTRA_HIGH),
        (five_hour(79, WEEK_START + timedelta(hours=25)), 24.5, SOL),
        (five_hour(100, WEEK_START + timedelta(hours=25)), 25, SOL),
        (five_hour(100, WEEK_START + timedelta(weeks=1, hours=1)), 168, OPUS_EXTRA_HIGH),
    ],
    ids=[
        "no-sample",
        "under-the-line",
        "at-the-line",
        "over-the-line",
        "under-the-ceiling",
        "over-the-ceiling",
        "at-100",
        "week-ended",
        "five-hour-at-the-ceiling",
        "five-hour-under-the-ceiling",
        "five-hour-window-reset",
        "five-hour-at-the-ceiling-after-the-week-ended",
    ],
)
def test_sol_reviews_under_both_lines_and_opus_at_extra_high_effort_from_the_lower_line_or_the_five_hour_ceiling(
    sample: Sample | None, hours_passed: float, expected: tuple[str, str, str | None]
) -> None:
    # At hour 120 of the week the pace line stands at 100%, and the ceiling at 100% - 20% * 48/168 = 94.3%.
    settings = UsageSettings(burst_multiple=2, reserve_share=0.2, five_hour_ceiling=80)
    reviewer = later_reviewer(sample, WEEK_START + timedelta(hours=hours_passed), settings)
    assert (reviewer.vendor, reviewer.model, reviewer.effort) == expected


@pytest.mark.parametrize(
    ("five_hour_percent", "reason"),
    [
        (None, "the Codex week is at 90% in a sample 0 minutes old, at or over the lower of the pace line of 28.6% and the ceiling of 82.9%"),
        (100, "the Codex five-hour window is at 100% in a sample 0 minutes old, at or over the ceiling of 80%"),
    ],
    ids=["over-the-lower-line", "at-the-five-hour-ceiling"],
)  # fmt: skip
def test_the_command_prints_the_reviewer_on_one_line_and_the_reason_on_stderr(
    capsys: pytest.CaptureFixture[str], five_hour_percent: float | None, reason: str
) -> None:
    now = datetime.now(UTC)
    sample = Sample(
        at=now,
        seven_day_percent=90,
        seven_day_resets_at=now + timedelta(days=6),
        window_started_at=now - timedelta(days=1),
        five_hour_percent=five_hour_percent,
        five_hour_resets_at=None if five_hour_percent is None else now + timedelta(hours=1),
        fable_percent=None,
    )
    with open_database() as connection:
        add_usage_row(connection, "codex", sample)
    assert main(["review", "later-reviewer"]) == 0
    printed = capsys.readouterr()
    assert printed.out == " ".join(OPUS_EXTRA_HIGH) + "\n"
    assert printed.err == reason + "\n"


@pytest.mark.parametrize(("vendor", "expected"), [("codex", SOL), ("claude", OPUS_EXTRA_HIGH)])
def test_a_named_vendor_gets_its_later_round_model_and_effort(
    vendor: Vendor, expected: tuple[str, str, str | None]
) -> None:
    reviewer = named_later_reviewer(vendor)
    assert (reviewer.vendor, reviewer.model, reviewer.effort) == expected


def test_the_command_with_a_named_vendor_reads_no_codex_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["review", "later-reviewer", "--vendor", "codex"]) == 0
    assert capsys.readouterr().out == f"codex {MODEL_OF_ROLE['codex-strong']} {EFFORT_OF_ROLE['codex-strong']}\n"
