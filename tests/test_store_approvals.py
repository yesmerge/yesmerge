"""The store of `approvals`: the rules of a yes and a hold, and the
use of a confirmed warning that the guard calls."""

import sqlite3
import threading
from datetime import UTC, datetime, timedelta

import pytest
from sample_rows import T0, insert

from yesmerge.models import YesMergeError
from yesmerge.models.approvals import WORDS_LIMIT, Approval, ApprovedHead, HumanWords, NewHold, NewIssueDecision, NewYes
from yesmerge.models.guard import CallKey, GuardConfirmation, NewConfirmation, NewWarning
from yesmerge.store.approvals import add_holds, add_issue_decisions, add_yes, approvals_of, newest_issue_row
from yesmerge.store.connection import open_database
from yesmerge.store.guard_confirmations import confirm, use_confirmation, warning_row

NOW = datetime(2026, 9, 24, 10, 0, tzinfo=UTC)
BOTH = HumanWords(said_at=NOW, words="yes to both", said_in_session="session-1")


@pytest.fixture
def items(connection: sqlite3.Connection) -> sqlite3.Connection:
    """The database with work items 1 to 3, which carry PRs 1 to 3."""
    connection.execute("UPDATE work_items SET pr_number = 1 WHERE id = 1")
    for number in (2, 3):
        insert(
            connection,
            "work_items",
            {"id": number, "project_id": 1, "branch": f"b{number}", "pr_number": number, "started_at": T0},
        )
    return connection


def newest(connection: sqlite3.Connection, work_item_id: int) -> Approval | None:
    """The row of the newest words of the work item, which decides whether a yes stands."""
    rows = approvals_of(connection, work_item_id)
    return rows[-1] if rows else None


def yes(words: HumanWords, *prs: int) -> NewYes:
    heads = tuple(ApprovedHead(work_item_id=pr, repo="acme/widget", pr=pr, head_sha="abc") for pr in prs)
    return NewYes(message=words, heads=heads, recorded_at=words.said_at)


def hold_at(minutes: int, words: HumanWords | None = None) -> NewHold:
    """A hold of PR 1, run by the session `agent` at `minutes` after `NOW`."""
    at = NOW + timedelta(minutes=minutes)
    return NewHold(message=words, caller_session="agent", work_item_ids=(1,), recorded_at=at)


def test_one_command_records_its_words_for_every_pr(items: sqlite3.Connection) -> None:
    written = add_yes(items, yes(BOTH, 1, 2))
    assert [(row.work_item_id, row.decision, row.words, row.head_sha) for row in written] == [
        (1, "yes", "yes to both", "abc"),
        (2, "yes", "yes to both", "abc"),
    ]
    assert newest(items, 2) == written[1]
    assert add_yes(items, yes(BOTH, 1, 2)) == []


def test_a_later_command_records_the_words_of_a_yes_for_a_pr_that_the_first_left_out(
    items: sqlite3.Connection,
) -> None:
    add_yes(items, yes(BOTH, 1))
    (written,) = add_yes(items, yes(BOTH, 1, 3))
    assert (written.work_item_id, written.words) == (3, "yes to both")
    assert newest(items, 3) == written


@pytest.mark.parametrize(("minutes_after_the_hold", "refused"), [(-1, True), (0, True), (1, False)])
def test_words_said_no_later_than_the_newest_hold_refuse_a_yes(
    items: sqlite3.Connection, minutes_after_the_hold: int, refused: bool
) -> None:
    add_holds(items, hold_at(5))
    words = HumanWords(said_at=NOW + timedelta(minutes=5 + minutes_after_the_hold), words="go", said_in_session="s")
    if refused:
        with pytest.raises(YesMergeError, match="acme/widget#1 is held since"):
            add_yes(items, yes(words, 1))
    else:
        (row,) = add_yes(items, yes(words, 1))
        assert newest(items, 1) == row


def test_after_a_hold_a_rerun_of_the_yes_and_words_older_than_the_hold_refuse(items: sqlite3.Connection) -> None:
    add_yes(items, yes(BOTH, 1))
    add_holds(items, hold_at(5))
    with pytest.raises(YesMergeError, match="acme/widget#1 is held since"):
        add_yes(items, yes(BOTH, 1))
    lifting = HumanWords(said_at=NOW + timedelta(minutes=7), words="go now", said_in_session="s")
    add_yes(items, yes(lifting, 1))
    older = HumanWords(said_at=NOW + timedelta(minutes=3), words="go then", said_in_session="s")
    with pytest.raises(YesMergeError, match="acme/widget#1 is held since"):
        add_yes(items, yes(older, 1))


def test_a_second_hold_writes_nothing_and_keeps_the_first(items: sqlite3.Connection) -> None:
    ((first, written),) = add_holds(items, hold_at(5))
    assert (first.words, first.said_in_session, written) == ("", "agent", True)
    hold_it = HumanWords(said_at=NOW + timedelta(minutes=9), words="hold it", said_in_session="s")
    assert add_holds(items, hold_at(9, hold_it)) == [(first, False)]
    assert newest(items, 1) == first


@pytest.mark.parametrize("words_minute", [-1, 0], ids=["older-than-the-yes", "the-words-of-the-yes"])
def test_a_hold_whose_words_are_no_newer_than_the_yes_carries_the_session_instead(
    items: sqlite3.Connection, words_minute: int
) -> None:
    add_yes(items, yes(BOTH, 1))
    words = (
        BOTH if words_minute == 0 else HumanWords(said_at=NOW - timedelta(minutes=1), words="hold", said_in_session="s")
    )
    ((held, written),) = add_holds(items, hold_at(5, words))
    assert (held.words, held.said_in_session, held.said_at, written) == ("", "agent", NOW + timedelta(minutes=5), True)
    assert newest(items, 1) == held


def test_the_words_of_a_hold_refuse_nothing(items: sqlite3.Connection) -> None:
    words = HumanWords(said_at=NOW, words="hold #1 but go ahead with #2", said_in_session="session-1")
    add_holds(items, NewHold(message=words, caller_session="", work_item_ids=(1,), recorded_at=NOW))
    add_yes(items, yes(words, 2))
    held, approved = newest(items, 1), newest(items, 2)
    assert held is not None and held.decision == "hold"
    assert approved is not None and approved.decision == "yes"


def test_the_words_are_cut_to_the_limit() -> None:
    words = HumanWords(said_at=NOW, words="y" * (WORDS_LIMIT + 50), said_in_session="session-1")
    assert words.words == "y" * WORDS_LIMIT


def test_of_two_repeats_that_race_for_one_confirmed_warning_exactly_one_runs(connection: sqlite3.Connection) -> None:
    warned = NewWarning(
        project_id=1, session_id="s", rules="owner-role", fingerprint="f", excerpt="psql", warned_at=NOW
    )
    row = warning_row(connection, warned)
    confirm(connection, NewConfirmation(code=row.code, session_id="s", reason="run it", at=NOW))
    start = threading.Barrier(2)
    won: list[GuardConfirmation | None] = []

    def use() -> None:
        with open_database() as own:
            start.wait()
            won.append(use_confirmation(own, CallKey(session_id="s", fingerprint="f"), NOW))

    racers = [threading.Thread(target=use) for _ in range(2)]
    for racer in racers:
        racer.start()
    for racer in racers:
        racer.join()
    assert sorted(used is not None for used in won) == [False, True]


def _issue_decision(decision: str, message: HumanWords, numbers: tuple[int, ...] = (40, 41)) -> NewIssueDecision:
    return NewIssueDecision(
        message=message,
        project_id=1,
        issue_numbers=numbers,
        decision="yes" if decision == "yes" else "hold",
        items=(1, 8) if decision == "yes" else (),
        source="command",
        recorded_at=message.said_at + timedelta(hours=5),
    )


def _write(connection: sqlite3.Connection, *decisions: NewIssueDecision) -> list[tuple[int, str, str]]:
    return [(row.issue_number, row.decision, row.words) for row in add_issue_decisions(connection, decisions)]


def test_a_decision_on_issues_writes_once_and_a_yes_older_than_the_hold_refuses(connection: sqlite3.Connection) -> None:
    assert _write(connection, _issue_decision("yes", BOTH)) == [(40, "yes", "yes to both"), (41, "yes", "yes to both")]
    assert _write(connection, _issue_decision("yes", BOTH)) == []
    assert _write(connection, _issue_decision("yes", BOTH, (41,)).model_copy(update={"items": (8,)})) == [
        (41, "yes", "yes to both")
    ]
    later = HumanWords(said_at=NOW + timedelta(hours=1), words="hold 40", said_in_session="session-1")
    assert _write(connection, _issue_decision("hold", later, (40,))) == [(40, "hold", "hold 40")]
    assert _write(connection, _issue_decision("hold", later, (40,))) == []
    with pytest.raises(YesMergeError, match="issue #40 is held since"):
        add_issue_decisions(connection, [_issue_decision("yes", BOTH, (40,))])
    newest_40, newest_41 = newest_issue_row(connection, 1, 40), newest_issue_row(connection, 1, 41)
    assert (newest_40 and newest_40.decision, newest_41 and newest_41.items) == ("hold", (8,))
    assert newest_issue_row(connection, 1, 42) is None


def test_a_hold_with_older_words_takes_the_time_of_the_command(connection: sqlite3.Connection) -> None:
    newer = HumanWords(said_at=NOW + timedelta(hours=2), words="approve 40", said_in_session="session-1")
    _write(connection, _issue_decision("yes", newer, (40,)))
    assert _write(connection, _issue_decision("hold", BOTH, (40,))) == [(40, "hold", "")]
    newest = newest_issue_row(connection, 1, 40)
    assert newest is not None
    assert (newest.decision, newest.said_at) == ("hold", NOW + timedelta(hours=5))


def test_a_refused_issue_writes_no_row_of_any_decision(connection: sqlite3.Connection) -> None:
    later = HumanWords(said_at=NOW + timedelta(hours=1), words="hold 41", said_in_session="session-1")
    _write(connection, _issue_decision("hold", later, (41,)))
    with pytest.raises(YesMergeError, match="issue #41 is held since"):
        add_issue_decisions(connection, [_issue_decision("yes", BOTH, (40,)), _issue_decision("yes", BOTH, (41,))])
    assert newest_issue_row(connection, 1, 40) is None
