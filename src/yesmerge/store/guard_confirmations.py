"""The `guard_confirmations` table: each warning of the guard, the session's confirmation of it, and
the one repeat of the call that the confirmation let run, and the reads of the confirmed rows that
`yesmerge confirmations` and `yesmerge inbox` show. The guard writes no row for a refusal."""

import secrets
import sqlite3
from datetime import datetime

from yesmerge.models import YesMergeError
from yesmerge.models.guard import (
    CONFIRMATION_WINDOW,
    CallKey,
    GuardConfirmation,
    ListedConfirmation,
    NewConfirmation,
    NewWarning,
)
from yesmerge.store.rows import fetch_all, fetch_one, insert_returning
from yesmerge.store.transaction import write_transaction

#: The characters of a code: no two that a reader takes for each other, such as 0 and O.
CODE_ALPHABET = "ACDEFHJKMNPQRTUVWXY3479"
CODE_LENGTH = 4
_SAME_CALL = "session_id = ? AND fingerprint = ?"


def warning_row(connection: sqlite3.Connection, warning: NewWarning) -> GuardConfirmation:
    """The unconfirmed row of the same session and call warned inside the window, with the rules of
    this warning, or a new row with a code that no row inside the window holds."""
    since = warning.warned_at - CONFIRMATION_WINDOW
    with write_transaction(connection):
        open_row = fetch_one(
            connection,
            GuardConfirmation,
            f"SELECT * FROM guard_confirmations WHERE {_SAME_CALL} AND warned_at >= ? AND confirmed_at IS NULL "
            "ORDER BY warned_at DESC LIMIT 1",
            (warning.session_id, warning.fingerprint, since),
        )
        if open_row is not None:
            connection.execute("UPDATE guard_confirmations SET rules = ? WHERE id = ?", (warning.rules, open_row.id))
            return open_row.model_copy(update={"rules": warning.rules})
        return insert_returning(
            connection,
            GuardConfirmation,
            "INSERT INTO guard_confirmations "
            "(code, project_id, session_id, rules, fingerprint, excerpt, warned_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING *",
            (
                _free_code(connection, since),
                warning.project_id,
                warning.session_id,
                warning.rules,
                warning.fingerprint,
                warning.excerpt,
                warning.warned_at,
            ),
        )


def _free_code(connection: sqlite3.Connection, since: datetime) -> str:
    """A code that no row warned at or after `since` holds."""
    while True:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        taken = connection.execute(
            "SELECT 1 FROM guard_confirmations WHERE code = ? AND warned_at >= ?", (code, since)
        ).fetchone()
        if taken is None:
            return code


def confirm(connection: sqlite3.Connection, confirmation: NewConfirmation) -> GuardConfirmation:
    """Write the reason and the time on the unconfirmed row of the code, which the session's own
    warning wrote inside the window. The store refuses an unknown code, a code of another session, an
    expired code and a confirmed code."""
    code, session_id, at = confirmation.code, confirmation.session_id, confirmation.at
    with write_transaction(connection):
        row = row_of_code(connection, code)
        if row.session_id != session_id:
            raise YesMergeError(f"the code {code} belongs to the warning of another session")
        if row.confirmable_until() < at:
            raise YesMergeError(f"the code {code} expired; repeat the call for a new warning and a new code")
        if row.confirmed_at is not None:
            raise YesMergeError(f"the code {code} is confirmed already")
        confirmed = fetch_one(
            connection,
            GuardConfirmation,
            "UPDATE guard_confirmations SET reason = ?, confirmed_at = ? WHERE id = ? RETURNING *",
            (confirmation.reason, at, row.id),
        )
        assert confirmed is not None, "the write transaction holds the row that it just read"
        return confirmed


def row_of_code(connection: sqlite3.Connection, code: str) -> GuardConfirmation:
    """The newest row that carries the code. The store refuses a code that no row carries."""
    row = fetch_one(
        connection,
        GuardConfirmation,
        "SELECT * FROM guard_confirmations WHERE code = ? ORDER BY warned_at DESC LIMIT 1",
        (code,),
    )
    if row is None:
        raise YesMergeError(f"no warning and no refusal carries the code {code}")
    return row


def use_confirmation(connection: sqlite3.Connection, call: CallKey, at: datetime) -> GuardConfirmation | None:
    """Mark used, in one conditional write, the confirmed and unused row of the same session and call
    confirmed inside the window, and return the row. None when no such row is left."""
    with write_transaction(connection):
        return fetch_one(
            connection,
            GuardConfirmation,
            "UPDATE guard_confirmations SET used_at = ? WHERE id = ("
            f"SELECT id FROM guard_confirmations WHERE {_SAME_CALL} AND confirmed_at >= ? "
            "AND used_at IS NULL ORDER BY warned_at DESC LIMIT 1"
            ") AND used_at IS NULL RETURNING *",
            (at, call.session_id, call.fingerprint, at - CONFIRMATION_WINDOW),
        )


def confirmed_count(connection: sqlite3.Connection, project_id: int, since: datetime) -> int:
    """How many rows of the project were confirmed at `since` or later."""
    (count,) = connection.execute(
        "SELECT count(*) FROM guard_confirmations WHERE project_id = ? AND confirmed_at >= ?",
        (project_id, since),
    ).fetchone()
    return count


def confirmations_between(connection: sqlite3.Connection, start: datetime, end: datetime) -> list[ListedConfirmation]:
    """The rows of every project confirmed at `start` or later and before `end`, the newest first, each
    with the branch of the lease that its session held at the warning."""
    return fetch_all(
        connection,
        ListedConfirmation,
        "SELECT projects.repo, confirmations.session_id, confirmations.rules, confirmations.excerpt, "
        "confirmations.reason, confirmations.confirmed_at, "
        "(SELECT work_items.branch FROM leases JOIN work_items ON work_items.id = leases.work_item_id "
        "WHERE leases.session_id = confirmations.session_id AND work_items.project_id = confirmations.project_id "
        "AND leases.started_at <= confirmations.warned_at "
        "AND (leases.ended_at IS NULL OR leases.ended_at >= confirmations.warned_at) "
        "ORDER BY leases.started_at DESC LIMIT 1) AS branch "
        "FROM guard_confirmations AS confirmations JOIN projects ON projects.id = confirmations.project_id "
        "WHERE confirmations.confirmed_at >= ? AND confirmations.confirmed_at < ? "
        "ORDER BY confirmations.confirmed_at DESC, confirmations.id DESC",
        (start, end),
    )
