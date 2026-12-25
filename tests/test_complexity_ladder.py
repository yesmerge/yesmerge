from datetime import UTC, datetime, timedelta
from itertools import count
from typing import NamedTuple

import pytest

from yesmerge.domain.complexity import (
    Ladder,
    alarms,
    budget_warning,
    cohort,
    delta_text,
    escalation_line,
    fix_growth,
    forecast_note,
    high_risk_line,
    is_high_risk,
    simplification_pass_line,
    stage_e_rerun_lines,
)
from yesmerge.models import YesMergeError
from yesmerge.models.complexity import AlarmNumbers, CheckpointKind, ComplexityCheckpoint, FileChange, FileTotals
from yesmerge.models.tier_changes import Tier

NUMBERS = AlarmNumbers()
TEST_PATHS = ("**/tests/**",)
_ids = count(1)
#: The totals of the one source file at each merge base, which every row at that base changes.
_BASE_TOTALS = {
    "b1": FileTotals(cognitive=10, cyclomatic=10, lines=100, functions=5, classes=1, parameters=9),
    "b2": FileTotals(cognitive=40, cyclomatic=40, lines=400, functions=5, classes=1, parameters=9),
}


def row(kind: CheckpointKind, cognitive: int, base: str = "b1", lines: int | None = 100) -> ComplexityCheckpoint:  # noqa: PLR0913
    """A checkpoint row, recorded one minute after the row before it. `cognitive` and `lines` are the
    whole tree's. The row's `per_file` holds one source file that carries the change from its totals
    at `base`, and one test file whose change no source number counts."""
    number = next(_ids)
    head = FileTotals(cognitive=cognitive, cyclomatic=cognitive, lines=lines, functions=5, classes=1, parameters=9)
    per_file = {
        "src/app.py": FileChange(base=_BASE_TOTALS[base], head=head),
        "tests/test_app.py": FileChange(base=FileTotals(cognitive=1), head=FileTotals(cognitive=9)),
    }
    return ComplexityCheckpoint(
        id=number,
        work_item_id=1,
        kind=kind,
        label="" if kind == "feature" else f"label{number}",
        base_sha=base,
        head_sha=f"head{number}",
        recorded_at=datetime(2026, 9, 25, tzinfo=UTC) + timedelta(minutes=number),
        cognitive_src=cognitive,
        cognitive_tests=0,
        cyclomatic_src=cognitive,
        source_lines=lines,
        source_functions=0,
        source_classes=0,
        source_parameters=0,
        per_file=per_file,
    )


def ladder(*rows: ComplexityCheckpoint) -> Ladder:
    return Ladder.of(rows, TEST_PATHS)


def test_the_cohort_is_the_merge_base_of_the_newest_feature_or_round_row() -> None:
    feature, fix = row("feature", 20), row("review_fix", 22)
    round_one, round_two = row("review_round", 55, base="b2"), row("review_round", 57, base="b2")
    assert cohort([feature, fix]) == [feature, fix]
    assert cohort([feature, fix, round_one, round_two]) == [round_one, round_two]


@pytest.mark.parametrize("kinds", [(), ("review_fix",)], ids=["no-row", "only-a-fix"])
def test_rows_without_a_feature_or_round_row_are_refused(kinds: tuple[CheckpointKind, ...]) -> None:
    with pytest.raises(YesMergeError, match="no feature or review_round checkpoint"):
        ladder(*(row(kind, 20) for kind in kinds))


def test_the_ladder_splits_the_feature_from_each_review_round() -> None:
    found = ladder(row("feature", 30), row("review_fix", 33), row("review_round", 35), row("review_round", 32))
    assert (found.budget_operand, found.feature_delta, found.round_deltas, found.review_total) == (22, 20, [5, -3], 2)
    assert found.fix_ratio == pytest.approx(0.1)


def test_a_new_feature_row_starts_the_review_split_again() -> None:
    found = ladder(row("feature", 30), row("review_round", 40), row("feature", 45), row("review_round", 47))
    assert (found.feature_delta, found.round_deltas, found.review_total, found.budget_operand) == (35, [2], 2, 37)


def test_rounds_without_a_feature_row_cannot_be_split() -> None:
    found = ladder(row("review_round", 55, base="b2"))
    assert (found.feature_delta, found.round_deltas, found.review_total, found.fix_ratio) == (None, None, None, None)
    assert found.budget_operand == 15


@pytest.mark.parametrize(
    ("feature", "head", "expected"),
    [
        (30, 37, None),
        (30, 38, "⚠ review fixes cost +8 cognitive (40% of the feature) — at or above the floor of 8 and past 20%"),
        (60, 70, None),
        (10, 18, "⚠ review fixes cost +8 cognitive (ratio n/a — the feature added none) — at or above the floor of 8"),
    ],
    ids=["below-the-floor", "past-the-ratio", "within-the-ratio", "feature-added-none"],
)
def test_the_review_fix_alarm(feature: int, head: int, expected: str | None) -> None:
    found = ladder(row("feature", feature), row("review_round", head))
    assert alarms(found, "human", NUMBERS)[:1] == ([] if expected is None else [expected])


OVER_THE_BUDGET = (
    "⚠ head − baseline +31 cognitive — over the tier-auto budget of 30: "
    "run a simplification pass and record the head again before merging"
)


@pytest.mark.parametrize(
    ("tier", "head", "expected"),
    [("auto", 41, OVER_THE_BUDGET), ("auto", 40, None), ("human", 90, None), (None, 90, None)],
    ids=["over", "at-the-budget", "tier-b", "no-tier"],
)
def test_the_budget_warning_serves_tier_auto(tier: Tier | None, head: int, expected: str | None) -> None:
    assert budget_warning(ladder(row("feature", head)), tier, 30) == expected


@pytest.mark.parametrize(
    ("tier", "heads", "fires"),
    [
        ("human", [55], True),
        ("human", [55, 60], False),
        ("human", [55, 40, 58], True),
        ("auto", [55], False),
        (None, [55], False),
    ],
    ids=["crossing", "staying-above", "climbing-back", "tier-a", "no-tier"],
)
def test_the_size_smell_fires_when_a_tier_human_head_crosses_it(
    tier: Tier | None, heads: list[int], fires: bool
) -> None:
    rows = [row("feature", heads[0]), *(row("review_round", head) for head in heads[1:])]
    smells = [text for text in alarms(ladder(*rows), tier, NUMBERS) if "size smell" in text]
    assert smells == (
        [f"⚠ head − baseline {heads[-1] - 10:+d} cognitive — at or above the size smell of 45 for tier {tier}"]
        if fires
        else []
    )


def with_code_lines(checkpoint: ComplexityCheckpoint, head_code_lines: int | None) -> ComplexityCheckpoint:
    """The row with 100 code lines in its source file at the merge base and `head_code_lines` at the head."""
    change = checkpoint.per_file["src/app.py"]
    with_code = FileChange(
        base=change.base.model_copy(update={"code_lines": 100}),
        head=change.head.model_copy(update={"code_lines": head_code_lines}),
    )
    return checkpoint.model_copy(update={"per_file": {**checkpoint.per_file, "src/app.py": with_code}})


@pytest.mark.parametrize(
    ("forecast", "head_code_lines", "expected"),
    [
        (100, 190, "forecast 100 code lines, built +90 (0.90x)"),
        (100, 250, "⚠ forecast 100 code lines, built +150 (1.50x) — at or above 1.5x"),
        (200, 399, "forecast 200 code lines, built +299 (<1.50x)"),
        (0, 100, "forecast 0 code lines, built +0"),
        (0, 101, "⚠ forecast 0 code lines, built +1 — any growth past a forecast of 0"),
        (100, None, "forecast 100 code lines, built unavailable"),
    ],
    ids=["under", "at-the-multiple", "just-under-the-multiple", "zero", "past-zero", "unrecorded"],
)
def test_the_forecast_note_counts_the_code_lines(forecast: int, head_code_lines: int | None, expected: str) -> None:
    """The source file keeps its 100 lines in all, so only the code lines can move the note."""
    found = ladder(with_code_lines(row("feature", 20, lines=100), head_code_lines))
    assert forecast_note(found, forecast, 1.5) == expected


def test_the_growth_of_a_fix_names_every_number() -> None:
    before = row("feature", 20, lines=100).model_copy(update={"other_line_growth": 30})
    after = row("review_fix", 17, lines=112)
    source = after.per_file["src/app.py"]
    grown = source.head.model_copy(update={"functions": 7, "classes": 2, "parameters": 12})
    after = after.model_copy(
        update={
            "other_line_growth": 25,
            "per_file": {**after.per_file, "src/app.py": FileChange(base=source.base, head=grown)},
        }
    )
    assert fix_growth(before, after, TEST_PATHS) == (
        "+12 lines, +2 functions, +1 classes, +3 parameters, -5 lines in files other than Python, "
        "-3 cognitive, -3 cyclomatic (src)"
    )
    unrecorded = row("feature", 20, lines=None)
    assert fix_growth(unrecorded, after, TEST_PATHS).startswith("unavailable lines, +2 functions")
    assert "unavailable lines in files other than Python, -3 cognitive" in fix_growth(unrecorded, after, TEST_PATHS)


def test_a_fix_after_a_row_of_an_older_meter_moves_no_number_that_the_fix_leaves() -> None:
    """An older YesMerge also measured `docs/history/`, so the round's totals
    hold 1442 lines, 65 functions and 292 cognitive that the fix's totals lack. The fix changed only a
    test file, and the per-file counts of an older row lack the functions, the classes and the
    parameters."""
    old_meter = FileTotals(cognitive=10, cyclomatic=10, lines=100)
    round_row = row("review_round", 20)
    round_row = round_row.model_copy(
        update={
            "cognitive_src": 6979,
            "source_lines": 53150,
            "source_functions": 2967,
            "per_file": {
                "src/app.py": FileChange(
                    base=old_meter, head=old_meter.model_copy(update={"cognitive": 20, "cyclomatic": 20})
                )
            },
        }
    )
    fix_row = row("review_fix", 20).model_copy(
        update={"cognitive_src": 6687, "source_lines": 51708, "source_functions": 2902}
    )
    assert fix_growth(round_row, fix_row, TEST_PATHS) == (
        "+0 lines, unavailable functions, unavailable classes, unavailable parameters, "
        "unavailable lines in files other than Python, +0 cognitive, +0 cyclomatic (src)"
    )
    measuring_one_more_folder = fix_row.model_copy(update={"cognitive_src": 7279})
    assert escalation_line(round_row, measuring_one_more_folder, TEST_PATHS) is None


@pytest.mark.parametrize(
    ("after", "escalated"), [(24, False), (25, True), (10, False)], ids=["below", "at-five", "falling"]
)
def test_a_fix_that_raises_the_cognitive_complexity_by_five_or_more_is_escalated(after: int, escalated: bool) -> None:
    found = escalation_line(row("feature", 20), row("review_fix", after), TEST_PATHS)
    assert found == (
        "escalate the finding: the fix raises the source cognitive complexity by 5 or more" if escalated else None
    )


class PassCase(NamedTuple):
    feature: tuple[int, int | None]
    round: tuple[int, int | None]
    label: str = "round1"


@pytest.mark.parametrize(
    ("case", "due"),
    [
        (PassCase(feature=(20, 110), round=(21, 125)), True),
        (PassCase(feature=(20, 130), round=(21, 140)), False),
        (PassCase(feature=(30, 150), round=(38, 155)), True),
        (PassCase(feature=(20, 80), round=(21, 83)), True),
        (PassCase(feature=(20, 80), round=(21, 79)), False),
        (PassCase(feature=(20, 110), round=(21, None)), False),
        (PassCase(feature=(20, None), round=(21, 125)), False),
        (PassCase(feature=(20, 110), round=(21, 125), label="round1-simplified"), False),
    ],
    ids=[
        "more-lines-than-the-feature",
        "fewer-lines-than-the-feature",
        "the-review-fix-alarm",
        "lines-after-a-feature-that-removed-lines",
        "fewer-lines-after-a-feature-that-removed-lines",
        "lines-unavailable",
        "feature-lines-unavailable",
        "after-the-pass",
    ],
)
def test_a_simplification_pass_is_due_when_the_review_fixes_outgrow_the_feature(case: PassCase, due: bool) -> None:
    feature = row("feature", case.feature[0], lines=case.feature[1])
    review_round = row("review_round", case.round[0], lines=case.round[1]).model_copy(update={"label": case.label})
    assert simplification_pass_line(ladder(feature, review_round), NUMBERS) == (
        "run one simplification pass over the review fixes, then run the checkpoint again with "
        "`--kind review_round --label round1-simplified`"
        if due
        else None
    )


def test_no_simplification_pass_is_due_at_a_feature_head() -> None:
    assert simplification_pass_line(ladder(row("feature", 20, lines=180)), NUMBERS) is None
    feature_that_added_none = ladder(row("feature", 10))
    assert simplification_pass_line(feature_that_added_none, AlarmNumbers(review_fix_floor=0)) is None


def test_no_simplification_pass_is_due_for_rounds_without_a_feature_row() -> None:
    assert simplification_pass_line(ladder(row("review_round", 21, lines=125)), NUMBERS) is None


@pytest.mark.parametrize(
    ("rows", "feature_delta"),
    [
        ((), None),
        ((("review_fix", 30, "b1"),), None),
        ((("review_round", 55, "b2"),), None),
        ((("feature", 19, "b1"),), None),
        ((("feature", 20, "b1"),), 10),
        ((("feature", 25, "b1"), ("review_round", 19, "b1")), 15),
        ((("feature", 25, "b1"), ("feature", 49, "b2")), None),
    ],
    ids=[
        "no-row",
        "only-a-fix",
        "no-feature-row",
        "feature-added-nine",
        "feature-added-ten",
        "fixes-after-a-high-risk-feature",
        "newest-feature-at-a-new-base-added-nine",
    ],
)
def test_a_feature_row_that_adds_ten_or_more_marks_a_high_risk_pr(
    rows: tuple[tuple[CheckpointKind, int, str], ...], feature_delta: int | None
) -> None:
    """`feature_delta` is the delta of a high-risk feature row, and None when the rows mark no high-risk PR."""
    built = [row(kind, cognitive, base) for kind, cognitive, base in rows]
    assert is_high_risk(built, TEST_PATHS) is (feature_delta is not None)
    if not any(kind in {"feature", "review_round"} for kind, _, _ in rows):
        return
    assert high_risk_line(ladder(*built)) == (
        None
        if feature_delta is None
        else f"high-risk PR: the feature raised the source cognitive complexity by +{feature_delta}, 10 or more, so "
        "round 2 of stage E runs when round 1 holds an accepted finding of any score"
    )


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ((), "no checkpoint"),
        ((("review_fix", 10, "b1"),), "no checkpoint"),
        ((("feature", 14, "b1"), ("review_round", 12, "b1")), "+2"),
        ((("feature", 14, "b1"), ("feature", 44, "b2")), "+4"),
        ((("feature", 7, "b1"),), "-3"),
        ((("feature", 10, "b1"),), "0"),
    ],
)
def test_the_history_shows_head_minus_baseline_or_why_there_is_none(
    rows: tuple[tuple[CheckpointKind, int, str], ...], expected: str
) -> None:
    assert delta_text([row(kind, cognitive, base=base) for kind, cognitive, base in rows], TEST_PATHS) == expected


def test_the_lines_since_the_approved_head_count_each_head_against_its_own_merge_base() -> None:
    approved = row("feature", 20, lines=130)
    rows = [approved, row("review_round", 45, base="b2", lines=442)]
    assert stage_e_rerun_lines(rows, approved.head_sha, TEST_PATHS).splitlines()[0] == (
        f"net source lines since the approved head {approved.head_sha}: +12"
    )


@pytest.mark.parametrize(
    ("net", "verdict"),
    [
        (50, "no, +50 is within +50 and -50"),
        (51, "yes, +51 is more than +50 or fewer than -50"),
        (-50, "no, -50 is within +50 and -50"),
        (-51, "yes, -51 is more than +50 or fewer than -50"),
    ],
)
def test_stage_e_reruns_only_beyond_fifty_net_source_lines_since_the_approved_head(net: int, verdict: str) -> None:
    approved = row("feature", 20, lines=130)
    rows = [approved, row("review_round", 20, lines=130 + net)]
    assert stage_e_rerun_lines(rows, approved.head_sha, TEST_PATHS).splitlines() == [
        f"net source lines since the approved head {approved.head_sha}: {net:+d}",
        f"stage E reruns: {verdict}",
    ]


@pytest.mark.parametrize(
    ("approved_lines", "approved_head"), [(130, "other"), (None, None)], ids=["no-row", "no-count"]
)
def test_the_lines_since_the_approved_head_are_unavailable_without_a_count_there(
    approved_lines: int | None, approved_head: str | None
) -> None:
    approved = row("feature", 20, lines=approved_lines)
    rows = [approved, row("review_round", 25, lines=150)]
    head = approved_head or approved.head_sha
    expected = (
        f"net source lines since the approved head {head[:8]}: unavailable, no feature or review_round checkpoint "
        "counted the source lines of the approved head and of the newest head\nstage E reruns: yes, the count is unavailable"
    )
    assert stage_e_rerun_lines(rows, head, TEST_PATHS) == expected
