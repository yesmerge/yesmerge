"""The `deliveries` table: one delivery, from its start to its close. `open_delivery` is the one way
a delivery opens. Every other write of a delivery holds only while the row is open, at the step and
under the owner the command read."""

import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime

from yesmerge.models import YesMergeError
from yesmerge.models.deliveries import (
    Delivery,
    DeliveryChangedError,
    DeliveryClosing,
    DeliveryFacts,
    DeliveryRequest,
    DeliveryStep,
    OpenDeliveriesChangedError,
    OpeningPlan,
    StepWrite,
    Verification,
)
from yesmerge.models.escapes import NewEscape
from yesmerge.store.escapes import add_escape
from yesmerge.store.rows import fetch_all, fetch_one, insert_returning
from yesmerge.store.transaction import write_transaction
from yesmerge.store.work import write_work_item_close

_FACTS = (
    "SELECT deliveries.*, work_items.pr_number, work_items.branch, work_items.outcome "
    "FROM deliveries JOIN work_items ON work_items.id = deliveries.work_item_id WHERE work_items.project_id = ?"
)
#: The condition of every write of an open delivery: the row is open, at the step and under the owner
#: that the command read. `_held` gives its values.
_HELD = "WHERE id = ? AND closed_at IS NULL AND stage = ? AND owner_pid IS ? AND owner_started_at IS ?"


def deliveries_of_project(connection: sqlite3.Connection, project_id: int) -> list[DeliveryFacts]:
    """Every delivery of the project, the oldest first."""
    return fetch_all(connection, DeliveryFacts, f"{_FACTS} ORDER BY deliveries.id", (project_id,))


def open_deliveries_of_project(connection: sqlite3.Connection, project_id: int) -> list[DeliveryFacts]:
    """The open deliveries of the project, the oldest first."""
    return fetch_all(
        connection, DeliveryFacts, f"{_FACTS} AND deliveries.closed_at IS NULL ORDER BY deliveries.id", (project_id,)
    )


def open_delivery(connection: sqlite3.Connection, request: DeliveryRequest, plan: OpeningPlan) -> Delivery:
    """Open or resume the delivery of a work item in one write transaction. The transaction reads
    the project's open rows again and refuses when they differ from the rows the plan judged. It
    then closes the plan's step-0 rows, and gives the plan's row to the requesting process, or
    writes a new row at step 0."""
    with write_transaction(connection):
        if tuple(open_deliveries_of_project(connection, request.project_id)) != plan.judged:
            raise OpenDeliveriesChangedError
        for row in plan.closes:
            _update(connection, row, "closed_at = ?, note = ?", (request.at, plan.close_note))
        owner = (request.owner.pid, request.owner.started_at)
        if plan.resume is not None:
            return _update(connection, plan.resume, "owner_pid = ?, owner_started_at = ?", owner)
        return insert_returning(
            connection,
            Delivery,
            "INSERT INTO deliveries (work_item_id, evaluated_head, stage, owner_pid, owner_started_at) "
            "VALUES (?, ?, ?, ?, ?) RETURNING *",
            (request.work_item_id, request.evaluated_head, DeliveryStep.PREPARED, *owner),
        )


def write_step(connection: sqlite3.Connection, delivery: Delivery, write: StepWrite) -> Delivery:
    """Move the delivery to the step it reached, in a transaction of its own, with the merge or
    the verification the step gave. A new verification replaces the old one. The store refuses a
    step lower than the row's. A merge that carries an escape line writes its row of `escapes` in the same transaction."""
    with write_transaction(connection):
        return _write_step(connection, delivery, write)


def write_migration_files(connection: sqlite3.Connection, delivery: Delivery, paths: Sequence[str]) -> Delivery:
    """Write the migration files of the evaluated head, once. A row that holds them keeps them."""
    with write_transaction(connection):
        return _update(connection, delivery, "migration_files = coalesce(migration_files, ?)", (json.dumps(paths),))


def write_deployed_at(connection: sqlite3.Connection, delivery: Delivery, at: datetime) -> Delivery:
    """Write the start of the deploy step, once. A row that holds one keeps it, so a resume keeps the
    start of the first run."""
    with write_transaction(connection):
        return _update(connection, delivery, "deployed_at = coalesce(deployed_at, ?)", (at,))


def hand_off_deployed(connection: sqlite3.Connection, delivery: Delivery) -> None:
    """Move the delivery to step 2 and give up its owner, for the process of the release that the
    deploy installed. The write names only the columns of the row's key, its step and its owner, and
    reads no row back, so that it holds after a migration that changed the other columns."""
    with write_transaction(connection):
        cursor = connection.execute(
            f"UPDATE deliveries SET stage = ?, owner_pid = NULL, owner_started_at = NULL {_HELD}",
            (DeliveryStep.DEPLOYED, *_held(delivery)),
        )
        if cursor.rowcount != 1:
            raise DeliveryChangedError(delivery)


def close_delivery(connection: sqlite3.Connection, delivery: Delivery, closing: DeliveryClosing) -> None:
    """Close the delivery with its note in one write transaction, and close its work item in the same
    transaction when `closing` carries the work item's close."""
    with write_transaction(connection):
        _close(connection, delivery, closing)


def _write_step(connection: sqlite3.Connection, delivery: Delivery, write: StepWrite) -> Delivery:
    """The step write of `write_step`, inside the caller's write transaction."""
    if write.stage < delivery.stage:
        raise YesMergeError(f"delivery {delivery.id} stands at step {delivery.stage}; step {write.stage} is lower")
    if write.escape is not None:
        if write.merged_at is None:
            raise AssertionError("a step write with an escape line is a merge, which carries the merge time")
        add_escape(connection, NewEscape(**write.escape.model_dump(), work_item_id=delivery.work_item_id))
    return _update(
        connection,
        delivery,
        "stage = ?, merge_sha = coalesce(?, merge_sha), merged_at = coalesce(?, merged_at), "
        "verification = coalesce(?, verification)",
        (write.stage, write.merge_sha, write.merged_at, _verification(write.verification)),
    )


def _close(connection: sqlite3.Connection, delivery: Delivery, closing: DeliveryClosing) -> None:
    """The close of `close_delivery`, inside the caller's write transaction."""
    if closing.work_item is not None and closing.work_item.work_item.id != delivery.work_item_id:
        raise AssertionError(f"delivery {delivery.id} is not of work item {closing.work_item.work_item.id}")
    _update(connection, delivery, "closed_at = ?, note = ?", (closing.at, closing.note))
    if closing.work_item is not None:
        write_work_item_close(connection, closing.work_item)


def _update(connection: sqlite3.Connection, delivery: Delivery, assignments: str, values: Sequence[object]) -> Delivery:  # noqa: PLR0913
    """Run the assignments on the delivery's row inside the caller's write transaction, only while the
    row is open, at the step and under the owner the command read, and return the row."""
    row = fetch_one(
        connection,
        Delivery,
        f"UPDATE deliveries SET {assignments} {_HELD} RETURNING *",
        (*values, *_held(delivery)),
    )
    if row is None:
        raise DeliveryChangedError(delivery)
    return row


def _held(delivery: Delivery) -> tuple[object, ...]:
    """The values of `_HELD` for the row as the command read it."""
    return (delivery.id, delivery.stage, delivery.owner_pid, delivery.owner_started_at)


def _verification(verification: Verification | None) -> str | None:
    return None if verification is None else verification.model_dump_json()
