"""The writes and reads of `escapes`, over the sample parent rows: project 1 with work item 1, and a
second project with work item 2."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from sample_rows import VALID_ROWS, insert

from yesmerge.models import YesMergeError
from yesmerge.models.escapes import EscapeLine, ListedEscape, MergedPr, NewEscape
from yesmerge.models.process_counts import ProjectPeriod
from yesmerge.store.escapes import add_escape, escapes_since, merged_prs_in
from yesmerge.store.rows import utc_text
from yesmerge.store.transaction import write_transaction

MERGED = datetime(2026, 10, 10, 9, 0, tzinfo=UTC)


@pytest.fixture
def two_projects(connection: sqlite3.Connection) -> sqlite3.Connection:
    connection.execute("UPDATE work_items SET pr_number = 402 WHERE id = 1")
    insert(connection, "projects", {"id": 2, "repo": "acme/gadget", "primary_checkout": "/src/gadget"})
    insert(connection, "work_items", {"id": 2, "project_id": 2, "branch": "b", "pr_number": 9, "started_at": "x"})
    insert(connection, "work_items", {"id": 3, "project_id": 1, "branch": "c", "pr_number": 403, "started_at": "x"})
    return connection


def new_escape(work_item_id: int, line: EscapeLine) -> NewEscape:
    return NewEscape(**line.model_dump(), work_item_id=work_item_id)


def add_delivery(connection: sqlite3.Connection, work_item_id: int, merged_at: datetime | None) -> None:
    row = {"work_item_id": work_item_id, "evaluated_head": "abc", "stage": 4 if merged_at else 0}
    insert(connection, "deliveries", row | {"merged_at": None if merged_at is None else utc_text(merged_at)})


def test_the_read_gives_the_rows_of_one_project_since_the_merge_of_the_repair_the_newest_first(
    two_projects: sqlite3.Connection,
) -> None:
    """The merge time is the one merged delivery's. A delivery of the repair that never merged adds no row."""
    caused = EscapeLine(introduced_pr=366, stage="D", cause="other", cause_note="the cache")
    later = MERGED + timedelta(hours=1)
    rows = (
        new_escape(1, caused),
        new_escape(2, EscapeLine()),
        new_escape(3, EscapeLine(introduced_other_repo_pr="acme/gadget#9", stage="E", cause="weak-test")),
    )
    for work_item_id, merged_at in ((1, None), (1, MERGED), (2, MERGED), (3, later)):
        add_delivery(two_projects, work_item_id, merged_at)
    with write_transaction(two_projects):
        for row in rows:
            add_escape(two_projects, row)
    newest = ListedEscape(**rows[2].model_dump(), repair_pr=403, merged_at=later)
    assert escapes_since(two_projects, 1, MERGED) == [
        newest,
        ListedEscape(**rows[0].model_dump(), repair_pr=402, merged_at=MERGED),
    ]
    assert escapes_since(two_projects, 1, MERGED + timedelta(minutes=1)) == [newest]


def test_a_repair_with_two_merged_deliveries_is_refused(two_projects: sqlite3.Connection) -> None:
    for merged_at in (MERGED, MERGED + timedelta(hours=1)):
        add_delivery(two_projects, 1, merged_at)
    with write_transaction(two_projects):
        add_escape(two_projects, new_escape(1, EscapeLine()))
    with pytest.raises(YesMergeError, match=r"work items \[1\] each hold more than one merged delivery"):
        escapes_since(two_projects, 1, MERGED)


@pytest.mark.parametrize("name", ["acme/gadget#12junk", "acme//gadget#12", "acme/gadget#1/extra", "gadget#12"])
def test_a_causing_pr_of_another_repository_outside_the_form_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="should match pattern"):
        EscapeLine(introduced_other_repo_pr=name, stage="D", cause="no-test")


def test_the_merged_prs_carry_the_tier_the_merge_the_escapes_whenever_the_repair_merged_and_the_rounds(
    two_projects: sqlite3.Connection,
) -> None:
    # Review numbers 1 and 2 hold a run that succeeded. Number 3 failed, number 4 read a proposal page,
    # and number 5 ran only the reuse reviewer, so work item 1 had two rounds.
    for number, status, page, role in (
        (1, "ok", 0, "scheduled"),
        (1, "ok", 0, "substitute"),
        (2, "ok", 0, "scheduled"),
        (3, "error", 0, "scheduled"),
        (4, "ok", 1, "scheduled"),
        (5, "ok", 0, "reuse"),
    ):
        run = {"head_sha": f"h{number}", "review_number": number, "status": status, "page": page, "role": role}
        insert(two_projects, "review_runs", VALID_ROWS["review_runs"] | run)
    for work_item_id, merged_at, merge_sha in ((1, MERGED, "m1"), (3, MERGED - timedelta(days=1), None)):
        delivery = {"work_item_id": work_item_id, "evaluated_head": "abc", "stage": 4, "merge_sha": merge_sha}
        insert(two_projects, "deliveries", delivery | {"merged_at": utc_text(merged_at)})
    for tier, at in (("auto", MERGED), ("human", MERGED + timedelta(hours=1))):
        insert(
            two_projects,
            "tier_changes",
            {"work_item_id": 1, "tier": tier, "cause": "intake", "reason": "", "at": utc_text(at)},
        )
    naming_402 = EscapeLine(introduced_pr=402, stage="D", cause="no-test", review_class="missed")
    with write_transaction(two_projects):
        add_escape(two_projects, new_escape(3, naming_402))
        add_escape(two_projects, new_escape(2, naming_402))

    def merged(since: datetime, until: datetime) -> list[MergedPr]:
        return merged_prs_in(two_projects, ProjectPeriod(project_id=1, since=since, until=until))

    later = MERGED + timedelta(minutes=1)
    assert merged(MERGED, later) == [
        MergedPr(
            work_item_id=1, tier="human", merged_at=MERGED, merge_sha="m1", escape_classes=("missed",), review_rounds=2
        )
    ]
    assert merged(later, later + timedelta(days=1)) == []
    assert merged(MERGED - timedelta(days=1), MERGED) == [
        MergedPr(
            work_item_id=3,
            tier=None,
            merged_at=MERGED - timedelta(days=1),
            merge_sha=None,
            escape_classes=(),
            review_rounds=0,
        )
    ]
