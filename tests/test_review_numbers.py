"""The review numbers of `yesmerge weekly-report numbers` that are no count: the shares, the serious accepted
finding, the table *Reviewers*, the escapes per 100 merged PRs with the mark of a week that still
fills, and the cost of stage E per merged PR."""

from datetime import date, datetime, time, timedelta

import pytest

from yesmerge.domain.health import report_week, report_weeks, week_from
from yesmerge.domain.review_numbers import (
    NOT_KEPT,
    Outcome,
    escapes_per_hundred_row,
    is_filling,
    is_serious_accepted,
    named_share_rows,
    reviewers_table,
    share_row,
    stage_e_cost_row,
)
from yesmerge.models.escapes import MergedPr
from yesmerge.models.process_counts import FindingFact, ReviewerRunFact
from yesmerge.models.reviews import SERIOUS_SCORE, GateFailed, RunStatus
from yesmerge.models.usage import TokenCounts

pytestmark = pytest.mark.usefixtures("jerusalem_time")

WEEKS = report_weeks(week_from(date(2026, 10, 4)))


def merged_on(day: date, escape_count: int, work_item_id: int = 1) -> MergedPr:
    merged_at = datetime.combine(day, time(12)).astimezone()
    return MergedPr(
        work_item_id=work_item_id,
        tier="auto",
        merged_at=merged_at,
        merge_sha=None,
        escape_classes=("missed",) * escape_count,
        review_rounds=1,
    )


def test_a_week_whose_report_fell_due_less_than_14_days_before_the_read_is_marked_filling() -> None:
    merged = [merged_on(WEEKS[3].first, 1), merged_on(WEEKS[3].last, 0), merged_on(WEEKS[4].first, 2)]
    # The report of the newest week fell due at 06:00 of 2026-10-11, and the report of the week before 7 days earlier.
    read_at = datetime.combine(date(2026, 10, 18), time(12)).astimezone()
    assert escapes_per_hundred_row(WEEKS, merged, read_at)[1:] == ["-", "-", "-", "50.0", "200.0, filling"]
    assert escapes_per_hundred_row(WEEKS, merged, read_at - timedelta(days=7))[1:] == [
        "-",
        "-",
        "-",
        "50.0, filling",
        "200.0, filling",
    ]


@pytest.mark.parametrize(
    ("day", "clock"),
    [
        # Israel left daylight saving on 2026-10-25: 14 elapsed days before this read fall after the
        # report time of the week before, at 06:00 of 2026-10-18.
        (date(2026, 11, 1), time(5, 30)),
        # Israel entered daylight saving on 2026-03-27: 14 elapsed days before this read fall before
        # the report time of three weeks earlier, at 06:00 of 2026-03-22.
        (date(2026, 4, 5), time(6, 30)),
        # The hours of a Sunday before 06:00, when the newest report week ended more than a day ago.
        (date(2026, 11, 15), time(1, 43)),
    ],
)
def test_the_two_newest_report_weeks_fill_also_across_a_change_of_the_clock(day: date, clock: time) -> None:
    local_read = datetime.combine(day, clock).astimezone()
    weeks = report_weeks(report_week(local_read))
    assert [is_filling(week, local_read) for week in weeks] == [False, False, False, True, True]


def test_the_cost_of_stage_e_divides_the_priced_and_the_unpriced_tokens_by_the_merged_prs(
    pinned_opus_price: None,
) -> None:
    day = WEEKS[4].first
    merged = [merged_on(day, 0, 1), merged_on(day, 0, 2)]
    usage = {1: {"claude-opus-5-5": TokenCounts(input=1_000_000), "claude-new": TokenCounts(input=4000)}, 2: {}}
    assert stage_e_cost_row(WEEKS, merged, usage)[1:] == ["-", "-", "-", "-", "$7.50, 2 k claude-new"]


def test_a_week_with_a_pr_whose_usage_rows_are_gone_shows_that_the_usage_was_not_kept() -> None:
    merged = [merged_on(WEEKS[3].first, 0, 1), merged_on(WEEKS[4].first, 0, 2)]
    assert stage_e_cost_row(WEEKS, merged, {2: {}})[1:] == ["-", "-", "-", NOT_KEPT, "$0.00"]


def at_noon(day: date) -> datetime:
    return datetime.combine(day, time(12)).astimezone()


def test_a_share_counts_the_passed_outcomes_of_each_week_and_marks_a_week_without_outcomes() -> None:
    day = WEEKS[4].first
    outcomes = [Outcome(at_noon(day), "claude", True), Outcome(at_noon(day), "codex", False)]
    outcomes.append(Outcome(at_noon(WEEKS[3].first), "claude", False))
    assert share_row(WEEKS, "accepted share", outcomes) == ["accepted share", "-", "-", "-", "0%", "50%"]
    assert named_share_rows(WEEKS, "accepted share", outcomes) == [
        ["accepted share, claude", "-", "-", "-", "0%", "100%"],
        ["accepted share, codex", "-", "-", "-", "-", "0%"],
    ]


def finding(score: int, gate_failed: GateFailed = "none") -> FindingFact:
    return FindingFact(
        at=at_noon(WEEKS[4].first),
        vendor="claude",
        model="claude-opus-5-5",
        work_item_id=1,
        dedup_key=f"1-code-{score:02d}",
        same_defect_as=None,
        path=None,
        gate_failed=gate_failed,
        score=score,
        fix_disposition="none",
    )


@pytest.mark.parametrize(
    ("score", "gate_failed", "serious"),
    [(SERIOUS_SCORE, "none", True), (SERIOUS_SCORE - 1, "none", False), (SERIOUS_SCORE, "2", False)],
)
def test_a_serious_accepted_finding_passed_every_gate_at_the_serious_score(
    score: int, gate_failed: GateFailed, serious: bool
) -> None:
    assert is_serious_accepted(finding(score, gate_failed)) is serious


def run(status: RunStatus, duration_s: float | None) -> ReviewerRunFact:
    return ReviewerRunFact(
        at=at_noon(WEEKS[4].first), vendor="claude", model="claude-opus-5-5", status=status, duration_s=duration_s
    )


def test_a_reviewer_whose_succeeded_runs_recorded_no_seconds_has_no_median() -> None:
    table = reviewers_table([run("ok", None), run("timeout", 600)], [finding(8), finding(3, "2")])
    assert table.splitlines()[2:] == ["| claude | claude-opus-5-5 | 2 | 1 | 2 | 1 | 1 | - |"]


def test_no_reviewer_run_says_so() -> None:
    assert reviewers_table([], []) == "No reviewer ran in the five weeks."
