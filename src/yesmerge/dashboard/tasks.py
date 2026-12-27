"""The rows of the Tasks tab: one row per piece of work, a sub-issue of a plan or a backlog issue together
with its `backlog/<n>` branch and its PR, or a PR on no plan. Each row reads its status, what it depends on,
what it unblocks and its last activity. The page groups the rows by their next step or by their plan,
and its filters and chips narrow the rows."""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, get_args

from pydantic import ConfigDict

from yesmerge.dashboard.board import (
    BacklogEntry,
    Color,
    IssuePlan,
    Look,
    ProjectBoard,
    RowView,
    ShownAsk,
    shown_tier,
)
from yesmerge.dashboard.statuses import (
    ASK_STATUSES,
    DELIVERY_STATUSES,
    GROUPS,
    STATE_STATUSES,
    Group,
    Status,
    StatusLabel,
    idle_session_words,
    parent_status,
)
from yesmerge.domain import inbox as inbox_rules
from yesmerge.domain.backlog import (
    HOLD_LABEL,
    HUMAN_ACTION_LABEL,
    URGENT_LABEL,
    newest_merged_pull_request,
    numbers_text,
)
from yesmerge.domain.board import asks_before_a_pull_request, still_works
from yesmerge.domain.display import local_time, span_text
from yesmerge.domain.kinds import backlog_branch, backlog_issue
from yesmerge.models import FrozenModel
from yesmerge.models.board import FINISHED_STATES, BoardRow, BoardState, BranchFacts, DeliveryWait
from yesmerge.models.github import issue_url, pull_url

#: The plan filter's value for the rows on no plan: the backlog issues and the PRs on no plan.
NO_PLAN = "no plan"
#: A chip that narrows the rows to the rows of one mark.
Mark = Literal["wedged", "throttled", "approved", "urgent"]
MARKS: tuple[Mark, ...] = get_args(Mark)
#: The value of the address's `show` filter: every row, the rows of one group, or of one mark.
Show = Literal["", Group, Mark]
GroupBy = Literal["next", "plan"]
#: How the page shows the rows: as the list of groups, or as the graph of what waits on what.
View = Literal["list", "graph"]
#: The actions of the bulk bar: Approve…, which each row with an issue takes, and Start now, Mark my step
#: done, Hold and Drop, which a backlog issue takes.
BulkAction = Literal["approve", "start", "step", "hold", "drop"]
#: How the last activity of a row reads: a session works on it, it is idle, it has waited for the
#: human for `inbox_rules.STALE_AFTER` or longer, or it is done.
Tone = Literal["active", "idle", "stale", "done"]
GROUP_TITLES: dict[Group, tuple[str, str]] = {
    "needs-you": ("Needs you", "most rows unblocked first, then the longest wait"),
    "running": ("Running", "a session works on it now"),
    "up-next": ("Up next", "ready to start, in the order the runner starts them"),
    "waiting": ("Waiting", "on another row, on a time, on a check, or on a step outside the runner"),
    "done": ("Done", "the merged and closed sub-issues of the open plans"),
}
GROUP_COLORS: dict[Group, Color] = {
    "needs-you": "amber",
    "running": "blue",
    "up-next": "grey",
    "waiting": "grey",
    "done": "green",
}
#: The delivery waits whose `BoardRow.since` is the time of the merge.
_WAITS_SINCE_THE_MERGE: frozenset[DeliveryWait] = frozenset({"delivering", "delivery failed"})
_EMPTY_GROUP = "Nothing here."
_EMPTY_UP_NEXT = "Nothing is ready to start. The runner starts the first ready row within 5 minutes."
_LATEST = datetime.max.replace(tzinfo=UTC)
#: The states of a sub-issue that closed, or whose PR closed, with no open delivery.
_CLOSED_STATES: frozenset[BoardState] = FINISHED_STATES | frozenset[BoardState]({"abandoned"})


class Filters(FrozenModel):
    """The filters of the page, each a parameter of its address. Each default lists every row."""

    #: FastAPI reads the filters from the address, and pydantic warns about a model it builds late there.
    model_config = ConfigDict(frozen=True, defer_build=False)

    #: The repository of the one project the page shows. Empty for every project.
    project: str = ""
    plan: str = ""
    tier: str = ""
    query: str = ""
    show: Show = ""
    group_by: GroupBy = "plan"
    view: View = "list"
    #: The Graph view draws the merged and closed rows too.
    done: bool = False

    @property
    def narrows_rows(self) -> bool:
        return bool(self.plan or self.tier or self.query or self.show)


class Dependency(FrozenModel):
    """An open item that a row waits on: its ID, and the group and the branch of its row. None for an
    item that no row of the page shows, such as an issue without the label `backlog`."""

    label: str
    group: Group | None
    branch: str | None = None
    #: The page on GitHub of an issue or a PR that no row of the project shows. Empty otherwise.
    url: str = ""


class Unblocked(FrozenModel):
    """An unfinished row that waits on another row, directly or through other rows."""

    id: str
    label: StatusLabel
    title: str


class Activity(FrozenModel):
    """The last activity of a row: its words, its tone, and every time the row has, each by its name,
    from the earliest to the latest."""

    text: str
    tone: Tone
    times: tuple[tuple[str, datetime | None], ...]


class TaskRow(FrozenModel):
    """One piece of work as the Tasks tab lists it."""

    repo: str
    #: The issue's `backlog/<n>` branch, or the PR's head branch.
    branch: str
    #: `#<n>` for a sub-issue, a backlog issue or a PR on no plan, `—` for a branch on no plan that has
    #: no PR.
    id: str
    title: str
    #: The line under the title, the plan or the backlog of the row.
    source: str
    #: The plan's name, `#<n> <title>` of a parent issue. Empty on no plan.
    plan: str = ""
    #: The page of the parent issue on GitHub. Empty on no plan.
    plan_url: str = ""
    #: The number of the row's backlog issue.
    issue: int | None = None
    status: Status
    #: The items of the branch that ask the human, the higher-ranked first.
    asks: tuple[ShownAsk, ...] = ()
    depends_on: tuple[Dependency, ...] = ()
    unblocks: tuple[Unblocked, ...] = ()
    #: The branches of the sibling sub-issues that the row's After line names, open or closed. Empty on a
    #: row of no plan.
    after: tuple[str, ...] = ()
    pr: int | None = None
    pr_title: str = ""
    #: The PR of the row's highest-ranked item that names a PR, such as a later PR of the branch of a merged
    #: row. None when no item names a PR.
    asked_pr: int | None = None
    #: `human`, `auto`, `NO_TIER_YET`, or empty without a tier.
    tier: str = ""
    activity: Activity
    #: When the row began to wait for the human. None for a row that does not.
    waits_since: datetime | None = None
    worker: Look | None = None
    worktree: Path | None = None
    #: The branch has a work item, whose sessions the worker log reads.
    has_work: bool = False
    open_session: str | None = None
    #: The address that the status button opens when the row has no session to open.
    status_url: str = ""
    failing_checks: tuple[str, ...] = ()
    marks: frozenset[Mark] = frozenset()
    actions: tuple[BulkAction, ...] = ()
    #: A Start now of the issue runs.
    starting: bool = False
    #: The row is on the board, so `ProjectBoard.facts` holds its branch.
    on_board: bool = False

    @property
    def menu_actions(self) -> tuple[BulkAction, ...]:
        """The actions of the row's menu and of the bulk bar: Approve… on a row with an issue, then the
        actions of the backlog issue."""
        return (*(("approve",) if self.issue is not None else ()), *self.actions)

    @property
    def failing_words(self) -> str:
        """The words of the failing checks beside an ask of the detail pane."""
        return failing_words(len(self.failing_checks))

    @property
    def id_url(self) -> str:
        """The page on GitHub of the issue or the PR that `id` names. Empty for a branch without either."""
        if self.issue is not None:
            return issue_url(self.repo, self.issue)
        return "" if self.pr is None else pull_url(self.repo, self.pr)

    @property
    def is_your_step(self) -> bool:
        """Whether the row waits for a step that only the human can do, on which the page starts a session."""
        return self.status.label == "Your step"

    @property
    def status_title(self) -> str:
        """The hover title of a status button."""
        if self.open_session:
            return f"Open the session of {self.id} in Claude Code to approve, ask or answer"
        if self.is_your_step:
            return f"Run {self.id} in a new Claude session, which does what it can and guides you through the rest"
        pr = self.asked_pr or self.pr
        return f"Open PR #{pr} on GitHub" if pr else f"Open issue {self.id} on GitHub"


class NestedPlan(FrozenModel):
    """The plan of a parent issue that is a row of another plan, as the row that heads it shows it."""

    key: str
    #: The plan's progress, such as `1 of 4 done`.
    progress: str
    #: The plan's words, as the section of a plan reads them.
    subtitle: str
    #: The plan's rows start shown, while the plan is unfinished.
    open: bool


class TreeRow(FrozenModel):
    """A row of a plan's section in Group by Plan, at its level of the tree of nested plans."""

    row: TaskRow
    #: The keys of the nested plans that hold the row, the outermost first. Empty for a row of the
    #: section's own plan.
    ancestors: tuple[str, ...] = ()
    #: The nested plan whose parent issue the row is. None for a row that heads no nested plan.
    node: NestedPlan | None = None

    @property
    def depth(self) -> int:
        return len(self.ancestors)


class RowGroup(FrozenModel):
    """A section of the list: the rows of one next step, of one plan, or of one project's backlog."""

    key: str
    title: str
    subtitle: str
    color: Color
    #: In the order of the list, the rows of every nested plan among them.
    rows: tuple[TaskRow, ...]
    #: The rows of a plan's section in Group by Plan with their levels, in the order of `rows`. Empty
    #: for every other section.
    tree: tuple[TreeRow, ...] = ()
    #: The section starts open.
    open: bool
    #: The repository and the parent issue of a plan's section, whose heading menu offers Approve…. Empty
    #: and None for every other section.
    repo: str = ""
    issue: int | None = None
    empty_text: str = _EMPTY_GROUP
    #: The header shows a Show and Hide button, as on the Done section, which starts collapsed.
    has_toggle: bool = False
    #: The merged rows of a plan's section, which the section hides behind its Show merged button.
    merged: int = 0
    #: The section starts with its merged rows shown, as when it lists no open row.
    merged_open: bool = False


class Header(FrozenModel):
    """The counts of every project the page shows, whatever the other filters list."""

    #: Each group with its rows, in the page's order.
    counts: tuple[tuple[Group, int], ...]
    total: int
    wedged: int
    throttled: int
    approved_undelivered: int
    urgent: int
    observations_owed: int

    @property
    def needs_you(self) -> int:
        return dict(self.counts)["needs-you"]


class BoardPage(FrozenModel):
    groups: tuple[RowGroup, ...]
    header: Header
    #: Every plan's name, then `NO_PLAN`, for the plan filter.
    plan_names: tuple[str, ...]
    #: The rows that the filters list.
    row_count: int
    #: Each project whose board a read refused, with the problem.
    problems: tuple[tuple[str, str], ...]
    #: The worktrees that no row names, by project.
    other_worktrees: tuple[tuple[str, tuple[tuple[str, Path], ...]], ...]


#: Each board with its rows.
type ProjectRows = Sequence[tuple[ProjectBoard, Sequence[TaskRow]]]


class Pane(FrozenModel):
    """The detail pane of one row, with the facts the board read of its branch and its backlog issue."""

    repo: str
    row: TaskRow
    facts: BranchFacts | None
    issue: BacklogEntry | None


def board_page(every: ProjectRows, filters: Filters) -> BoardPage:
    """The list of the rows of `every` that the filters list, in its groups, with the header's counts."""
    boards = [board for board, _ in every]
    rows = [row for _, rows_of_project in every for row in rows_of_project]
    shown = listed(rows, filters)
    groups = (
        _plan_groups(every, shown, filters) if filters.group_by == "plan" else _next_step_groups(shown, filters.show)
    )
    names = sorted({plan.name for board in boards for plan in board.issue_plans})
    return BoardPage(
        groups=groups,
        header=_header(boards, rows),
        plan_names=(*names, NO_PLAN),
        row_count=len(shown),
        problems=tuple((board.project.repo, board.problem) for board in boards if board.problem),
        other_worktrees=tuple(
            (board.project.repo, tuple(sorted(board.other_worktrees.items())))
            for board in boards
            if board.other_worktrees
        ),
    )


def project_rows(boards: Sequence[ProjectBoard], now: datetime) -> ProjectRows:
    """Each board with its rows at the moment `now`."""
    return [(board, task_rows(board, now)) for board in boards]


def listed(rows: Iterable[TaskRow], filters: Filters) -> list[TaskRow]:
    """The rows that the filters list."""
    return [row for row in rows if _shown(row, filters)]


def pane(board: ProjectBoard, branch: str) -> Pane | None:
    """The pane of the branch's row. None when no row shows the branch."""
    row = next((row for row in task_rows(board, datetime.now(UTC)) if row.branch == branch), None)
    if row is None:
        return None
    return Pane(
        repo=board.project.repo,
        row=row,
        facts=board.facts.branches[branch] if row.on_board else None,
        issue=next((item for item in board.backlog if backlog_branch(item.issue.number) == branch), None),
    )


def _issue_plan_of_each_issue(board: ProjectBoard) -> dict[int, IssuePlan]:
    """The plan of each backlog issue that a parent issue's plan holds, by issue number: a sub-issue's
    plan, and a parent's own plan when the parent is a sub-issue of no plan."""
    plans = {plan.number: plan for plan in board.issue_plans}
    children = {item.issue.number: plans[item.issue.parent] for item in board.backlog if item.issue.parent in plans}
    return plans | children


def task_rows(board: ProjectBoard, now: datetime) -> tuple[TaskRow, ...]:
    """Every row of the project: the sub-issues that the board shows, the rows on no plan, then the backlog issues whose branch has no row, in the order of the backlog line,
    then the oldest first."""
    builder = _RowBuilder(board, now)
    drafts: list[tuple[TaskRow, tuple[str | int, ...]]] = []
    for issue_plan in board.issue_plans:
        drafts += [builder.sub_issue_row(view, issue_plan) for view in issue_plan.rows if builder.shows_board_row(view)]
    drafts += [builder.unplanned_row(view) for view in board.unplanned]
    on_board = {row.branch for row, _ in drafts}
    line = {number: place for place, number in enumerate(board.backlog_line)}
    issues = sorted(
        (item for item in board.backlog if backlog_branch(item.issue.number) not in on_board),
        key=lambda item: line.get(item.issue.number, len(line)),
    )
    drafts += [builder.issue_row(item) for item in issues]
    after = _after_branches(board)
    return tuple(row.model_copy(update={"after": after.get(row.branch, ())}) for row in _linked(drafts))


def _after_branches(board: ProjectBoard) -> dict[str, tuple[str, ...]]:
    """The branches of the sibling sub-issues that each sub-issue's After line names, by the branch of the
    sub-issue."""
    found: dict[str, tuple[str, ...]] = {}
    for plan in board.issue_plans:
        branches = {view.row.task_id: view.row.branch for view in plan.rows}
        found |= {view.row.branch: tuple(branches[task] for task in view.row.after) for view in plan.rows}
    return found


class _RowBuilder:
    """The rows of one project's board at the moment `now`."""

    def __init__(self, board: ProjectBoard, now: datetime) -> None:
        self.board, self.now, self.repo = board, now, board.project.repo
        self.asks: dict[str, list[ShownAsk]] = defaultdict(list)
        for ask in board.asks:
            self.asks[ask.item.branch].append(ask)
        #: The branches whose open PR has the human's yes and waits for its delivery.
        self.approved = {row.branch for row in board.inbox.approved_undelivered}
        self.issues = {backlog_branch(item.issue.number): item for item in board.backlog}
        self.issue_plans = _issue_plan_of_each_issue(board)
        self.plan_numbers = {plan.number for plan in board.issue_plans}
        self.open_pull_branches = {pull.head_branch for pull in board.facts.open_pull_requests}

    def shows_board_row(self, view: RowView) -> bool:
        """Whether a sub-issue shows its board row instead of its backlog row: the row of its open PR, of its
        merged PR whose delivery is open, or of its branch that asks before a PR, as on no plan, or the row
        of a closed sub-issue or a parent issue that the backlog does not list. Every other open backlog
        sub-issue reads its backlog status in the row of `issue_row`."""
        branch = view.row.branch
        merged = view.row.delivery_wait is not None
        if merged or branch in self.open_pull_branches or asks_before_a_pull_request(self.board.facts.branches[branch]):
            return True
        unlisted = branch not in self.issues
        is_parent = backlog_issue(branch) in self.plan_numbers or view.row.waits_on_sub_issues
        return unlisted and (view.row.state in _CLOSED_STATES or is_parent)

    def sub_issue_row(self, view: RowView, plan: IssuePlan) -> tuple[TaskRow, tuple[str | int, ...]]:
        """The board row of a sub-issue, joined with its backlog issue when the issue is open."""
        if view.row.branch in self.issues:
            return self.unplanned_row(view)
        row = view.row
        built = self._from_board(view, row.task_id, row.title, "")
        update = {"tier": _work_tier(self.board.facts.branches[row.branch]), "issue": backlog_issue(row.branch)}
        return built.model_copy(update=update | self._plan_fields(plan)), ()

    def unplanned_row(self, view: RowView) -> tuple[TaskRow, tuple[str | int, ...]]:
        """The row of a branch on no plan or of a sub-issue's board row, joined with its backlog issue when
        the issue is open, with the open items of the issue's `after` line that the row depends on."""
        row, facts = view.row, self.board.facts.branches[view.row.branch]
        item = self.issues.get(row.branch)
        tier = _work_tier(facts)
        if item is None:
            kind = "PR" if row.pr else "branch"
            return self._from_board(view, row.task_id, row.title, f"{kind} on no plan of {self.repo}").model_copy(
                update={"tier": tier}
            ), ()
        joined = self._from_board(view, f"#{item.issue.number}", item.issue.title, f"backlog of {self.repo}")
        update = {
            "tier": tier,
            "issue": item.issue.number,
            "actions": _actions(item, joined.status, launch_refused=facts.kept or row.delivery_wait is not None),
            "marks": joined.marks | _issue_marks(item),
        }
        return joined.model_copy(update=update | self._issue_plan(item)), self._blocking_after(item)

    def issue_row(self, item: BacklogEntry) -> tuple[TaskRow, tuple[str | int, ...]]:
        """The row of a backlog issue whose branch has no row on the board."""
        if item.status is None:
            raise AssertionError(f"#{item.issue.number} lists no status: `with_page_reads` reads it")
        status, issue, branch = item.status.status, item.issue, backlog_branch(item.issue.number)
        waits_since = issue.created_at if status.group == "needs-you" else None
        since = item.launched_at or issue.created_at
        times = (("filed", issue.created_at), ("launched", item.launched_at), ("in state since", since))
        active = status.group == "running"
        return TaskRow(
            repo=self.repo,
            branch=branch,
            id=f"#{issue.number}",
            title=issue.title,
            source=f"backlog of {self.repo}",
            issue=issue.number,
            status=status,
            pr=item.status.pr,
            tier=item.tier or "",
            activity=_activity(status, active, _Moments(times, None, since, waits_since), self.now),
            waits_since=waits_since,
            worktree=self.board.worktrees.get(branch),
            has_work=item.launched_at is not None,
            status_url=issue_url(self.repo, issue.number),
            marks=frozenset[Mark]({"throttled"} if item.status.throttled else ()) | _issue_marks(item),
            actions=_actions(item, status, launch_refused=item.status.launch_refused),
            starting=item.status.starting,
        ).model_copy(update=self._issue_plan(item)), self._blocking_after(item)

    def _issue_plan(self, item: BacklogEntry) -> dict[str, str]:
        """The plan fields of the row of a backlog issue that a parent issue's plan holds, and none for
        an issue on no plan."""
        return self._plan_fields(self.issue_plans.get(item.issue.number))

    def _plan_fields(self, plan: IssuePlan | None) -> dict[str, str]:
        """The plan fields of a row of the parent issue's plan `plan`, and none for a row on no plan."""
        if plan is None:
            return {}
        return {"plan": plan.name, "plan_url": issue_url(self.repo, plan.number), "source": f"plan {plan.name}"}

    def _from_board(self, view: RowView, row_id: str, title: str, source: str) -> TaskRow:  # noqa: PLR0913 -- one model of the id, the title and the source would serve only this method
        row, facts = view.row, self.board.facts.branches[view.row.branch]
        asks = tuple(self.asks[row.branch])
        shown = next(iter(asks), None)
        status = _board_status(view, facts, shown)
        merged_since = row.since if row.delivery_wait is not None and status.group == "needs-you" else None
        waits_since = merged_since if shown is None else shown.item.waiting_since
        if row.delivery_wait is not None:
            status = status.model_copy(update={"hint": self._delivery_hint(row, facts)})
        opened = ((f"PR #{row.pr} opened", view.pr_opened_at),) if row.pr else ()
        times = (
            *self._filed(row.branch),
            *opened,
            ("launched", None if facts.work_item is None else facts.work_item.started_at),
            ("in state since", row.since),
        )
        marks: set[Mark] = {"wedged"} if row.wedge else set()
        if row.launch_note is not None and row.launch_note.kind == "throttled":
            marks.add("throttled")
        if row.branch in self.approved:
            marks.add("approved")
        asked_pr = next((ask.item.pr for ask in asks if ask.item.pr is not None), None)
        return TaskRow(
            repo=self.repo,
            branch=row.branch,
            id=row_id,
            title=title,
            source=source,
            status=status,
            asks=asks,
            pr=row.pr,
            pr_title=view.pr_title,
            asked_pr=asked_pr,
            activity=_activity(
                status, facts.driven, _Moments(times, view.last_activity, row.since, waits_since), self.now
            ),
            waits_since=waits_since,
            worker=view.worker,
            worktree=view.worktree,
            has_work=view.has_work,
            open_session=view.open_session,
            status_url=self._status_url(row.branch, asked_pr or row.pr),
            failing_checks=row.failing_checks,
            marks=frozenset(marks),
            on_board=True,
        )

    def _delivery_hint(self, row: BoardRow, facts: BranchFacts) -> str:
        """The hover lines of a merged row: each command of the section "After the merge", when the wait
        began, and the backlog issues whose After line holds them back until the row's issue closes."""
        if facts.delivery is None or row.since is None:
            raise AssertionError(f"{row.branch} has a delivery wait without a merged task")
        issue = backlog_issue(row.branch)
        held_back = [item.issue.number for item in self.board.backlog if issue in self._blocking_after(item)]
        began = "merged at" if row.delivery_wait in _WAITS_SINCE_THE_MERGE else "waits since"
        lines = [*facts.delivery.commands, f"{began} {local_time(row.since)}"]
        if held_back:
            lines.append(f"holds back {numbers_text(held_back)}")
        return "\n".join(lines)

    def _filed(self, branch: str) -> tuple[tuple[str, datetime | None], ...]:
        """When the branch's backlog issue was filed, or nothing for a branch without an open issue."""
        item = self.issues.get(branch)
        return () if item is None else (("filed", item.issue.created_at),)

    def _status_url(self, branch: str, pr: int | None) -> str:
        item = self.issues.get(branch)
        if item is not None and pr is None:
            return issue_url(self.repo, item.issue.number)
        return "" if pr is None else pull_url(self.repo, pr)

    def _blocking_after(self, item: BacklogEntry) -> tuple[int, ...]:
        return tuple(number for number in item.body.after if number in self.board.blocking_named_items)


def _issue_marks(item: BacklogEntry) -> frozenset[Mark]:
    """The marks that the labels of the backlog issue give its row: `urgent` for the label `urgent`."""
    return frozenset[Mark]({"urgent"} if URGENT_LABEL in item.issue.labels else ())


def _work_tier(facts: BranchFacts) -> str:
    """The tier that the page shows of the branch's work item, empty without a work item."""
    return shown_tier(facts.work_item is not None, None if facts.tier is None else facts.tier.tier) or ""


def _board_status(view: RowView, facts: BranchFacts, ask: ShownAsk | None) -> Status:
    """The status of a board row: its delivery wait, its ask, or the row's state, with the launch note, the
    wedge and the failing checks after its detail. The launch note says why a pass did not start the row, so it stands
    for the detail of a row that asks nothing. A row with a delivery wait and an ask, such as the ask of a later PR of
    the branch, needs the human, also while its session works."""
    row = view.row
    if row.delivery_wait is not None:
        label, group = DELIVERY_STATUSES[row.delivery_wait]
        if ask is not None:
            group = "needs-you"
        elif still_works(facts):
            group = "running"
        status = Status(label=label, group=group, detail=row.detail)
    elif ask is not None:
        label, detail = ASK_STATUSES[ask.item.ask]
        status = Status(label=label, group="needs-you", detail=detail or ask.subject)
        if ask.item.held:
            status = _with_detail(status, "on hold")
    elif view.waits_for_you:
        status = Status(label="Look", group="needs-you", detail=row.detail or "waits for you")
    else:
        status = _state_status(view, facts)
    if row.launch_note is not None:
        note = f"{row.launch_note.kind}: {row.launch_note.reason}"
        status = _with_detail(status, note) if ask is not None else status.model_copy(update={"detail": note})
    if row.wedge is not None:
        status = _with_detail(status, f"wedged: {row.wedge}")
    if row.failing_checks and status.group != "done":
        status = _with_detail(status, failing_words(len(row.failing_checks)))
    return status


def failing_words(count: int) -> str:
    """`1 check fails` or `3 checks fail`."""
    return f"{count} check{' fails' if count == 1 else 's fail'}"


def _state_status(view: RowView, facts: BranchFacts) -> Status:
    """The status of a board row that asks nothing, by its state."""
    row = view.row
    match row.state:
        case "abandoned" if row.pr is None:
            return Status(label="Closed", group="done", detail="the sub-issue closed as not planned")
        case "done":
            return Status(label="Done", group="done", detail=_done_words(view, facts))
        case state if state in STATE_STATUSES:
            return STATE_STATUSES[state]
        case "waiting":
            return Status(label="Waits", group="waiting", detail=row.detail)
        case "ordered":
            return Status(label="Waits", group="waiting", detail="ready to merge, and a delivery holds every merge")
        case "blocked":
            waited = f"waits for {view.waits_for}" if view.waits_for else ""
            if row.waits_on_sub_issues:
                parent = parent_status(row.detail).model_copy(update={"waits_on_sub_issues": not waited})
                return _with_detail(parent, waited)
            return Status(label="Blocked", group="waiting", detail=waited)
        case _ if facts.driven:
            return Status(label="Running", group="running", detail="" if view.worker is None else view.worker.title)
        case _:
            return Status(label="Waits", group="waiting", detail=idle_session_words(facts))


def _done_words(view: RowView, facts: BranchFacts) -> str:
    """How the task of a done row ended: with the merge of its newest merged PR, or with the close of its
    issue alone. The row can show a later PR that did not merge, so the words name the merged PR."""
    merged = newest_merged_pull_request(facts.pull_requests)
    if merged is None:
        return "the issue closed as completed"
    return f"#{merged} is merged{' and checked in production' if view.checked_in_production else ''}"


def and_list(words: Sequence[str]) -> str:
    """`A`, `A and B`, or `A, B and C`."""
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _with_detail(status: Status, more: str) -> Status:
    return status.model_copy(update={"detail": " · ".join(part for part in (status.detail, more) if part)})


def _actions(item: BacklogEntry, status: Status, launch_refused: bool) -> tuple[BulkAction, ...]:
    """The bulk actions that the issue takes: Start now unless the issue runs, starts or is
    `launch_refused`, with Mark my step done in its place on an unheld step that only the human can do,
    also while the step waits for its After line. Then Hold unless the issue runs, starts or is held,
    and Drop."""
    starting = item.status is not None and item.status.starting
    running = status.group == "running" or starting
    actions: list[BulkAction] = []
    held = HOLD_LABEL in item.issue.labels
    if not running and not launch_refused:
        actions.append("step" if HUMAN_ACTION_LABEL in item.issue.labels and not held else "start")
    if not running and not held:
        actions.append("hold")
    return (*actions, "drop")


@dataclass(frozen=True)
class _Moments:
    """The times of a row: each by its name, then its last activity, when it entered its state, and
    when it began to wait for the human."""

    named: tuple[tuple[str, datetime | None], ...]
    last: datetime | None
    since: datetime | None
    waits_since: datetime | None


def _activity(status: Status, active: bool, moments: _Moments, now: datetime) -> Activity:  # noqa: PLR0913 -- one model of the status and the active flag would serve only this function
    """`active now` while a session works on the row. Otherwise the time since the last activity, or
    since the row entered its state when nothing acted on it, amber once the row has waited for the
    human for `inbox_rules.STALE_AFTER`. A done row reads the time since it entered its state."""
    waits = () if moments.waits_since is None else (("waits for you since", moments.waits_since),)
    times = _in_time_order((*moments.named, ("last activity", moments.last), *waits))
    since = moments.since
    if status.group == "done":
        verb = status.label.lower()
        return Activity(text=verb if since is None else f"{verb} {span_text(now - since, 1)}", tone="done", times=times)
    if active:
        return Activity(text="active now", tone="active", times=times)
    base = moments.last or since
    stale = moments.waits_since is not None and inbox_rules.is_stale(moments.waits_since, now)
    text = "idle" if base is None else f"idle {span_text(now - base, 1)}"
    return Activity(text=text, tone="stale" if stale else "idle", times=times)


def _in_time_order(
    times: tuple[tuple[str, datetime | None], ...],
) -> tuple[tuple[str, datetime | None], ...]:
    """The named times from the earliest to the latest, with each missing time last in its given order."""
    return tuple(sorted(times, key=lambda name_and_time: name_and_time[1] or _LATEST))


def _linked(drafts: Sequence[tuple[TaskRow, tuple[str | int, ...]]]) -> tuple[TaskRow, ...]:
    """The rows with what each depends on and what each unblocks. A row depends on a branch, or on
    an issue or a PR by its number."""
    by_branch = {row.branch: row for row, _ in drafts}
    by_number: dict[int, str] = {row.issue: row.branch for row, _ in drafts if row.issue is not None}
    for row, _ in drafts:
        if row.pr is not None:
            by_number.setdefault(row.pr, row.branch)
    dependents: dict[str, list[str]] = defaultdict(list)
    depends_on: dict[str, tuple[Dependency, ...]] = {}
    for row, keys in drafts:
        found: list[Dependency] = []
        for key in keys:
            branch = key if isinstance(key, str) else by_number.get(key)
            target = None if branch is None else by_branch.get(branch)
            found.append(
                Dependency(
                    label=f"#{key}" if target is None else target.id,
                    group=None if target is None else target.status.group,
                    branch=None if target is None else target.branch,
                    url=issue_url(row.repo, key) if target is None and isinstance(key, int) else "",
                )
            )
            if target is not None:
                dependents[target.branch].append(row.branch)
        depends_on[row.branch] = tuple(found)

    def unblocks(row: TaskRow) -> tuple[Unblocked, ...]:
        if row.status.group == "done":
            return ()
        waiting = [by_branch[branch] for branch in _downstream(row.branch, dependents)]
        return tuple(
            Unblocked(id=one.id, label=one.status.label, title=one.title)
            for one in waiting
            if one.status.group != "done"
        )

    return tuple(
        row.model_copy(update={"depends_on": depends_on[row.branch], "unblocks": unblocks(row)}) for row, _ in drafts
    )


def _downstream(branch: str, dependents: Mapping[str, Sequence[str]]) -> list[str]:
    """Every branch that waits on `branch`, directly or through other branches, the nearest first."""
    found: list[str] = []
    queue = list(dependents.get(branch, ()))
    while queue:
        one = queue.pop(0)
        if one not in found and one != branch:
            found.append(one)
            queue += dependents.get(one, ())
    return found


def _shown(row: TaskRow, filters: Filters) -> bool:
    return (
        filters.plan in ("", row.plan or NO_PLAN)
        and filters.tier in ("", row.tier)
        and filters.show in ("", row.status.group, *row.marks)
        and _matches(filters.query, row.title, row.id, row.plan, str(row.pr or ""))
    )


def _matches(query: str, *texts: str) -> bool:
    return any(query.lower() in text.lower() for text in texts)


def _next_step_groups(shown: Sequence[TaskRow], show: Show) -> tuple[RowGroup, ...]:
    """A group per next step, each in the order of the rows, Needs you ranked by the rows it unblocks,
    then by the longest wait. Done starts collapsed unless its chip is chosen. A chip of one group
    lists that group alone, and a chip of a mark lists the groups that hold a row of it."""
    keys = (show,) if show in GROUPS else GROUPS
    groups: list[RowGroup] = []
    for key in keys:
        members = [row for row in shown if row.status.group == key]
        if key == "needs-you":
            members.sort(key=lambda row: (-len(row.unblocks), row.waits_since or _LATEST))
        if show in MARKS and not members:
            continue
        title, subtitle = GROUP_TITLES[key]
        groups.append(
            RowGroup(
                key=key,
                title=title,
                subtitle=subtitle,
                color=GROUP_COLORS[key],
                rows=tuple(members),
                open=key != "done" or show == "done",
                empty_text=_EMPTY_UP_NEXT if key == "up-next" else _EMPTY_GROUP,
                has_toggle=key == "done" and bool(members),
            )
        )
    return tuple(groups)


def _plan_groups(every: ProjectRows, shown: Sequence[TaskRow], filters: Filters) -> tuple[RowGroup, ...]:
    """A section per plan of a parent issue, a finished plan collapsed, its merged tasks behind a Show merged button while it lists an open task, then one backlog
    section per project that holds the backlog issues and the PRs on no plan. A section that no row of
    the filters fills is left out while a filter narrows the rows."""
    listed = {(row.repo, row.branch) for row in shown}
    groups: list[RowGroup] = []
    for board, rows in every:
        repo = board.project.repo
        listed_rows = [row for row in rows if (repo, row.branch) in listed]
        groups += _plan_tree_groups(board.issue_plans, repo, listed_rows)
        groups.append(
            RowGroup(
                key=f"backlog:{repo}",
                title=f"Backlog of {repo}",
                subtitle="the PRs on no plan, then the backlog issues",
                color="grey",
                rows=tuple(row for row in listed_rows if not row.plan),
                open=True,
            )
        )
    return tuple(group for group in groups if group.rows or not filters.narrows_rows)


def _plan_tree_groups(plans: Sequence[IssuePlan], repo: str, rows: Sequence[TaskRow]) -> list[RowGroup]:
    """A section per plan of the project `repo` whose parent issue is no row of another plan of `rows`.
    Every other plan nests under the row of its parent issue, in the section of the plan that holds
    that row. A nested plan with no row of `rows`, such as one whose every row the human hid, shows
    nowhere, whatever the filters, and the row of its parent issue carries no caret."""
    row_of_issue = {row.issue: row for row in rows if row.issue is not None}
    nested = {
        plan.number: plan
        for plan in plans
        if (head := row_of_issue.get(plan.number)) is not None and head.plan and head.plan != plan.name
    }
    tree = _PlanTree(repo, {plan.name: [row for row in rows if row.plan == plan.name] for plan in plans}, nested)
    return [_plan_group(plan, repo, tree.rows(plan, ())) for plan in plans if plan.number not in nested]


@dataclass(frozen=True)
class _PlanTree:
    """The rows of each plan of the project `repo` by the plan's name, and each nested plan by the
    number of its parent issue."""

    repo: str
    members: Mapping[str, Sequence[TaskRow]]
    nested: Mapping[int, IssuePlan]

    def rows(self, plan: IssuePlan, ancestors: tuple[str, ...]) -> list[TreeRow]:
        """The rows of the plan, each followed by the rows of the nested plan that it heads, one level
        deeper. A row heads its nested plan only when the nested plan has a row of its own."""
        tree: list[TreeRow] = []
        for row in self.members[plan.name]:
            child = self.nested.get(row.issue) if row.issue is not None else None
            if child is None:
                tree.append(TreeRow(row=row, ancestors=ancestors))
                continue
            key = child.key(self.repo)
            below = self.rows(child, (*ancestors, key))
            node = (
                NestedPlan(
                    key=key, progress=child.progress, subtitle=child.subtitle(self.repo), open=not child.finished
                )
                if below
                else None
            )
            tree += [TreeRow(row=row, ancestors=ancestors, node=node), *below]
        return tree


def _plan_group(plan: IssuePlan, repo: str, tree: Sequence[TreeRow]) -> RowGroup:
    """The section of the plan of the project `repo`, which holds the rows of `tree`, open while the
    plan is unfinished."""
    members = tuple(entry.row for entry in tree)
    merged = sum(row.status.group == "done" for row in members)
    return RowGroup(
        key=plan.key(repo),
        title=plan.name,
        subtitle=plan.subtitle(repo),
        color="blue",
        rows=members,
        tree=tuple(tree),
        open=not plan.finished,
        repo=repo,
        issue=plan.number,
        merged=merged,
        merged_open=merged == len(members),
    )


def _header(boards: Sequence[ProjectBoard], rows: Sequence[TaskRow]) -> Header:
    return Header(
        counts=tuple((group, sum(row.status.group == group for row in rows)) for group in GROUPS),
        total=len(rows),
        wedged=sum("wedged" in row.marks for row in rows),
        throttled=sum("throttled" in row.marks for row in rows),
        approved_undelivered=sum("approved" in row.marks for row in rows),
        urgent=sum("urgent" in row.marks for row in rows),
        observations_owed=sum(len(board.inbox.observations_owed) for board in boards),
    )
