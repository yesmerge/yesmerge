"""The writes and reads of `deliveries`: the opening, which keeps one delivery of a project open at a
time, the step writes and the close, over a database with PR #701 of work item 1, at tier auto,
and PR #702 of work item 2, at tier human."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from conftest import RegisteredCheckout
from pydantic import ValidationError
from sample_rows import insert

from yesmerge.domain.deliveries import plan_opening
from yesmerge.models import YesMergeError
from yesmerge.models.deliveries import (
    Delivery,
    DeliveryChangedError,
    DeliveryClosing,
    DeliveryRequest,
    DeliveryStep,
    JudgedDelivery,
    OpenDeliveriesChangedError,
    Owner,
    Probe,
    StepWrite,
    Verification,
)
from yesmerge.models.escapes import EscapeLine
from yesmerge.models.tier_changes import Tier
from yesmerge.models.work import Claim, Closing, Intake, NewWorkItem, WorkItem, WorkItemChangedError
from yesmerge.store.connection import open_database
from yesmerge.store.deliveries import (
    close_delivery,
    deliveries_of_project,
    hand_off_deployed,
    open_deliveries_of_project,
    open_delivery,
    write_deployed_at,
    write_migration_files,
    write_step,
)
from yesmerge.store.rows import utc_text
from yesmerge.store.work import add_work_item, claim, find_work_item_of_pr, set_pr_number

T0 = datetime(2026, 9, 26, 9, 0, tzinfo=UTC)
HEAD = "a" * 40
OWNER = Owner(pid=4242, started_at=T0)
LATER_OWNER = Owner(pid=4343, started_at=T0 + timedelta(hours=1))
GREEN = Verification(measured_at=T0, probes=(Probe(name="site", passed=True, detail="200"),))
ITEMS: tuple[tuple[str, int, Tier], ...] = (("own", 701, "auto"), ("other", 702, "human"))
RED = Verification(measured_at=T0, probes=(Probe(name="site", passed=False, detail="502"),))


@pytest.fixture
def database(registered_checkout: RegisteredCheckout) -> sqlite3.Connection:
    connection = registered_checkout.connection
    for branch, pr, tier in ITEMS:
        intake = Intake(tier=tier, criterion="criterion 1")
        item = add_work_item(connection, NewWorkItem(project_id=1, branch=branch, intake=intake, at=T0))
        assert item is not None
        set_pr_number(connection, item, pr)
    return connection


def opened(connection: sqlite3.Connection, work_item_id: int, owner: Owner = OWNER) -> Delivery:
    """Open the delivery of the work item after judging every open row's owner gone and every step-0
    row unmerged."""
    rows = open_deliveries_of_project(connection, 1)
    plan = plan_opening(
        work_item_id,
        700 + work_item_id,
        [JudgedDelivery(row=row, owner_alive=False, merged_at_head=False) for row in rows],
    )
    request = DeliveryRequest(project_id=1, work_item_id=work_item_id, evaluated_head=HEAD, owner=owner, at=T0)
    return open_delivery(connection, request, plan)


def row_at(connection: sqlite3.Connection, work_item_id: int, stage: DeliveryStep) -> None:
    """An open row of the work item at the step, whose owner is `OWNER`."""
    merged = {} if stage == DeliveryStep.PREPARED else {"merge_sha": "m" * 40, "merged_at": utc_text(T0)}
    insert(
        connection,
        "deliveries",
        {
            "work_item_id": work_item_id,
            "evaluated_head": HEAD,
            "stage": stage,
            "owner_pid": OWNER.pid,
            "owner_started_at": utc_text(OWNER.started_at),
        }
        | merged,
    )


def item(connection: sqlite3.Connection, pr: int) -> WorkItem:
    found = find_work_item_of_pr(connection, 1, pr)
    assert found is not None
    return found


def test_the_opening_writes_a_row_at_step_0_for_its_process(database: sqlite3.Connection) -> None:
    delivery = opened(database, 1)
    assert (delivery.stage, delivery.evaluated_head, delivery.owner_pid, delivery.owner_started_at) == (
        DeliveryStep.PREPARED,
        HEAD,
        OWNER.pid,
        OWNER.started_at,
    )
    assert delivery.migration_files is None


def test_an_opening_whose_rows_changed_since_its_judgement_is_refused(database: sqlite3.Connection) -> None:
    with open_database() as other:
        judged_empty = plan_opening(2, 702, [])
        opened(database, 1)
        request = DeliveryRequest(project_id=1, work_item_id=2, evaluated_head=HEAD, owner=LATER_OWNER, at=T0)
        with pytest.raises(OpenDeliveriesChangedError):
            open_delivery(other, request, judged_empty)
    assert [row.pr_number for row in open_deliveries_of_project(database, 1)] == [701]


def test_the_opening_closes_a_stranded_row_and_resumes_the_prs_own_row(database: sqlite3.Connection) -> None:
    row_at(database, 2, DeliveryStep.PREPARED)
    row_at(database, 1, DeliveryStep.DEPLOYED)
    resumed = opened(database, 1, LATER_OWNER)
    assert (resumed.id, resumed.stage, resumed.owner_pid) == (2, DeliveryStep.DEPLOYED, LATER_OWNER.pid)
    stranded = deliveries_of_project(database, 1)[0]
    assert (stranded.closed_at, stranded.note) == (
        T0,
        "closed at the opening of a delivery of #701: its owner was gone, and its PR had not merged at its head",
    )


def test_the_steps_count_up_with_the_merge_and_the_verification(database: sqlite3.Connection) -> None:
    delivery = opened(database, 1)
    merged = write_step(database, delivery, StepWrite(stage=DeliveryStep.MERGED, merge_sha="m" * 40, merged_at=T0))
    red = write_step(
        database,
        write_step(database, merged, StepWrite(stage=DeliveryStep.MIGRATED)),
        StepWrite(stage=DeliveryStep.MIGRATED, verification=RED),
    )
    green = write_step(database, red, StepWrite(stage=DeliveryStep.VERIFIED, verification=GREEN))
    assert (green.stage, green.merge_sha, green.merged_at, green.verification) == (
        DeliveryStep.VERIFIED,
        "m" * 40,
        T0,
        GREEN,
    )
    with pytest.raises(YesMergeError, match="delivery 1 stands at step 4; step 2 is lower"):
        write_step(database, green, StepWrite(stage=DeliveryStep.DEPLOYED))


@pytest.mark.parametrize(
    ("stage", "verification", "refusal"),
    [
        (DeliveryStep.MERGED, None, "step 1 carries the merge commit and the merge time"),
        (DeliveryStep.VERIFIED, RED, "a red verification leaves the delivery at step 3"),
    ],
)
def test_a_step_write_carries_what_its_step_means(
    stage: DeliveryStep, verification: Verification | None, refusal: str
) -> None:
    with pytest.raises(ValidationError, match=refusal):
        StepWrite(stage=stage, verification=verification)


def test_only_the_merge_carries_an_escape_line() -> None:
    with pytest.raises(ValidationError, match="only step 1 carries an escape line"):
        StepWrite(stage=DeliveryStep.DEPLOYED, escape=EscapeLine())


def test_a_process_that_lost_its_row_writes_nothing(database: sqlite3.Connection) -> None:
    lost = opened(database, 1)
    opened(database, 1, LATER_OWNER)
    with pytest.raises(DeliveryChangedError, match="delivery 1 changed since this command read it"):
        write_step(database, lost, StepWrite(stage=DeliveryStep.MERGED, merge_sha="m" * 40, merged_at=T0))
    with pytest.raises(DeliveryChangedError, match="delivery 1 changed since this command read it"):
        hand_off_deployed(database, lost)


def test_the_hand_off_moves_the_row_to_step_2_without_an_owner_and_keeps_it_open(database: sqlite3.Connection) -> None:
    merged = write_step(
        database, opened(database, 1), StepWrite(stage=DeliveryStep.MERGED, merge_sha="m" * 40, merged_at=T0)
    )
    hand_off_deployed(database, merged)
    (row,) = deliveries_of_project(database, 1)
    assert (row.stage, row.owner_pid, row.owner_started_at, row.closed_at) == (DeliveryStep.DEPLOYED, None, None, None)
    assert (row.merge_sha, row.merged_at) == ("m" * 40, T0)


def test_the_migration_files_and_the_deploy_start_keep_their_first_value(database: sqlite3.Connection) -> None:
    delivery = opened(database, 1)
    first = write_deployed_at(database, write_migration_files(database, delivery, ["db/0042.py"]), T0)
    again = write_deployed_at(database, write_migration_files(database, first, []), T0 + timedelta(minutes=5))
    assert (again.migration_files, again.deployed_at) == (("db/0042.py",), T0)


def test_a_close_closes_the_work_item_in_the_same_transaction(database: sqlite3.Connection) -> None:
    delivery = opened(database, 1)
    closing = Closing(work_item=item(database, 701), outcome="completed", usage={}, at=T0)
    claim(database, Claim(project_id=1, branch="own", session_id="session-1", acquired_by="human", at=T0))
    with pytest.raises(WorkItemChangedError):
        close_delivery(database, delivery, DeliveryClosing(note="the page renders", at=T0, work_item=closing))
    assert deliveries_of_project(database, 1)[0].closed_at is None
    database.execute("UPDATE leases SET ended_at = ?, end_reason = 'released'", (utc_text(T0),))
    close_delivery(database, delivery, DeliveryClosing(note="the page renders", at=T0, work_item=closing))
    closed = deliveries_of_project(database, 1)[0]
    assert (closed.closed_at, closed.note, closed.outcome) == (T0, "the page renders", "completed")


def test_a_close_refuses_the_work_item_of_another_delivery(database: sqlite3.Connection) -> None:
    delivery = opened(database, 1)
    closing = Closing(work_item=item(database, 702), outcome="completed", usage={}, at=T0)
    with pytest.raises(AssertionError, match="delivery 1 is not of work item 2"):
        close_delivery(database, delivery, DeliveryClosing(note="the page renders", at=T0, work_item=closing))
