"""The `notice_clocks` table: the clock of the notice of each item that waits for the human."""

import sqlite3
from collections.abc import Iterable
from datetime import datetime

from yesmerge.models.notice_clocks import NoticeClaim, NoticeClock, session_decision_key
from yesmerge.store.rows import fetch_all, fetch_one
from yesmerge.store.transaction import write_transaction
from yesmerge.store.work import newest_work_item_of_session


def find_notice_clock(connection: sqlite3.Connection, project_id: int, item_key: str) -> NoticeClock | None:
    return fetch_one(
        connection,
        NoticeClock,
        "SELECT * FROM notice_clocks WHERE project_id = ? AND item_key = ?",
        (project_id, item_key),
    )


def notice_clocks_of_project(connection: sqlite3.Connection, project_id: int) -> list[NoticeClock]:
    """Every notice clock of the project, by key."""
    return fetch_all(
        connection, NoticeClock, "SELECT * FROM notice_clocks WHERE project_id = ? ORDER BY item_key", (project_id,)
    )


def claim_notice_once(  # noqa: PLR0913
    connection: sqlite3.Connection, project_id: int, item_key: str, at: datetime
) -> NoticeClaim | None:
    """Set the item's `notified_at` to `at` when it is empty, creating the item when the project has
    none of that key, and return the claim. None when the item's notice went out already."""
    with write_transaction(connection):
        claimed = connection.execute(
            "INSERT INTO notice_clocks (project_id, item_key, notified_at) VALUES (?, ?, ?) "
            "ON CONFLICT (project_id, item_key) DO UPDATE SET notified_at = excluded.notified_at "
            "WHERE notice_clocks.notified_at IS NULL",
            (project_id, item_key, at),
        )
    if claimed.rowcount == 0:
        return None
    return NoticeClaim(project_id=project_id, item_key=item_key, claimed_at=at)


def release_notice_claim(connection: sqlite3.Connection, claim: NoticeClaim) -> None:
    """Empty the item's `notified_at`, so that the next run tries again. A clock that no longer holds
    the claim's time, because a settle deleted it, stays as it is."""
    with write_transaction(connection):
        connection.execute(
            "UPDATE notice_clocks SET notified_at = NULL WHERE project_id = ? AND item_key = ? AND notified_at = ?",
            (claim.project_id, claim.item_key, claim.claimed_at),
        )


def delete_notice_clock(connection: sqlite3.Connection, project_id: int, item_key: str) -> None:
    """Delete the item's notice clock inside the caller's write transaction, so that the item's next
    notice goes at once."""
    connection.execute("DELETE FROM notice_clocks WHERE project_id = ? AND item_key = ?", (project_id, item_key))


def delete_notice_clocks(connection: sqlite3.Connection, project_id: int, item_keys: Iterable[str]) -> None:
    """Delete the notice clocks of the project with these keys."""
    with write_transaction(connection):
        connection.executemany(
            "DELETE FROM notice_clocks WHERE project_id = ? AND item_key = ?", [(project_id, key) for key in item_keys]
        )


def decision_key(connection: sqlite3.Connection, project_id: int, session_id: str) -> str:
    """The key of the decisions a session waits at, by the work item of the session's newest lease on
    the project, as `session_decision_key` says."""
    return session_decision_key(session_id, newest_work_item_of_session(connection, project_id, session_id))
