"""`yesmerge escapes`: the counts of the repairs of the project of the current checkout in the
period, and one line per escape with the tier of its causing PR."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from sample_rows import insert

from yesmerge.cli import main
from yesmerge.domain.display import local_day
from yesmerge.models.escapes import EscapeLine, NewEscape
from yesmerge.models.tier_changes import NewTierChange
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.store.escapes import add_escape
from yesmerge.store.rows import utc_text
from yesmerge.store.tier_changes import add_tier_change
from yesmerge.store.transaction import write_transaction
from yesmerge.store.work import add_work_item, set_pr_number

NOW = datetime.now(UTC)
STARTED = utc_text(NOW)
AUTO = Intake(tier="auto", criterion="criterion 1: a task of an approved design and plan")
#: The finding on causing PR 370 that named the defect of repair PR 403.
FINDING = "https://github.com/acme/widget/pull/370#discussion_r1"
#: Each repair PR, the days before the test began that the PR merged, and its escape line. The line of
#: repair PR 408 was recorded before the review class.
REPAIRS = (
    (402, 1, EscapeLine(introduced_pr=366, stage="D", cause="failure-path", review_class="missed")),
    (403, 2, EscapeLine(introduced_pr=370, stage="C", cause="no-test", review_class="declined", finding_url=FINDING)),
    (404, 3, EscapeLine(introduced_pr=371, stage="D", cause="failure-path", review_class="missed")),
    (405, 4, EscapeLine()),
    (
        406,
        5,
        EscapeLine(introduced_pr=372, stage="B", cause="other", cause_note="a stale cache", review_class="fix-caused"),
    ),
    (407, 40, EscapeLine(introduced_pr=373, stage="A", cause="requirement", review_class="unseen")),
    (408, 6, EscapeLine(introduced_other_repo_pr="acme/gadget#12", stage="D", cause="no-test")),
    (409, 45, EscapeLine(introduced_pr=366, stage="E", cause="weak-test", review_class="none")),
)


def work_item_of_pr(connection: sqlite3.Connection, pr: int) -> int:
    """A work item with the tier auto that carries PR `pr`."""
    item = add_work_item(connection, NewWorkItem(project_id=1, branch=f"branch-{pr}", intake=AUTO, at=NOW))
    assert item is not None
    set_pr_number(connection, item, pr)
    return item.id


@pytest.fixture
def repairs(database: sqlite3.Connection) -> None:
    """The rows of `REPAIRS`. Causing PR 366 moved from tier auto to tier human, PR 371 holds tier
    auto, PR 372 has a work item without a tier, PR 370 has no work item and PR acme/gadget#12 is of
    another repository. PRs 366 and 371 merged 10 days ago, PR 380 of tier auto with no escape
    merged 3 days ago, and PR 372 merged 50 days ago. Each repair PR has a work item without a tier."""
    demoted = work_item_of_pr(database, 366)
    add_tier_change(database, NewTierChange(work_item_id=demoted, tier="human", cause="list-item", reason="", at=NOW))
    auto = work_item_of_pr(database, 371)
    untiered_work_item_id = 1372
    insert(
        database,
        "work_items",
        {"id": untiered_work_item_id, "project_id": 1, "branch": "untiered", "pr_number": 372, "started_at": STARTED},
    )
    for pr, days_ago, line in REPAIRS:
        add_repair(database, pr, NOW - timedelta(days=days_ago), line)
    for work_item_id, days_ago in (
        (demoted, 10),
        (auto, 10),
        (work_item_of_pr(database, 380), 3),
        (untiered_work_item_id, 50),
    ):
        add_delivery(database, work_item_id, NOW - timedelta(days=days_ago))


def add_delivery(connection: sqlite3.Connection, work_item_id: int, merged_at: datetime) -> None:
    """A delivery of the work item that merged at `merged_at`."""
    insert(
        connection,
        "deliveries",
        {"work_item_id": work_item_id, "evaluated_head": "abc", "stage": 4, "merged_at": utc_text(merged_at)},
    )


def add_repair(connection: sqlite3.Connection, pr: int, merged_at: datetime, line: EscapeLine) -> None:  # noqa: PLR0913
    """The work item of repair PR `pr`, its delivery that merged at `merged_at`, and the row of its escape line."""
    insert(
        connection,
        "work_items",
        {"id": pr, "project_id": 1, "branch": f"repair-{pr}", "pr_number": pr, "started_at": STARTED},
    )
    add_delivery(connection, pr, merged_at)
    with write_transaction(connection):
        add_escape(connection, NewEscape(**line.model_dump(), work_item_id=pr))


def day(days_ago: int) -> str:
    return local_day(NOW - timedelta(days=days_ago))


@pytest.mark.usefixtures("repairs")
def test_the_command_counts_the_repairs_of_the_period_and_lists_each_escape_the_newest_first(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["escapes"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"acme/widget, {day(28)} to {day(0)}",
        "repairs 6, escapes 5, no escape 1",
        "escape rate per tier, the share of the PRs merged in the period that caused an escape:",
        "  auto: PRs 2, escapes 1, PRs with an escape 1, rate 50.0%",
        "  human: PRs 1, escapes 2, PRs with an escape 1, rate 100.0%",
        "  unknown: PRs 6, escapes 0, PRs with an escape 0, rate 0.0%",
        "by cause: failure-path 2, no-test 2, other 1",
        "by stage: B 1, C 1, D 3",
        "by review class: declined 1, fix-caused 1, missed 2, not recorded 1",
        "by tier: auto 1, human 1, unknown 3",
        f"#402  introduced by #366  stage D  cause failure-path  review missed  tier human  merged {day(1)}",
        f"#403  introduced by #370  stage C  cause no-test  review declined {FINDING}  tier unknown  merged {day(2)}",
        f"#404  introduced by #371  stage D  cause failure-path  review missed  tier auto  merged {day(3)}",
        f"#406  introduced by #372  stage B  cause other: a stale cache  review fix-caused  tier unknown  merged {day(5)}",
        f"#408  introduced by acme/gadget#12  stage D  cause no-test  review not recorded  tier unknown  merged {day(6)}",
    ]


@pytest.mark.usefixtures("repairs")
def test_the_days_set_the_period(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["escapes", "--days", "60"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == [f"acme/widget, {day(60)} to {day(0)}", "repairs 8, escapes 7, no escape 1"]
    assert lines[5:7] == [
        "  unknown: PRs 9, escapes 1, PRs with an escape 1, rate 11.1%",
        "by cause: failure-path 2, no-test 2, requirement 1, weak-test 1, other 1",
    ]
    assert lines[-1] == f"#409  introduced by #366  stage E  cause weak-test  review none  tier human  merged {day(45)}"


def test_a_period_of_repairs_without_an_escape_prints_the_counts_and_the_rate_of_the_repairs(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_repair(database, 405, NOW - timedelta(hours=1), EscapeLine())
    assert main(["escapes"]) == 0
    assert capsys.readouterr().out.splitlines()[1:] == [
        "repairs 1, escapes 0, no escape 1",
        "escape rate per tier, the share of the PRs merged in the period that caused an escape:",
        "  unknown: PRs 1, escapes 0, PRs with an escape 0, rate 0.0%",
    ]


@pytest.mark.usefixtures("database")
def test_a_period_without_a_row_prints_the_first_two_lines(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["escapes", "--days", "7"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"acme/widget, {day(7)} to {day(0)}",
        "repairs 0, escapes 0, no escape 0",
    ]


def test_a_number_of_days_below_one_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["escapes", "--days", "0"])
    assert "a number below one" in capsys.readouterr().err
