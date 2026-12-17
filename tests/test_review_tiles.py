"""The verdict tiles of the Reviews tab: the facts that a category chip keeps, the figure of each tile
per week and over the weeks together, and the weeks that a tile's total covers."""

from datetime import date, datetime, time, timedelta

import pytest

from yesmerge.domain.file_category import FileCategory
from yesmerge.domain.health import ReportWeek, week_from
from yesmerge.domain.review_numbers import NOT_KEPT
from yesmerge.domain.review_tiles import (
    TILE_WEEKS,
    CategoryChoice,
    TileFacts,
    TileFinding,
    TilePr,
    of_category,
    tile_weeks,
    verdict_tiles,
)
from yesmerge.models.usage import TokenCounts, UsageByModel

pytestmark = pytest.mark.usefixtures("jerusalem_time", "pinned_opus_price")

WEEKS = [week_from(date(2026, 10, 4) + timedelta(weeks=n)) for n in range(TILE_WEEKS)]
#: A read 20 days after the end of the newest week, when no week fills any longer.
LATE_READ = datetime.combine(WEEKS[-1].report_day + timedelta(days=20), time(12)).astimezone()
#: 1 M input tokens of the pinned Opus price, $15.
FIFTEEN_DOLLARS: UsageByModel = {"claude-opus-5-5": TokenCounts(input=1_000_000)}


def in_week(week: ReportWeek) -> datetime:
    return datetime.combine(week.first + timedelta(days=1), time(12)).astimezone()


def finding(category: FileCategory | None, *, accepted: bool = True, serious: bool = False) -> TileFinding:
    return TileFinding(
        at=in_week(WEEKS[1]), category=category, decision="fixed" if accepted else "gate-2", serious=serious
    )


def pr(  # noqa: PLR0913 -- each test names only the fields that it checks
    week: ReportWeek,
    *categories: FileCategory,
    rounds: int = 1,
    escapes: int = 0,
    usage: UsageByModel | None = None,
) -> TilePr:
    return TilePr(
        merged_at=in_week(week),
        categories=frozenset(categories),
        review_rounds=rounds,
        escape_classes=("missed",) * escapes,
        stage_e_usage=FIFTEEN_DOLLARS if usage is None else usage,
    )


def test_the_weeks_are_the_four_newest_report_weeks_the_oldest_first() -> None:
    sunday_evening = datetime.combine(WEEKS[-1].report_day, time(20)).astimezone()
    assert tile_weeks(sunday_evening) == WEEKS


@pytest.mark.parametrize(
    ("choice", "findings", "prs"),
    [
        ("", 4, 3),
        ("code", 2, 2),
        ("test code", 1, 1),
        ("instruction document", 1, 1),
        ("design document", 0, 0),
    ],
)
def test_a_chip_keeps_the_findings_and_the_prs_of_its_category_and_code_holds_test_code(
    choice: CategoryChoice, findings: int, prs: int
) -> None:
    facts = TileFacts(
        findings=[finding("code"), finding("test code"), finding("instruction document"), finding(None)],
        prs=[pr(WEEKS[1], "code"), pr(WEEKS[1], "test code", "instruction document"), pr(WEEKS[1])],
    )
    chosen = of_category(facts, choice)
    assert (len(chosen.findings), len(chosen.prs)) == (findings, prs)


def figures(facts: TileFacts, read_at: datetime = LATE_READ) -> dict[str, tuple[str, list[str], int]]:
    """Each tile's total, its figure of each week, and the weeks that its total covers, by its title."""
    return {
        tile.title: (tile.total.text, [point.figure.text for point in tile.points], tile.covered_weeks)
        for tile in verdict_tiles(WEEKS, facts, read_at)
    }


def test_each_tile_counts_its_week_and_the_weeks_together() -> None:
    facts = TileFacts(
        findings=[finding("code", serious=True), finding("code", serious=True), finding("code", accepted=False)],
        prs=[pr(WEEKS[1], rounds=2, escapes=1), pr(WEEKS[1]), pr(WEEKS[3], rounds=0, usage={})],
    )
    assert figures(facts) == {
        "cost of stage E per merged PR": ("$10.00", ["-", "$15.00", "-", "$0.00"], 4),
        "cost per serious finding": ("$15.00", ["-", "$15.00", "-", "-"], 4),
        "accepted share": ("67%", ["-", "67%", "-", "-"], 4),
        "PRs with a second round": ("50%", ["-", "50%", "-", "-"], 4),
        "escapes per 100 merged PRs": ("33.3", ["-", "50.0", "-", "0.0"], 4),
    }


def lost(week: ReportWeek) -> TilePr:
    """A PR merged in the week whose usage rows the prune removed."""
    return TilePr(
        merged_at=in_week(week), categories=frozenset(), review_rounds=1, escape_classes=(), stage_e_usage=None
    )


def test_a_week_without_the_usage_rows_of_a_pr_is_left_out_of_the_cost_total() -> None:
    facts = TileFacts(findings=[finding("code", serious=True)], prs=[lost(WEEKS[0]), pr(WEEKS[1]), pr(WEEKS[2])])
    tiles = figures(facts)
    assert tiles["cost of stage E per merged PR"] == ("$15.00", [NOT_KEPT, "$15.00", "$15.00", "-"], 3)
    assert tiles["cost per serious finding"] == ("$30.00", [NOT_KEPT, "$15.00", "-", "-"], 3)
    assert tiles["PRs with a second round"][2] == TILE_WEEKS
    every_week_lost = TileFacts(findings=[], prs=[lost(week) for week in WEEKS])
    assert figures(every_week_lost)["cost of stage E per merged PR"] == (NOT_KEPT, [NOT_KEPT] * TILE_WEEKS, 0)


def test_only_the_escape_tile_marks_the_weeks_that_still_fill() -> None:
    read_at = datetime.combine(WEEKS[-1].report_day + timedelta(days=1), time(12)).astimezone()
    tiles = {tile.title: tile for tile in verdict_tiles(WEEKS, TileFacts(findings=[], prs=[]), read_at)}
    assert [point.filling for point in tiles["escapes per 100 merged PRs"].points] == [False, False, True, True]
    assert not any(point.filling for point in tiles["accepted share"].points)
