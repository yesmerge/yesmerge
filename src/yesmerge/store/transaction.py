"""The one way the tool writes: a transaction that takes the write lock at its start."""

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager


@contextmanager
def write_transaction(connection: sqlite3.Connection) -> Generator[None]:
    """Commit what the block wrote, or roll all of it back when the block raises. `BEGIN
    IMMEDIATE` makes a second writer wait for the busy timeout instead of failing later."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")
