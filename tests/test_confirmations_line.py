"""The line that reports the guard in `yesmerge inbox`: the count of the project's confirmations of
the last 24 hours."""

import sqlite3
from collections.abc import Generator
from datetime import UTC, datetime

import pytest
from sample_rows import PARENT_ROWS, insert

from yesmerge.cli.board import confirmations_line
from yesmerge.store.connection import open_database
from yesmerge.store.rows import utc_text

NOW = datetime.now(UTC)


@pytest.fixture
def connection() -> Generator[sqlite3.Connection]:
    with open_database() as opened:
        insert(opened, *PARENT_ROWS[0])
        yield opened


@pytest.mark.parametrize(
    ("confirmed", "line"),
    [
        (0, None),
        (1, "1 guard confirmation in the last 24 hours: `yesmerge confirmations` lists them"),
        (2, "2 guard confirmations in the last 24 hours: `yesmerge confirmations` lists them"),
    ],
)
def test_the_confirmations_line_counts_the_rows_confirmed_in_24_hours(
    connection: sqlite3.Connection, confirmed: int, line: str | None
) -> None:
    for index in range(confirmed):
        row = {"code": f"AC{index}E", "project_id": 1, "session_id": "s", "rules": "merge-route"}
        row |= {"fingerprint": str(index), "excerpt": "gh pr merge 12", "warned_at": utc_text(NOW)}
        insert(connection, "guard_confirmations", row | {"reason": "why", "confirmed_at": utc_text(NOW)})
    assert confirmations_line(connection, 1, NOW) == line
