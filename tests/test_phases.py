"""The phase rule, which part of the cycle spent a row's tokens: the design items, the times of each work
item that the rule reads, and the phase of a row."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sample_rows import PARENT_ROWS, T0, insert

from yesmerge.cli.usage import phases_now
from yesmerge.domain.attribution import Attribution, Phase, Phases, SessionLinks, is_design_change
from yesmerge.models import YesMergeError
from yesmerge.models.github import ChangedFile
from yesmerge.models.usage import ItemTimes, UsageAttribution
from yesmerge.models.work import Lease, WorkItem
from yesmerge.project import ProjectConfig, ProjectSection
from yesmerge.store.work import every_item_times

START = datetime(2026, 9, 28, 9, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
WORKTREES = Path("/src/widget-worktrees")
CONFIG = ProjectConfig(project=ProjectSection(plans_dir=Path("docs/plans")))


def changed(path: str, status: str = "modified") -> ChangedFile:
    return ChangedFile(path=path, additions=1, deletions=0, status=status, previous_path=None)


@pytest.mark.parametrize(
    ("files", "design"),
    [
        ([changed("docs/specs/x-design.md", "added"), changed("docs/plans/x-plan.md", "added")], True),
        ([changed("docs/specs/x-design.md"), changed("docs/specs/x-rows.svg", "added")], True),
        ([changed("docs/specs/x-design.md"), changed("CHANGELOG.md")], True),
        ([changed("src/a.py"), changed("docs/specs/x-design.md")], False),
        ([changed("tests/test_a.py"), changed("docs/specs/x-design.md")], False),
        ([changed(".github/workflows/tests.yml"), changed("docs/specs/x-design.md")], False),
        ([changed("src/a.py", "removed"), changed("docs/specs/x-design.md")], False),
        ([changed("docs/specs/old-design.md", "removed")], False),
        ([changed("docs/specs-old/x.md"), changed("docs/plans/x-plan.md")], False),
        ([], False),
    ],
    ids=[
        "added-spec-and-plan",
        "changed-spec-and-image",
        "spec-and-prose",
        "spec-and-code",
        "spec-and-test",
        "spec-and-workflow",
        "spec-and-removed-code",
        "removed-spec",
        "outside-the-folder",
        "no-files",
    ],
)
def test_a_design_change_adds_or_changes_a_spec_and_changes_no_code(files: list[ChangedFile], design: bool) -> None:
    assert is_design_change(files, CONFIG) is design


def times(work_item_id: int, delivery_closed_at: datetime | None = START + 4 * HOUR) -> ItemTimes:
    """Item `work_item_id`: leased at `START`, tested an hour later, reviewed two hours later, and
    merged three hours later."""
    return ItemTimes(
        work_item_id=work_item_id,
        first_lease_at=START,
        first_tests_passed_at=START + HOUR,
        first_review_at=START + 2 * HOUR,
        merged_at=START + 3 * HOUR,
        delivery_closed_at=delivery_closed_at,
    )


def item(item_id: int, branch: str) -> WorkItem:
    return WorkItem(
        id=item_id,
        project_id=1,
        branch=branch,
        pr_number=item_id,
        started_at=START - 2 * HOUR,
        closed_at=None,
        outcome=None,
        usage=None,
    )


def lease(session: str, item_id: int) -> Lease:
    return Lease(
        id=item_id,
        work_item_id=item_id,
        session_id=session,
        acquired_by="runner",
        started_at=START,
        ended_at=None,
        end_reason=None,
    )


#: Item 1 changes code, item 2 is a design item, and item 3 is merged and never closed its delivery.
ATTRIBUTION = Attribution.of(
    reviewed_items={"reviewer": 1, "design-reviewer": 2},
    leases=[lease("worker", 1), lease("designer", 2), lease("deliverer", 3)],
    work_items=[item(1, "plan/T1"), item(2, "plan/T0"), item(3, "plan/T2")],
    worktrees_folders={1: WORKTREES},
    links=SessionLinks(jobs_root=Path("/jobs")),
)
PHASES = Phases(times={1: times(1), 2: times(2), 3: times(3, delivery_closed_at=None)}, design_items={2})


@pytest.mark.parametrize(
    ("session", "at", "cwd", "phase"),
    [
        ("reviewer", START - HOUR, "/elsewhere", "review"),
        ("design-reviewer", START + 5 * HOUR, "/elsewhere", "design review"),
        ("desk", START - HOUR, f"{WORKTREES}/plan/T1", "unassigned"),
        ("worker", START, "/elsewhere", "implementation"),
        ("worker", START + HOUR, "/elsewhere", "verification"),
        ("desk", START + 2 * HOUR, f"{WORKTREES}/plan/T1/src", "fixes"),
        ("worker", START + 3 * HOUR, "/elsewhere", "delivery"),
        ("worker", START + 4 * HOUR, "/elsewhere", "unassigned"),
        ("designer", START + HOUR, "/elsewhere", "design"),
        ("designer", START + 2 * HOUR, "/elsewhere", "design fixes"),
        ("designer", START + 3 * HOUR, "/elsewhere", "delivery"),
        ("deliverer", START + 30 * HOUR, "/elsewhere", "delivery"),
        ("desk", START, "/elsewhere", "unassigned"),
    ],
    ids=[
        "review",
        "design-review",
        "human-before-the-first-lease",
        "implementation",
        "verification",
        "human-fixes",
        "delivery",
        "after-the-delivery-closed",
        "design-before-the-review",
        "design-fixes",
        "design-delivery",
        "open-delivery",
        "outside-any-item",
    ],
)
def test_the_phase_of_a_row_is_the_first_rule_that_matches(session: str, at: datetime, cwd: str, phase: Phase) -> None:  # noqa: PLR0913
    row = UsageAttribution(
        message_id="msg-A",
        session_id=session,
        file_created_at=START - HOUR,
        at=at,
        model="claude-opus-5-5",
        cwd=cwd,
        input=1,
        output=1,
        cache_write=0,
        cache_read=0,
    )
    assert PHASES.phase(ATTRIBUTION, row) == phase


T1 = "2026-09-24T11:00:00.000000+00:00"
T2 = "2026-09-24T12:00:00.000000+00:00"
T3 = "2026-09-24T13:00:00.000000+00:00"


def test_the_phase_facts_read_each_items_own_rows_and_the_files_of_the_weeks_pull_requests(
    connection: sqlite3.Connection,
) -> None:
    """Item 1 holds review run 1 at T0. Item 2 changes a design spec and holds only a run of the page
    review, whose start is no start of a review. Item 3 changes code and a design spec, item 4
    changes a proposal page and owns no row of the week, and item 5 changes a design spec in a
    removed file."""
    for item_id, pr_number in ((2, 12), (3, 13), (4, 14), (5, 15)):
        insert(
            connection,
            "work_items",
            {"id": item_id, "project_id": 1, "branch": f"plan/T{item_id}", "pr_number": pr_number, "started_at": T0},
        )
    files = {
        12: [changed("docs/specs/x-design.md")],
        13: [changed("src/a.py"), changed("docs/specs/x-design.md")],
        14: [changed("docs/proposals/x.html")],
        15: [changed("docs/specs/y-design.md", "removed")],
    }
    _, run = PARENT_ROWS[2]
    insert(connection, "review_runs", {**run, "id": 2, "work_item_id": 2, "page": 1})
    asked: list[int] = []

    def files_of(work_item: WorkItem) -> list[ChangedFile]:
        assert work_item.pr_number is not None
        asked.append(work_item.pr_number)
        return files[work_item.pr_number]

    insert(connection, "leases", {"work_item_id": 1, "session_id": "s-2", "acquired_by": "human", "started_at": T1})
    insert(
        connection,
        "leases",
        {
            "work_item_id": 1,
            "session_id": "s-1",
            "acquired_by": "human",
            "started_at": T0,
            "ended_at": T1,
            "end_reason": "released",
        },
    )
    for head, passed, at in (("a", 0, T0), ("b", 1, T2), ("c", 1, T1)):
        insert(
            connection,
            "evidence_checks",
            {"work_item_id": 1, "head_sha": head, "check": "tests", "passed": passed, "detail": "-", "at": at},
        )
    insert(connection, "deliveries", {"work_item_id": 1, "evaluated_head": "a", "stage": 0, "closed_at": T1})
    insert(
        connection,
        "deliveries",
        {"work_item_id": 1, "evaluated_head": "c", "stage": 1, "merge_sha": "m", "merged_at": T2, "closed_at": T3},
    )

    phases = phases_now(connection, {1, 2, 3, 5}, files_of)

    assert phases.design_items == {2}
    assert sorted(asked) == [12, 13, 15]
    assert phases.times[1] == ItemTimes.model_validate(
        {
            "work_item_id": 1,
            "first_lease_at": T0,
            "first_tests_passed_at": T1,
            "first_review_at": T0,
            "merged_at": T2,
            "delivery_closed_at": T3,
        }
    )
    assert phases.times[2] == ItemTimes(
        work_item_id=2,
        first_lease_at=None,
        first_tests_passed_at=None,
        first_review_at=None,
        merged_at=None,
        delivery_closed_at=None,
    )


def test_an_item_with_two_merged_deliveries_raises(connection: sqlite3.Connection) -> None:
    for head in ("a", "b"):
        insert(
            connection,
            "deliveries",
            {"work_item_id": 1, "evaluated_head": head, "stage": 1, "merge_sha": head, "merged_at": T2},
        )
    with pytest.raises(YesMergeError, match=r"work items \[1\] each hold more than one merged delivery"):
        every_item_times(connection)
