"""The reads of the tables that no store function writes yet, over the sample rows."""

import sqlite3
from collections.abc import Callable
from datetime import datetime

import pytest
from pydantic import BaseModel
from sample_rows import T0, VALID_ROWS, insert

from yesmerge.models.complexity import FileChange, FileTotals
from yesmerge.store.complexity import checkpoints_of
from yesmerge.store.evidence import evidence_at
from yesmerge.store.notice_clocks import find_notice_clock
from yesmerge.store.reviews import findings_of, review_runs_of

Read = Callable[[sqlite3.Connection], BaseModel | None]

#: (table, the read that finds its sample row, one field of the row, its expected value)
READS: list[tuple[str, Read, str, object]] = [
    ("evidence_checks", lambda connection: evidence_at(connection, 1, "abc")[0], "passed", True),
    ("evidence_checks", lambda connection: evidence_at(connection, 1, "abc")[0], "at", datetime.fromisoformat(T0)),
    (
        "complexity_checkpoints",
        lambda connection: checkpoints_of(connection, 1)[0],
        "per_file",
        {
            "src/a.py": FileChange(
                base=FileTotals(cognitive=1, cyclomatic=2), head=FileTotals(cognitive=3, cyclomatic=4)
            )
        },
    ),
    ("review_runs", lambda connection: review_runs_of(connection, 1)[-1], "reviewer_session_id", "session-3"),
    ("review_findings", lambda connection: findings_of(connection, 1)[0], "fix_disposition", "escalated"),
    (
        "notice_clocks",
        lambda connection: find_notice_clock(connection, 1, "approval:7"),
        "notified_at",
        datetime.fromisoformat(T0),
    ),
]


@pytest.mark.parametrize(("table", "read", "field", "expected"), READS)
def test_each_read_returns_its_row_as_a_model(  # noqa: PLR0913
    connection: sqlite3.Connection, table: str, read: Read, field: str, expected: object
) -> None:
    insert(connection, table, VALID_ROWS[table])
    assert getattr(read(connection), field) == expected
