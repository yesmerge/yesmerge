"""The board: the facts its rules read, one model for the whole project, and what the rules derive
from them. The board's states of each sub-issue of a parent issue and each open PR on no plan, each
plan's blocks and critical path, the inbox lists, and the items that ask the human."""

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime

from yesmerge.models import FrozenModel
from yesmerge.models.answers import HumanAnswer
from yesmerge.models.approvals import Approval
from yesmerge.models.challenges import Signal
from yesmerge.models.deliveries import DeliveryFacts
from yesmerge.models.gate import GateResult
from yesmerge.models.github import NO_SUB_ISSUES, BranchPullRequest, ListedIssue, OpenPullRequest, SubIssueCount
from yesmerge.models.launch_notes import LaunchNote
from yesmerge.models.tier_changes import Tier, TierState
from yesmerge.models.work import WorkItem

BoardState = Literal[
    "done",
    "merged",
    "abandoned",
    "held",
    "ordered",
    "waiting for the human",
    "in review",
    "blocked",
    "waiting",
    "orphaned",
    "working",
    "ready",
    "cannot start",
]
#: The states of a task that no delivery holds open after its merge. The issue of a task that cannot start
#: is still open.
FINISHED_STATES: frozenset[BoardState] = frozenset({"done", "cannot start"})
#: What a merged task waits for before it is done.
DeliveryWait = Literal["delivering", "your step", "your decision", "delivery failed", "checking"]
#: The kind of an item that asks the human.
ItemKind = Literal["waiting", "untiered", "stalled", "decision", "answered"]
AskWords = Literal[
    "Approve the spec",
    "Approve the implementation",
    "Decide a demoted PR",
    "Decide",
    "Look — nobody is driving it",
    "Look — you answered it in another session",
]


#: What the live process of a background session does: it rests outside a turn with no job, or it
#: works, in a turn or on a job.
WorkerActivity = Literal["resting", "working"]


class Holder(FrozenModel):
    """The session of the branch's open lease."""

    #: A background session whose process lives, that is in a turn, that has no wedge verdict, and
    #: whose newest model response carries no turn-end line.
    runs_as_worker: bool
    #: An interactive session whose process lives.
    interactive: bool
    #: The session is in a turn.
    in_turn: bool = False
    #: The wedge verdict of a background session in a turn, or None.
    wedge: str | None = None

    @property
    def keeps_the_branch(self) -> bool:
        """Whether the holder runs as a worker, or is an interactive session that lives."""
        return self.runs_as_worker or self.interactive

    @property
    def drives(self) -> bool:
        """Whether the holder works on the branch now: it runs as a worker, or it is an interactive
        session in a turn."""
        return self.runs_as_worker or (self.interactive and self.in_turn)


class LastTurn(FrozenModel):
    """The turn that ended with the standing turn-end line, by `standing_turn_end_line`, of the session
    of the work item's newest lease that has a session. The transcript reader skips a turn that the Stop
    hook refused."""

    turn_end_line: str
    at: AwareDatetime
    #: The whole model response of the turn, which a decision item shows.
    text: str
    #: No model response of the session came after the turn-end line, or after the newest `GATE: reply`
    #: that keeps the line standing. So the session has not answered in another turn since, whatever
    #: background command it left running.
    last_response: bool


class ProductionCheckIssue(FrozenModel):
    """The open production-check issue of a merged PR."""

    number: int
    #: The time of the issue's not-before line, or None without a readable line.
    not_before: AwareDatetime | None
    #: The supervisor step filed the issue, which it also does while a command still waits for the human.
    by_supervisor: bool


class MergedTaskFacts(FrozenModel):
    """What the board reads of a branch whose PR merged and whose delivery is still open."""

    row: DeliveryFacts
    #: The `yesmerge deliver` process that the delivery names its owner still runs.
    owner_lives: bool
    #: The title of the merged PR, or the branch's name for a PR that is gone from GitHub.
    pr_title: str
    #: The commands of the section "After the merge" of the PR body.
    commands: tuple[str, ...]
    #: The line above each command of `commands`, by `lines_above_the_commands`.
    lines_above: tuple[str, ...]
    #: The open production-check issue of the PR, or None when no issue names the PR.
    production_check: ProductionCheckIssue | None


class BranchFacts(FrozenModel):
    """What the board reads of one branch: a sub-issue's branch, the head branch of an open PR, a
    branch whose worker asked a decision before it opened a PR, the branch of an open delivery after
    the merge, or the branch of another open work item."""

    branch: str
    #: Every PR whose head is the branch, as GitHub lists them. Read for the branch of a sub-issue only.
    pull_requests: tuple[BranchPullRequest, ...] = ()
    #: A worktree of the branch exists in the project's checkout.
    worktree: bool = False
    #: The branch exists on GitHub.
    pushed: bool = False
    #: The newest work item of the branch.
    work_item: WorkItem | None = None
    #: The tier of the work item. None for a branch without a work item or a tier.
    tier: TierState | None = None
    #: The signal of the challenger's answer that made the newest tier move. None when no stored
    #: answer made that move.
    tier_signal: Signal | None = None
    #: The first line of the open PR's body.
    intake_line: str = ""
    #: The approval rows of the work item, the oldest words first.
    approvals: tuple[Approval, ...] = ()
    #: The gate at the head of the branch's open PR, read with cached GitHub facts and an unsettled
    #: mergeability passing. None without an open PR.
    gate: GateResult | None = None
    #: A clean review covers the open PR's head. A review read that failed gives False.
    clean_review: bool = False
    holder: Holder | None = None
    #: The session of the branch's newest lease gave that lease back with `yesmerge lease end`, would
    #: still keep the branch by `Holder.keeps_the_branch`, and has not asked for the yes on the open PR.
    #: A session holds one lease, so a session that builds two PRs gives back the lease of one of them.
    works_without_lease: bool = False
    #: When the open lease began. None without an open lease.
    held_since: AwareDatetime | None = None
    #: The session of the newest lease whose session has a transcript.
    session: str | None = None
    #: What the live background process of `session` does. None when `session` has none, which also
    #: holds after the branch's lease ended, since a worker's process outlives its lease.
    worker_activity: WorkerActivity | None = None
    #: What a stop of the live background process of `session_to_open` interrupts when the human opens
    #: that session, by `activity_at_open`.
    open_activity: WorkerActivity | None = None
    #: When `session` last acted: the last record of its transcript, or its last job progress when
    #: that came later.
    acted_at: AwareDatetime | None = None
    last_turn: LastTurn | None = None
    #: The newest answer that `yesmerge answer` recorded on the branch's backlog issue or on the PR of
    #: its work item, when the human said it after `last_turn`, after the work item started, and after
    #: the start of each lease of the work item that a session took. No worker has read such an answer,
    #: so the worker's last ask is stale. None otherwise.
    newer_answer: HumanAnswer | None = None
    #: The relaunches of the work item since local midnight.
    relaunches_today: int = 0
    launch_note: LaunchNote | None = None
    #: The open delivery of the branch after its merge. None without one, and when the caller did not ask
    #: for the plans of parent issues.
    delivery: MergedTaskFacts | None = None

    @property
    def last_turn_end_line(self) -> str | None:
        return None if self.last_turn is None else self.last_turn.turn_end_line

    @property
    def session_to_open(self) -> str | None:
        """The session that the dashboard opens for the branch: the session of `newer_answer`, where
        the human answered the worker's ask, or else `session`."""
        return self.session if self.newer_answer is None else self.newer_answer.said_in_session

    @property
    def kept(self) -> bool:
        """Whether a holder keeps the branch."""
        return self.holder is not None and self.holder.keeps_the_branch

    @property
    def driven(self) -> bool:
        """Whether a holder drives the branch."""
        return self.holder is not None and self.holder.drives


class IssuePlanFacts(FrozenModel):
    """A parent issue and its sub-issues, the plan that the parent groups."""

    parent: int
    #: `#<parent> <title>`, or `#<parent>` when the list of the open items lacks the parent.
    name: str
    #: Every sub-issue of the parent, open or closed, in GitHub's order.
    sub_issues: tuple[ListedIssue, ...]


class BoardFacts(FrozenModel):
    """Every fact the board reads of one project at one moment."""

    now: AwareDatetime
    open_pull_requests: tuple[OpenPullRequest, ...]
    #: Each open issue that has a sub-issue, and each ancestor of an open backlog issue at every level of
    #: sub-issues, by the parent's number.
    #: Empty unless the caller asked for the plans of parent issues.
    issue_plans: tuple[IssuePlanFacts, ...] = ()
    #: The facts of the `backlog/<n>` branch of each sub-issue of `issue_plans`, of each open PR's head branch, of each other branch whose worker asked a
    #: decision before it opened a PR, and of the branch of each open delivery after the merge, by branch.
    branches: dict[str, BranchFacts]
    #: The facts of the branch of each other open work item, by branch. The board gives these branches
    #: no row.
    other_work_branches: dict[str, BranchFacts] = {}
    #: The project's deliveries.
    deliveries: tuple[DeliveryFacts, ...] = ()


class BoardRow(FrozenModel):
    """One sub-issue of a parent issue, or one open PR, one asking branch or one open delivery after the
    merge on no plan, in its state."""

    branch: str
    #: `#<n>` for a sub-issue n or a PR n on no plan, or `—` for a branch on no plan that has no PR.
    task_id: str
    title: str
    #: The work item's tier of a sub-issue or of a PR on no plan, or human when it has none.
    tier: Tier
    state: BoardState
    #: What a merged row waits for. None on every other row.
    delivery_wait: DeliveryWait | None = None
    pr: int | None
    #: When the row entered its state, or when the wait of a merged row began. None when no fact dates it.
    since: datetime | None
    #: What a waiting row, or a row that `waits_on_sub_issues`, waits for, why a
    #: sub-issue cannot start, or the description line of a merged row. Empty on every other row.
    detail: str = ""
    #: The row is a blocked sub-issue that has sub-issues of its own.
    waits_on_sub_issues: bool = False
    #: The open sub-issues that wait on the sub-issue, over the After lines of open sub-issues. A
    #: closed sub-issue blocks 0.
    blocks: int = 0
    #: The task's own open dependencies, direct ones only, in plan order.
    blocked_by: tuple[str, ...] = ()
    #: The sibling sub-issues that the task's After line names, open or closed, in the order of their
    #: numbers.
    after: tuple[str, ...] = ()
    #: The task checks that fail at the open PR's head.
    failing_checks: tuple[str, ...] = ()
    #: The holder's wedge verdict.
    wedge: str | None = None
    #: The branch's throttled or capped launch note, on a ready, an orphaned or a waiting row.
    launch_note: LaunchNote | None = None


class PlanBoard(FrozenModel):
    """The board of a parent issue's plan."""

    #: `#<parent> <title>` of the parent issue.
    plan: str
    rows: tuple[BoardRow, ...]
    critical_path: tuple[str, ...]
    bottleneck: str
    #: The count of the plan's tasks at every level of sub-issues, and of the closed ones.
    tasks: SubIssueCount = NO_SUB_ISSUES

    @property
    def all_finished(self) -> bool:
        """Whether every row is finished and no open sub-issue, at any level of sub-issues, is left on the
        critical path."""
        return not self.critical_path and all(row.state in FINISHED_STATES for row in self.rows)


class Board(FrozenModel):
    """The plan of each parent issue that has an unfinished sub-issue, a plan whose every sub-issue is
    finished only when the caller asks for the finished plans, and each open PR, each asking branch and
    each open delivery after the merge on no plan."""

    #: The plan of each parent issue of `BoardFacts.issue_plans`.
    issue_plans: tuple[PlanBoard, ...] = ()
    #: Each open PR, each asking branch and each open delivery after the merge that is no sub-issue of
    #: `issue_plans`.
    unplanned: tuple[BoardRow, ...]

    @property
    def rows(self) -> tuple[BoardRow, ...]:
        """Each row of the board: the rows of the plans, then those on no plan."""
        return (*(row for plan in self.issue_plans for row in plan.rows), *self.unplanned)


class InboxRow(FrozenModel):
    pr: int
    branch: str
    title: str
    tier: Tier | None
    head: str
    #: When the wait began: the PR's opening, the yes, or the PR's last change.
    waiting_since: datetime
    #: The newest approval row of a PR that waits for a yes is a hold.
    on_hold: bool = False
    #: The open sub-issues downstream of the PR's sub-issue. 0 for a PR on no plan.
    blocks: int = 0


class Inbox(FrozenModel):
    """What waits for the human, each list ranked by `blocks`, then by age."""

    #: Tier human, and no standing approval.
    waiting_for_human: tuple[InboxRow, ...]
    #: No tier.
    untiered: tuple[InboxRow, ...]
    #: A standing approval at least an hour old, which no session has delivered.
    approved_undelivered: tuple[InboxRow, ...]
    #: Tier auto, untouched for hours while nothing holds every merge.
    stalled_autonomous: tuple[InboxRow, ...]
    #: The deliveries whose probes passed and whose observation nobody wrote, the oldest merge first.
    observations_owed: tuple[DeliveryFacts, ...]


class NeedsYouRow(FrozenModel):
    """One item that asks the human."""

    kind: ItemKind
    ask: AskWords
    branch: str
    #: None for a decision item.
    pr: int | None
    tier: Tier | None
    held: bool
    blocks: int
    waiting_since: datetime
    #: The model response that a decision item shows. Empty on a PR item.
    text: str
