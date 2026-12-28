"""The board's rules: the state of each sub-issue of a parent issue and of each open PR on no plan,
and each plan's blocks, critical path and bottleneck. A plan is a parent issue and its sub-issues. A
row takes the first state whose rule holds. The functions read one `BoardFacts` and write nothing,
so the caller gathers the facts and prints the result."""

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from yesmerge.domain.approvals import is_held
from yesmerge.domain.backlog import DONE_STATES, merged_pull_request_text, not_before_text, parse_body
from yesmerge.domain.display import cut_text
from yesmerge.domain.kinds import backlog_branch, backlog_issue
from yesmerge.domain.markdown import PLAIN_LINE_LENGTH, plain_line
from yesmerge.domain.runner import RELAUNCHES_PER_DAY
from yesmerge.domain.turn_end import (
    DECISION_TURN_END_LINE,
    DONE_TURN_END_LINE,
    HOLD_TURN_END_LINE,
    WAITING_PREFIX,
    TurnEndLine,
    approval_pr,
    waited_job,
    without_turn_end_line,
)
from yesmerge.domain.wedge import in_turn, wedge_verdict
from yesmerge.models import ClaudeSession, ProcessRow, YesMergeError
from yesmerge.models.board import (
    Board,
    BoardFacts,
    BoardRow,
    BoardState,
    BranchFacts,
    DeliveryWait,
    IssuePlanFacts,
    MergedTaskFacts,
    PlanBoard,
)
from yesmerge.models.deliveries import DeliveryStep
from yesmerge.models.gate import ApprovalReason, GateResult
from yesmerge.models.github import BranchPullRequest, IssueSummary, ListedIssue, OpenPullRequest, SubIssueCount
from yesmerge.models.launch_notes import LaunchNote, LaunchNoteKind
from yesmerge.models.tier_changes import Tier

#: The gate's checks about the queue and the human's yes. Every other check of the
#: gate is a task check, about the change itself.
_NOT_TASK_CHECKS = frozenset({"approval", "previous_delivery"})
#: The check that holds every merge: a delivery that blocks the next merge.
_QUEUE_CHECKS = frozenset({"previous_delivery"})
#: The states of a task or an open PR whose worker a pass resumes.
RESUMABLE: frozenset[BoardState] = frozenset({"orphaned", "waiting"})
#: The states that a launch starts from.
_LAUNCHABLE: frozenset[BoardState] = frozenset({"ready", "orphaned"})
#: The states of a task or an open PR that a pass tries, which a throttled or a capped launch note annotates.
TRIED_BY_A_PASS: frozenset[BoardState] = RESUMABLE | _LAUNCHABLE
#: The kinds of launch note that a board row shows.
_SHOWN_NOTES: frozenset[LaunchNoteKind] = frozenset({"throttled", "capped"})
#: The turn-end lines that wait for the human whatever PR is open. `GATE: approval #<n>` waits for the
#: human while PR n wants a yes.
_HUMAN_STOP_LINES = frozenset({DECISION_TURN_END_LINE, HOLD_TURN_END_LINE})
#: The id of the row of a branch on no plan that has no PR.
NO_PULL_REQUEST_ID = "—"
#: The short words of each delivery wait, which a waiting issue and a parent name the merged task with.
_DELIVERY_WAIT_WORDS: dict[DeliveryWait, str] = {
    "delivering": "merged, its delivery runs",
    "your step": "merged, needs your step",
    "your decision": "merged, needs your decision",
    "delivery failed": "merged, its delivery failed",
    "checking": "merged, its production check is left",
}
_EPOCH = datetime.min.replace(tzinfo=UTC)
#: The dependencies of each task of a plan by the task's id, in the plan's order. The dependencies of a
#: task are in the order that the critical path breaks a tie by.
type _Graph = Mapping[str, tuple[str, ...]]
#: The tasks that each task of a plan adds to a critical path, by the task's id: the critical path of
#: the task's own plan for a sub-issue whose plan has an open task, else none for a closed task, and
#: else the task itself. A task with no path counts as closed for the blocks and the dependencies.
type _Paths = Mapping[str, tuple[str, ...]]


@dataclass(frozen=True)
class _Subject:
    """One row's own facts, and what its rules read of the rest of the board."""

    facts: BranchFacts
    pull: BranchPullRequest | None
    #: The work item's tier, or human when it has none.
    tier: Tier
    #: Whether every sibling that a sub-issue's After line names has closed. True for a row on no plan.
    after_line_closed: bool
    #: When the newest closed sibling of a sub-issue's After line closed. None for a sub-issue whose
    #: After line names no closed sibling, and for a row on no plan.
    after_line_closed_at: datetime | None
    #: When the sub-issue opened. None for a row on no plan.
    plan_added_at: datetime | None
    #: The open PRs whose gate's approval check did not pass.
    wanting_a_yes: frozenset[int]
    #: The sub-issue of a parent issue's plan. None for a row on no plan.
    issue: ListedIssue | None = None
    #: What a sub-issue that has sub-issues of its own waits for, by `parent_wait_text`. Empty on every
    #: other row.
    parent_wait: str = ""

    @property
    def merged_task(self) -> MergedTaskFacts | None:
        """The open delivery of the row's PR after its merge. A row of a branch with an open delivery
        shows the delivery's PR, and takes the PR's number from the delivery when GitHub lists no
        record of the PR."""
        return self.facts.delivery

    @property
    def pr(self) -> int | None:
        """The number of the row's PR. None for a branch without a PR."""
        if self.pull is not None:
            return self.pull.number
        return None if self.merged_task is None else self.merged_task.row.pr_number

    @property
    def pr_title(self) -> str:
        """The title of the row's PR, or the branch's name for a branch without a PR."""
        if self.pull is not None:
            return self.pull.title
        return self.facts.branch if self.merged_task is None else self.merged_task.pr_title


def board(facts: BoardFacts, *, with_finished: bool = False) -> Board:
    """Each parent issue's plan that has an unfinished sub-issue, and each row on no plan.
    `with_finished` keeps the plans whose every sub-issue is finished too. The PR of a sub-issue shows in
    its parent's plan alone."""
    every_issue_plan = (issue_plan_board(plan, facts) for plan in facts.issue_plans)
    issue_plans = tuple(one for one in every_issue_plan if with_finished or not one.all_finished)
    shown = {row.branch for plan in issue_plans for row in plan.rows}
    return Board(
        issue_plans=issue_plans,
        unplanned=tuple(row for row in unplanned_rows(facts) if row.branch not in shown),
    )


def issue_plan_board(plan: IssuePlanFacts, facts: BoardFacts) -> PlanBoard:
    """The rows, critical path, bottleneck and count of tasks of a parent issue's plan. Each sub-issue
    `#<n>` is a task on the branch `backlog/<n>`, and waits for the sibling sub-issues that its After line
    names. A sub-issue with a plan of its own stands in the critical path for the critical path of that
    plan. A sub-issue has closed when the issue closed, also as not planned, since the runner starts an
    issue once no item of its After line is open. An open sub-issue whose branch's PR merged has not
    closed, because the runner still waits for the issue. A cycle of After lines refuses the board."""
    issues = {f"#{issue.number}": issue for issue in plan.sub_issues}
    graph = {task_id: _sibling_ids(issue, issues) for task_id, issue in issues.items()}
    names = {task_id: backlog_branch(issue.number) for task_id, issue in issues.items()}
    branches = {task_id: facts.branches[name] for task_id, name in names.items()}
    pulls = {task_id: _shown_pull_request(branches[task_id]) for task_id in issues}
    closed_at = {task_id: issue.closed_at for task_id, issue in issues.items()}
    plans = {one.parent: one for one in facts.issue_plans}
    paths = {
        task_id: _nested_path(issue, plans, facts) or (() if closed_at[task_id] else (task_id,))
        for task_id, issue in issues.items()
    }
    wanting = wanting_a_yes(facts)
    rows = [
        _row(
            _Subject(
                facts=branches[task_id],
                pull=pulls[task_id],
                tier=_work_item_tier(branches[task_id]),
                after_line_closed=not any(paths[other] for other in graph[task_id]),
                after_line_closed_at=_last_close_of(graph[task_id], closed_at),
                plan_added_at=issue.created_at,
                wanting_a_yes=wanting,
                issue=issue,
                parent_wait=parent_wait_text(issue, facts) if issue.sub_issues.total > 0 else "",
            ),
            task_id,
            issue.title,
        )
        for task_id, issue in issues.items()
    ]
    board = _plan_board_of_graph(plan.name, graph, rows, paths)
    return board.model_copy(update={"tasks": _nested_sub_issue_count(plan, plans)})


def _nested_path(issue: ListedIssue, plans: Mapping[int, IssuePlanFacts], facts: BoardFacts) -> tuple[str, ...]:
    """The critical path of the sub-issue's own plan when the sub-issue has sub-issues that the board
    shows as a plan, or empty."""
    return issue_plan_board(plans[issue.number], facts).critical_path if issue.number in plans else ()


def _nested_sub_issue_count(plan: IssuePlanFacts, plans: Mapping[int, IssuePlanFacts]) -> SubIssueCount:
    """The count of the tasks of the parent's plan at every level of sub-issues, and of the closed ones.
    `plans` holds each plan of the board by its parent's number. A sub-issue with a plan of its own counts
    the tasks of that plan. A sub-issue with sub-issues and no plan counts its sub-issues as GitHub counts
    them. Every other sub-issue counts as one task."""
    counts = [_task_count(issue, plans) for issue in plan.sub_issues]
    return SubIssueCount(total=sum(count.total for count in counts), closed=sum(count.closed for count in counts))


def _task_count(issue: ListedIssue, plans: Mapping[int, IssuePlanFacts]) -> SubIssueCount:
    if issue.number in plans:
        return _nested_sub_issue_count(plans[issue.number], plans)
    if issue.sub_issues.total > 0:
        return issue.sub_issues
    return SubIssueCount(total=1, closed=int(issue.closing is not None))


def _sibling_ids(issue: ListedIssue, siblings: Mapping[str, ListedIssue]) -> tuple[str, ...]:
    """The ids of the sibling sub-issues that the issue's After line names, in the order of their numbers."""
    return tuple(f"#{number}" for number in sorted(parse_body(issue.body).after) if f"#{number}" in siblings)


def _plan_board_of_graph(name: str, graph: _Graph, rows: Sequence[BoardRow], paths: _Paths) -> PlanBoard:  # noqa: PLR0913
    """The board of the plan `name`, with `rows` one row per task of `graph` in the plan's order: each
    row's blocks, open dependencies and every dependency, the critical path and the bottleneck. A dependency cycle
    refuses the board."""
    order = _dependency_order(name, graph)
    closed = {task_id: not path for task_id, path in paths.items()}
    blocks = _blocks(order, graph, closed)
    counted = [
        row.model_copy(
            update={
                "blocks": blocks[row.task_id],
                "blocked_by": tuple(other for other in graph if other in graph[row.task_id] and not closed[other]),
                "after": graph[row.task_id],
            }
        )
        for row in rows
    ]
    return PlanBoard(
        plan=name,
        rows=tuple(counted),
        critical_path=_critical_path(graph, order, paths),
        bottleneck=_bottleneck(counted, closed),
    )


def unplanned_rows(facts: BoardFacts) -> tuple[BoardRow, ...]:
    """A row for each open PR, then a row for each other branch that has an open delivery after the merge,
    or whose worker `asks_before_a_pull_request`. The row of an open PR whose branch has an open delivery
    shows the delivery in its place, as `_shown_pull_request` does. Such a row has no dependencies, and
    without a tier it stands in as tier human."""
    wanting = wanting_a_yes(facts)

    def row(branch: BranchFacts, pull: OpenPullRequest | None) -> BoardRow:
        subject = _Subject(
            facts=branch,
            pull=None if pull is None or branch.delivery is not None else _branch_pull_request(pull),
            tier=_work_item_tier(branch),
            after_line_closed=True,
            after_line_closed_at=None,
            plan_added_at=None,
            wanting_a_yes=wanting,
        )
        return _row(subject, NO_PULL_REQUEST_ID if subject.pr is None else f"#{subject.pr}", subject.pr_title)

    pulls = facts.open_pull_requests
    shown = {pull.head_branch for pull in pulls}
    without_an_open_pull = [
        branch
        for name, branch in facts.branches.items()
        if name not in shown and _shows_without_an_open_pull_request(branch)
    ]
    return (
        *(row(facts.branches[pull.head_branch], pull) for pull in pulls),
        *(row(branch, None) for branch in without_an_open_pull),
    )


def _shows_without_an_open_pull_request(branch: BranchFacts) -> bool:
    return branch.delivery is not None or asks_before_a_pull_request(branch)


def _work_item_tier(branch: BranchFacts) -> Tier:
    """The tier of the branch's work item, or human when it has none."""
    return "human" if branch.tier is None else branch.tier.tier


def asks_before_a_pull_request(facts: BranchFacts) -> bool:
    """Whether the branch's worker asked the human a decision before it opened a PR: the branch's work
    item is open and holds no PR, and its last turn ended at `GATE: decision`."""
    item = facts.work_item
    open_without_a_pull_request = item is not None and item.closed_at is None and item.pr_number is None
    return open_without_a_pull_request and facts.last_turn_end_line == DECISION_TURN_END_LINE


def asks_a_decision(facts: BranchFacts) -> bool:
    """Whether the branch's last turn ended at `GATE: decision`. With an open delivery after the merge, the
    turn must have ended after the merge, because the merge settled each earlier question."""
    turn, task = facts.last_turn, facts.delivery
    if turn is None or turn.turn_end_line != DECISION_TURN_END_LINE:
        return False
    return task is None or task.row.merged_at is None or turn.at > task.row.merged_at


def delivery_wait(facts: BranchFacts, task: MergedTaskFacts) -> DeliveryWait:
    """What the merged task `task` of the branch waits for: the first wait whose rule holds. A
    production-check issue of the supervisor step does not show that the commands ran."""
    unverified = task.row.stage < DeliveryStep.VERIFIED
    works = still_works(facts)
    if unverified and task.owner_lives:
        return "delivering"
    if asks_a_decision(facts) and not works:
        return "your decision"
    if unverified:
        return "delivery failed"
    check = task.production_check
    if not task.commands or (check is not None and not check.by_supervisor):
        return "checking"
    return "delivering" if works else "your step"


def delivery_wait_words(wait: DeliveryWait) -> str:
    """The words that tell a reader of another row what the merged task waits for."""
    return _DELIVERY_WAIT_WORDS[wait]


def waited_items_text(numbers: Sequence[int], facts: BoardFacts) -> str:
    """The issues and PRs that a row waits for, such as `#41, #42`. A merged task among them names its
    delivery wait, and a semicolon then ends each item, as in `#41: merged, needs your step; #42`."""
    merged = _merged_tasks_by_issue(facts)
    return ("; " if merged.keys() & set(numbers) else ", ").join(merged.get(one, f"#{one}") for one in numbers)


def parent_wait_text(parent: IssueSummary, facts: BoardFacts) -> str:
    """What the issue `parent` waits for: its closed sub-issues of all, then each sub-issue with a delivery
    wait, such as `9 of 10 sub-issues done · #41: merged, needs your step`."""
    merged = _merged_tasks_by_issue(facts)
    sub_issues = next((plan.sub_issues for plan in facts.issue_plans if plan.parent == parent.number), ())
    waits = (merged[issue.number] for issue in sub_issues if issue.number in merged)
    return " · ".join((f"{parent.sub_issues.closed_of_total} sub-issues done", *waits))


def _merged_tasks_by_issue(facts: BoardFacts) -> dict[int, str]:
    """Each issue whose PR merged and whose delivery is open, with its delivery wait, such as `#41: merged,
    needs your step`, by the issue's number."""
    return {
        number: f"#{number}: {delivery_wait_words(delivery_wait(branch, branch.delivery))}"
        for name, branch in facts.branches.items()
        if branch.delivery is not None and (number := backlog_issue(name)) is not None
    }


def is_human_stop(line: str | None, wanting: Set[int]) -> bool:
    """Whether the last turn-end line waits for the human: `GATE: decision`, `GATE: hold`, or
    `GATE: approval #<n>` while PR n is among the open PRs `wanting` a yes."""
    return line in _HUMAN_STOP_LINES or (line is not None and approval_pr(line) in wanting)


def answers_the_stop(turn_end: TurnEndLine, said_at: datetime | None) -> bool:
    """Whether an answer of `yesmerge answer` that the human said at `said_at` answers the stop
    `turn_end`: a stop `GATE: decision` or `GATE: approval #<pr>` that the session wrote before
    `said_at`. An answer to an earlier stop answers no later stop. No answer answers `GATE: hold`,
    which stays until the human lifts the hold."""
    asks_an_answer = turn_end.line == DECISION_TURN_END_LINE or approval_pr(turn_end.line) is not None
    return asks_an_answer and said_at is not None and said_at > turn_end.at


def wanting_a_yes(facts: BoardFacts) -> frozenset[int]:
    """The open PRs whose gate's approval check did not pass: those that want a yes, the held ones,
    and those without a tier."""
    return frozenset(
        pull.number
        for pull in facts.open_pull_requests
        if approval_reason(facts.branches[pull.head_branch].gate) != "ok"
    )


def runs_as_a_worker(  # noqa: PLR0913
    session: ClaudeSession,
    last_progress_at: datetime | None,
    processes: Sequence[ProcessRow],
    now: datetime,
    *,
    project_markers: Sequence[str],
) -> bool:
    """Whether the board counts the session as a running worker: a background session whose process
    is in the process table, in a turn, with no wedge verdict under the project's job markers. A
    worker idle at a gate and a wedged worker hold their leases and do not run."""
    return (
        session.kind == "background"
        and any(row.pid == session.pid for row in processes)
        and in_turn(session)
        and wedge_verdict(session, last_progress_at, processes, now, project_markers=project_markers) is None
    )


def launch_note_text(note: LaunchNote, now: datetime) -> str:
    """The note's kind, its age in minutes and its reason, as a waiting row shows them."""
    return f"{note.kind} {(now - note.since) // timedelta(minutes=1)} min: {note.reason}"


def holds_every_merge(gate: GateResult | None) -> bool:
    """Whether a delivery that blocks the next merge holds the PR's merge."""
    return gate is not None and any(check.name in _QUEUE_CHECKS and not check.passed for check in gate.checks)


def _row(subject: _Subject, task_id: str, title: str) -> BoardRow:
    state = _state(subject)
    facts, holder, note = subject.facts, subject.facts.holder, subject.facts.launch_note
    task = subject.merged_task
    if task is None:
        wait, since, detail = None, _since(state, subject), _detail(state, subject)
    else:
        wait = delivery_wait(facts, task)
        since, detail = _wait_began(wait, facts, task), _wait_text(wait, facts, task)
    return BoardRow(
        branch=facts.branch,
        task_id=task_id,
        title=title,
        tier=subject.tier,
        state=state,
        delivery_wait=wait,
        pr=subject.pr,
        since=since,
        detail=detail,
        waits_on_sub_issues=state == "blocked" and _parent_count(subject.issue) is not None,
        failing_checks=() if task is not None else _failing_checks(facts.gate),
        wedge=None if holder is None else holder.wedge,
        launch_note=note if state in TRIED_BY_A_PASS and note is not None and note.kind in _SHOWN_NOTES else None,
    )


def _state(subject: _Subject) -> BoardState:
    return _settled_state(subject) or _open_pull_request_state(subject) or _started_state(subject)


def _settled_state(subject: _Subject) -> BoardState | None:
    """The states that no worker changes. A task whose PR merged is merged while its delivery is open. An
    open sub-issue whose own work ended, such as by the merge of its spec PR, is blocked while it has a
    sub-issue of its own. Every other open sub-issue whose PR merged cannot start, because the runner
    starts no worker on the branch of a merged PR. A closed sub-issue is done when its PR merged or the
    issue closed as completed, and abandoned otherwise. A PR is held by its
    own hold, or by a hold of an issue above it that the gate's last run of the PR found."""
    facts, pull = subject.facts, subject.pull
    if subject.merged_task is not None:
        return "merged"
    if _work_ended(subject) and _is_open_parent(subject.issue):
        return "blocked"
    issue = subject.issue
    merged = pull is not None and pull.merged_at is not None
    if merged and issue is not None and issue.closing is None:
        return "cannot start"
    if merged or (facts.work_item is not None and facts.work_item.outcome == "completed"):
        return "done"
    if issue is not None and issue.closing is not None:
        return "done" if issue.closing in DONE_STATES else "abandoned"
    if pull is not None and pull.closed_at is not None:
        return "abandoned"
    held = is_held(facts.approvals) or approval_reason(facts.gate) == "held"
    return "held" if held else None


def _work_ended(subject: _Subject) -> bool:
    """Whether the branch's work item completed, or its PR merged or closed without a merge."""
    item, pull = subject.facts.work_item, subject.pull
    return (item is not None and item.outcome == "completed") or (pull is not None and pull.closed_at is not None)


def _is_open_parent(issue: ListedIssue | None) -> bool:
    return issue is not None and issue.closing is None and _parent_count(issue) is not None


def _open_pull_request_state(subject: _Subject) -> BoardState | None:
    """The states of an open PR that is not a draft. A PR that wants only the human's yes waits for
    the human once its session no longer works on it."""
    facts, pull = subject.facts, subject.pull
    if pull is None or pull.draft:
        return None
    deliverable = _is_ready(facts) and approval_reason(facts.gate) == "ok"
    line = facts.last_turn_end_line
    if wants_only_the_yes(facts):
        return "waiting for the human"
    if facts.kept:
        return "in review"
    if deliverable and line == DONE_TURN_END_LINE and facts.tier is not None and facts.tier.tier == "auto":
        return "ordered" if holds_every_merge(facts.gate) else "orphaned"
    if is_human_stop(line, subject.wanting_a_yes):
        return "in review"
    return "waiting" if line is not None and line.startswith(WAITING_PREFIX) else "orphaned"


def wants_only_the_yes(facts: BranchFacts) -> bool:
    """Whether the branch's open PR is ready and wants only the human's yes, while its session no longer
    works on it."""
    return _is_ready(facts) and approval_reason(facts.gate) == "want-of-yes" and not still_works(facts)


def _is_ready(facts: BranchFacts) -> bool:
    """Whether a clean review covers the branch's open PR and no task check of its gate fails."""
    return facts.clean_review and facts.gate is not None and not _failing_checks(facts.gate)


def still_works(facts: BranchFacts) -> bool:
    """Whether the branch's session still works: a holder drives the branch, or a live holder keeps
    the branch after a turn that ended at `GATE: waiting`. A job of such a session still runs."""
    line = facts.last_turn_end_line
    return facts.driven or (facts.kept and line is not None and line.startswith(WAITING_PREFIX))


def _started_state(subject: _Subject) -> BoardState:
    """The states of a branch with no open PR, or with a draft. A sub-issue without a PR that has a
    sub-issue of its own, open or closed, is blocked, since the runner starts no issue that has a
    sub-issue."""
    facts = subject.facts
    if subject.pull is None and _parent_count(subject.issue) is not None:
        return "blocked"
    if facts.worktree or facts.pushed or subject.pull is not None:
        return "working" if facts.kept or facts.last_turn_end_line in _HUMAN_STOP_LINES else "orphaned"
    return "ready" if subject.after_line_closed else "blocked"


def _since(state: BoardState, subject: _Subject) -> datetime | None:
    """When the row entered its state: the time of the fact that put the row there. A sub-issue that no
    session started entered its state when it opened, or when the last sibling it waits for closed if
    that came later. A blocked sub-issue whose PR merged or closed entered its state when the PR closed.
    A closed sub-issue entered its state when the issue closed. A row held by its own hold entered its
    state when the human said hold. The board reads no time for a hold of an issue above the PR, so a
    row that only such a hold holds has no time."""
    facts, pull, issue = subject.facts, subject.pull, subject.issue
    match state:
        case "done" | "abandoned" if issue is not None and issue.closed_at is not None:
            return issue.closed_at
        case "done" if facts.work_item is not None:
            return facts.work_item.closed_at
        case "cannot start" if pull is not None:
            return pull.merged_at
        case "abandoned" if pull is not None:
            return pull.closed_at
        case "held":
            return facts.approvals[-1].said_at if is_held(facts.approvals) else None
        case "ready":
            return newest(subject.plan_added_at, subject.after_line_closed_at)
        case "blocked":
            return subject.plan_added_at if pull is None else pull.closed_at
        case _:
            return _since_of_started_work(state, facts, None if pull is None else pull.created_at)


def _since_of_started_work(state: BoardState, facts: BranchFacts, opened: datetime | None) -> datetime | None:
    """When a row with a session or an open PR entered its state. A holder that drives the branch put
    a working or an in-review row there when its lease began. Without such a holder, that row began
    when its session ended the turn of its last turn-end line, or when its lease began if that came
    later. An orphaned row began when its session last acted. Every other row began when its
    session ended the turn of its last turn-end line. No row but a working one began before its PR
    opened."""
    turn_ended = None if facts.last_turn is None else facts.last_turn.at
    began = facts.held_since if facts.driven else newest(facts.held_since, turn_ended)
    match state:
        case "working":
            return began
        case "in review":
            return newest(opened, began)
        case "orphaned":
            return newest(opened, facts.acted_at)
        case _:
            return newest(opened, turn_ended)


def _wait_began(wait: DeliveryWait, facts: BranchFacts, task: MergedTaskFacts) -> datetime | None:
    """When the delivery wait of a merged row began, and never before the merge: the end of the last turn
    for a wait for the human, and the pass of the probes for a production check. The table `deliveries`
    stores no moment for a failed step, so every other wait began at the merge."""
    row = task.row
    match wait:
        case "your decision" | "your step":
            return newest(row.merged_at, None if facts.last_turn is None else facts.last_turn.at)
        case "checking":
            return newest(row.merged_at, None if row.verification is None else row.verification.measured_at)
        case "delivering" | "delivery failed":
            return row.merged_at


def _wait_text(wait: DeliveryWait, facts: BranchFacts, task: MergedTaskFacts) -> str:
    """The description line of a merged row."""
    merged = f"#{task.row.pr_number} is merged"
    match wait:
        case "delivering" if task.row.stage < DeliveryStep.VERIFIED:
            return f"{merged}, the deploy and its checks are running"
        case "delivering":
            return f'{merged}, its session runs the commands of "After the merge"'
        case "your step":
            count = len(task.commands)
            return f"{merged}, run {count} command{'' if count == 1 else 's'} to finish: {_first_step(task)}"
        case "your decision" if facts.newer_answer is not None:
            return f"{merged}, you answered it in another session"
        case "your decision":
            return f"{merged}, the worker asks: {_question(facts)}"
        case "delivery failed":
            works = ", and its session works on it" if still_works(facts) else ""
            return f"{merged}, but its delivery stopped at step {int(task.row.stage)}{works}"
        case "checking":
            return f"#{task.row.pr_number} is live, {_check_left(task)}"


def _check_left(task: MergedTaskFacts) -> str:
    """The production check that the merged task still needs, with its issue and the time before which the
    runner does not start the issue's worker."""
    check = task.production_check
    if check is None:
        return "only the production check is left"
    if check.not_before is None:
        return f"only the production check #{check.number} is left"
    return f"only the production check #{check.number} is left, not before {not_before_text(check.not_before)}"


def _first_step(task: MergedTaskFacts) -> str:
    """What the first command of the merged task does, in the words of the line above the command, or the
    start of the command when no line stands above it. The first word loses its capital letter inside the
    sentence, unless the word holds another one, such as `GitHub`."""
    line = plain_line(task.lines_above[0]).removesuffix(":")
    if not line:
        return cut_text(task.commands[0].splitlines()[0], PLAIN_LINE_LENGTH)
    word, space, rest = line.partition(" ")
    return f"{word.lower() if word[1:].islower() else word}{space}{rest}"


def _question(facts: BranchFacts) -> str:
    """The start of the decision that the last turn asks, without the turn-end line."""
    if facts.last_turn is None:
        raise AssertionError(f"{facts.branch} waits for a decision without a last turn")
    return plain_line(without_turn_end_line(facts.last_turn.text))


def _last_close_of(task_ids: Sequence[str], closed_at: Mapping[str, datetime | None]) -> datetime | None:
    """When the last of the tasks that closed did so. `closed_at` holds when each task closed."""
    return newest(*(closed_at[task_id] for task_id in task_ids))


def _parent_count(issue: ListedIssue | None) -> SubIssueCount | None:
    """GitHub's count of the sub-issues of an issue that has a sub-issue, open or closed, or None."""
    return issue.sub_issues if issue is not None and issue.sub_issues.total > 0 else None


def _detail(state: BoardState, subject: _Subject) -> str:
    facts = subject.facts
    if state == "waiting" and facts.last_turn is not None:
        what = waited_job(facts.last_turn.turn_end_line)
        return f"its worker waits for {what}, resumed {facts.relaunches_today} of {RELAUNCHES_PER_DAY} times today"
    if state == "blocked":
        return subject.parent_wait
    if state == "cannot start" and subject.issue is not None and subject.pull is not None:
        return merged_pull_request_text(subject.issue.number, subject.pull.number)
    return ""


def newest(*moments: datetime | None) -> datetime | None:
    """The latest of the moments that are known, or None when none is."""
    return max((moment for moment in moments if moment is not None), default=None)


def _failing_checks(gate: GateResult | None) -> tuple[str, ...]:
    """The task checks that fail. A PR without a tier fails `tier_history`, the only check it runs."""
    if gate is None:
        return ()
    return tuple(check.name for check in gate.checks if not check.passed and check.name not in _NOT_TASK_CHECKS)


def approval_reason(gate: GateResult | None) -> ApprovalReason:
    """Why the approval check passed or failed, or empty when it did not run or its read failed."""
    approval = None if gate is None else next((check for check in gate.checks if check.name == "approval"), None)
    return "" if approval is None else approval.reason


def _shown_pull_request(facts: BranchFacts) -> BranchPullRequest | None:
    """The PR that the row of the branch shows: the PR of the open delivery, else the open PR, else the
    newest merged PR, else the newest PR. A worker can open a second PR on the branch after the merge of
    its first PR, and the row then shows the merged task while its delivery is open, by S6 of the design
    `docs/specs/2026-12-20-issue-open-until-delivered-design.md`. With an open delivery whose PR GitHub
    no longer lists, the function gives no PR, and the row takes the PR's number and title from the
    delivery. A merged PR goes before a newer PR that closed without a merge, as for the runner, which
    starts no worker on the branch of a merged PR. GitHub numbers PRs in the order they open, so the
    newest PR has the highest number."""
    if facts.delivery is not None:
        return next((pull for pull in facts.pull_requests if pull.number == facts.delivery.row.pr_number), None)
    return max(
        facts.pull_requests,
        key=lambda pull: (pull.closed_at is None, pull.merged_at is not None, pull.number),
        default=None,
    )


def _branch_pull_request(pull: OpenPullRequest) -> BranchPullRequest:
    return BranchPullRequest(
        number=pull.number,
        title=pull.title,
        draft=pull.draft,
        created_at=pull.created_at,
        closed_at=None,
        merged_at=None,
        author=pull.author,
        author_role=pull.author_role,
    )


def _dependency_order(name: str, graph: _Graph) -> list[str]:
    """The ids of the plan `name`, each after every task it waits on. A dependency cycle refuses the board."""
    order: list[str] = []
    placed: set[str] = set()

    def place(task_id: str, path: tuple[str, ...]) -> None:
        if task_id in placed:
            return
        if task_id in path:
            cycle = " -> ".join((*path[path.index(task_id) :], task_id))
            raise YesMergeError(f"{name} has a dependency cycle: {cycle}")
        for dependency in graph[task_id]:
            place(dependency, (*path, task_id))
        placed.add(task_id)
        order.append(task_id)

    for task_id in graph:
        place(task_id, ())
    return order


def _blocks(order: Sequence[str], graph: _Graph, closed: Mapping[str, bool]) -> dict[str, int]:
    """The number of open tasks that wait on each task. No task waits on a closed task, so a closed task
    blocks none, and the walk stops at it."""
    successors: dict[str, set[str]] = {task_id: set() for task_id in order}
    for task_id in order:
        for dependency in graph[task_id]:
            successors[dependency].add(task_id)
    downstream: dict[str, set[str]] = {}
    for task_id in reversed(order):
        nodes = {node for after in successors[task_id] for node in (after, *downstream[after])}
        downstream[task_id] = set() if closed[task_id] else nodes
    return {task_id: sum(not closed[after] for after in nodes) for task_id, nodes in downstream.items()}


def _critical_path(graph: _Graph, order: Sequence[str], paths: _Paths) -> tuple[str, ...]:
    """The longest chain of open tasks, each task replaced by its path of `paths`. Of two chains of
    equal length the one of the first task in plan order wins, and at a task the first dependency in the
    graph's order."""
    longest: dict[str, tuple[str, ...]] = {}
    for task_id in order:
        if paths[task_id]:
            chains = (longest[dependency] for dependency in graph[task_id] if dependency in longest)
            longest[task_id] = (*max(chains, key=len, default=()), *paths[task_id])
    return max((longest[task_id] for task_id in graph if task_id in longest), key=len, default=())


def _bottleneck(rows: Sequence[BoardRow], closed: Mapping[str, bool]) -> str:
    """The row that waits for the human and blocks the most, or else the open row that blocks the
    most. `closed` holds whether each task has closed, with the tasks of its own plan."""
    waiting = [row for row in rows if row.state == "waiting for the human"]
    if waiting:
        chosen = min(waiting, key=lambda row: (-row.blocks, row.since or _EPOCH))
        return f"bottleneck: {chosen.task_id} is waiting for the human and blocks {chosen.blocks}"
    still_open = [row for row in rows if not closed[row.task_id]]
    if not still_open:
        return "bottleneck: every task has merged or closed"
    chosen = max(still_open, key=lambda row: (row.blocks, row.task_id))
    return (
        f"bottleneck: {chosen.task_id} blocks the most ({chosen.blocks}) "
        "and no task is ready to merge except for the human's yes"
    )
