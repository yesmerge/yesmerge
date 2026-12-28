"""The board's rules, over facts built in the test: the first state
whose rule holds, and the blocks, critical path and bottleneck of each parent issue's plan."""

from datetime import datetime, timedelta
from typing import TypedDict, Unpack

import pytest
from board_samples import (
    IDLE,
    LIVES,
    LIVES_IN_A_TURN,
    NOW,
    OPENED,
    RUNS,
    approval,
    board_facts,
    delivery,
    gate,
    issue_plan,
    merged_task,
    open_pull,
    pull,
    sub_issue,
    tier_state,
    turn,
    untiered_gate,
    work_item,
)

from yesmerge.domain.board import (
    answers_the_stop,
    board,
    delivery_wait,
    delivery_wait_words,
    issue_plan_board,
    launch_note_text,
    runs_as_a_worker,
    waited_items_text,
    wants_only_the_yes,
)
from yesmerge.domain.turn_end import TurnEndLine
from yesmerge.domain.wedge import STALL
from yesmerge.models import ClaudeSession, ProcessRow, YesMergeError
from yesmerge.models.answers import HumanAnswer
from yesmerge.models.board import BoardRow, BranchFacts, DeliveryWait, MergedTaskFacts, ProductionCheckIssue
from yesmerge.models.deliveries import DeliveryStep, Probe, Verification
from yesmerge.models.github import Closing, OpenPullRequest, SubIssueCount
from yesmerge.models.launch_notes import LaunchNote, LaunchNoteKind
from yesmerge.models.work import WorkItem

OPEN = (pull(7),)
#: The detail of a sub-issue that waits for one of its own two sub-issues.
OPEN_PARENT = "1 of 2 sub-issues done"
#: The branch of sub-issue #52, the row under test.
BRANCH = "backlog/52"
#: The open PR #7 of the row under test, for the rules that read the open PRs of the project.
PR_7 = (open_pull(7, BRANCH),)
#: When the session under test started, a day before the board reads it.
STARTED = NOW - timedelta(days=1)
#: The facts of a PR whose every task check passes and that wants only the human's yes.
WANTS_A_YES = {"gate": gate(7, approval="want-of-yes"), "clean_review": True}


def branch(**fields: object) -> BranchFacts:
    return BranchFacts.model_validate({"branch": ""} | fields)


class Setup(TypedDict, total=False):
    """The plan around sub-issue #52: whether #51, which its After line names, merged and closed, when
    #52 opened, how #52 closed, and the project's open PRs."""

    start_after_merged: bool
    opened: datetime
    closing: Closing
    open_pulls: tuple[OpenPullRequest, ...]


#: The setup of a sub-issue #52 that closed as completed.
CLOSED: Setup = {"closing": "closed as completed"}


def row_of(facts: BranchFacts, **setup: Unpack[Setup]) -> BoardRow:
    """The row of sub-issue #52, whose After line names #51."""
    start_after_merged = setup.get("start_after_merged", True)
    parent = issue_plan(
        sub_issue(51, closing="closed as completed" if start_after_merged else None),
        sub_issue(52, 51, opened=setup.get("opened", OPENED), closing=setup.get("closing")),
    )
    branches = {
        "backlog/51": branch(pull_requests=(pull(1, merged=start_after_merged),)),
        BRANCH: facts,
    }
    facts_of_plan = board_facts(branches, setup.get("open_pulls", ()), issue_plans=[parent])
    return issue_plan_board(parent, facts_of_plan).rows[1]


@pytest.mark.parametrize(
    ("facts", "setup", "state"),
    [
        pytest.param(
            branch(pull_requests=(pull(7, merged=True),), work_item=work_item("completed")), CLOSED, "done", id="done"
        ),
        pytest.param(
            branch(pull_requests=(pull(7, merged=True),), work_item=work_item("resolved")),
            CLOSED,
            "done",
            id="done-with-a-resolved-work-item",
        ),
        pytest.param(
            branch(pull_requests=(pull(7, merged=True),), delivery=merged_task(DeliveryStep.VERIFIED)),
            CLOSED,
            "merged",
            id="merged-with-an-open-delivery-and-a-closed-issue",
        ),
        pytest.param(
            branch(pull_requests=(pull(7, merged=True),), delivery=merged_task(DeliveryStep.MERGED)),
            {},
            "merged",
            id="merged-with-an-open-delivery-and-an-open-issue",
        ),
        pytest.param(
            branch(pull_requests=(pull(8),), delivery=merged_task(DeliveryStep.VERIFIED)),
            {},
            "merged",
            id="a-later-open-pr-of-a-branch-whose-delivery-pr-github-no-longer-lists",
        ),
        pytest.param(
            branch(pull_requests=(pull(7, merged=True),), work_item=work_item("completed")),
            {},
            "cannot start",
            id="reopened-after-its-delivery",
        ),
        pytest.param(
            branch(pull_requests=(pull(7, merged=True),), work_item=work_item()),
            {},
            "cannot start",
            id="open-after-its-merge",
        ),
        pytest.param(branch(pull_requests=(pull(7, closed=True),)), {}, "abandoned"),
        pytest.param(branch(pull_requests=OPEN, approvals=(approval("yes"), approval("hold"))), {}, "held"),
        pytest.param(
            branch(
                pull_requests=OPEN,
                approvals=(approval("hold"), approval("yes")),
                gate=gate(7, "evidence"),
                last_turn=turn("GATE: approval #7"),
            ),
            {},
            "orphaned",
            id="approved-with-a-failing-task-check",
        ),
        pytest.param(
            branch(pull_requests=OPEN, gate=gate(7, approval="want-of-yes"), clean_review=True),
            {},
            "waiting for the human",
        ),
        pytest.param(
            branch(pull_requests=OPEN, **WANTS_A_YES, holder=LIVES_IN_A_TURN), {}, "in review", id="yes-in-a-turn"
        ),
        pytest.param(
            branch(pull_requests=OPEN, **WANTS_A_YES, holder=LIVES, last_turn=turn("GATE: waiting review round 2")),
            {},
            "in review",
            id="yes-while-a-job-runs",
        ),
        pytest.param(
            branch(pull_requests=OPEN, **WANTS_A_YES, holder=LIVES, last_turn=turn("GATE: reply")),
            {},
            "waiting for the human",
            id="yes-after-a-reply",
        ),
        pytest.param(branch(pull_requests=OPEN, gate=gate(7, "evidence"), holder=RUNS), {}, "in review", id="worker"),
        pytest.param(branch(pull_requests=OPEN, holder=LIVES), {}, "in review", id="interactive-holder"),
        pytest.param(
            branch(
                pull_requests=OPEN,
                gate=gate(7, "previous_delivery", tier="auto"),
                clean_review=True,
                tier=tier_state("auto"),
                last_turn=turn("GATE: done"),
            ),
            {},
            "ordered",
            id="tier-a-done-while-a-delivery-blocks",
        ),
        pytest.param(
            branch(
                pull_requests=OPEN,
                gate=gate(7, tier="auto"),
                clean_review=True,
                tier=tier_state("auto"),
                last_turn=turn("GATE: done"),
            ),
            {},
            "orphaned",
            id="tier-a-done-and-nothing-holds",
        ),
        pytest.param(branch(pull_requests=OPEN, last_turn=turn("GATE: decision")), {}, "in review", id="decision"),
        pytest.param(
            branch(pull_requests=OPEN, gate=gate(7, "evidence"), last_turn=turn("GATE: done")),
            {},
            "orphaned",
            id="done-and-not-deliverable",
        ),
        pytest.param(
            branch(
                pull_requests=OPEN,
                gate=gate(7, "evidence", approval="want-of-yes"),
                last_turn=turn("GATE: approval #7"),
            ),
            {"open_pulls": PR_7},
            "in review",
            id="approval-line-while-a-yes-is-wanted",
        ),
        pytest.param(
            branch(pull_requests=OPEN, gate=gate(7, "evidence"), last_turn=turn("GATE: approval #7")),
            {"open_pulls": PR_7},
            "orphaned",
            id="approval-line-after-the-yes",
        ),
        pytest.param(branch(pull_requests=OPEN, last_turn=turn("GATE: waiting #734 to merge")), {}, "waiting"),
        pytest.param(branch(pull_requests=OPEN, holder=IDLE), {}, "orphaned", id="idle-holder"),
        pytest.param(branch(worktree=True, holder=RUNS), {}, "working", id="worktree-and-a-worker"),
        pytest.param(branch(pushed=True, last_turn=turn("GATE: hold")), {}, "working", id="pushed-at-a-hold"),
        pytest.param(branch(pull_requests=(pull(7, draft=True),)), {}, "orphaned", id="draft-and-no-holder"),
        pytest.param(branch(worktree=True, last_turn=turn("GATE: waiting x")), {}, "orphaned", id="worktree-waiting"),
        pytest.param(branch(), {"start_after_merged": False}, "blocked", id="start-after-task-unmerged"),
        pytest.param(branch(), {}, "ready"),
    ],
)
def test_a_row_takes_the_first_state_whose_rule_holds(facts: BranchFacts, setup: Setup, state: str) -> None:
    assert row_of(facts, **setup).state == state


@pytest.mark.usefixtures("jerusalem_time")
@pytest.mark.parametrize(
    ("facts", "since", "detail"),
    [
        (
            branch(pull_requests=OPEN, last_turn=turn("GATE: waiting for #734 to merge", NOW), relaunches_today=1),
            NOW,
            "its worker waits for #734 to merge, resumed 1 of 3 times today",
        ),
        (
            branch(pull_requests=(pull(7, merged=True),)),
            NOW,
            "its PR #7 merged, so the issue cannot start. A runner pass that may start the issues of the backlog "
            "files a new issue in its place, once nothing else holds the issue back. When its parent is in another "
            "repository, file the steps that are left as a new issue yourself. Then run "
            '`yesmerge backlog drop 52 --reason "<why>" --replaced-by <the new issue>`',
        ),
    ],
    ids=["waiting", "cannot-start"],
)
def test_the_row_names_since_when_and_what_a_waiting_row_waits_for_or_why_a_row_cannot_start(
    facts: BranchFacts, since: object, detail: str
) -> None:
    row = row_of(facts)
    assert (row.since, row.detail) == (since, detail)


#: The worker asked a decision after the merge of PR #7, or before it.
ASKED_AFTER, ASKED_BEFORE = (
    turn("GATE: decision", NOW - timedelta(hours=3), "Run it **now**?\n\nGATE: decision"),
    turn("GATE: decision", OPENED - timedelta(hours=1)),
)
#: One command of "After the merge", with the line above it.
ONE_COMMAND = {"commands": ("restart it",), "lines_above": ("Restart the **dashboard**:",)}
STOPPED = merged_task(DeliveryStep.DEPLOYED)
VERIFIED = merged_task(DeliveryStep.VERIFIED)
CHECK_ISSUE = ProductionCheckIssue(number=96, not_before=None, by_supervisor=False)
SUPERVISOR_ISSUE = CHECK_ISSUE.model_copy(update={"by_supervisor": True})
OWES_A_COMMAND = merged_task(DeliveryStep.VERIFIED, **ONE_COMMAND)


@pytest.mark.parametrize(
    ("facts", "task", "wait"),
    [
        pytest.param(
            branch(last_turn=ASKED_AFTER),
            merged_task(DeliveryStep.MERGED, owner_lives=True),
            "delivering",
            id="the-owner-of-the-delivery-lives",
        ),
        pytest.param(branch(last_turn=ASKED_AFTER), STOPPED, "your decision", id="asks-about-a-stopped-delivery"),
        pytest.param(branch(last_turn=ASKED_AFTER), OWES_A_COMMAND, "your decision", id="asks-about-a-command"),
        pytest.param(branch(last_turn=ASKED_BEFORE), OWES_A_COMMAND, "your step", id="asked-before-the-merge"),
        pytest.param(
            branch(last_turn=ASKED_AFTER, holder=LIVES_IN_A_TURN), STOPPED, "delivery failed", id="fixes-the-delivery"
        ),
        pytest.param(branch(), STOPPED, "delivery failed", id="nobody-works-on-a-stopped-delivery"),
        pytest.param(branch(holder=RUNS), VERIFIED, "checking", id="no-command"),
        pytest.param(
            branch(),
            merged_task(DeliveryStep.VERIFIED, **ONE_COMMAND, production_check=CHECK_ISSUE),
            "checking",
            id="a-production-check-issue-after-the-commands",
        ),
        pytest.param(
            branch(),
            merged_task(DeliveryStep.VERIFIED, **ONE_COMMAND, production_check=SUPERVISOR_ISSUE),
            "your step",
            id="the-supervisor-step-s-issue-while-a-command-waits",
        ),
        pytest.param(branch(holder=RUNS), OWES_A_COMMAND, "delivering", id="the-session-runs-the-command"),
        pytest.param(
            branch(holder=LIVES, last_turn=turn("GATE: waiting the backfill")),
            OWES_A_COMMAND,
            "delivering",
            id="a-job-of-the-session-runs",
        ),
        pytest.param(branch(holder=LIVES, last_turn=turn("GATE: done")), OWES_A_COMMAND, "your step", id="your-step"),
    ],
)
def test_a_merged_task_takes_the_first_delivery_wait_whose_rule_holds(
    facts: BranchFacts, task: MergedTaskFacts, wait: DeliveryWait
) -> None:
    assert delivery_wait(facts.model_copy(update={"delivery": task}), task) == wait


PROBED = NOW - timedelta(hours=20)
VERIFICATION = Verification(measured_at=PROBED, probes=(Probe(name="http", passed=True, detail="200"),))
ANSWER = HumanAnswer(
    id=1,
    project_id=1,
    number=7,
    comment_id=1,
    said_at=NOW,
    words="Now.",
    said_in_session="session-2",
    body="Now.",
    recorded_at=NOW,
)


@pytest.mark.parametrize(
    ("facts", "task", "since", "detail"),
    [
        pytest.param(
            branch(),
            merged_task(DeliveryStep.MERGED, owner_lives=True),
            OPENED,
            "#7 is merged, the deploy and its checks are running",
            id="delivering",
        ),
        pytest.param(
            branch(holder=RUNS),
            OWES_A_COMMAND,
            OPENED,
            '#7 is merged, its session runs the commands of "After the merge"',
            id="delivering-at-step-4",
        ),
        pytest.param(
            branch(last_turn=turn("GATE: done", ASKED_AFTER.at)),
            OWES_A_COMMAND,
            ASKED_AFTER.at,
            "#7 is merged, run 1 command to finish: restart the dashboard",
            id="your-step",
        ),
        pytest.param(
            branch(),
            merged_task(DeliveryStep.VERIFIED, commands=("one\ntwo", "three"), lines_above=("", "Say three")),
            OPENED,
            "#7 is merged, run 2 commands to finish: one",
            id="your-step-without-a-line-above-the-command",
        ),
        pytest.param(
            branch(),
            merged_task(DeliveryStep.VERIFIED, commands=("one",), lines_above=("GitHub needs the new label",)),
            OPENED,
            "#7 is merged, run 1 command to finish: GitHub needs the new label",
            id="your-step-that-starts-with-a-name",
        ),
        pytest.param(
            branch(last_turn=ASKED_AFTER),
            STOPPED,
            ASKED_AFTER.at,
            "#7 is merged, the worker asks: Run it now?",
            id="your-decision",
        ),
        pytest.param(
            branch(last_turn=ASKED_AFTER, newer_answer=ANSWER),
            STOPPED,
            ASKED_AFTER.at,
            "#7 is merged, you answered it in another session",
            id="your-decision-answered",
        ),
        pytest.param(
            branch(), STOPPED, OPENED, "#7 is merged, but its delivery stopped at step 2", id="delivery-failed"
        ),
        pytest.param(
            branch(holder=RUNS),
            STOPPED,
            OPENED,
            "#7 is merged, but its delivery stopped at step 2, and its session works on it",
            id="delivery-failed-and-in-work",
        ),
        pytest.param(
            branch(),
            merged_task(
                DeliveryStep.VERIFIED, row=delivery(DeliveryStep.VERIFIED, pr_number=7, verification=VERIFICATION)
            ),
            PROBED,
            "#7 is live, only the production check is left",
            id="checking",
        ),
        pytest.param(
            branch(), VERIFIED, OPENED, "#7 is live, only the production check is left", id="checking-without-a-probe"
        ),
        pytest.param(
            branch(),
            merged_task(DeliveryStep.VERIFIED, production_check=CHECK_ISSUE),
            OPENED,
            "#7 is live, only the production check #96 is left",
            id="checking-in-an-issue",
        ),
        pytest.param(
            branch(),
            merged_task(DeliveryStep.VERIFIED, production_check=SUPERVISOR_ISSUE),
            OPENED,
            "#7 is live, only the production check #96 is left",
            id="checking-in-an-issue-of-the-supervisor-step",
        ),
        pytest.param(
            branch(),
            merged_task(
                DeliveryStep.VERIFIED,
                production_check=CHECK_ISSUE.model_copy(
                    update={"not_before": datetime(2027, 1, 3, 7, 50).astimezone()}
                ),
            ),
            OPENED,
            "#7 is live, only the production check #96 is left, not before 2027-01-03 07:50",
            id="checking-in-an-issue-that-waits",
        ),
    ],
)
def test_a_merged_row_names_its_wait_since_the_wait_began(  # noqa: PLR0913 -- the facts and the three values of a case
    facts: BranchFacts, task: MergedTaskFacts, since: datetime, detail: str
) -> None:
    row = row_of(facts.model_copy(update={"pull_requests": (pull(7, merged=True),), "delivery": task}))
    assert (row.state, row.pr) == ("merged", 7)
    assert (row.since, row.detail) == (since, detail)


def test_the_words_of_a_delivery_wait_say_what_a_merged_task_needs() -> None:
    assert delivery_wait_words("your step") == "merged, needs your step"


@pytest.mark.parametrize(
    ("numbers", "expected"),
    [
        pytest.param((), "", id="none"),
        pytest.param((52, 9), "#52, #9", id="no-merged-task"),
        pytest.param((51,), "#51: merged, its production check is left", id="a-merged-task"),
        pytest.param((9, 51), "#9; #51: merged, its production check is left", id="a-merged-task-beside-another-item"),
    ],
)
def test_the_items_that_a_row_waits_for_name_the_wait_of_each_merged_task(
    numbers: tuple[int, ...], expected: str
) -> None:
    facts = board_facts({"backlog/51": branch(delivery=VERIFIED), "fix/a": branch(delivery=VERIFIED)})
    assert waited_items_text(numbers, facts) == expected


def test_a_parent_names_each_of_its_sub_issues_whose_delivery_is_open() -> None:
    """Issue #60 holds #50, whose sub-issue #51 merged and whose sub-issue #52 waits for #51."""
    split = sub_issue(50).model_copy(update={"parent": 60, "sub_issues": SubIssueCount(total=2, closed=0)})
    plans = [issue_plan(sub_issue(51), sub_issue(52, 51)), issue_plan(split, parent=60)]
    facts = board_facts(
        {"backlog/51": branch(pull_requests=(pull(7, merged=True),), delivery=VERIFIED)}, issue_plans=plans
    )
    (row,) = issue_plan_board(plans[1], facts).rows
    assert (row.state, row.waits_on_sub_issues) == ("blocked", True)
    assert row.detail == "0 of 2 sub-issues done · #51: merged, its production check is left"


def test_the_branch_of_an_open_delivery_on_no_plan_has_a_row_unless_an_open_pr_shows_it() -> None:
    """The list of the open PRs may still hold a PR that just merged, such as #7 of `fix/b`."""
    facts = board_facts(
        {"fix/a": branch(delivery=VERIFIED), "fix/b": branch(delivery=VERIFIED)}, [open_pull(7, "fix/b")]
    )
    assert [(row.branch, row.task_id, row.title, row.state, row.pr) for row in board(facts).unplanned] == [
        ("fix/b", "#7", "PR 7", "merged", 7),
        ("fix/a", "#7", "PR 7", "merged", 7),
    ]


def test_an_open_delivery_shows_in_place_of_a_later_open_pr_of_its_branch() -> None:
    """The workers of #51 and of `fix/c` each opened a PR after the merge of #7, whose delivery waits for
    its production check."""
    parent = issue_plan(sub_issue(51))
    facts = board_facts(
        {
            "backlog/51": branch(
                pull_requests=(pull(7, merged=True), pull(9)), delivery=VERIFIED, gate=gate(9, "checkpoint")
            ),
            "fix/c": branch(delivery=VERIFIED),
        },
        [open_pull(9, "backlog/51"), open_pull(8, "fix/c")],
        issue_plans=[parent],
    )
    whole = board(facts)
    rows = (*whole.issue_plans[0].rows, *whole.unplanned)
    assert [(row.branch, row.pr, row.state, row.delivery_wait, row.failing_checks) for row in rows] == [
        ("backlog/51", 7, "merged", "checking", ()),
        ("fix/c", 7, "merged", "checking", ()),
    ]


@pytest.mark.parametrize(
    ("facts", "wants"),
    [
        (branch(**WANTS_A_YES, holder=LIVES, last_turn=turn("GATE: done")), True),
        (branch(**WANTS_A_YES, holder=LIVES_IN_A_TURN), False),
        (branch(gate=gate(7, "checkpoint", approval="want-of-yes"), clean_review=True, holder=LIVES), False),
        (branch(gate=gate(7, approval="want-of-yes"), holder=LIVES), False),
        (branch(gate=gate(7), clean_review=True, holder=LIVES), False),
    ],
    ids=["ready-kept", "ready-driven", "failing-check", "no-clean-review", "approved"],
)
def test_a_pr_wants_only_the_yes_when_it_is_ready_and_its_session_no_longer_works(
    facts: BranchFacts, wants: bool
) -> None:
    assert wants_only_the_yes(facts) == wants


#: The moments of a started row, each later than the PR's opening: its lease began, its session ended
#: the turn of its last turn-end line, and its session last acted.
HELD, ASKED, ACTED = (NOW - timedelta(hours=hours) for hours in (5, 3, 1))
#: When the sub-issue opened, before any sibling merged.
PLAN_ADDED = NOW - timedelta(days=2)
STARTED_ROW = {"held_since": HELD, "last_turn": turn("GATE: approval #7", ASKED), "acted_at": ACTED}


@pytest.mark.parametrize(
    ("facts", "setup", "state", "since"),
    [
        pytest.param(branch(worktree=True, holder=RUNS, **STARTED_ROW), {}, "working", HELD, id="lease-began"),
        pytest.param(
            branch(pushed=True, held_since=HELD, last_turn=turn("GATE: decision", ASKED)),
            {},
            "working",
            ASKED,
            id="asked-a-decision",
        ),
        pytest.param(
            branch(worktree=True, holder=LIVES, held_since=HELD, last_turn=turn("GATE: decision", ASKED)),
            {},
            "working",
            ASKED,
            id="live-holder-at-a-decision",
        ),
        pytest.param(
            branch(worktree=True, holder=LIVES, held_since=HELD, last_turn=turn("GATE: hold", ASKED)),
            {},
            "working",
            ASKED,
            id="live-holder-at-a-hold",
        ),
        pytest.param(
            branch(worktree=True, holder=LIVES, held_since=ACTED, last_turn=turn("GATE: hold", ASKED)),
            {},
            "working",
            ACTED,
            id="lease-began-after-the-last-turn",
        ),
        pytest.param(
            branch(pull_requests=OPEN, holder=LIVES_IN_A_TURN, **STARTED_ROW), {}, "in review", HELD, id="holder-drives"
        ),
        pytest.param(branch(pull_requests=OPEN, holder=LIVES, **STARTED_ROW), {}, "in review", ASKED, id="idle-holder"),
        pytest.param(
            branch(pull_requests=OPEN, holder=LIVES, held_since=OPENED - timedelta(hours=1)),
            {},
            "in review",
            OPENED,
            id="pr-opened-after-the-lease-began",
        ),
        pytest.param(
            branch(pull_requests=OPEN, **STARTED_ROW), {"open_pulls": PR_7}, "in review", ASKED, id="asked-a-yes"
        ),
        pytest.param(
            branch(pull_requests=OPEN, **WANTS_A_YES, **STARTED_ROW), {}, "waiting for the human", ASKED, id="waits"
        ),
        pytest.param(branch(pull_requests=OPEN, holder=IDLE, **STARTED_ROW), {}, "orphaned", ACTED, id="last-acted"),
        pytest.param(
            branch(pull_requests=OPEN, approvals=(approval("yes"), approval("hold", ASKED))),
            {},
            "held",
            ASKED,
            id="own-hold",
        ),
        pytest.param(
            branch(pull_requests=OPEN, gate=gate(7, approval="held")), {}, "held", None, id="issue-hold-without-a-row"
        ),
        pytest.param(
            branch(pull_requests=OPEN, approvals=(approval("yes", ASKED),), gate=gate(7, approval="held")),
            {},
            "held",
            None,
            id="issue-hold-over-an-own-yes",
        ),
        pytest.param(branch(pull_requests=OPEN), {}, "orphaned", OPENED, id="pr-without-a-session"),
        pytest.param(branch(worktree=True), {}, "orphaned", None, id="worktree-without-a-session"),
        pytest.param(branch(), {}, "ready", NOW, id="start-after-task-merged"),
        pytest.param(branch(), {"opened": PLAN_ADDED}, "ready", NOW, id="start-after-task-merged-later"),
        pytest.param(
            branch(),
            {"start_after_merged": False, "opened": PLAN_ADDED},
            "blocked",
            PLAN_ADDED,
            id="never-started",
        ),
    ],
)
def test_a_started_row_entered_its_state_at_the_fact_that_put_it_there(  # noqa: PLR0913
    facts: BranchFacts, setup: Setup, state: str, since: object
) -> None:
    row = row_of(facts, **setup)
    assert (row.state, row.since) == (state, since)


def test_the_bottleneck_is_the_sub_issue_waiting_for_the_human_that_blocks_the_most() -> None:
    parent = issue_plan(sub_issue(51), sub_issue(52), sub_issue(53, 52))
    waiting = branch(pull_requests=OPEN, gate=gate(7, approval="want-of-yes"), clean_review=True)
    facts = board_facts({"backlog/51": waiting, "backlog/52": waiting}, issue_plans=[parent])
    assert issue_plan_board(parent, facts).bottleneck == "bottleneck: #52 is waiting for the human and blocks 1"


def test_every_merged_sub_issue_leaves_no_critical_path() -> None:
    parent = issue_plan(sub_issue(51, closing="closed as completed"))
    facts = board_facts({"backlog/51": branch(pull_requests=(pull(1, merged=True),))}, issue_plans=[parent])
    result = issue_plan_board(parent, facts)
    assert (result.critical_path, result.bottleneck, result.all_finished) == (
        (),
        "bottleneck: every task has merged or closed",
        True,
    )


def test_an_open_sub_issue_whose_pr_merged_cannot_start_and_holds_its_siblings_back() -> None:
    parent = issue_plan(sub_issue(51), sub_issue(52, 51))
    facts = board_facts({"backlog/51": branch(pull_requests=(pull(1, merged=True),))}, issue_plans=[parent])
    result = issue_plan_board(parent, facts)
    assert [(row.task_id, row.state, row.blocks, row.blocked_by) for row in result.rows] == [
        ("#51", "cannot start", 1, ()),
        ("#52", "blocked", 0, ("#51",)),
    ]
    assert (result.critical_path, result.all_finished) == (("#51", "#52"), False)


def test_a_plan_whose_only_open_sub_issue_cannot_start_stays_on_the_board() -> None:
    parent = issue_plan(sub_issue(51))
    facts = board_facts({"backlog/51": branch(pull_requests=(pull(1, merged=True),))}, issue_plans=[parent])
    assert [plan.plan for plan in board(facts).issue_plans] == ["#50 The parent"]


def test_a_split_sub_issue_stands_for_its_own_plan_in_its_parents_critical_path_and_count() -> None:
    """Issue #60 holds #61 and #50, which waits for #61 and holds #51 and #52, which waits for #51."""
    split = sub_issue(50, 61).model_copy(update={"parent": 60, "sub_issues": SubIssueCount(total=2, closed=0)})
    grandparent = issue_plan(sub_issue(61).model_copy(update={"parent": 60}), split, parent=60)
    parent = issue_plan(sub_issue(51), sub_issue(52, 51))
    result = issue_plan_board(grandparent, board_facts({}, issue_plans=[parent, grandparent]))
    assert (result.critical_path, result.tasks) == (("#61", "#51", "#52"), SubIssueCount(total=3, closed=0))
    first, second = result.rows
    assert (first.state, first.blocks) == ("ready", 1)
    assert (second.state, second.detail, second.blocked_by) == (
        "blocked",
        "0 of 2 sub-issues done",
        ("#61",),
    )


def test_a_merged_sub_issue_whose_own_plan_has_open_tasks_keeps_its_place_in_its_parents_critical_path() -> None:
    """The PR of #50 merged and filed #51 and #52, which are open. #62 of #60 waits for #50."""
    split = sub_issue(50).model_copy(update={"parent": 60, "sub_issues": SubIssueCount(total=2, closed=0)})
    after = sub_issue(62, 50).model_copy(update={"parent": 60})
    grandparent = issue_plan(split, after, parent=60)
    parent = issue_plan(sub_issue(51), sub_issue(52, 51))
    merged = {"backlog/50": branch(pull_requests=(pull(4, merged=True),))}
    result = issue_plan_board(grandparent, board_facts(merged, issue_plans=[parent, grandparent]))
    assert result.critical_path == ("#51", "#52", "#62")
    assert [(row.state, row.blocks, row.blocked_by) for row in result.rows] == [
        ("blocked", 1, ()),
        ("blocked", 0, ("#50",)),
    ]


@pytest.mark.parametrize(
    ("facts", "closing", "expected"),
    [
        (branch(pull_requests=(pull(4, merged=True),)), None, ("blocked", OPEN_PARENT, NOW)),
        (branch(pull_requests=(pull(4, closed=True),)), None, ("blocked", OPEN_PARENT, NOW)),
        (branch(work_item=work_item("completed")), None, ("blocked", OPEN_PARENT, OPENED)),
        (branch(pull_requests=(pull(4, merged=True),)), "closed as completed", ("done", "", NOW)),
        (branch(pull_requests=(pull(4),), holder=RUNS), None, ("in review", "", OPENED)),
    ],
    ids=["merged-pr", "closed-pr", "completed-work", "closed-issue", "open-pr"],
)
def test_a_split_sub_issue_whose_own_work_ended_is_blocked_until_the_issue_closes(
    facts: BranchFacts, closing: Closing | None, expected: tuple[str, str, datetime]
) -> None:
    """`expected` is the state of the row, its detail, and when it entered the state."""
    split = sub_issue(50, closing=closing).model_copy(
        update={"parent": 60, "sub_issues": SubIssueCount(total=2, closed=1)}
    )
    grandparent = issue_plan(split, parent=60)
    row = issue_plan_board(grandparent, board_facts({"backlog/50": facts}, issue_plans=[grandparent])).rows[0]
    assert (row.state, row.detail, row.since) == expected


def test_a_sub_issue_whose_every_sub_issue_closed_stays_blocked_as_a_parent() -> None:
    split = sub_issue(50).model_copy(update={"parent": 60, "sub_issues": SubIssueCount(total=3, closed=3)})
    grandparent = issue_plan(split, parent=60)
    row = issue_plan_board(grandparent, board_facts({}, issue_plans=[grandparent])).rows[0]
    assert (row.state, row.detail) == ("blocked", "3 of 3 sub-issues done")


def test_an_open_split_sub_issue_without_a_plan_holds_its_siblings_back_after_its_pr_merged() -> None:
    """Every sub-issue of #50 closed, so the board reads no plan of #50. #62 waits for #50."""
    split = sub_issue(50).model_copy(update={"parent": 60, "sub_issues": SubIssueCount(total=2, closed=2)})
    grandparent = issue_plan(split, sub_issue(62, 50).model_copy(update={"parent": 60}), parent=60)
    merged = {"backlog/50": branch(pull_requests=(pull(4, merged=True),))}
    result = issue_plan_board(grandparent, board_facts(merged, issue_plans=[grandparent]))
    assert result.critical_path == ("#50", "#62")
    assert [(row.state, row.blocks, row.blocked_by) for row in result.rows] == [
        ("blocked", 1, ()),
        ("blocked", 0, ("#50",)),
    ]


def test_a_plan_whose_only_task_merged_with_open_tasks_of_its_own_is_unfinished() -> None:
    """The PR of #50, the only sub-issue of #60, merged and filed #51, which is open."""
    split = sub_issue(50).model_copy(update={"parent": 60, "sub_issues": SubIssueCount(total=1, closed=0)})
    grandparent = issue_plan(split, parent=60)
    parent = issue_plan(sub_issue(51))
    merged = {"backlog/50": branch(pull_requests=(pull(4, merged=True),))}
    facts = board_facts(merged, issue_plans=[parent, grandparent])
    result = issue_plan_board(grandparent, facts)
    assert (result.all_finished, result.critical_path) == (False, ("#51",))
    assert result.bottleneck.startswith("bottleneck: #50 blocks the most (0)")
    assert [plan.plan for plan in board(facts).issue_plans] == ["#50 The parent", "#60 The parent"]


def test_a_closed_split_sub_issue_without_a_plan_counts_its_sub_issues_as_github_counts_them() -> None:
    closed = sub_issue(54, closing="closed as completed").model_copy(
        update={"sub_issues": SubIssueCount(total=3, closed=3)}
    )
    parent = issue_plan(closed, sub_issue(55, closing="closed as not planned"), sub_issue(56))
    result = issue_plan_board(parent, board_facts({}, issue_plans=[parent]))
    assert (result.tasks, result.rows[0].state) == (SubIssueCount(total=5, closed=4), "done")


@pytest.mark.parametrize(
    ("facts", "shown"),
    [
        (branch(pull_requests=(pull(9), pull(4, merged=True))), 9),
        (branch(pull_requests=(pull(4, merged=True), pull(9, merged=True))), 9),
        (branch(pull_requests=(pull(4), pull(9, closed=True))), 4),
        (branch(pull_requests=(pull(4, merged=True), pull(9, closed=True))), 4),
        (branch(pull_requests=(pull(4, closed=True), pull(9, closed=True))), 9),
    ],
    ids=[
        "open-after-merged",
        "newest-of-merged",
        "open-before-closed",
        "merged-before-closed",
        "newest-of-closed",
    ],
)
def test_a_branch_with_two_prs_shows_the_open_pr_the_newest_merged_or_else_the_newest(
    facts: BranchFacts, shown: int
) -> None:
    parent = issue_plan(sub_issue(51))
    board = board_facts({"backlog/51": facts}, issue_plans=[parent])
    row = issue_plan_board(parent, board).rows[0]
    assert row.pr == shown


@pytest.mark.parametrize(
    ("kind", "facts", "shown"),
    [
        ("throttled", branch(), True),
        ("throttled", branch(worktree=True), True),
        ("capped", branch(worktree=True), True),
        ("capped", branch(pull_requests=OPEN, last_turn=turn("GATE: waiting #9 to merge")), True),
        ("failed", branch(), False),
        ("throttled", branch(pull_requests=OPEN, holder=RUNS), False),
    ],
    ids=["ready", "orphaned", "capped-orphaned", "capped-waiting", "failed-note", "in-review"],
)
def test_a_throttled_or_capped_note_annotates_a_row_that_a_pass_tries(
    kind: LaunchNoteKind, facts: BranchFacts, shown: bool
) -> None:
    note = LaunchNote(
        project_id=1,
        branch=BRANCH,
        kind=kind,
        reason="memory pressure",
        since=NOW - timedelta(minutes=12),
    )
    row = row_of(facts.model_copy(update={"launch_note": note}))
    assert (row.launch_note is not None) == shown


def test_the_launch_note_text_gives_the_kind_the_age_in_minutes_and_the_reason() -> None:
    note = LaunchNote(
        project_id=1,
        branch=BRANCH,
        kind="throttled",
        reason="memory pressure",
        since=NOW - timedelta(minutes=12, seconds=59),
    )
    assert launch_note_text(note, NOW) == "throttled 12 min: memory pressure"


def test_the_board_reads_a_row_for_each_open_pr_on_no_plan() -> None:
    pulls = (open_pull(11, "fix/untiered"), open_pull(13, "fix/draft", draft=True), open_pull(14, "old/T1"))
    branches = {
        "fix/untiered": branch(gate=untiered_gate(11)),
        "fix/draft": branch(),
        "old/T1": branch(tier=tier_state("auto"), holder=RUNS),
    }
    assert [(row.task_id, row.tier, row.state) for row in board(board_facts(branches, pulls)).unplanned] == [
        ("#11", "human", "orphaned"),
        ("#13", "human", "orphaned"),
        ("#14", "auto", "in review"),
    ]


def asking(item: WorkItem | None, turn_end_line: str = "GATE: decision") -> BranchFacts:
    """A branch with a worktree and the work item `item`, whose worker's last turn ended at `turn_end_line`."""
    return branch(worktree=True, work_item=item, last_turn=turn(turn_end_line))


@pytest.mark.parametrize(
    ("facts", "shown"),
    [
        (asking(work_item()), True),
        (asking(work_item(), turn_end_line="GATE: done"), False),
        (asking(work_item("resolved")), False),
        (asking(work_item().model_copy(update={"pr_number": 7})), False),
        (asking(None), False),
    ],
    ids=["asks", "other-turn-end-line", "closed-item", "item-with-a-pr", "no-item"],
)
def test_a_branch_on_no_plan_has_a_row_only_while_its_worker_asks_before_a_pull_request(
    facts: BranchFacts, shown: bool
) -> None:
    rows = board(board_facts({"backlog/40": facts})).unplanned
    expected = [("—", "backlog/40", "human", "working", None)] if shown else []
    assert [(row.task_id, row.title, row.tier, row.state, row.pr) for row in rows] == expected


@pytest.mark.parametrize(
    ("fields", "progress_minutes_ago", "runs"),
    [
        ({"status": "busy"}, 1, True),
        ({"status": "idle", "state": "blocked"}, 1, False),
        ({"status": "waiting"}, STALL // timedelta(minutes=1) + 1, False),
        ({"status": "busy"}, STALL // timedelta(minutes=1) + 1, False),
        ({"status": "busy", "kind": "interactive"}, 1, False),
        ({"status": "busy", "pid": 2}, 1, False),
    ],
    ids=["in-a-turn", "idle-at-a-gate", "stalled-on-a-prompt", "stalled-without-progress", "interactive", "exited"],
)
def test_only_a_live_background_session_in_a_turn_without_a_wedge_runs_as_a_worker(
    fields: dict[str, object], progress_minutes_ago: int | None, runs: bool
) -> None:
    session = ClaudeSession.model_validate(
        {"session_id": "holder", "name": "worker", "kind": "background", "pid": 1, "cwd": "/src/widget"}
        | {"started_at": STARTED}
        | fields
    )
    processes = [ProcessRow(pid=1, parent_pid=0, started_at=STARTED, command="claude --bg")]
    progress = None if progress_minutes_ago is None else NOW - timedelta(minutes=progress_minutes_ago)
    assert runs_as_a_worker(session, progress, processes, NOW, project_markers=()) is runs


def test_a_parent_issues_plan_counts_blocks_and_finds_the_critical_path_from_the_after_lines() -> None:
    """#51 closed as completed and #52 merged and closed, so neither blocks. #53 names #900, which is no sibling,
    and the graph leaves it out. #56 closed as not planned, so #57 is ready from the close of #56, as
    the runner starts it. The PR of #58 closed unmerged and its issue is open, so #59 stays blocked.
    #61 closed as not planned while #60, which its After line names, is open, so #60 blocks no task."""
    parent = issue_plan(
        sub_issue(51, closing="closed as completed"),
        sub_issue(52, 51, closing="closed as completed"),
        sub_issue(53, 52, 900),
        sub_issue(54, 53),
        sub_issue(55, 51),
        sub_issue(56, closing="closed as not planned"),
        sub_issue(57, 56),
        sub_issue(58),
        sub_issue(59, 58),
        sub_issue(60),
        sub_issue(61, 60, closing="closed as not planned"),
        sub_issue(62, 61),
    )
    branches = {
        "backlog/52": branch(pull_requests=(pull(8, merged=True),)),
        "backlog/58": branch(pull_requests=(pull(9, closed=True),)),
    }
    result = issue_plan_board(parent, board_facts(branches, issue_plans=[parent]))
    assert [(row.task_id, row.state, row.blocks, row.blocked_by) for row in result.rows] == [
        ("#51", "done", 0, ()),
        ("#52", "done", 0, ()),
        ("#53", "ready", 1, ()),
        ("#54", "blocked", 0, ("#53",)),
        ("#55", "ready", 0, ()),
        ("#56", "abandoned", 0, ()),
        ("#57", "ready", 0, ()),
        ("#58", "abandoned", 1, ()),
        ("#59", "blocked", 0, ("#58",)),
        ("#60", "ready", 0, ()),
        ("#61", "abandoned", 0, ("#60",)),
        ("#62", "ready", 0, ()),
    ]
    assert result.critical_path == ("#53", "#54")
    assert result.bottleneck == (
        "bottleneck: #58 blocks the most (1) and no task is ready to merge except for the human's yes"
    )
    assert [(row.since, row.branch, row.tier) for row in result.rows[:3]] == [
        (NOW, "backlog/51", "human"),
        (NOW, "backlog/52", "human"),
        (NOW, "backlog/53", "human"),
    ]
    assert result.rows[6].since == NOW


def test_a_sub_issue_closed_as_completed_after_its_pr_closed_unmerged_is_done() -> None:
    parent = issue_plan(sub_issue(51, closing="closed as completed"), sub_issue(52, 51))
    closed = {"backlog/51": branch(pull_requests=(pull(8, closed=True),))}
    result = issue_plan_board(parent, board_facts(closed, issue_plans=[parent]))
    assert [(row.task_id, row.state) for row in result.rows] == [("#51", "done"), ("#52", "ready")]


def test_a_sub_issue_is_ready_since_its_last_dependency_closed_as_completed() -> None:
    """#52 merged and closed three hours ago, and #51 closed as completed two hours ago without a PR."""
    two_hours_ago, three_hours_ago = NOW - timedelta(hours=2), NOW - timedelta(hours=3)
    parent = issue_plan(
        sub_issue(51, closing="closed as completed", closed=two_hours_ago),
        sub_issue(52, closing="closed as completed", closed=three_hours_ago),
        sub_issue(53, 51, 52),
    )
    merged = pull(8, merged=True).model_copy(update={"merged_at": three_hours_ago})
    facts = board_facts({"backlog/52": branch(pull_requests=(merged,))}, issue_plans=[parent])
    row = issue_plan_board(parent, facts).rows[2]
    assert (row.state, row.since) == ("ready", two_hours_ago)


def test_a_sub_issue_is_ready_since_the_split_sibling_that_it_waits_for_closed() -> None:
    """The PR of #51 merged three hours ago, and #51 closed an hour ago, with its own last sub-issue."""
    three_hours_ago, an_hour_ago = NOW - timedelta(hours=3), NOW - timedelta(hours=1)
    split = sub_issue(51, closing="closed as completed", closed=an_hour_ago).model_copy(
        update={"sub_issues": SubIssueCount(total=2, closed=2)}
    )
    parent = issue_plan(split, sub_issue(52, 51))
    merged = pull(8, merged=True).model_copy(update={"merged_at": three_hours_ago})
    facts = board_facts({"backlog/51": branch(pull_requests=(merged,))}, issue_plans=[parent])
    row = issue_plan_board(parent, facts).rows[1]
    assert (row.state, row.since) == ("ready", an_hour_ago)


def test_a_cycle_of_after_lines_refuses_the_board() -> None:
    parent = issue_plan(sub_issue(51, 53), sub_issue(52, 51), sub_issue(53, 52))
    with pytest.raises(YesMergeError, match=r"#50 The parent has a dependency cycle: #51 -> #53 -> #52 -> #51"):
        issue_plan_board(parent, board_facts({}, issue_plans=[parent]))


def test_the_board_shows_a_sub_issues_pr_in_its_parents_plan_and_not_on_no_plan() -> None:
    active = issue_plan(sub_issue(51), sub_issue(52, 51))
    finished = issue_plan(sub_issue(61, closing="closed as completed"), parent=60)
    pulls = (open_pull(8, "backlog/51"), open_pull(9, "fix/typo"))
    branches = {"backlog/51": branch(pull_requests=(pull(8),)), "fix/typo": branch()}
    facts = board_facts(branches, pulls, issue_plans=[active, finished])
    result = board(facts)
    assert [one.plan for one in result.issue_plans] == ["#50 The parent"]
    assert [one.plan for one in board(facts, with_finished=True).issue_plans] == ["#50 The parent", "#60 The parent"]
    assert [(row.task_id, row.pr, row.blocks) for row in result.issue_plans[0].rows] == [
        ("#51", 8, 1),
        ("#52", None, 0),
    ]
    assert [row.task_id for row in result.unplanned] == ["#9"]
    assert [row.task_id for row in result.rows] == ["#51", "#52", "#9"]


STOPPED_AT = datetime(2026, 12, 19, 10, 0).astimezone()


@pytest.mark.parametrize(
    ("line", "said_after", "answered"),
    [
        ("GATE: decision", timedelta(seconds=1), True),
        ("GATE: approval #7", timedelta(seconds=1), True),
        ("GATE: decision", timedelta(), False),
        ("GATE: decision", None, False),
        ("GATE: hold", timedelta(seconds=1), False),
        ("GATE: done", timedelta(seconds=1), False),
    ],
    ids=["a-decision", "an-approval", "said-at-the-stop", "no-answer", "a-hold", "no-stop-for-the-human"],
)
def test_an_answer_said_after_a_decision_or_an_approval_stop_answers_it(
    line: str, said_after: timedelta | None, answered: bool
) -> None:
    turn_end = TurnEndLine(line=line, text=f"The brief.\n{line}", at=STOPPED_AT, last_response=True)
    said_at = None if said_after is None else STOPPED_AT + said_after
    assert answers_the_stop(turn_end, said_at) is answered
