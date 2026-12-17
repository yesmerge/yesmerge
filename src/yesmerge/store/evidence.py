"""The `evidence_checks` table: one check result at one head."""

import sqlite3
from collections.abc import Iterable

from yesmerge.models.evidence import CheckName, EvidenceCheck
from yesmerge.store.rows import fetch_all
from yesmerge.store.transaction import write_transaction


def _names(columns: Iterable[str]) -> str:
    """The columns as SQL names, each quoted, because `check` is an SQL keyword."""
    return ", ".join(f'"{column}"' for column in columns)


_KEY = ("work_item_id", "head_sha", "check")
_COLUMNS = tuple(EvidenceCheck.model_fields)
_INSERT_ON_KEY_CONFLICT = (
    f"INSERT INTO evidence_checks ({_names(_COLUMNS)}) VALUES ({', '.join('?' for _ in _COLUMNS)}) "
    f"ON CONFLICT ({_names(_KEY)})"
)
#: The row of the same work item, head and check takes the new result.
_REPLACE = f"{_INSERT_ON_KEY_CONFLICT} DO UPDATE SET " + ", ".join(
    f'"{column}" = excluded."{column}"' for column in _COLUMNS if column not in _KEY
)


def evidence_at(connection: sqlite3.Connection, work_item_id: int, head_sha: str) -> list[EvidenceCheck]:
    """The check results of a work item at one head."""
    return fetch_all(
        connection,
        EvidenceCheck,
        'SELECT * FROM evidence_checks WHERE work_item_id = ? AND head_sha = ? ORDER BY "check"',
        (work_item_id, head_sha),
    )


def latest_check(connection: sqlite3.Connection, work_item_id: int, check: CheckName) -> EvidenceCheck | None:
    """The newest result of the check on the work item, at any head, or None before the first one."""
    rows = fetch_all(
        connection,
        EvidenceCheck,
        'SELECT * FROM evidence_checks WHERE work_item_id = ? AND "check" = ? ORDER BY at DESC LIMIT 1',
        (work_item_id, check),
    )
    return rows[0] if rows else None


def newest_passed_tests(
    connection: sqlite3.Connection, work_item_id: int, other_than_head: str
) -> EvidenceCheck | None:
    """The newest `tests` result of a work item that passed and ran a test command, at a head other
    than `other_than_head`. None when the work item holds no such result."""
    rows = fetch_all(
        connection,
        EvidenceCheck,
        "SELECT * FROM evidence_checks WHERE work_item_id = ? AND head_sha != ? AND \"check\" = 'tests'"
        " AND passed = 1 AND test_command IS NOT NULL ORDER BY at DESC LIMIT 1",
        (work_item_id, other_than_head),
    )
    return rows[0] if rows else None


def put_evidence_check(connection: sqlite3.Connection, check: EvidenceCheck) -> None:
    """Store one check result in a transaction of its own, in place of the result of the same check
    of the work item at the same head, so that a passed check after a failed one counts."""
    with write_transaction(connection):
        connection.execute(_REPLACE, _values(check))


def _values(check: EvidenceCheck) -> list[object]:
    fields = check.model_dump()
    return [fields[column] for column in _COLUMNS]
