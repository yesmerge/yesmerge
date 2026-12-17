"""The `tier_changes` table: the intake tier of a work item and every later move. Append only."""

import sqlite3

from yesmerge.models import YesMergeError
from yesmerge.models.tier_changes import NewTierChange, Tier, TierChange, WorkItemTierChange
from yesmerge.store.rows import fetch_all, insert_returning
from yesmerge.store.transaction import write_transaction

#: The demotion triggers and promotion grounds the development cycle no longer accepts. Only the
#: rows copied from the old tooling's records carry one.
RETIRED_CAUSES = frozenset({"budget", "review-fix-alarm", "third-cycle", "mis-measured"})
#: The query of the newest tier of the work item of the row `work_items` of the outer query.
NEWEST_TIER = "SELECT tier FROM tier_changes WHERE work_item_id = work_items.id ORDER BY at DESC, id DESC LIMIT 1"


def add_tier_change(connection: sqlite3.Connection, change: NewTierChange) -> TierChange:
    """Append one tier of a work item in a transaction of its own."""
    with write_transaction(connection):
        return insert_tier_change(connection, change)


def insert_tier_change(connection: sqlite3.Connection, change: NewTierChange) -> TierChange:
    """Append one tier of a work item inside the caller's write transaction. The store refuses a
    retired trigger or ground, and a tier that the work item holds already."""
    if change.cause in RETIRED_CAUSES:
        raise YesMergeError(f"{change.cause} is a retired trigger or ground; a new tier change may not use it")
    return _append(connection, change)


def add_first_tier_change(connection: sqlite3.Connection, change: NewTierChange) -> bool:
    """Append the first tier of a work item, in one write transaction that first checks that the work
    item has no tier. A work item that has a tier keeps its rows. Returns whether the row was written."""
    with write_transaction(connection):
        if tier_changes_of(connection, change.work_item_id):
            return False
        insert_tier_change(connection, change)
        return True


def tier_changes_of(connection: sqlite3.Connection, work_item_id: int) -> list[TierChange]:
    """Every tier of a work item, the intake first and the current tier last."""
    return fetch_all(
        connection, TierChange, "SELECT * FROM tier_changes WHERE work_item_id = ? ORDER BY at, id", (work_item_id,)
    )


def tiers_of(connection: sqlite3.Connection, work_item_id: int) -> list[Tier]:
    """Every tier of the work item, the intake first. The newest is its current tier."""
    return [change.tier for change in tier_changes_of(connection, work_item_id)]


def every_tier_change(connection: sqlite3.Connection) -> list[TierChange]:
    """Every tier change of every project, the oldest first."""
    return fetch_all(connection, TierChange, "SELECT * FROM tier_changes ORDER BY at, id")


def tier_changes_of_open_work_items(connection: sqlite3.Connection, project_id: int) -> list[WorkItemTierChange]:
    """Every tier of every open work item of the project, in one read: the oldest work item first,
    and each work item's intake first."""
    return fetch_all(
        connection,
        WorkItemTierChange,
        "SELECT tier_changes.*, work_items.branch, work_items.pr_number FROM tier_changes "
        "JOIN work_items ON work_items.id = tier_changes.work_item_id "
        "WHERE work_items.project_id = ? AND work_items.closed_at IS NULL "
        "ORDER BY work_items.started_at, work_items.id, tier_changes.at, tier_changes.id",
        (project_id,),
    )


def _append(connection: sqlite3.Connection, change: NewTierChange) -> TierChange:
    """Append the row inside the caller's write transaction, unless the work item's newest row
    holds the same tier. The unique key refuses a second row of one tier at one time."""
    newest: tuple[str] | None = connection.execute(
        "SELECT tier FROM tier_changes WHERE work_item_id = ? ORDER BY at DESC, id DESC LIMIT 1",
        (change.work_item_id,),
    ).fetchone()
    if newest is not None and newest[0] == change.tier:
        raise YesMergeError(f"work item {change.work_item_id} holds tier {change.tier} already")
    return insert_returning(
        connection,
        TierChange,
        "INSERT INTO tier_changes (work_item_id, tier, cause, reason, at) VALUES (?, ?, ?, ?, ?) RETURNING *",
        (change.work_item_id, change.tier, change.cause, change.reason, change.at),
    )
