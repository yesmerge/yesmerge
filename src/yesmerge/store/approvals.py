"""The tables `approvals` and `issue_approvals`: the human's yes and hold of the PRs and of the issues."""

import sqlite3
from collections.abc import Sequence
from datetime import datetime

from yesmerge.models import YesMergeError
from yesmerge.models.approvals import (
    Approval,
    ApprovalRecord,
    HumanWords,
    IssueApproval,
    IssueApprovalRecord,
    NewHold,
    NewIssueDecision,
    NewYes,
    WorkItemApproval,
)
from yesmerge.store.rows import fetch_all, insert_returning
from yesmerge.store.transaction import write_transaction

_INSERT_APPROVAL = (
    "INSERT INTO approvals (work_item_id, decision, said_at, words, said_in_session, head_sha, recorded_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)"
)
_WITH_PR_AND_REPO = (
    "SELECT approvals.*, work_items.pr_number, projects.repo FROM approvals "
    "JOIN work_items ON work_items.id = approvals.work_item_id JOIN projects ON projects.id = work_items.project_id"
)


def add_yes(connection: sqlite3.Connection, yes: NewYes) -> list[Approval]:
    """Record one message's yes for each of its PRs in one write transaction, and return the rows
    written. A work item that holds the yes of these words already gets no second row. A later
    command may record the same words for a PR that an earlier command left out, so that the human
    never approves that PR again. The store refuses words said no later than the newest hold of a
    PR."""
    message = yes.message
    with write_transaction(connection):
        for head in yes.heads:
            holds = [row for row in approvals_of(connection, head.work_item_id) if row.decision == "hold"]
            if holds and message.said_at <= holds[-1].said_at:
                raise YesMergeError(
                    f"{head.repo}#{head.pr} is held since {holds[-1].said_at.astimezone().isoformat(timespec='seconds')}; "
                    "only words said after the hold lift it"
                )
        recorded = {row.work_item_id for row in yes_rows_of_message(connection, message.said_at, message.words)}
        new = [head for head in yes.heads if head.work_item_id not in recorded]
        return [
            _insert(
                connection,
                ApprovalRecord(
                    **message.model_dump(),
                    work_item_id=head.work_item_id,
                    decision="yes",
                    head_sha=head.head_sha,
                    recorded_at=yes.recorded_at,
                ),
            )
            for head in new
        ]


def add_holds(connection: sqlite3.Connection, hold: NewHold) -> list[tuple[Approval, bool]]:
    """Record the hold of each work item whose newest row is not a hold, in one write transaction.
    Return, for each work item in order, its newest hold and whether this call wrote it. The words
    of a hold refuse nothing, and nothing refuses a hold. Words no newer than the work item's newest
    row give way to the session and the time of the command, so that the hold is the newest row."""
    without_words = HumanWords(said_at=hold.recorded_at, words="", said_in_session=hold.caller_session)
    with write_transaction(connection):
        held: list[tuple[Approval, bool]] = []
        for work_item_id in hold.work_item_ids:
            rows = approvals_of(connection, work_item_id)
            if rows and rows[-1].decision == "hold":
                held.append((rows[-1], False))
                continue
            message = hold.message
            if message is None or (rows and message.said_at <= rows[-1].said_at):
                message = without_words
            record = ApprovalRecord(
                **message.model_dump(),
                work_item_id=work_item_id,
                decision="hold",
                head_sha=None,
                recorded_at=hold.recorded_at,
            )
            held.append((_insert(connection, record), True))
        return held


def approvals_of(connection: sqlite3.Connection, work_item_id: int) -> list[Approval]:
    """Every row of a work item, the oldest words first."""
    return fetch_all(
        connection, Approval, "SELECT * FROM approvals WHERE work_item_id = ? ORDER BY said_at, id", (work_item_id,)
    )


def every_approval(connection: sqlite3.Connection) -> list[Approval]:
    """Every yes row and hold row of every project, the oldest words first."""
    return fetch_all(connection, Approval, "SELECT * FROM approvals ORDER BY said_at, id")


def approvals_of_open_work_items(connection: sqlite3.Connection, project_id: int) -> list[WorkItemApproval]:
    """Every row of every open work item of the project, in one read, by PR number and then the
    oldest words first."""
    return fetch_all(
        connection,
        WorkItemApproval,
        f"{_WITH_PR_AND_REPO} WHERE work_items.project_id = ? AND work_items.closed_at IS NULL "
        "ORDER BY work_items.pr_number, approvals.said_at, approvals.id",
        (project_id,),
    )


def yes_rows_of_message(connection: sqlite3.Connection, said_at: datetime, words: str) -> list[Approval]:
    """The yes rows of the message said at `said_at` with `words`."""
    return fetch_all(
        connection,
        Approval,
        "SELECT * FROM approvals WHERE decision = 'yes' AND said_at = ? AND words = ?",
        (said_at, words),
    )


_INSERT_ISSUE_APPROVAL = (
    "INSERT INTO issue_approvals (project_id, issue_number, decision, items, said_at, words, said_in_session, "
    "source, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *"
)


def add_issue_decisions(connection: sqlite3.Connection, decisions: Sequence[NewIssueDecision]) -> list[IssueApproval]:
    """Record each decision's yes or hold on each of its issues in one write transaction, and return the
    rows written. A yes refuses words said no later than the issue's newest hold, as `add_yes` refuses
    for a PR, and writes no second row of the same words and items. A hold writes no row on a held
    issue, and words no newer than the issue's newest row give way to the time of the command, as
    `add_holds` does for a PR, so that the hold is the newest row."""
    with write_transaction(connection):
        planned = [
            (decision, number, newest_issue_row(connection, decision.project_id, number))
            for decision in decisions
            for number in decision.issue_numbers
        ]
        for decision, number, newest in planned:
            if decision.decision == "yes" and _held_since_the_words(decision, newest):
                held_at = newest.said_at.astimezone().isoformat(timespec="seconds") if newest else ""
                raise YesMergeError(f"issue #{number} is held since {held_at}; only words said after the hold lift it")
        return [
            _insert_issue_row(connection, _issue_record(decision, number, newest))
            for decision, number, newest in planned
            if not _already_written(decision, newest)
        ]


def _held_since_the_words(decision: NewIssueDecision, newest: IssueApproval | None) -> bool:
    """Whether the issue's newest row is a hold said no earlier than the decision's words."""
    return newest is not None and newest.decision == "hold" and decision.message.said_at <= newest.said_at


def _words_of_the_row(decision: NewIssueDecision, newest: IssueApproval | None) -> HumanWords:
    """The words that the row carries: the decision's message, or for a hold whose words are no newer
    than the issue's newest row, no words and the time of the command."""
    message = decision.message
    if decision.decision == "hold" and newest is not None and message.said_at <= newest.said_at:
        return HumanWords(said_at=decision.recorded_at, words="", said_in_session=message.said_in_session)
    return message


def _already_written(decision: NewIssueDecision, newest: IssueApproval | None) -> bool:
    """Whether the issue's newest row already is this decision: a hold on a held issue, or a yes of the
    same message and the same items."""
    if newest is None or newest.decision != decision.decision:
        return False
    if decision.decision == "hold":
        return True
    message = decision.message
    return (newest.said_at, newest.words, newest.items) == (message.said_at, message.words, decision.items)


def _issue_record(decision: NewIssueDecision, number: int, newest: IssueApproval | None) -> IssueApprovalRecord:
    """The row that the decision writes on issue `number`, whose newest row is `newest`."""
    return IssueApprovalRecord(
        **_words_of_the_row(decision, newest).model_dump(),
        project_id=decision.project_id,
        issue_number=number,
        decision=decision.decision,
        items=decision.items,
        source=decision.source,
        recorded_at=decision.recorded_at,
    )


def _insert_issue_row(connection: sqlite3.Connection, record: IssueApprovalRecord) -> IssueApproval:
    values = (
        record.project_id,
        record.issue_number,
        record.decision,
        ",".join(map(str, record.items)),
        record.said_at,
        record.words,
        record.said_in_session,
        record.source,
        record.recorded_at,
    )
    return insert_returning(connection, IssueApproval, _INSERT_ISSUE_APPROVAL, values)


def newest_issue_row(connection: sqlite3.Connection, project_id: int, issue_number: int) -> IssueApproval | None:
    """The newest yes or hold on the issue, by the time of the words and then by the row, or None when
    the human never decided on the issue."""
    rows = fetch_all(
        connection,
        IssueApproval,
        "SELECT * FROM issue_approvals WHERE project_id = ? AND issue_number = ? ORDER BY said_at DESC, id DESC LIMIT 1",
        (project_id, issue_number),
    )
    return rows[0] if rows else None


def _insert(connection: sqlite3.Connection, record: ApprovalRecord) -> Approval:
    return insert_returning(connection, Approval, f"{_INSERT_APPROVAL} RETURNING *", _approval_values(record))


def _approval_values(record: ApprovalRecord) -> tuple[object, ...]:
    return (
        record.work_item_id,
        record.decision,
        record.said_at,
        record.words,
        record.said_in_session,
        record.head_sha,
        record.recorded_at,
    )
