"""Which answer of `yesmerge answer` the board reads as newer than the last turn and the newest lease
of a work item."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.cli.board_facts import newer_answer
from yesmerge.models.answers import NewHumanAnswer
from yesmerge.models.board import LastTurn
from yesmerge.models.work import Lease, WorkItem
from yesmerge.store.human_answers import add_answer

#: When the work item started.
STARTED = datetime(2026, 12, 19, 9, tzinfo=UTC)
#: The number on which the human answered.
ANSWERED = 7


def answer_at(said_at: datetime) -> NewHumanAnswer:
    return NewHumanAnswer(
        project_id=1,
        number=ANSWERED,
        comment_id=1,
        said_at=said_at,
        words="Leave it.",
        said_in_session="session-answer",
        body="The human answered with this message:\n\n> Leave it.",
        recorded_at=said_at,
    )


@pytest.mark.parametrize(
    ("branch", "pr_number", "lease", "turn_hours", "said_hours", "newer"),
    [
        # On the issue of the branch, after the turn and before it.
        (f"backlog/{ANSWERED}", None, (0, "session-worker"), 1, 2, True),
        (f"backlog/{ANSWERED}", None, (0, "session-worker"), 3, 2, False),
        # A lease that started after the answer, such as the launch that follows `yesmerge answer`,
        # before its worker ended a turn.
        (f"backlog/{ANSWERED}", None, (3, "session-worker"), 1, 2, False),
        # The lease of a launch that failed before its worker started, which no session took.
        (f"backlog/{ANSWERED}", None, (3, None), 1, 2, True),
        # On the PR of a work item with no turn, after the item started and before it.
        ("plan/T1", ANSWERED, None, None, 2, True),
        ("plan/T1", ANSWERED, None, None, -1, False),
        # The item has neither the issue nor the PR of the answer.
        ("plan/T1", None, None, None, 2, False),
    ],
)
def test_an_answer_is_newer_when_the_human_said_it_after_the_item_s_last_turn_and_newest_lease(  # noqa: PLR0913 -- pytest gives each fixture and each case value as its own parameter
    connection: sqlite3.Connection,
    branch: str,
    pr_number: int | None,
    lease: tuple[int, str | None] | None,
    turn_hours: int | None,
    said_hours: int,
    newer: bool,
) -> None:
    item = WorkItem(
        id=1,
        project_id=1,
        branch=branch,
        pr_number=pr_number,
        started_at=STARTED,
        closed_at=None,
        outcome=None,
        usage=None,
    )
    turn = (
        None
        if turn_hours is None
        else LastTurn(
            turn_end_line="GATE: decision", at=STARTED + timedelta(hours=turn_hours), text="", last_response=True
        )
    )
    leases = (
        []
        if lease is None
        else [
            Lease(
                id=1,
                work_item_id=1,
                session_id=lease[1],
                acquired_by="runner",
                started_at=STARTED + timedelta(hours=lease[0]),
                ended_at=None,
                end_reason=None,
            )
        ]
    )
    stored = add_answer(connection, answer_at(STARTED + timedelta(hours=said_hours)))
    assert newer_answer(connection, item, leases, turn) == (stored if newer else None)
