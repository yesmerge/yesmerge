"""The reads of the whole database that never change it, the backup copy and the read-only query,
and the check of a backup copy."""

import sqlite3
from collections.abc import Callable, Collection
from pathlib import Path

from yesmerge.models import QueryResult, YesMergeError
from yesmerge.store.connection import open_file_read_only, open_read_only


def write_copy(target: Path) -> None:
    """Write a copy of the database to `target` with `VACUUM INTO`. SQLite writes
    the copy from one read transaction, the part still in the WAL file included, so a copy never
    holds half of a write, as a copy of the file could. The copy keeps the database's schema
    version, because the connection does not migrate."""
    with open_read_only() as connection:
        connection.execute("VACUUM INTO ?", (str(target),))


def check_copy(copy: Path) -> None:
    """Raise when SQLite's `quick_check` finds the copy at `copy` damaged, or cannot read the copy
    as a database."""
    with open_file_read_only(copy) as connection:
        try:
            (result,) = connection.execute("PRAGMA quick_check(1)").fetchone()
        except sqlite3.Error as error:
            raise YesMergeError(f"the copy {copy} failed its check: {error}") from error
    if result != "ok":
        raise YesMergeError(f"the copy {copy} failed its check: {result}")


def read_only_query(sql: str, hidden_tables: Collection[str] = ()) -> QueryResult:
    """Run one SQL statement and return its rows. SQLite itself refuses a write: the connection is
    read-only, and `query_only` also refuses a write into the temporary schema. A limit of zero
    attached databases refuses `ATTACH` and `VACUUM INTO` before SQLite creates their file. SQLite's
    authorizer refuses each read of a table of `hidden_tables`, also through a subquery. A refused
    or invalid statement raises the error SQLite gave."""
    with open_read_only() as connection:
        connection.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        connection.execute("PRAGMA query_only = ON")
        if hidden_tables:
            connection.set_authorizer(_refusal_of_reads(hidden_tables))
        try:
            cursor = connection.execute(sql)
            rows = cursor.fetchall()
        except sqlite3.Error as error:
            raise YesMergeError(f"the query failed: {error}") from error
        columns = tuple(column[0] for column in cursor.description or ())
    return QueryResult(columns=columns, rows=tuple(rows))


def _refusal_of_reads(
    hidden_tables: Collection[str],
) -> Callable[[int, str | None, str | None, str | None, str | None], int]:
    """The authorizer of SQLite that refuses each read of a column of `hidden_tables`, and allows
    every other action. SQLite reports a table that a statement names without a column, such as in
    `count(*)`, as a read of the empty column."""

    def authorized(action: int, table: str | None, *_others: str | None) -> int:
        refused = action == sqlite3.SQLITE_READ and table in hidden_tables
        return sqlite3.SQLITE_DENY if refused else sqlite3.SQLITE_OK

    return authorized
