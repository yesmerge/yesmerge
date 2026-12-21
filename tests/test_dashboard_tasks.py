"""The status of a row of the Tasks tab, by the row's state, its ask and the facts of its branch."""

from datetime import UTC, datetime

import pytest
from board_samples import IDLE, LIVES, LIVES_IN_A_TURN, RUNS, gate, pull, turn

from yesmerge.dashboard.board import BacklogEntry, RowView, ShownAsk
from yesmerge.dashboard.statuses import Status
from yesmerge.dashboard.tasks import (
    BulkAction,
    _actions,  # pyright: ignore[reportPrivateUsage]
    _activity,  # pyright: ignore[reportPrivateUsage]
    _board_status,  # pyright: ignore[reportPrivateUsage]
    _issue_marks,  # pyright: ignore[reportPrivateUsage]
    _Moments,  # pyright: ignore[reportPrivateUsage]
)
from yesmerge.domain.backlog import URGENT_LABEL, parse_body
from yesmerge.models.board import BoardRow, BoardState, BranchFacts, NeedsYouRow
from yesmerge.models.github import NO_SUB_ISSUES, BacklogIssue

NOW = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


def view(state: BoardState, *, waits_for_you: bool = False, **row: object) -> RowView:
    fields = {
        "branch": "widget/T5",
        "task_id": "T5",
        "title": "Task T5",
        "tier": "human",
        "state": state,
        "pr": 5,
        "since": NOW,
    }
    return RowView(
        row=BoardRow.model_validate(fields | row),
        last_activity=None,
        worker=None,
        worktree=None,
        has_work=True,
        open_session=None,
        waits_for_you=waits_for_you,
    )


def held_ask() -> ShownAsk:
    item = NeedsYouRow(
        kind="waiting",
        ask="Approve the implementation",
        branch="widget/T5",
        pr=5,
        tier="human",
        held=True,
        blocks=0,
        waiting_since=NOW,
        text="",
    )
    return ShownAsk(item=item, subject="PR 5")


@pytest.mark.parametrize(
    ("row", "facts", "ask", "expected"),
    [
        pytest.param(
            view("held"), BranchFacts(branch="widget/T5"), None, ("Held", "waiting", "you said hold"), id="held"
        ),
        pytest.param(
            view("ordered"),
            BranchFacts(branch="widget/T5", gate=gate(5, "previous_delivery")),
            None,
            ("Waits", "waiting", "ready to merge, and a delivery holds every merge"),
            id="ordered-behind-a-delivery",
        ),
        pytest.param(
            view("blocked").model_copy(update={"waits_for": "#1: merged, needs your step; #2"}),
            BranchFacts(branch="widget/T5"),
            None,
            ("Blocked", "waiting", "waits for #1: merged, needs your step; #2"),
            id="blocked",
        ),
        pytest.param(
            view("done", pr=None),
            BranchFacts(branch="widget/T5"),
            None,
            ("Done", "done", "the issue closed as completed"),
            id="done-without-a-pr",
        ),
        pytest.param(
            view("done"),
            BranchFacts(branch="widget/T5", pull_requests=(pull(5, closed=True),)),
            None,
            ("Done", "done", "the issue closed as completed"),
            id="done-after-its-pr-closed-without-a-merge",
        ),
        pytest.param(
            view("done"),
            BranchFacts(branch="widget/T5", pull_requests=(pull(5, merged=True),)),
            None,
            ("Done", "done", "#5 is merged"),
            id="done-without-a-production-check",
        ),
        pytest.param(
            view("done", pr=9),
            BranchFacts(branch="widget/T5", pull_requests=(pull(5, merged=True), pull(9))),
            None,
            ("Done", "done", "#5 is merged"),
            id="done-with-a-later-open-pr",
        ),
        pytest.param(
            view("done").model_copy(update={"checked_in_production": True}),
            BranchFacts(branch="widget/T5", pull_requests=(pull(5, merged=True),)),
            None,
            ("Done", "done", "#5 is merged and checked in production"),
            id="done-after-its-production-check",
        ),
        pytest.param(
            view("merged", delivery_wait="delivering", detail="the line"),
            BranchFacts(branch="widget/T5"),
            None,
            ("Merged · delivering", "running", "the line"),
            id="delivering",
        ),
        pytest.param(
            view("merged", delivery_wait="your step", detail="the line"),
            BranchFacts(branch="widget/T5"),
            None,
            ("Merged · your step", "needs-you", "the line"),
            id="merged-your-step",
        ),
        pytest.param(
            view("merged", delivery_wait="your decision", detail="the line"),
            BranchFacts(branch="widget/T5"),
            held_ask(),
            ("Merged · your decision", "needs-you", "the line"),
            id="merged-your-decision-before-its-ask",
        ),
        pytest.param(
            view("merged", delivery_wait="checking", detail="the line"),
            BranchFacts(branch="widget/T5"),
            None,
            ("Merged · checking", "waiting", "the line"),
            id="checking",
        ),
        pytest.param(
            view("merged", delivery_wait="checking", detail="the line"),
            BranchFacts(branch="widget/T5"),
            held_ask(),
            ("Merged · checking", "needs-you", "the line"),
            id="checking-with-the-ask-of-a-later-pr",
        ),
        pytest.param(
            view("merged", delivery_wait="delivering", detail="the line"),
            BranchFacts(branch="widget/T5", holder=RUNS),
            held_ask(),
            ("Merged · delivering", "needs-you", "the line"),
            id="a-held-ask-of-a-later-pr-while-its-session-works",
        ),
        pytest.param(
            view("merged", delivery_wait="delivery failed", detail="the line"),
            BranchFacts(branch="widget/T5"),
            None,
            ("Merged · delivery failed", "needs-you", "the line"),
            id="delivery-failed",
        ),
        pytest.param(
            view("merged", delivery_wait="delivery failed", detail="the line"),
            BranchFacts(branch="widget/T5", holder=RUNS),
            None,
            ("Merged · delivery failed", "running", "the line"),
            id="delivery-failed-while-its-session-works",
        ),
        pytest.param(
            view("merged", delivery_wait="checking", detail="the line"),
            BranchFacts(branch="widget/T5"),
            None,
            ("Merged · checking", "waiting", "the line"),
            id="checking",
        ),
        pytest.param(
            view("merged", delivery_wait="checking", detail="the line"),
            BranchFacts(branch="widget/T5", holder=RUNS),
            None,
            ("Merged · checking", "running", "the line"),
            id="checking-while-its-session-works",
        ),
        pytest.param(
            view("cannot start", detail="its PR #5 merged"),
            BranchFacts(branch="widget/T5"),
            None,
            ("Closed", "done", "its PR merged"),
            id="cannot-start-outside-the-backlog",
        ),
        pytest.param(
            view("working"),
            BranchFacts(branch="widget/T5", holder=RUNS),
            None,
            ("Running", "running", ""),
            id="working",
        ),
        pytest.param(
            view("in review"),
            BranchFacts(branch="widget/T5", holder=IDLE, last_turn=turn("GATE: done")),
            None,
            ("Waits", "waiting", "its session ended at GATE: done"),
            id="in-review-unheld",
        ),
        pytest.param(
            view("in review"),
            BranchFacts(branch="widget/T5", holder=LIVES, last_turn=turn("GATE: approval #5")),
            None,
            ("Waits", "waiting", "its session ended at GATE: approval #5"),
            id="in-review-kept-between-turns",
        ),
        pytest.param(
            view("working", pr=None),
            BranchFacts(branch="widget/T5", holder=LIVES),
            None,
            ("Waits", "waiting", "its session holds it between turns"),
            id="working-kept-between-turns-without-a-turn-end-line",
        ),
        pytest.param(
            view("in review"),
            BranchFacts(branch="widget/T5", holder=LIVES_IN_A_TURN),
            None,
            ("Running", "running", ""),
            id="in-review-in-a-turn",
        ),
        pytest.param(
            view("in review"),
            BranchFacts(branch="widget/T5"),
            None,
            ("Waits", "waiting", "no session holds it"),
            id="in-review-without-a-session",
        ),
        pytest.param(
            view("in review", waits_for_you=True),
            BranchFacts(branch="widget/T5"),
            None,
            ("Look", "needs-you", "waits for you"),
            id="waits-for-you-without-an-ask",
        ),
        pytest.param(
            view("in review", wedge="no progress for 40 min"),
            BranchFacts(branch="widget/T5", holder=RUNS),
            held_ask(),
            ("Approve", "needs-you", "the implementation · on hold · wedged: no progress for 40 min"),
            id="held-ask-of-a-wedged-worker",
        ),
    ],
)
def test_a_row_reads_the_status_of_its_ask_or_of_its_state(  # noqa: PLR0913
    row: RowView, facts: BranchFacts, ask: ShownAsk | None, expected: tuple[str, str, str]
) -> None:
    assert _board_status(row, facts, ask) == Status(label=expected[0], group=expected[1], detail=expected[2])  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    ("waits_for", "detail", "only_sub_issues"),
    [
        pytest.param("", "1 of 2 sub-issues done", True, id="its-sub-issues"),
        pytest.param("#1", "1 of 2 sub-issues done · waits for #1", False, id="also-a-sibling"),
    ],
)
def test_a_parent_waits_only_for_its_sub_issues_while_it_waits_for_no_sibling(
    waits_for: str, detail: str, only_sub_issues: bool
) -> None:
    row = view("blocked", detail="1 of 2 sub-issues done", waits_on_sub_issues=True)
    status = _board_status(row.model_copy(update={"waits_for": waits_for}), BranchFacts(branch="widget/T5"), None)
    assert (status.label, status.detail, status.waits_on_sub_issues) == ("Waits", detail, only_sub_issues)


def test_the_times_of_a_row_read_from_the_earliest_to_the_latest_with_each_missing_time_last() -> None:
    def at(hour: int, minute: int) -> datetime:
        return datetime(2026, 11, 7, hour, minute, tzinfo=UTC)

    named = (
        ("filed", at(7, 17)),
        ("PR #17 opened", at(7, 24)),
        ("launched", at(7, 21)),
        ("merged", None),
        ("in state since", at(7, 40)),
    )
    moments = _Moments(named, last=at(7, 41), since=at(7, 40), waits_since=at(7, 39))
    activity = _activity(Status(label="Approve", group="needs-you"), active=False, moments=moments, now=at(7, 42))

    assert [name for name, _ in activity.times] == [
        "filed",
        "launched",
        "PR #17 opened",
        "waits for you since",
        "in state since",
        "last activity",
        "merged",
    ]


@pytest.mark.parametrize(
    ("status", "launch_refused", "expected"),
    [
        pytest.param(Status(label="Waits", group="waiting"), False, ("start", "hold", "drop"), id="waits"),
        pytest.param(Status(label="Running", group="running"), False, ("drop",), id="runs"),
        pytest.param(Status(label="Waits", group="waiting"), True, ("hold", "drop"), id="kept-between-turns"),
        pytest.param(
            Status(label="Approve", group="needs-you"), True, ("hold", "drop"), id="kept-at-its-approval-stop"
        ),
    ],
)
def test_the_bulk_actions_of_an_issue_follow_its_status_and_whether_a_launch_is_refused(
    status: Status, launch_refused: bool, expected: tuple[BulkAction, ...]
) -> None:
    issue = BacklogIssue(
        number=5,
        title="",
        body="",
        labels=(),
        created_at=NOW,
        parent=None,
        sub_issues=NO_SUB_ISSUES,
        author="acme",
        author_role="OWNER",
    )
    item = BacklogEntry(issue=issue, body=parse_body(""))

    assert _actions(item, status, launch_refused=launch_refused) == expected


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        pytest.param(("backlog", URGENT_LABEL), {"urgent"}, id="urgent"),
        pytest.param(("backlog", "cleanup"), set[str](), id="not-urgent"),
    ],
)
def test_the_label_urgent_gives_the_row_of_an_issue_the_mark_urgent(
    labels: tuple[str, ...], expected: set[str]
) -> None:
    issue = BacklogIssue(
        number=5,
        title="",
        body="",
        labels=labels,
        created_at=NOW,
        parent=None,
        sub_issues=NO_SUB_ISSUES,
        author="acme",
        author_role="OWNER",
    )

    assert _issue_marks(BacklogEntry(issue=issue, body=parse_body(""))) == expected
