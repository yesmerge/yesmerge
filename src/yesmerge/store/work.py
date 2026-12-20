"""The `work_items` and `leases` tables: one branch of work, and the sessions that held it. The
claim function here is the one function that opens a lease."""

import sqlite3
from collections import Counter
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from datetime import datetime

from pydantic import TypeAdapter

from yesmerge.models import YesMergeError
from yesmerge.models.tier_changes import NewTierChange
from yesmerge.models.usage import ItemTimes, UsageByModel
from yesmerge.models.work import (
    BACKLOG_BRANCH_PREFIX,
    BranchLease,
    Claim,
    ClosedWorkItem,
    Closing,
    Intake,
    Lease,
    LeaseChangedError,
    LeaseHeldError,
    NewWorkItem,
    PullRequestTakenError,
    WorkItem,
    WorkItemChangedError,
)
from yesmerge.store.rows import fetch_all, fetch_one, insert_returning
from yesmerge.store.tier_changes import NEWEST_TIER, insert_tier_change
from yesmerge.store.transaction import write_transaction

_BRANCH_LEASES = (
    "SELECT leases.*, work_items.project_id, work_items.branch FROM leases "
    "JOIN work_items ON work_items.id = leases.work_item_id"
)
_OPEN_BRANCH_LEASES = f"{_BRANCH_LEASES} WHERE leases.ended_at IS NULL"
_USAGE = TypeAdapter(UsageByModel)
_WRITE_PR_NUMBER = "UPDATE work_items SET pr_number = ? WHERE id = ? AND pr_number IS NULL AND closed_at IS NULL"


def find_open_work_item(connection: sqlite3.Connection, project_id: int, branch: str) -> WorkItem | None:
    return fetch_one(
        connection,
        WorkItem,
        "SELECT * FROM work_items WHERE project_id = ? AND branch = ? AND closed_at IS NULL",
        (project_id, branch),
    )


def find_work_item(connection: sqlite3.Connection, work_item_id: int) -> WorkItem | None:
    return fetch_one(connection, WorkItem, "SELECT * FROM work_items WHERE id = ?", (work_item_id,))


def find_work_item_of_pr(connection: sqlite3.Connection, project_id: int, pr_number: int) -> WorkItem | None:
    """The work item, open or closed, that carries the PR number."""
    return fetch_one(
        connection, WorkItem, "SELECT * FROM work_items WHERE project_id = ? AND pr_number = ?", (project_id, pr_number)
    )


def work_items_with_pr_numbers(connection: sqlite3.Connection, project_id: int) -> list[WorkItem]:
    """Every work item of the project, open or closed, that carries a PR number, by PR number."""
    return fetch_all(
        connection,
        WorkItem,
        "SELECT * FROM work_items WHERE project_id = ? AND pr_number IS NOT NULL ORDER BY pr_number",
        (project_id,),
    )


def work_items_of_branch(connection: sqlite3.Connection, project_id: int, branch: str) -> list[WorkItem]:
    """Every work item of a branch, open or closed, the oldest first."""
    return fetch_all(
        connection,
        WorkItem,
        "SELECT * FROM work_items WHERE project_id = ? AND branch = ? ORDER BY started_at, id",
        (project_id, branch),
    )


def open_lease_of_branch(connection: sqlite3.Connection, project_id: int, branch: str) -> BranchLease | None:
    return fetch_one(
        connection,
        BranchLease,
        f"{_OPEN_BRANCH_LEASES} AND work_items.project_id = ? AND work_items.branch = ?",
        (project_id, branch),
    )


def open_lease_of_session(connection: sqlite3.Connection, session_id: str) -> BranchLease | None:
    return fetch_one(connection, BranchLease, f"{_OPEN_BRANCH_LEASES} AND leases.session_id = ?", (session_id,))


def has_held_a_lease(connection: sqlite3.Connection, session_id: str) -> bool:
    """Whether the session holds or held a lease on a work item of any project."""
    return connection.execute("SELECT 1 FROM leases WHERE session_id = ? LIMIT 1", (session_id,)).fetchone() is not None


def newest_lease_of_session(connection: sqlite3.Connection, project_id: int, session_id: str) -> BranchLease | None:
    """The session's newest lease on a work item of the project, open or ended."""
    return fetch_one(
        connection,
        BranchLease,
        f"{_BRANCH_LEASES} WHERE leases.session_id = ? AND work_items.project_id = ? "
        "ORDER BY leases.started_at DESC, leases.id DESC LIMIT 1",
        (session_id, project_id),
    )


def newest_work_item_of_session(connection: sqlite3.Connection, project_id: int, session_id: str) -> WorkItem | None:
    """The work item of the session's newest lease on the project, open or ended."""
    lease = newest_lease_of_session(connection, project_id, session_id)
    return None if lease is None else find_work_item(connection, lease.work_item_id)


def open_leases(connection: sqlite3.Connection) -> list[BranchLease]:
    """Every open lease of every project, the oldest first."""
    return fetch_all(connection, BranchLease, f"{_OPEN_BRANCH_LEASES} ORDER BY leases.started_at, leases.id")


def open_leases_of_project(connection: sqlite3.Connection, project_id: int) -> list[BranchLease]:
    """Every open lease of the project, the oldest first."""
    return fetch_all(
        connection,
        BranchLease,
        f"{_OPEN_BRANCH_LEASES} AND work_items.project_id = ? ORDER BY leases.started_at, leases.id",
        (project_id,),
    )


def open_work_items(connection: sqlite3.Connection, project_id: int) -> list[WorkItem]:
    """The open work items of a project, the oldest first."""
    return fetch_all(
        connection,
        WorkItem,
        "SELECT * FROM work_items WHERE project_id = ? AND closed_at IS NULL ORDER BY started_at, id",
        (project_id,),
    )


def count_runner_starts(connection: sqlite3.Connection, project_id: int, since: datetime) -> int:
    """How many work items of the project that are on a backlog branch or have the intake tier auto
    had their first lease opened by the runner at `since` or later, and opened a PR or are still open.
    A work item that closed without a PR counts no more. A later tier row moves no count."""
    row: tuple[int] = connection.execute(
        "SELECT count(*) FROM work_items JOIN leases ON leases.id = "
        "(SELECT id FROM leases WHERE work_item_id = work_items.id ORDER BY started_at, id LIMIT 1) "
        "WHERE project_id = ? AND acquired_by = 'runner' AND leases.started_at >= ? "
        "AND (work_items.pr_number IS NOT NULL OR work_items.closed_at IS NULL) "
        f"AND ((branch GLOB '{BACKLOG_BRANCH_PREFIX}[0-9]*' AND branch NOT GLOB '{BACKLOG_BRANCH_PREFIX}*[^0-9]*') OR "
        "(SELECT tier FROM tier_changes WHERE work_item_id = work_items.id ORDER BY at, id LIMIT 1) = 'auto')",
        (project_id, since),
    ).fetchone()
    return row[0]


def every_lease(connection: sqlite3.Connection) -> list[Lease]:
    """Every lease of every project, the oldest first."""
    return fetch_all(connection, Lease, "SELECT * FROM leases ORDER BY started_at, id")


def every_work_item(connection: sqlite3.Connection) -> list[WorkItem]:
    """Every work item of every project, open or closed, the oldest first."""
    return fetch_all(connection, WorkItem, "SELECT * FROM work_items ORDER BY started_at, id")


def every_item_times(connection: sqlite3.Connection) -> list[ItemTimes]:
    """The times that the phase rule reads, of every work item of every project. A pull request
    merges once, so an item with two deliveries that carry a `merged_at` raises."""
    times = fetch_all(
        connection,
        ItemTimes,
        "SELECT work_items.id AS work_item_id, "
        "(SELECT min(started_at) FROM leases WHERE work_item_id = work_items.id) AS first_lease_at, "
        "(SELECT min(at) FROM evidence_checks "
        "WHERE work_item_id = work_items.id AND \"check\" = 'tests' AND passed = 1) AS first_tests_passed_at, "
        "(SELECT min(started_at) FROM review_runs WHERE work_item_id = work_items.id AND page = 0) AS first_review_at, "
        "merged.merged_at, merged.closed_at AS delivery_closed_at "
        "FROM work_items LEFT JOIN deliveries AS merged "
        "ON merged.work_item_id = work_items.id AND merged.merged_at IS NOT NULL",
    )
    refuse_a_second_merge(row.work_item_id for row in times)
    return times


def refuse_a_second_merge(work_item_ids: Iterable[int]) -> None:
    """Raise when a work item repeats among the rows of a join on its merged delivery. A pull
    request merges once, so a repeat is a work item with two deliveries that carry a `merged_at`."""
    repeated = [item for item, count in Counter(work_item_ids).items() if count > 1]
    if repeated:
        raise YesMergeError(f"work items {repeated} each hold more than one merged delivery")


def leases_of(connection: sqlite3.Connection, work_item_id: int) -> list[Lease]:
    """Every lease of a work item, the oldest first."""
    return fetch_all(
        connection, Lease, "SELECT * FROM leases WHERE work_item_id = ? ORDER BY started_at, id", (work_item_id,)
    )


def closed_work_items(
    connection: sqlite3.Connection, since: datetime, until: datetime | None = None
) -> list[ClosedWorkItem]:
    """The work items of every project closed at `since` or later, and before `until` when given, the
    earliest close first."""
    return fetch_all(
        connection,
        ClosedWorkItem,
        "SELECT work_items.*, projects.repo, "
        f"({NEWEST_TIER}) AS tier "
        "FROM work_items JOIN projects ON projects.id = work_items.project_id "
        "WHERE closed_at >= ? AND (? IS NULL OR closed_at < ?) ORDER BY closed_at, work_items.id",
        (since, until, until),
    )


def usage_models(connection: sqlite3.Connection) -> set[str]:
    """Every model that the stored usage of a work item names."""
    rows: list[tuple[str]] = connection.execute(
        "SELECT DISTINCT json_each.key FROM work_items, json_each(work_items.usage)"
    ).fetchall()
    return {model for (model,) in rows}


def claim(connection: sqlite3.Connection, request: Claim) -> Lease:
    """Open a lease on a branch in one write transaction. The transaction first ends `request.ends`,
    then creates the work item with its intake tier, or untiered, when the branch has no open work
    item, then opens the lease. The two partial unique indexes of `leases` refuse a second open
    lease of the work item and a second open lease of the session, and the refusal names the open
    lease that holds it. A refusal rolls back the whole transaction."""
    with write_transaction(connection):
        if request.ends is not None:
            _end(connection, request.ends.lease, request.ends.reason, request.at)
        item = find_open_work_item(connection, request.project_id, request.branch) or _create_work_item(
            connection, _new_work_item(request)
        )
        with _refused_by_the_holder(connection, item.id, request.session_id):
            return insert_returning(
                connection,
                Lease,
                "INSERT INTO leases (work_item_id, session_id, acquired_by, started_at) VALUES (?, ?, ?, ?) "
                "RETURNING *",
                (item.id, request.session_id, request.acquired_by, request.at),
            )


def add_work_item(connection: sqlite3.Connection, item: NewWorkItem) -> WorkItem | None:
    """Create the open work item of a branch and write its intake tier when it has one, in one write
    transaction, without a lease. None when the branch already has an open work item, which keeps its tier."""
    with write_transaction(connection):
        if find_open_work_item(connection, item.project_id, item.branch) is not None:
            return None
        return _create_work_item(connection, item)


def bind_lease(connection: sqlite3.Connection, lease: Lease, session_id: str) -> None:
    """Give an open lease that no session has taken yet its session. The second partial unique
    index refuses a session that already holds an open lease."""
    with write_transaction(connection), _refused_by_the_holder(connection, None, session_id):
        updated = connection.execute(
            "UPDATE leases SET session_id = ? WHERE id = ? AND ended_at IS NULL AND session_id IS NULL",
            (session_id, lease.id),
        )
        if updated.rowcount == 0:
            raise LeaseChangedError(lease)


def end_lease(connection: sqlite3.Connection, lease: Lease, reason: str, at: datetime) -> None:  # noqa: PLR0913
    """End an open lease, as the command read it, with one of the end reasons that the
    schema of `leases` allows."""
    with write_transaction(connection):
        _end(connection, lease, reason, at)


def set_pr_number(connection: sqlite3.Connection, item: WorkItem, pr_number: int) -> None:
    """Write the PR of an open work item that has none. A PR that another work item of the project
    already has is refused. An update that changes no row means the item changed since the command
    read it."""
    with write_transaction(connection), _refused_when_taken(pr_number, item.branch):
        if connection.execute(_WRITE_PR_NUMBER, (pr_number, item.id)).rowcount == 0:
            raise WorkItemChangedError(item)


def close_work_item(connection: sqlite3.Connection, closing: Closing) -> None:
    """Close an open work item, once, in one write transaction: end `closing.ends` first, then write
    the close time, the outcome and the usage. An item that closed or has another open lease since
    the command read it is refused."""
    with write_transaction(connection):
        write_work_item_close(connection, closing)


def write_work_item_close(connection: sqlite3.Connection, closing: Closing) -> None:
    """The close of `close_work_item`, inside the caller's write transaction."""
    item = closing.work_item
    if closing.ends is not None:
        _end(connection, closing.ends.lease, closing.ends.reason, closing.at)
    updated = connection.execute(
        "UPDATE work_items SET closed_at = ?, outcome = ?, usage = ? WHERE id = ? AND closed_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM leases WHERE work_item_id = work_items.id AND ended_at IS NULL)",
        (closing.at, closing.outcome, _USAGE.dump_json(closing.usage).decode(), item.id),
    )
    if updated.rowcount == 0:
        raise WorkItemChangedError(item)


def _end(connection: sqlite3.Connection, lease: Lease, reason: str, at: datetime) -> None:  # noqa: PLR0913
    """End the lease inside the caller's transaction, only while it is still open with the session
    the caller read, so that no command ends a lease it did not see."""
    updated = connection.execute(
        "UPDATE leases SET ended_at = ?, end_reason = ? WHERE id = ? AND ended_at IS NULL AND session_id IS ?",
        (at, reason, lease.id, lease.session_id),
    )
    if updated.rowcount == 0:
        raise LeaseChangedError(lease)


@contextmanager
def _refused_when_taken(pr_number: int, branch: str) -> Generator[None]:
    """Turn a refusal by the unique key of `work_items` over the project and the PR number into
    `PullRequestTakenError`."""
    try:
        yield
    except sqlite3.IntegrityError as error:
        if error.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
            raise
        raise PullRequestTakenError(f"PR #{pr_number} of {branch} is already the PR of another work item") from error


def _new_work_item(request: Claim) -> NewWorkItem:
    """The work item a claim creates for a branch that has no open one."""
    if request.intake is None and not request.untiered:
        raise YesMergeError(f"{request.branch} has no open work item")
    return NewWorkItem(project_id=request.project_id, branch=request.branch, intake=request.intake, at=request.at)


def _create_work_item(connection: sqlite3.Connection, new: NewWorkItem) -> WorkItem:
    """Create the work item inside the caller's write transaction and write its intake tier when it
    has one."""
    item = insert_returning(
        connection,
        WorkItem,
        "INSERT INTO work_items (project_id, branch, started_at) VALUES (?, ?, ?) RETURNING *",
        (new.project_id, new.branch, new.at),
    )
    if new.intake is not None:
        _insert_intake(connection, item.id, new.intake, new.at)
    return item


def _insert_intake(connection: sqlite3.Connection, work_item_id: int, intake: Intake, at: datetime) -> None:  # noqa: PLR0913
    """Write the work item's intake tier inside the caller's write transaction."""
    change = NewTierChange(work_item_id=work_item_id, tier=intake.tier, cause=intake.criterion, reason="", at=at)
    insert_tier_change(connection, change)


@contextmanager
def _refused_by_the_holder(
    connection: sqlite3.Connection, work_item_id: int | None, session_id: str | None
) -> Generator[None]:
    """Turn a refusal by a partial unique index of `leases` into `LeaseHeldError`, naming the open
    lease of the work item, or else the open lease of the session."""
    try:
        yield
    except sqlite3.IntegrityError as error:
        if error.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
            raise
        holder = fetch_one(
            connection,
            BranchLease,
            f"{_OPEN_BRANCH_LEASES} AND (leases.work_item_id = ? OR leases.session_id = ?) "
            "ORDER BY leases.work_item_id = ? DESC LIMIT 1",
            (work_item_id, session_id, work_item_id),
        )
        if holder is None:
            raise
        raise LeaseHeldError(holder, of_session=holder.work_item_id != work_item_id) from error
