"""The health monitor's tables: the signature rows, one per issue, with their day counts, and the
cursor of each source. Each write runs inside the caller's write transaction."""

import json
import sqlite3
from datetime import datetime, timedelta

from yesmerge.models import YesMergeError
from yesmerge.models.github import IssueReference
from yesmerge.models.health import (
    LevelClass,
    Sample,
    SignatureDay,
    SignatureRow,
    SignatureState,
    SignedRecord,
    SourceCursor,
)
from yesmerge.store.rows import fetch_all, fetch_one, insert_returning

#: How many of the newest records a signature row keeps.
SAMPLES_KEPT = 10
#: How long after its issue's close a signature's record still joins the closed row. A fix closes the
#: issue when its PR merges, and production logs the old error until the fix runs there.
CLOSE_GRACE = timedelta(hours=6)
#: How long a row in `ignored` keeps an urgent line from a new issue. A drop judges the cause of its day,
#: and the signature can return with another one. In the 70 days that set the value, one row with 1,291
#: lines would have filed 4 more issues, and two outages of another cause came 22 days apart.
DROP_TERM = timedelta(days=14)


def add_record(connection: sqlite3.Connection, signed: SignedRecord) -> SignatureRow:
    """Add the record to the row that its time belongs to, by this routing: the oldest
    closed row whose issue closed after the record's time, else the newest closed row when the record
    came at most `CLOSE_GRACE` after its issue's close, else the open row, else a new row, which
    waits for its issue in the class `issue` and only counts in the class `count`. An urgent record
    that `returns_after_its_drop` closes the open row first, and starts a new row. Add one to that
    row's count of the record's day. Return the row as it stands after."""
    existing = _row_of_record(connection, signed)
    sample, at = signed.sample, signed.sample.at
    if existing is not None and returns_after_its_drop(existing, at, urgent=signed.urgent):
        close_row(connection, existing.id, _ignored_at(existing))
        existing = None
    if existing is None:
        state: SignatureState = "waiting" if signed.level_class == "issue" else "counting"
        row = insert_returning(
            connection,
            SignatureRow,
            "INSERT INTO health_signatures (project_id, hash, signature, source, level_class, first_at, "
            "last_at, count, state, samples) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?) RETURNING *",
            (
                signed.project_id,
                signed.hash,
                signed.signature,
                signed.source,
                signed.level_class,
                at,
                at,
                state,
                _samples_text((sample,)),
            ),
        )
    else:
        samples = (*existing.samples, sample)[-SAMPLES_KEPT:]
        row = insert_returning(
            connection,
            SignatureRow,
            "UPDATE health_signatures SET last_at = max(last_at, ?), count = count + 1, samples = ? "
            "WHERE id = ? RETURNING *",
            (at, _samples_text(samples), existing.id),
        )
    connection.execute(
        "INSERT INTO health_signature_days (signature_id, day, count) VALUES (?, ?, 1) "
        "ON CONFLICT (signature_id, day) DO UPDATE SET count = count + 1",
        (row.id, signed.day),
    )
    return row


def _row_of_record(connection: sqlite3.Connection, signed: SignedRecord) -> SignatureRow | None:
    """The closed row whose incident still ran when the record was logged, else the newest closed row
    when the record came within the grace period after its close, else the open row."""
    key = (signed.project_id, signed.hash, signed.level_class)
    ended_later = fetch_one(
        connection,
        SignatureRow,
        "SELECT * FROM health_signatures WHERE project_id = ? AND hash = ? AND level_class = ? AND state = 'closed' "
        "AND closed_at > ? ORDER BY closed_at, id LIMIT 1",
        (*key, signed.sample.at),
    )
    if ended_later is not None:
        return ended_later
    newest = newest_closed_row(connection, *key)
    if newest is not None and newest.closed_at is not None and signed.sample.at <= newest.closed_at + CLOSE_GRACE:
        return newest
    return open_row(connection, *key)


def returns_after_its_drop(row: SignatureRow, at: datetime, *, urgent: bool) -> bool:
    """Whether a record of the row's signature at the time `at` needs a new issue although the row is in
    `ignored`: the record is urgent, and came more than `DROP_TERM` after the drop."""
    return urgent and row.state == "ignored" and at > _ignored_at(row) + DROP_TERM


def _ignored_at(row: SignatureRow) -> datetime:
    assert row.ignored_at is not None, f"the row {row.id} in {row.state} carries the time of its drop"
    return row.ignored_at


def _samples_text(samples: tuple[Sample, ...]) -> str:
    return json.dumps([sample.model_dump(mode="json") for sample in samples])


def open_row(  # noqa: PLR0913
    connection: sqlite3.Connection, project_id: int, signature_hash: str, level_class: LevelClass
) -> SignatureRow | None:
    """The row of the signature and the level class that is not closed, of which there is at most one."""
    return fetch_one(
        connection,
        SignatureRow,
        "SELECT * FROM health_signatures WHERE project_id = ? AND hash = ? AND level_class = ? AND state != 'closed'",
        (project_id, signature_hash, level_class),
    )


def newest_closed_row(  # noqa: PLR0913
    connection: sqlite3.Connection, project_id: int, signature_hash: str, level_class: LevelClass
) -> SignatureRow | None:
    """The newest closed row of the signature and the level class."""
    return fetch_one(
        connection,
        SignatureRow,
        "SELECT * FROM health_signatures WHERE project_id = ? AND hash = ? AND level_class = ? AND state = 'closed' "
        "ORDER BY closed_at DESC, id DESC LIMIT 1",
        (project_id, signature_hash, level_class),
    )


def row_of_id(connection: sqlite3.Connection, row_id: int) -> SignatureRow:
    row = fetch_one(connection, SignatureRow, "SELECT * FROM health_signatures WHERE id = ?", (row_id,))
    if row is None:
        raise YesMergeError(f"no signature row has the id {row_id}")
    return row


def signature_rows(connection: sqlite3.Connection, project_id: int, state: SignatureState) -> list[SignatureRow]:
    """The project's rows in `state`, the oldest first signature first."""
    return fetch_all(
        connection,
        SignatureRow,
        "SELECT * FROM health_signatures WHERE project_id = ? AND state = ? ORDER BY first_at, id",
        (project_id, state),
    )


def rows_of_project(connection: sqlite3.Connection, project_id: int) -> list[SignatureRow]:
    """Every row of the project, the oldest first signature first."""
    return fetch_all(
        connection,
        SignatureRow,
        "SELECT * FROM health_signatures WHERE project_id = ? ORDER BY first_at, id",
        (project_id,),
    )


def days_since(connection: sqlite3.Connection, project_id: int, first_day: str) -> list[SignatureDay]:
    """The day counts of the project's rows from the local day `first_day` on."""
    return fetch_all(
        connection,
        SignatureDay,
        "SELECT health_signature_days.* FROM health_signature_days JOIN health_signatures "
        "ON health_signatures.id = health_signature_days.signature_id "
        "WHERE health_signatures.project_id = ? AND health_signature_days.day >= ?",
        (project_id, first_day),
    )


def mark_urgent(connection: sqlite3.Connection, row_id: int) -> None:
    connection.execute("UPDATE health_signatures SET urgent = 1 WHERE id = ?", (row_id,))


def mark_issued(connection: sqlite3.Connection, row_id: int, issue: IssueReference, reported_count: int) -> None:  # noqa: PLR0913 -- a model of the issue and the count would serve this call alone
    """Move the row to `issued` with the issue's repository and number, and the count that the issue
    reports."""
    connection.execute(
        "UPDATE health_signatures SET state = 'issued', issue_repo = ?, issue_number = ?, reported_count = ?, "
        "filing_title = NULL WHERE id = ?",
        (issue.repo, issue.number, reported_count, row_id),
    )


def mark_filing(connection: sqlite3.Connection, row_id: int, title: str, repo: str) -> None:  # noqa: PLR0913 -- a model of the title and the repository would serve this call alone
    """Keep the title and the repository of the waiting row's filing before the filing, since GitHub
    may make the issue of a filing that fails."""
    connection.execute(
        "UPDATE health_signatures SET filing_title = ?, issue_repo = ? WHERE id = ?", (title, repo, row_id)
    )


def close_row(connection: sqlite3.Connection, row_id: int, closed_at: datetime) -> None:
    """End the row at `closed_at`: its issue closed as completed, or an urgent line returned after its drop."""
    connection.execute("UPDATE health_signatures SET state = 'closed', closed_at = ? WHERE id = ?", (closed_at, row_id))


def ignore_row(connection: sqlite3.Connection, row_id: int, ignored_at: datetime) -> None:
    """Keep the row counting with no comment from `ignored_at` on: its issue closed as not planned, or is
    gone."""
    connection.execute(
        "UPDATE health_signatures SET state = 'ignored', ignored_at = ? WHERE id = ?", (ignored_at, row_id)
    )


def mark_reported(connection: sqlite3.Connection, row_id: int, reported_count: int) -> None:
    connection.execute("UPDATE health_signatures SET reported_count = ? WHERE id = ?", (reported_count, row_id))


def source_cursor(connection: sqlite3.Connection, project_id: int, source: str) -> SourceCursor | None:
    """The cursor row of the source, or None before its first read."""
    return fetch_one(
        connection,
        SourceCursor,
        "SELECT * FROM health_cursors WHERE project_id = ? AND source = ?",
        (project_id, source),
    )


def put_cursor(connection: sqlite3.Connection, cursor: SourceCursor) -> None:
    """Write the source's cursor row, in place of the row it had."""
    connection.execute(
        "INSERT INTO health_cursors (project_id, source, cursor) VALUES (?, ?, ?) "
        "ON CONFLICT (project_id, source) DO UPDATE SET cursor = excluded.cursor",
        (cursor.project_id, cursor.source, cursor.cursor),
    )
