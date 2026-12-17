"""The `guard_confirmations` table: a warning's row and its code, and the reads of the confirmed
rows that `yesmerge inbox` counts and `yesmerge confirmations` lists."""

import sqlite3
from collections.abc import Generator, Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sample_rows import PARENT_ROWS, insert

from yesmerge.models.guard import CONFIRMATION_WINDOW, CallKey, NewConfirmation, NewWarning
from yesmerge.store.connection import open_database
from yesmerge.store.guard_confirmations import (
    CODE_ALPHABET,
    CODE_LENGTH,
    confirm,
    confirmations_between,
    confirmed_count,
    use_confirmation,
    warning_row,
)
from yesmerge.store.rows import utc_text

NOW = datetime(2026, 10, 5, 12, 0, tzinfo=UTC)


@pytest.fixture
def connection() -> Generator[sqlite3.Connection]:
    with open_database() as opened:
        insert(opened, *PARENT_ROWS[0])
        yield opened


def warning(fingerprint: str, at: datetime) -> NewWarning:
    return NewWarning(
        project_id=1,
        session_id="session-1",
        rules="merge-route",
        fingerprint=fingerprint,
        excerpt="gh pr merge",
        warned_at=at,
    )


def confirmation(code: str) -> NewConfirmation:
    return NewConfirmation(code=code, session_id="session-1", reason="the merge route is down", at=NOW)


def test_a_confirmation_lets_one_repeat_of_the_same_call_run(connection: sqlite3.Connection) -> None:
    row = warning_row(connection, warning("same", NOW))
    confirm(connection, confirmation(row.code))
    other_call = CallKey(session_id="session-1", fingerprint="other")
    same = other_call.model_copy(update={"fingerprint": "same"})
    assert use_confirmation(connection, other_call, NOW) is None
    assert use_confirmation(connection, same, NOW) is not None
    assert use_confirmation(connection, same, NOW) is None


@pytest.mark.parametrize(("minutes_after", "passes"), [(9, True), (11, False)], ids=["inside", "expired"])
def test_the_window_of_the_repeat_counts_from_the_confirmation_not_from_the_warning(
    connection: sqlite3.Connection, minutes_after: int, passes: bool
) -> None:
    warned_at = NOW - timedelta(minutes=30)
    confirmed_at = warned_at + timedelta(minutes=9)
    row = warning_row(connection, warning("late", warned_at))
    confirmed = confirm(connection, confirmation(row.code).model_copy(update={"at": confirmed_at}))
    assert confirmed.passes_until() == confirmed_at + CONFIRMATION_WINDOW
    same = CallKey(session_id="session-1", fingerprint="late")
    repeat_at = confirmed_at + timedelta(minutes=minutes_after)
    assert (use_confirmation(connection, same, repeat_at) is not None) == passes


def test_an_unconfirmed_row_has_no_repeat_to_pass(connection: sqlite3.Connection) -> None:
    row = warning_row(connection, warning("unconfirmed", NOW))
    assert row.confirmable_until() == NOW + CONFIRMATION_WINDOW
    with pytest.raises(ValueError, match=f"the code {row.code} is not confirmed"):
        row.passes_until()


def test_a_new_code_skips_a_code_that_a_row_inside_the_window_holds(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    letters: Iterator[str] = iter("A" * CODE_LENGTH * 3 + "C" * CODE_LENGTH)

    def choice(alphabet: str) -> str:
        assert alphabet == CODE_ALPHABET
        return next(letters)

    monkeypatch.setattr("yesmerge.store.guard_confirmations.secrets.choice", choice)
    old = warning_row(connection, warning("first", NOW - timedelta(minutes=11)))
    inside = warning_row(connection, warning("second", NOW))
    third = warning_row(connection, warning("third", NOW))
    assert (old.code, inside.code, third.code) == ("AAAA", "AAAA", "CCCC")


def test_a_repeat_warned_by_other_rules_keeps_the_code_and_names_the_rules_of_the_repeat(
    connection: sqlite3.Connection,
) -> None:
    first = warning_row(connection, warning("same", NOW - timedelta(minutes=1)))
    repeat = warning_row(connection, warning("same", NOW).model_copy(update={"rules": "merge-route, tool-install"}))
    assert (repeat.code, repeat.rules) == (first.code, "merge-route, tool-install")
    assert connection.execute("SELECT rules FROM guard_confirmations").fetchall() == [("merge-route, tool-install",)]


def confirmed_row(  # noqa: PLR0913
    session_id: str, warned_at: datetime, *, confirmed: bool = True, project_id: int = 1
) -> dict[str, object]:
    row: dict[str, object] = {"code": "ACDE", "project_id": project_id, "session_id": session_id}
    row |= {"rules": "merge-route", "fingerprint": session_id, "excerpt": "gh pr merge 12"}
    row |= {"warned_at": utc_text(warned_at), "reason": None, "confirmed_at": None}
    if confirmed:
        row |= {"reason": f"the reason of {session_id}", "confirmed_at": utc_text(warned_at + timedelta(minutes=1))}
    return row


def test_the_count_takes_the_rows_of_the_project_confirmed_since_the_moment(connection: sqlite3.Connection) -> None:
    insert(connection, "projects", {"id": 2, "repo": "acme/gadget", "primary_checkout": "/src/gadget"})
    since = NOW - timedelta(hours=24)
    for row in (
        confirmed_row("inside", since),
        confirmed_row("before", since - timedelta(minutes=2)),
        confirmed_row("unconfirmed", NOW, confirmed=False),
        confirmed_row("other project", NOW, project_id=2),
    ):
        insert(connection, "guard_confirmations", row)
    assert confirmed_count(connection, 1, since) == 1


def test_the_list_names_the_branch_of_the_lease_that_the_session_held_at_the_warning(
    connection: sqlite3.Connection,
) -> None:
    for item_id, branch in ((1, "first"), (2, "second")):
        insert(
            connection, "work_items", {"id": item_id, "project_id": 1, "branch": branch, "started_at": utc_text(NOW)}
        )
    leases = [
        (1, "held", NOW - timedelta(hours=5), NOW - timedelta(hours=3)),
        (2, "held", NOW - timedelta(hours=3), None),
        (1, "ended before", NOW - timedelta(hours=5), NOW - timedelta(hours=4)),
    ]
    for item_id, session, started, ended in leases:
        lease = {
            "work_item_id": item_id,
            "session_id": session,
            "acquired_by": "human",
            "started_at": utc_text(started),
        }
        end = {} if ended is None else {"ended_at": utc_text(ended), "end_reason": "complete"}
        insert(connection, "leases", lease | end)
    for row in (
        confirmed_row("held", NOW - timedelta(hours=4)),
        confirmed_row("held", NOW - timedelta(hours=1)),
        confirmed_row("ended before", NOW - timedelta(hours=2)),
        confirmed_row("no lease", NOW - timedelta(minutes=30)),
        confirmed_row("unconfirmed", NOW - timedelta(minutes=20), confirmed=False),
        confirmed_row("outside", NOW - timedelta(days=8)),
    ):
        insert(connection, "guard_confirmations", row)
    listed = confirmations_between(connection, NOW - timedelta(days=7), NOW)
    assert [(row.session_id, row.branch, row.repo) for row in listed] == [
        ("no lease", None, "acme/widget"),
        ("held", "second", "acme/widget"),
        ("ended before", None, "acme/widget"),
        ("held", "first", "acme/widget"),
    ]
    assert listed[0].reason == "the reason of no lease"
