"""The board that the Tasks tab reads: the rows of each parent issue's plan and of the open PRs on
no plan, the items that ask the human, and the backlog with the status of the work on each issue.
The server computes each project's board from one gathering of the board's facts and keeps it. The
human starts backlog work from the page, so the server reads the backlog's work again at each
render.

`yesmerge.dashboard.tasks.task_rows` joins the three lists into the rows of the Tasks tab, one
`TaskRow` per piece of work. Each `RowView` on no plan becomes one `TaskRow`. Each `RowView` of a plan
becomes one `TaskRow` when `_RowBuilder.shows_board_row` keeps the `RowView`. Every `TaskRow` built from
a `RowView`, on a plan or on no plan, takes its status from the highest-ranked `ShownAsk` of its branch
and from the branch's facts. That `TaskRow` also takes the issue fields of the open `BacklogEntry` of
its `backlog/<n>` branch, when the backlog lists that issue. Each `BacklogEntry` whose branch got no
`TaskRow` from a `RowView` becomes a `TaskRow` of its own, with the status of `BacklogEntry.status`."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cache, partial
from pathlib import Path
from typing import Literal

from yesmerge.cli.backlog_line import backlog_line_of, blocking_named_items, daily_cap_reason
from yesmerge.cli.board_facts import SeenProcesses, board_facts
from yesmerge.cli.gate import GateRun, new_run
from yesmerge.dashboard.statuses import (
    AUTO_START_OFF,
    OUT_OF_LINE,
    RUNNER_OFF,
    YOUR_STEP,
    BacklogStatus,
    Status,
    idle_session_words,
    parent_status,
    up_next,
)
from yesmerge.domain import board as board_rules
from yesmerge.domain import inbox as inbox_rules
from yesmerge.domain.backlog import (
    BacklogBody,
    backlog_wait,
    merged_pull_request_text,
    newest_merged_pull_request,
    parse_body,
)
from yesmerge.domain.display import local_time
from yesmerge.domain.kinds import backlog_branch
from yesmerge.domain.markdown import plain_line
from yesmerge.domain.runner import PASS_INTERVAL
from yesmerge.models import FrozenModel, Project, ProjectSettings, YesMergeError
from yesmerge.models.board import (
    BoardFacts,
    BoardRow,
    BranchFacts,
    Inbox,
    IssuePlanFacts,
    NeedsYouRow,
    PlanBoard,
    WorkerActivity,
)
from yesmerge.models.deliveries import DeliveryStep
from yesmerge.models.github import BacklogIssue, SubIssueCount
from yesmerge.models.launch_notes import LaunchNote, LaunchNoteKind
from yesmerge.models.tier_changes import Tier
from yesmerge.models.work import BranchLease
from yesmerge.origins import git
from yesmerge.project import ProjectConfig
from yesmerge.project.settings import settings_of
from yesmerge.services.github_cache import BACKLOG_ISSUES, OPEN_PULL_REQUESTS, NoSavedCopyError, stored_copy
from yesmerge.store.connection import Connection, DatabaseOperationalError, open_database
from yesmerge.store.launch_notes import launch_notes_of_project
from yesmerge.store.projects import list_projects
from yesmerge.store.tier_changes import tier_changes_of_open_work_items
from yesmerge.store.usage import open_launch_blocks
from yesmerge.store.work import open_leases_of_project, open_work_items, work_items_with_pr_numbers

Color = Literal["amber", "blue", "green", "red", "grey"]
#: The words of the control that opens a branch's session in the Claude desktop app, by what the
#: session's live background process does. The app cannot resume a session while that process
#: lives, so the control stops the process first, and its words say so.
OPEN_SESSION_LABELS: dict[WorkerActivity | None, str] = {
    None: "Open in Claude Code",
    "resting": "Stop the idle worker and open in Claude Code",
    "working": "Interrupt the running worker and open in Claude Code",
}


class Look(FrozenModel):
    """How the page shows the worker of a branch: its words, its colour and its hover title."""

    label: str
    color: Color
    title: str = ""


class RowView(FrozenModel):
    """A board row with the facts of its branch that the Tasks tab shows."""

    row: BoardRow
    #: When the branch's session last acted, or when anyone last changed the open PR on GitHub,
    #: whichever came later.
    last_activity: datetime | None
    worker: Look | None
    #: The folder of the branch's worktree.
    worktree: Path | None
    #: The branch has a work item, whose sessions the worker log reads.
    has_work: bool
    #: The words of the control that opens the branch's session in the Claude desktop app. None for
    #: a branch without a session.
    open_session: str | None
    #: The row waits for the human, as `inbox_rules.waits_for_you` says.
    waits_for_you: bool
    #: The title of the row's PR, and when the PR opened. Empty and None without a PR.
    pr_title: str = ""
    pr_opened_at: datetime | None = None
    #: The words of the open siblings that the row waits for, by `waited_items_text`. Empty without one.
    waits_for: str = ""
    #: `yesmerge complete` closed the delivery of the branch's newest merged PR, which the Done words
    #: name. The row can show a later PR that did not merge.
    checked_in_production: bool = False


class ShownAsk(FrozenModel):
    """An item that asks the human, with its subject: the PR's title, or the first words of a
    decision's text."""

    item: NeedsYouRow
    subject: str


#: The tier of a work item that no tier row names yet.
NoTierYet = Literal["no tier yet"]
NO_TIER_YET: NoTierYet = "no tier yet"
_PASS_MINUTES = PASS_INTERVAL // timedelta(minutes=1)


class BacklogEntry(FrozenModel):
    """An open issue with the label `backlog`, with the work on it."""

    issue: BacklogIssue
    body: BacklogBody
    status: BacklogStatus | None = None
    #: The tier of the issue's open work item, `NO_TIER_YET` while no tier row names it, and None
    #: without an open work item.
    tier: Tier | NoTierYet | None = None
    #: When the issue's open work item started.
    launched_at: datetime | None = None


class IssuePlan(FrozenModel):
    """A parent issue, whose sub-issues and the parent itself the page shows as one plan, with its
    critical path and bottleneck. `name` is `#<number> <title>`, or `#<number>` for a closed parent,
    whose title the list of open items lacks. `rows` holds the row of each sub-issue, open or closed."""

    number: int
    name: str
    critical_path: tuple[str, ...]
    bottleneck: str
    rows: tuple[RowView, ...]
    #: Every sub-issue is finished, by `PlanBoard.all_finished`.
    finished: bool
    #: The count of the plan's tasks at every level of sub-issues and of the closed ones among them.
    sub_issues: SubIssueCount

    @property
    def progress(self) -> str:
        """`k of n done`, from the count of the plan's closed tasks."""
        return f"{self.sub_issues.closed_of_total} done"

    def key(self, repo: str) -> str:
        """The key of the plan's section in Group by Plan and of its band in the Graph view."""
        return f"plan:{repo}:#{self.number}"

    def subtitle(self, repo: str) -> str:
        """The words under the plan's name in Group by Plan and in the Graph view."""
        path = " → ".join(self.critical_path) or "—"
        parts = (f"plan of {repo}", self.progress, f"critical path {path}", self.bottleneck)
        return " · ".join(part for part in parts if part)


class ProjectBoard(FrozenModel):
    """One project's board as the server keeps it. A read that refused the board leaves every list
    empty and names the problem. The server then keeps the earlier board with the problem, as
    `kept_through_refusal` says."""

    project: Project
    facts: BoardFacts
    inbox: Inbox
    unplanned: tuple[RowView, ...]
    #: The worktree of each branch, the primary checkout left out.
    worktrees: dict[str, Path]
    #: Ranked by the rows downstream, then by the wait.
    asks: tuple[ShownAsk, ...]
    #: The oldest issue first.
    backlog: tuple[BacklogEntry, ...]
    #: The plan of each parent issue of `BoardFacts.issue_plans`, in the order of their numbers.
    issue_plans: tuple[IssuePlan, ...] = ()
    #: The backlog issues in the order that runner passes start them.
    backlog_line: tuple[int, ...] = ()
    #: The items that the `after` lines of the backlog name and that hold the issues back: the open items.
    blocking_named_items: frozenset[int] = frozenset()
    #: The open direction issue that holds each backlog issue back, by the held issue's number.
    held_by: dict[int, int] = {}
    #: The merged PR of each open backlog issue that cannot start because of that PR, by issue number.
    merged: dict[int, int] = {}
    #: The project's `yesmerge.toml`, None when a read refused the board.
    config: ProjectConfig | None = None
    problem: str | None = None
    #: When GitHub gave the saved list of open PRs, for a board built from the saved copies alone. None
    #: for a board that read GitHub.
    saved_at: datetime | None = None

    @property
    def rows(self) -> tuple[RowView, ...]:
        return (*(row for plan in self.issue_plans for row in plan.rows), *self.unplanned)

    @property
    def other_worktrees(self) -> dict[str, Path]:
        """The worktree of each branch that no row and no backlog issue names."""
        named = {
            *(view.row.branch for view in self.rows),
            *(backlog_branch(item.issue.number) for item in self.backlog),
        }
        return {branch: path for branch, path in self.worktrees.items() if branch not in named}


def project_board(connection: Connection, project: Project, *, saved_only: bool = False) -> ProjectBoard:
    """The project's board from one gathering of its facts, the plans of parent issues among them, with
    its open issues that carry the label `backlog`. With `saved_only`, the board reads its GitHub facts
    from the saved copies at any age, apart from the live reads that the docstring of `gate` names."""
    try:
        run = new_run(connection, project, cached=True)
        if saved_only:
            run = _of_saved_copies(run)
        facts = board_facts(run, SeenProcesses.read(run.timeout), with_issue_plans=True)
        issues = run.read(BACKLOG_ISSUES, "")
        board = _board(project, facts, issues, git.worktrees(project.primary_checkout, run.timeout))
        line = backlog_line_of(run, issues)
        update = {
            "config": run.config,
            "backlog_line": tuple(issue.number for issue in line.issues),
            "blocking_named_items": blocking_named_items(run, issues),
            "held_by": line.held_by,
            "merged": line.merged,
            "saved_at": _saved_at(run) if saved_only else None,
        }
        return board.model_copy(update=update)
    except (YesMergeError, DatabaseOperationalError) as error:
        empty = BoardFacts(now=datetime.now(UTC), open_pull_requests=(), branches={})
        return _board(project, empty, [], {}).model_copy(update={"problem": str(error)})


def _of_saved_copies(run: GateRun) -> GateRun:
    """The run, reading the saved copies of its cache alone."""
    if run.cache is None:
        raise AssertionError("a run of the board reads GitHub through its cache")
    return replace(run, cache=replace(run.cache, saved_only=True))


def _saved_at(run: GateRun) -> datetime:
    """When GitHub gave the saved list of open PRs that the run read."""
    saved = stored_copy(run.connection, run.project.id, OPEN_PULL_REQUESTS, "")
    if saved is None:
        raise AssertionError("the board read the saved list of open PRs")
    return saved.observed_at


def every_project_board(*, saved_only: bool = False) -> tuple[ProjectBoard, ...]:
    """The board of every registered project, in the order of the repositories' names. Each board waits
    mostly on git and GitHub, so each project's board builds in its own thread, over its own
    connection. With `saved_only`, a project's board reads the saved GitHub copies, as `project_board`
    says, and the board of a project that lacks a copy reads GitHub."""
    with open_database() as connection:
        projects = list_projects(connection)
    if not projects:
        return ()
    with ThreadPoolExecutor(max_workers=len(projects), thread_name_prefix="board") as pool:
        return tuple(pool.map(partial(_one_board, saved_only=saved_only), projects))


def _one_board(project: Project, *, saved_only: bool) -> ProjectBoard:
    with open_database() as connection:
        if saved_only:
            try:
                return project_board(connection, project, saved_only=True)
            except NoSavedCopyError:
                pass
        return project_board(connection, project)


def kept_through_refusal(kept: ProjectBoard | None, new: ProjectBoard) -> ProjectBoard:
    """The board that the server keeps of one project after a new read. A read that succeeded keeps
    `new`. A refused read leaves every list of `new` empty. After a refused read, a `kept` board that
    holds the facts of an earlier read stays, with the problem of `new`. The moment of the kept facts
    shows the age of those facts. A board that a refused read emptied holds no `config`, and gives way
    to `new`."""
    if new.problem is None or kept is None or kept.config is None:
        return new
    return kept.model_copy(update={"problem": new.problem})


def with_page_reads(connection: Connection, board: ProjectBoard, starts: Mapping[int, BacklogStatus]) -> ProjectBoard:
    """The board with the backlog's work as the database holds it now. `starts` holds the status of each
    Start now that the server runs or that failed, by issue number."""
    work = {item.branch: item for item in open_work_items(connection, board.project.id)}
    tiers: dict[str, Tier] = {
        change.branch: change.tier for change in tier_changes_of_open_work_items(connection, board.project.id)
    }
    statuses = _backlog_statuses(connection, board, starts)

    def with_work(item: BacklogEntry) -> BacklogEntry:
        branch = backlog_branch(item.issue.number)
        opened = work.get(branch)
        update = {
            "status": statuses(item),
            "tier": shown_tier(opened is not None, tiers.get(branch)),
            "launched_at": None if opened is None else opened.started_at,
        }
        return item.model_copy(update=update)

    return board.model_copy(update={"backlog": tuple(map(with_work, board.backlog))})


def shown_tier(has_work: bool, tier: Tier | None) -> Tier | NoTierYet | None:
    """The tier that the page shows of a branch: the tier of its work item, `NO_TIER_YET` while its
    work item has no tier row, and None without a work item."""
    if tier is not None:
        return tier
    return NO_TIER_YET if has_work else None


def _board(  # noqa: PLR0913
    project: Project, facts: BoardFacts, issues: Iterable[BacklogIssue], worktrees: Mapping[str, Path]
) -> ProjectBoard:
    whole = board_rules.board(facts, with_finished=True)
    listed = inbox_rules.inbox(facts, whole)
    awaiting = inbox_rules.awaiting_the_human(listed)
    completed = {
        row.pr_number for row in facts.deliveries if row.outcome == "completed" and row.stage == DeliveryStep.VERIFIED
    }

    def view(row: BoardRow) -> RowView:
        branch = facts.branches[row.branch]
        open_pull = next((one for one in facts.open_pull_requests if one.number == row.pr), None)
        pull = open_pull or next((one for one in branch.pull_requests if one.number == row.pr), None)
        return RowView(
            row=row,
            last_activity=board_rules.newest(branch.acted_at, None if open_pull is None else open_pull.updated_at),
            worker=_worker(branch),
            worktree=worktrees.get(row.branch),
            has_work=branch.work_item is not None,
            open_session=open_session_label(branch),
            waits_for_you=inbox_rules.waits_for_you(row, branch, awaiting),
            pr_title="" if pull is None else pull.title,
            pr_opened_at=None if pull is None else pull.created_at,
            waits_for=board_rules.waited_items_text([int(one.removeprefix("#")) for one in row.blocked_by], facts),
            checked_in_production=newest_merged_pull_request(branch.pull_requests) in completed,
        )

    return ProjectBoard(
        project=project,
        facts=facts,
        inbox=listed,
        issue_plans=tuple(
            _issue_plan(parent, one, view) for parent, one in zip(facts.issue_plans, whole.issue_plans, strict=True)
        ),
        unplanned=tuple(map(view, whole.unplanned)),
        worktrees={
            branch: path for branch, path in worktrees.items() if path.resolve() != project.primary_checkout.resolve()
        },
        asks=tuple(_ask(item, facts) for item in inbox_rules.needs_you(facts, whole, listed)),
        backlog=_backlog(issues),
    )


def with_backlog(board: ProjectBoard, issues: Iterable[BacklogIssue]) -> ProjectBoard:
    """The board with the backlog of `issues`, the open issues that carry the label `backlog`."""
    return board.model_copy(update={"backlog": _backlog(issues)})


def _backlog(issues: Iterable[BacklogIssue]) -> tuple[BacklogEntry, ...]:
    return tuple(
        BacklogEntry(issue=issue, body=parse_body(issue.body))
        for issue in sorted(issues, key=lambda issue: (issue.created_at, issue.number))
    )


def open_session_label(branch: BranchFacts) -> str | None:
    """The words of the control that opens the branch's `session_to_open`, which name what the control
    does to a live worker first. None for a branch without a session."""
    return None if branch.session_to_open is None else OPEN_SESSION_LABELS[branch.open_activity]


def _worker(branch: BranchFacts) -> Look | None:
    holder = branch.holder
    if holder is None:
        return None
    if holder.wedge is not None:
        return Look(label="wedged", color="red", title=holder.wedge)
    if holder.runs_as_worker:
        return Look(label="running", color="blue", title="a background session in a turn holds the branch")
    if holder.interactive:
        return Look(label="interactive", color="blue", title="an interactive session holds the branch")
    return Look(label="not running", color="grey", title="the session that holds the branch is not in a turn")


def _issue_plan(parent: IssuePlanFacts, board: PlanBoard, view: Callable[[BoardRow], RowView]) -> IssuePlan:
    return IssuePlan(
        name=board.plan,
        number=parent.parent,
        sub_issues=board.tasks,
        critical_path=board.critical_path,
        bottleneck=board.bottleneck,
        rows=tuple(map(view, board.rows)),
        finished=board.all_finished,
    )


def _ask(item: NeedsYouRow, facts: BoardFacts) -> ShownAsk:
    """The item with its subject. A decision item's subject is the start of its text."""
    pull = next((pull for pull in facts.open_pull_requests if pull.number == item.pr), None)
    return ShownAsk(item=item, subject=plain_line(item.text) if pull is None else pull.title)


def _backlog_statuses(
    connection: Connection, board: ProjectBoard, starts: Mapping[int, BacklogStatus]
) -> Callable[[BacklogEntry], BacklogStatus]:
    """The status of the work on a backlog issue: the merged PR that keeps the issue from a start, the
    PR the work opened, the open lease, a Start now of the server, or the launch note, the first that
    exists. An issue with none of them reads what it waits for, its own wait of `_waiting` first, then
    its wait in the backlog line."""
    project_id = board.project.id
    blocked_by = {view.row.branch: view.row.blocked_by for plan in board.issue_plans for view in plan.rows}
    prs = {item.branch: item.pr_number for item in work_items_with_pr_numbers(connection, project_id)}
    leases = {lease.branch: lease for lease in open_leases_of_project(connection, project_id)}
    notes = {note.branch: note for note in launch_notes_of_project(connection, project_id)}

    @cache
    def queue() -> dict[int, BacklogStatus]:
        return _queue(connection, board)

    def status(item: BacklogEntry) -> BacklogStatus:
        number = item.issue.number
        branch = backlog_branch(number)
        merged = board.merged.get(number)
        if merged is not None:
            detail = merged_pull_request_text(number, merged)
            return BacklogStatus(
                status=Status(label="Blocked", group="waiting", detail=detail), pr=merged, launch_refused=True
            )
        pr = prs.get(branch)
        if pr is not None:
            # This PR merged or closed, or it opened after the board's last read. The next read gives the
            # branch of an open PR a row on the board, with the actions of that row.
            return BacklogStatus(
                status=Status(label="Waits", group="waiting", detail=f"its work opened PR #{pr}"),
                pr=pr,
                launch_refused=True,
            )
        facts = board.facts.branches.get(branch) or board.facts.other_work_branches.get(branch)
        lease = _lease_status(leases.get(branch), facts)
        work = lease or starts.get(number) or _launch_note_status(notes.get(branch))
        waiting = _waiting(item, board, blocked_by.get(branch, ()))
        return work or waiting or queue().get(number, OUT_OF_LINE)

    return status


def _waiting(item: BacklogEntry, board: ProjectBoard, blocked_by: Sequence[str]) -> BacklogStatus | None:
    """What an issue with no work waits for before a runner pass may start it, as `backlog_wait` says.
    An issue that only the human can finish reads `YOUR_STEP` once its After line holds it back no more.
    A sub-issue that waits for its After line reads Blocked while `blocked_by`, the ids of its open
    sibling sub-issues, holds one, and names every item of the line that holds it back.
    None for an issue that a pass may start."""
    blocking = board.blocking_named_items
    wait = backlog_wait(item.issue, item.body, blocking, datetime.now(UTC))
    if wait is None:
        return None
    match wait.kind:
        case "held":
            status = Status(label="Held", group="waiting", detail=wait.reason)
        case "human action":
            status = Status(label="Your step", group="needs-you", detail=YOUR_STEP)
        case "not before":
            status = Status(label="Scheduled", group="waiting", detail=f"not before {wait.reason}")
        case "sub-issues":
            status = parent_status(board_rules.parent_wait_text(item.issue, board.facts))
        case "after":
            waited = board_rules.waited_items_text([one for one in item.body.after if one in blocking], board.facts)
            label, start = ("Blocked", "waits for") if blocked_by else ("Waits", "for")
            status = Status(label=label, group="waiting", detail=f"{start} {waited}")
    return BacklogStatus(status=status)


def _queue(connection: Connection, board: ProjectBoard) -> dict[int, BacklogStatus]:
    """What each issue of the backlog line waits for, by issue number: the hold on every launch, the
    daily cap, which holds every backlog issue, or else its place in the line."""
    hold = _runner_hold(connection, settings_of(connection, board.project))
    capped = daily_cap_reason(connection, board.project, datetime.now(UTC))
    if hold is None and capped is not None:
        hold = _note_status("throttled", capped)
    return {number: hold or _place_in_line(ahead) for ahead, number in enumerate(board.backlog_line)}


def _runner_hold(connection: Connection, settings: ProjectSettings) -> BacklogStatus | None:
    """What holds every issue of the backlog line: the runner starts no backlog issue, or the machine
    refused every launch of the last pass. None while the next pass may start the first issue of the
    backlog line. The block of a stale sample refuses no launch, so it holds no issue. The block
    `offline` comes first, because an older block, such as `sign_in`, would hide that the Mac is offline."""
    if not settings.runner_enabled:
        return RUNNER_OFF
    if not settings.backlog_auto_start:
        return AUTO_START_OFF
    blocks = [block for block in open_launch_blocks(connection) if block.project_id is None and block.cause != "stale"]
    blocks.sort(key=lambda block: block.cause != "offline")
    return _note_status("throttled", blocks[0].reason) if blocks else None


def _place_in_line(ahead: int) -> BacklogStatus:
    """When the runner starts the issue with `ahead` issues that a pass starts ahead of it in the
    backlog line: the next pass for the first issue, and a pass for each issue ahead."""
    if ahead == 0:
        return up_next(f"queued: first in line, the next runner pass starts it within {_PASS_MINUTES} minutes")
    return up_next(
        f"queued: {ahead} issue{'' if ahead == 1 else 's'} ahead, the runner starts one every {_PASS_MINUTES} minutes"
    )


def _lease_status(lease: BranchLease | None, facts: BranchFacts | None) -> BacklogStatus | None:
    """The status of the branch's open lease, by `facts`, the facts that the board read of the branch:
    Waits with what the session did last while the lease's session drives nothing, and otherwise
    Running. A lease that the board has not read yet reads Running, and so does a lease whose session
    the session list does not show, such as the lease of a worker that the runner still starts."""
    if lease is None:
        return None
    if facts is None or facts.held_since != lease.started_at or facts.holder is None or facts.driven:
        detail = f"lease {lease.id} open since {local_time(lease.started_at)}"
        return BacklogStatus(status=Status(label="Running", group="running", detail=detail))
    detail = idle_session_words(facts)
    if facts.holder.wedge is not None:
        detail = f"{detail} · wedged: {facts.holder.wedge}"
    return BacklogStatus(status=Status(label="Waits", group="waiting", detail=detail), launch_refused=facts.kept)


def _launch_note_status(note: LaunchNote | None) -> BacklogStatus | None:
    if note is None:
        return None
    return _note_status(note.kind, note.reason).model_copy(update={"throttled": note.kind == "throttled"})


def _note_status(kind: LaunchNoteKind, reason: str) -> BacklogStatus:
    """The status of a launch note, or of the throttled note the runner would write. The runner tries a
    throttled launch again at a later pass."""
    detail = f"{kind}: {reason}"
    return (
        up_next(detail)
        if kind == "throttled"
        else BacklogStatus(status=Status(label="Waits", group="waiting", detail=detail))
    )
