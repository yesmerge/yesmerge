"""The `complexity_checkpoints` table: the complexity measurements of a work item."""

import json
import sqlite3

from yesmerge.models.complexity import ComplexityCheckpoint, NewCheckpoint
from yesmerge.store.rows import fetch_all, insert_returning
from yesmerge.store.transaction import write_transaction

_COLUMNS = tuple(NewCheckpoint.model_fields)
_INSERT = f"INSERT INTO complexity_checkpoints ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' for _ in _COLUMNS)})"
#: The fix row of the same work item, head and review comment takes the new measurement.
_REPLACE = " ON CONFLICT (work_item_id, head_sha, kind, label) DO UPDATE SET " + ", ".join(
    f"{column} = excluded.{column}" for column in _COLUMNS
)


def checkpoints_of(connection: sqlite3.Connection, work_item_id: int) -> list[ComplexityCheckpoint]:
    """Every complexity measurement of a work item, oldest first."""
    return fetch_all(
        connection,
        ComplexityCheckpoint,
        "SELECT * FROM complexity_checkpoints WHERE work_item_id = ? ORDER BY recorded_at, id",
        (work_item_id,),
    )


def add_checkpoint(connection: sqlite3.Connection, checkpoint: NewCheckpoint) -> ComplexityCheckpoint:
    """Store one measurement in a transaction of its own. The unique key refuses a second row of the
    same work item, head, kind and label."""
    with write_transaction(connection):
        return insert_returning(connection, ComplexityCheckpoint, f"{_INSERT} RETURNING *", _values(checkpoint))


def put_fix(connection: sqlite3.Connection, checkpoint: NewCheckpoint) -> ComplexityCheckpoint:
    """Store the measurement of one review fix in a transaction of its own, replacing the row of the
    same fix at the same head, so that a fix measured again keeps only its last measurement."""
    if checkpoint.kind != "review_fix":
        raise ValueError(f"only a review_fix row is replaced, not a {checkpoint.kind} row")
    with write_transaction(connection):
        return insert_returning(
            connection, ComplexityCheckpoint, f"{_INSERT}{_REPLACE} RETURNING *", _values(checkpoint)
        )


def _values(checkpoint: NewCheckpoint) -> list[object]:
    fields = checkpoint.model_dump()
    fields["per_file"] = json.dumps(fields["per_file"])
    return [fields[column] for column in _COLUMNS]
