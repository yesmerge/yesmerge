"""The `escapes` table: the escape line of each repaired work item."""

import sqlite3
from datetime import datetime

from yesmerge.models.escapes import EscapeLine, ListedEscape, MergedPr, NewEscape
from yesmerge.models.process_counts import ProjectPeriod
from yesmerge.store.process_counts import ROUND_RUN
from yesmerge.store.rows import fetch_all, fetch_one
from yesmerge.store.tier_changes import NEWEST_TIER
from yesmerge.store.work import refuse_a_second_merge

_COLUMNS = tuple(NewEscape.model_fields)


def add_escape(connection: sqlite3.Connection, escape: NewEscape) -> None:
    """Write one row inside the caller's write transaction. The primary key refuses a second row of
    one work item."""
    row = escape.model_dump()
    columns = ", ".join(row)
    values = ", ".join(f":{column}" for column in row)
    connection.execute(f"INSERT INTO escapes ({columns}) VALUES ({values})", row)


def escape_of(connection: sqlite3.Connection, work_item_id: int) -> NewEscape | None:
    """The row of the work item, or None when the work item has no escape line."""
    columns = ", ".join(_COLUMNS)
    return fetch_one(connection, NewEscape, f"SELECT {columns} FROM escapes WHERE work_item_id = ?", (work_item_id,))


def set_review_class(connection: sqlite3.Connection, work_item_id: int, review: EscapeLine) -> None:
    """Write the review class and the finding's URL of `review` on the row of the work item, inside
    the caller's write transaction. The row must hold no class, so a class from an escape line
    stays."""
    cursor = connection.execute(
        "UPDATE escapes SET review_class = ?, finding_url = ? WHERE work_item_id = ? AND review_class IS NULL",
        (review.review_class, review.finding_url, work_item_id),
    )
    if cursor.rowcount != 1:
        raise AssertionError(f"work item {work_item_id} has no row of `escapes` without a review class")


def escapes_since(connection: sqlite3.Connection, project_id: int, since: datetime) -> list[ListedEscape]:
    """The rows of the project whose repair PR merged at `since` or later, the newest first. The merge
    time is the `merged_at` of the repair's work item's one merged delivery. A work item with two
    merged deliveries raises."""
    columns = ", ".join(f"escapes.{column}" for column in _COLUMNS)
    escapes = fetch_all(
        connection,
        ListedEscape,
        f"SELECT {columns}, work_items.pr_number AS repair_pr, deliveries.merged_at FROM escapes "
        "JOIN work_items ON work_items.id = escapes.work_item_id "
        "JOIN deliveries ON deliveries.work_item_id = escapes.work_item_id AND deliveries.merged_at IS NOT NULL "
        "WHERE work_items.project_id = ? AND deliveries.merged_at >= ? ORDER BY deliveries.merged_at DESC",
        (project_id, since),
    )
    refuse_a_second_merge(escape.work_item_id for escape in escapes)
    return escapes


def merged_prs_in(connection: sqlite3.Connection, period: ProjectPeriod) -> list[MergedPr]:
    """The work items of the project whose delivery merged in the period, each with its newest tier,
    the time and the commit of its merge, the review class of each escape of the project that names
    its PR as the causing PR, whenever the repair merged, and the count of its review numbers that
    hold a `ROUND_RUN`. A work item with two merged deliveries in the period raises."""
    merged = fetch_all(
        connection,
        MergedPr,
        f"SELECT work_items.id AS work_item_id, ({NEWEST_TIER}) AS tier, deliveries.merged_at, "
        "deliveries.merge_sha, "
        "(SELECT json_group_array(escapes.review_class) FROM escapes "
        "JOIN work_items AS repairs ON repairs.id = escapes.work_item_id "
        "WHERE repairs.project_id = work_items.project_id AND escapes.introduced_pr = work_items.pr_number) "
        "AS escape_classes, (SELECT COUNT(DISTINCT review_number) FROM review_runs "
        f"WHERE review_runs.work_item_id = work_items.id AND {ROUND_RUN}) AS review_rounds FROM work_items "
        "JOIN deliveries ON deliveries.work_item_id = work_items.id WHERE work_items.project_id = ? "
        "AND deliveries.merged_at >= ? AND deliveries.merged_at < ? ORDER BY work_items.id",
        (period.project_id, period.since, period.until),
    )
    refuse_a_second_merge(pr.work_item_id for pr in merged)
    return merged
