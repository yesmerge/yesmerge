import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from functools import partial

import pytest
from sample_rows import T0, insert

from yesmerge.models import YesMergeError
from yesmerge.models.tier_changes import NewTierChange
from yesmerge.models.work import (
    AcquiredBy,
    Claim,
    Closing,
    Intake,
    Lease,
    LeaseChangedError,
    LeaseEnd,
    LeaseHeldError,
    NewWorkItem,
    PullRequestTakenError,
    WorkItemChangedError,
)
from yesmerge.store.rows import utc_text
from yesmerge.store.tier_changes import add_first_tier_change, tier_changes_of
from yesmerge.store.work import (
    add_work_item,
    bind_lease,
    claim,
    close_work_item,
    closed_work_items,
    count_runner_starts,
    end_lease,
    every_item_times,
    find_open_work_item,
    leases_of,
    open_lease_of_branch,
    open_lease_of_session,
    open_leases,
    set_pr_number,
)

NOW = datetime(2026, 9, 24, 10, 0, tzinfo=UTC)
INTAKE = Intake(tier="auto", criterion="criterion 1: a task of an approved design and plan")


def _claim(  # noqa: PLR0913
    connection: sqlite3.Connection,
    branch: str,
    session_id: str | None,
    acquired_by: AcquiredBy = "human",
    ends: LeaseEnd | None = None,
) -> Lease:
    request = Claim(
        project_id=1, branch=branch, session_id=session_id, acquired_by=acquired_by, at=NOW, intake=INTAKE, ends=ends
    )
    return claim(connection, request)


def test_a_claim_of_a_new_branch_creates_its_work_item_with_the_intake_tier(connection: sqlite3.Connection) -> None:
    lease = _claim(connection, "feature", "session-1")
    item = find_open_work_item(connection, 1, "feature")
    assert item is not None
    assert (item.started_at, item.closed_at, lease.work_item_id) == (NOW, None, item.id)
    assert (lease.session_id, lease.acquired_by, lease.started_at, lease.ended_at) == ("session-1", "human", NOW, None)
    assert [(change.tier, change.cause) for change in tier_changes_of(connection, item.id)] == [
        ("auto", INTAKE.criterion)
    ]


def test_a_claim_of_an_open_work_item_writes_no_second_intake(connection: sqlite3.Connection) -> None:
    first = _claim(connection, "feature", "session-1")
    end_lease(connection, first, "released", NOW)
    second = _claim(connection, "feature", "session-2")
    assert second.work_item_id == first.work_item_id
    assert len(tier_changes_of(connection, first.work_item_id)) == 1


def test_a_work_item_added_without_a_lease_keeps_its_first_intake(connection: sqlite3.Connection) -> None:
    item = add_work_item(connection, NewWorkItem(project_id=1, branch="feature", intake=INTAKE, at=NOW))
    assert item is not None and item == find_open_work_item(connection, 1, "feature")
    again = NewWorkItem(project_id=1, branch="feature", intake=Intake(tier="human", criterion="another"), at=NOW)
    assert add_work_item(connection, again) is None
    assert [(change.tier, change.cause) for change in tier_changes_of(connection, item.id)] == [
        ("auto", INTAKE.criterion)
    ]
    assert open_lease_of_branch(connection, 1, "feature") is None


def test_an_untiered_work_item_has_no_tier_row_and_takes_its_first_tier_row_once(
    connection: sqlite3.Connection,
) -> None:
    added = add_work_item(connection, NewWorkItem(project_id=1, branch="backlog/7", intake=None, at=NOW))
    request = Claim(project_id=1, branch="backlog/8", session_id=None, acquired_by="runner", at=NOW, untiered=True)
    claimed = claim(connection, request)
    assert added is not None
    assert tier_changes_of(connection, added.id) == tier_changes_of(connection, claimed.work_item_id) == []
    first = NewTierChange(work_item_id=added.id, tier="human", cause="list: spend", reason="PR 9", at=NOW)
    assert add_first_tier_change(connection, first)
    assert not add_first_tier_change(connection, first.model_copy(update={"tier": "auto"}))
    assert [(change.tier, change.cause) for change in tier_changes_of(connection, added.id)] == [
        ("human", "list: spend")
    ]


def test_a_claim_without_an_intake_needs_an_open_work_item(connection: sqlite3.Connection) -> None:
    request = Claim(project_id=1, branch="feature", session_id=None, acquired_by="resume", at=NOW)
    with pytest.raises(YesMergeError, match="feature has no open work item"):
        claim(connection, request)


@pytest.mark.parametrize(("session_id", "acquired_by"), [("session-2", "human"), (None, "runner")])
def test_a_second_lease_of_a_work_item_is_refused_by_its_holder(
    connection: sqlite3.Connection, session_id: str | None, acquired_by: AcquiredBy
) -> None:
    held = _claim(connection, "feature", "session-1")
    with pytest.raises(
        LeaseHeldError, match=f"the open lease {held.id} of feature is held by session session-1"
    ) as refused:
        _claim(connection, "feature", session_id, acquired_by)
    assert (refused.value.holder.id, refused.value.of_session) == (held.id, False)


def test_a_session_that_holds_a_lease_is_refused_a_second_one_and_nothing_is_written(
    connection: sqlite3.Connection,
) -> None:
    held = _claim(connection, "feature", "session-1")
    with pytest.raises(LeaseHeldError) as refused:
        _claim(connection, "other", "session-1")
    assert (refused.value.holder.id, refused.value.holder.branch, refused.value.of_session) == (
        held.id,
        "feature",
        True,
    )
    assert find_open_work_item(connection, 1, "other") is None


def test_a_claim_ends_the_lease_it_replaces(connection: sqlite3.Connection) -> None:
    held = _claim(connection, "feature", "session-1")
    reason = "takeover by session-2: the holder stopped answering"
    taken = _claim(connection, "feature", "session-2", "takeover", LeaseEnd(lease=held, reason=reason))
    assert open_lease_of_branch(connection, 1, "feature") == open_lease_of_session(connection, "session-2")
    assert taken.work_item_id == held.work_item_id
    (ended,) = connection.execute("SELECT ended_at, end_reason FROM leases WHERE id = ?", (held.id,)).fetchall()
    assert ended == (utc_text(NOW), reason)


def test_a_refused_claim_keeps_the_lease_it_would_have_ended(connection: sqlite3.Connection) -> None:
    held = _claim(connection, "feature", "session-1")
    _claim(connection, "other", "session-2")
    ends = LeaseEnd(lease=held, reason="takeover by session-2: why")
    with pytest.raises(LeaseHeldError):
        _claim(connection, "feature", "session-2", "takeover", ends)
    lease = open_lease_of_branch(connection, 1, "feature")
    assert lease is not None
    assert lease.id == held.id


def test_a_lease_that_changed_since_it_was_read_is_not_ended_again(connection: sqlite3.Connection) -> None:
    held = _claim(connection, "feature", None, "runner")
    bind_lease(connection, held, "session-1")
    with pytest.raises(LeaseChangedError, match=f"lease {held.id} changed since this command read it"):
        end_lease(connection, held, "launch-failed: the session never appeared", NOW)
    bound = open_lease_of_branch(connection, 1, "feature")
    assert bound is not None
    assert (bound.session_id, bound.ended_at) == ("session-1", None)


def test_a_close_is_refused_while_a_lease_it_does_not_end_is_open_and_after_the_item_closed(
    connection: sqlite3.Connection,
) -> None:
    held = _claim(connection, "feature", "session-1")
    item = find_open_work_item(connection, 1, "feature")
    assert item is not None
    closing = Closing(work_item=item, outcome="completed", usage={}, at=NOW)
    with pytest.raises(WorkItemChangedError, match="the work item of feature changed since this command read it"):
        close_work_item(connection, closing)
    close_work_item(connection, closing.model_copy(update={"ends": LeaseEnd(lease=held, reason="complete")}))
    with pytest.raises(WorkItemChangedError):
        close_work_item(connection, closing)
    assert connection.execute(
        "SELECT outcome, work_items.usage, end_reason FROM work_items JOIN leases ON work_item_id = work_items.id "
        "WHERE branch = 'feature'"
    ).fetchall() == [("completed", "{}", "complete")]


def test_a_pr_number_of_another_work_item_is_refused(connection: sqlite3.Connection) -> None:
    first = add_work_item(connection, NewWorkItem(project_id=1, branch="first", intake=INTAKE, at=NOW))
    second = add_work_item(connection, NewWorkItem(project_id=1, branch="second", intake=INTAKE, at=NOW))
    assert first is not None and second is not None
    set_pr_number(connection, first, 7)
    with pytest.raises(PullRequestTakenError, match="PR #7 of second is already the PR of another work item"):
        set_pr_number(connection, second, 7)
    with pytest.raises(WorkItemChangedError):
        set_pr_number(connection, first, 8)


def test_a_bind_is_refused_for_a_session_that_holds_another_lease(connection: sqlite3.Connection) -> None:
    held = _claim(connection, "feature", "session-1")
    claimed = _claim(connection, "other", None, "runner")
    with pytest.raises(LeaseHeldError) as refused:
        bind_lease(connection, claimed, "session-1")
    assert (refused.value.holder.id, refused.value.of_session) == (held.id, True)


def test_the_open_leases_carry_their_branch_oldest_first(connection: sqlite3.Connection) -> None:
    first = _claim(connection, "feature", "session-1")
    second = _claim(connection, "other", None, "runner")
    end_lease(connection, first, "released", NOW)
    third = _claim(connection, "feature", "session-3")
    assert [(lease.id, lease.branch, lease.project_id) for lease in open_leases(connection)] == [
        (second.id, "other", 1),
        (third.id, "feature", 1),
    ]


def test_a_time_is_stored_in_utc_with_its_offset(connection: sqlite3.Connection) -> None:
    local = datetime(2026, 9, 24, 13, 0, tzinfo=timezone(timedelta(hours=3)))
    lease = claim(
        connection,
        Claim(project_id=1, branch="feature", session_id="session-1", acquired_by="human", at=local, intake=INTAKE),
    )
    (stored,) = connection.execute("SELECT started_at FROM leases WHERE id = ?", (lease.id,)).fetchone()
    assert stored == "2026-09-24T10:00:00.000000+00:00"
    assert lease.started_at == local


def test_a_time_without_a_zone_is_refused() -> None:
    with pytest.raises(ValueError, match="carries no time zone"):
        utc_text(datetime(2026, 9, 24, 10, 0))  # noqa: DTZ001


def test_a_bound_time_without_a_zone_is_refused(connection: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="carries no time zone"):
        closed_work_items(connection, datetime(2026, 9, 24, 10, 0))  # noqa: DTZ001


@pytest.mark.parametrize(
    ("table", "first", "second"),
    [
        ("work_items", {"branch": "feature"}, {"branch": "feature"}),
        ("leases", {"work_item_id": 1, "session_id": "session-1"}, {"work_item_id": 1, "session_id": "session-2"}),
        ("leases", {"work_item_id": 1, "session_id": "session-1"}, {"work_item_id": 2, "session_id": "session-1"}),
    ],
)
def test_the_partial_unique_indexes_refuse_a_second_open_row(  # noqa: PLR0913
    connection: sqlite3.Connection, table: str, first: dict[str, object], second: dict[str, object]
) -> None:
    insert(connection, "work_items", {"id": 2, "project_id": 1, "branch": "other", "started_at": T0})
    defaults: dict[str, object] = (
        {"project_id": 1, "started_at": T0} if table == "work_items" else {"acquired_by": "human", "started_at": T0}
    )
    insert(connection, table, defaults | first)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        insert(connection, table, defaults | second)


@pytest.mark.parametrize(
    "read_leases",
    [
        partial(count_runner_starts, project_id=1, since=NOW),
        partial(leases_of, work_item_id=1),
        every_item_times,
    ],
    ids=["count_runner_starts", "leases_of", "every_item_times"],
)
def test_each_reader_of_the_leases_of_a_work_item_by_their_start_searches_their_index(
    connection: sqlite3.Connection, read_leases: Callable[[sqlite3.Connection], object]
) -> None:
    statements: list[str] = []
    connection.set_trace_callback(statements.append)
    read_leases(connection)
    connection.set_trace_callback(None)
    plans = [step for statement in statements for *_, step in connection.execute(f"EXPLAIN QUERY PLAN {statement}")]
    assert not [step for step in plans if step.startswith("SCAN leases")]
    assert [step for step in plans if "INDEX leases_of_work_item (work_item_id=?)" in step]
