"""The pacing rule, the launch blocks of the store, and `yesmerge usage allowance`."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.cli import main
from yesmerge.cli.usage import pacing_now
from yesmerge.config import UsageSettings
from yesmerge.domain.model_roles import MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.domain.pacing import PacingInput, launch_limit, pace_line, pacing_rule
from yesmerge.models.usage import FailedRow, LaunchBlockScope, Sample
from yesmerge.models.work import Claim, Intake
from yesmerge.store.connection import open_database
from yesmerge.store.usage import add_usage_row, close_launch_blocks, open_launch_block, open_launch_blocks
from yesmerge.store.work import claim

#: A Monday 01:00 UTC, two days before the weekly reset.
NOW = datetime(2026, 9, 28, 1, 0, tzinfo=UTC)
RESET = NOW + timedelta(days=2)
SETTINGS = UsageSettings()
STRONG = "claude-opus-5-5"
FABLE = "claude-fable-5-1"
INTAKE = Intake(tier="auto", criterion="criterion 1: a task of an approved design and plan")
RATE_LIMITED = FailedRow(at=NOW - timedelta(minutes=3), kind="rate_limited")
RATE_LIMITED_REASON = (
    "rate_limited: a Claude usage reading 3 minutes ago failed with rate_limited, and no sample came after it, "
    "so the subscription's limit is spent"
)


def a_sample(  # noqa: PLR0913
    week: float = 50.0, five_hour: float | None = None, fable: float | None = None, age: timedelta = timedelta(0)
) -> Sample:
    return Sample(
        at=NOW - age,
        seven_day_percent=week,
        seven_day_resets_at=RESET,
        window_started_at=RESET - timedelta(weeks=1),
        five_hour_percent=five_hour,
        five_hour_resets_at=None,
        fable_percent=fable,
    )


def early_sample(week: float, hours_passed: float) -> Sample:
    """A sample of `week` percent, in a week that started `hours_passed` hours before `NOW`."""
    started = NOW - timedelta(hours=hours_passed)
    return a_sample(week=week).model_copy(
        update={"window_started_at": started, "seven_day_resets_at": started + timedelta(weeks=1)}
    )


def given(  # noqa: PLR0913 -- one model of the four values of a case would serve only this helper
    sample: Sample | None,
    *,
    model: str = STRONG,
    failure: FailedRow | None = None,
    now: datetime = NOW,
) -> PacingInput:
    """The input of the rule. A failed row of the kind `rate_limited` is the newest such row too."""
    rate_limited = failure if failure is not None and failure.kind == "rate_limited" else None
    return PacingInput(
        sample=sample,
        failure=failure,
        rate_limited=rate_limited,
        settings=SETTINGS,
        now=now,
        model=model,
    )


def refusal_of(pacing: PacingInput) -> str | None:
    refusal = pacing_rule(pacing).refusal
    return None if refusal is None else refusal.reason


@pytest.mark.parametrize(
    ("pacing", "expected"),
    [
        (given(a_sample(age=timedelta(minutes=60))), None),
        # The reserve of the two days left is 20% times 2/7, so 94.2% leaves 0.09%.
        (given(a_sample(week=94.2)), "room: allowance 0.09%, under the launch margin of 0.2%"),
        (given(a_sample(week=94.0)), None),
        (
            # A day into the week the pace line is 2 times 100% times 24/168.
            given(early_sample(28.5, hours_passed=24)),
            "pace: used 28.5% + the launch margin 0.2% = 28.70%, over the pace line 28.57%, 2 times the even pace",
        ),
        (given(early_sample(28.3, hours_passed=24)), None),
        (
            given(early_sample(0.0, hours_passed=0)),
            "pace: used 0% + the launch margin 0.2% = 0.20%, over the pace line 0.00%, 2 times the even pace",
        ),
        (given(a_sample(five_hour=80.0)), "five_hour: five-hour usage 80%, ceiling 80%"),
        (given(a_sample(five_hour=79.0)), None),
        (given(a_sample(five_hour=100.0).model_copy(update={"five_hour_resets_at": NOW})), None),
        (given(a_sample(fable=90.0), model=FABLE), "fable: Fable usage 90%, ceiling 90%"),
        (given(a_sample(fable=90.0), model=STRONG), None),
        (given(a_sample(fable=None), model=FABLE), None),
        (given(a_sample(week=99.0, five_hour=95.0)), "room: allowance -4.71%, under the launch margin of 0.2%"),
        (given(a_sample(week=94.2), failure=RATE_LIMITED), RATE_LIMITED_REASON),
        (given(a_sample(), failure=FailedRow(at=NOW - timedelta(minutes=3), kind="network")), None),
    ],
    ids=[
        "sample-at-the-greatest-age",
        "no-room",
        "room-for-the-margin",
        "over-the-pace-line",
        "under-the-pace-line",
        "the-week-just-started",
        "five-hour-ceiling",
        "under-the-five-hour-ceiling",
        "five-hour-window-reset",
        "fable-ceiling",
        "fable-ceiling-spares-another-model",
        "no-fable-limit",
        "room-refuses-before-five-hour",
        "rate-limited-refuses-before-room",
        "a-network-failure-refuses-nothing",
    ],
)
def test_the_rule_reports_the_first_refusal_with_its_numbers(pacing: PacingInput, expected: str | None) -> None:
    assert refusal_of(pacing) == expected


@pytest.mark.parametrize(
    ("pacing", "reason"),
    [
        (given(None), "stale: no sample yet"),
        (
            given(None, failure=FailedRow(at=NOW - timedelta(minutes=4), kind="network")),
            "stale: no sample yet; the newest failed row, network, was 4 minutes ago",
        ),
        (
            given(a_sample(week=99.0, age=timedelta(minutes=61))),
            "stale: the newest sample is 61 minutes old, over 60 minutes",
        ),
        (
            given(a_sample(week=99.0), now=RESET + timedelta(minutes=7)),
            "stale: the week ended 7 minutes ago, and no sample of the new week exists",
        ),
    ],
    ids=["no-sample", "no-sample-after-a-failed-row", "old-sample", "week-ended"],
)
def test_a_stale_sample_refuses_no_launch_and_says_why(pacing: PacingInput, reason: str) -> None:
    result = pacing_rule(pacing)
    assert (result.refusal, result.allowance, result.stale_reason) == (None, None, reason)


@pytest.mark.parametrize(
    ("sample", "stale"),
    [
        (None, "stale: no sample yet; the newest failed row, rate_limited, was 3 minutes ago"),
        (
            a_sample(week=99.0, age=timedelta(minutes=61)),
            "stale: the newest sample is 61 minutes old, over 60 minutes; "
            "the newest failed row, rate_limited, was 3 minutes ago",
        ),
    ],
    ids=["no-sample", "old-sample"],
)
def test_a_rate_limited_row_refuses_on_a_stale_sample_and_computes_no_allowance(
    sample: Sample | None, stale: str
) -> None:
    result = pacing_rule(given(sample, failure=RATE_LIMITED))
    refusal = result.refusal
    assert refusal is not None
    assert (refusal.check, refusal.reason, result.allowance, result.stale_reason) == (
        "rate_limited",
        RATE_LIMITED_REASON,
        None,
        stale,
    )


@pytest.mark.parametrize(
    ("hours_passed", "check"), [(10, "pace"), (60, "pace"), (120, "room")], ids=["early", "pace-line", "ceiling"]
)
def test_a_launch_starts_just_below_the_launch_limit_and_is_refused_just_above_it(
    hours_passed: float, check: str
) -> None:
    limit = launch_limit(hours_passed, SETTINGS)
    assert refusal_of(given(early_sample(week=limit - 0.01, hours_passed=hours_passed))) is None
    above = pacing_rule(given(early_sample(week=limit + 0.01, hours_passed=hours_passed))).refusal
    assert above is not None
    assert above.check == check


def test_the_reserve_shrinks_with_the_week_and_the_allowance_is_what_the_reserve_leaves() -> None:
    result = pacing_rule(given(a_sample(week=50.0)))
    assert result.allowance is not None
    # 20% of the two days left of the week's seven.
    assert result.allowance.reserve == pytest.approx(20 * 2 / 7)
    assert result.allowance.allowance == pytest.approx(100 - 50 - 20 * 2 / 7)
    # The week started 120 hours ago, so twice the even pace passes 100.
    assert result.allowance.pace_line == 100


def test_an_overspent_week_has_a_negative_allowance_and_a_stale_sample_gives_none() -> None:
    overspent = pacing_rule(given(a_sample(week=100.0))).allowance
    assert overspent is not None
    assert overspent.allowance < 0
    assert pacing_rule(given(None)).allowance is None


MACHINE_SCOPE = LaunchBlockScope(cause="pace", project_id=None, branch=None)
BRANCH_SCOPE = LaunchBlockScope(cause="fable", project_id=1, branch="widget/T1")


def blocks(connection: sqlite3.Connection) -> list[tuple[object, ...]]:
    return connection.execute(
        "SELECT cause, project_id, branch, reason, started_at, ended_at FROM launch_blocks ORDER BY id"
    ).fetchall()


def test_a_block_opens_once_for_its_scope_and_closes_at_a_pass_that_its_cause_did_not_refuse(
    connection: sqlite3.Connection,
) -> None:
    assert open_launch_block(connection, MACHINE_SCOPE, "pace: first", NOW)
    assert not open_launch_block(connection, MACHINE_SCOPE, "pace: second", NOW + timedelta(minutes=5))
    open_launch_block(connection, BRANCH_SCOPE, "fable: first", NOW)
    assert [block.reason for block in open_launch_blocks(connection)] == ["pace: first", "fable: first"]

    close_launch_blocks(connection, [BRANCH_SCOPE], NOW + timedelta(minutes=10))
    assert blocks(connection) == [
        ("pace", None, None, "pace: first", "2026-09-28T01:00:00.000000+00:00", "2026-09-28T01:10:00.000000+00:00"),
        ("fable", 1, "widget/T1", "fable: first", "2026-09-28T01:00:00.000000+00:00", None),
    ]
    open_launch_block(connection, MACHINE_SCOPE, "pace: again", NOW + timedelta(minutes=15))
    assert [block.reason for block in open_launch_blocks(connection)] == ["fable: first", "pace: again"]


def test_a_network_row_after_a_rate_limited_row_keeps_the_refusal_until_the_next_sample() -> None:
    now = datetime.now(UTC)
    with open_database() as connection:
        add_usage_row(connection, "claude", a_sample(week=20.0).model_copy(update={"at": now - timedelta(minutes=9)}))
        add_usage_row(connection, "claude", FailedRow(at=now - timedelta(minutes=6), kind="rate_limited"))
        add_usage_row(connection, "claude", FailedRow(at=now - timedelta(minutes=3), kind="network"))
        refused = pacing_now(connection, SETTINGS, STRONG, now).refusal
        add_usage_row(connection, "claude", a_sample(week=20.0).model_copy(update={"at": now - timedelta(minutes=1)}))
        lifted = pacing_now(connection, SETTINGS, STRONG, now).refusal
    assert refused is not None
    assert refused.check == "rate_limited"
    assert lifted is None


def test_the_rule_reads_the_claude_sample_when_a_codex_row_is_newer() -> None:
    now = datetime.now(UTC)
    with open_database() as connection:
        add_usage_row(connection, "claude", a_sample(week=20.0).model_copy(update={"at": now - timedelta(minutes=5)}))
        codex = a_sample(week=99.0).model_copy(update={"at": now - timedelta(minutes=1), "fable_percent": None})
        add_usage_row(connection, "codex", codex)
        result = pacing_now(connection, SETTINGS, STRONG, now)
    assert result.sample is not None
    assert result.sample.seven_day_percent == 20.0


@pytest.mark.usefixtures("usage_allows")
def test_the_allowance_command_prints_the_rule_for_the_model_and_writes_nothing(
    connection: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    claim(
        connection,
        Claim(
            project_id=1,
            branch="widget/T1",
            session_id="worker-1",
            acquired_by="runner",
            at=datetime.now(UTC),
            intake=INTAKE,
        ),
    )
    before = connection.execute("SELECT count(*) FROM usage_samples").fetchone()
    assert main(["usage", "allowance", "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["model"] == MODEL_OF_ROLE[WORKER_ROLE]
    assert printed["refusal"] is None
    # A running worker takes nothing from the allowance.
    assert printed["allowance"]["allowance"] == pytest.approx(100 - 10 - 20 * 3 / 7, abs=0.01)
    assert main(["usage", "allowance", "--json", "--model", FABLE]) == 0
    assert json.loads(capsys.readouterr().out)["model"] == FABLE
    assert connection.execute("SELECT count(*) FROM usage_samples").fetchone() == before
    assert connection.execute("SELECT count(*) FROM launch_blocks").fetchone() == (0,)


@pytest.mark.parametrize(
    ("hours_passed", "multiple", "line"),
    [(0, 2, 0.0), (24, 2, 200 * 24 / 168), (84, 2, 100.0), (120, 2, 100.0), (84, 1, 50.0)],
    ids=["week-start", "one-day", "half-week-at-two-times", "capped-at-100", "half-week-at-even-pace"],
)
def test_the_pace_line_rises_at_the_multiple_of_the_even_pace_up_to_100(
    hours_passed: int, multiple: float, line: float
) -> None:
    sample = a_sample()
    at = sample.window_started_at + timedelta(hours=hours_passed)
    assert pace_line(sample, at, multiple) == pytest.approx(line)
