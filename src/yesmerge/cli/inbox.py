"""`yesmerge inbox --json`: the tasks that wait for the human, as the dashboard's group Needs you lists
them, of the project whose repository holds the current folder, or of every registered project with
`--all`. Each task holds the dashboard's row, its task id, its session, its whole ask and the Remote
Control links. The command changes no task and no GitHub state. It writes only the GitHub cache, and
the log of a tool run that fails. It exits 0 also when a read fails, and names each failure under
`problems`. `yesmerge inbox --tree` prints the same tasks as a markdown tree, and
`yesmerge inbox open <task>` opens the session of one task."""

import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Literal

from yesmerge.cli.board_facts import SeenProcesses
from yesmerge.cli.gate import GateRun, new_run
from yesmerge.cli.note import project_database
from yesmerge.cli.runner import InteractiveSearch, interactive_session_in_the_worktree
from yesmerge.cli.session_open import (
    SecondSessionError,
    WorkerInATurnError,
    newest_session_of_branch,
    refuse_a_second_session,
    stop_the_live_worker,
)
from yesmerge.config import load_machine_config
from yesmerge.dashboard.board import ProjectBoard, every_project_board, project_board, with_page_reads
from yesmerge.dashboard.statuses import DELIVERY_STATUSES
from yesmerge.dashboard.tasks import Filters, TaskRow, board_page, project_rows, task_rows
from yesmerge.domain.after_the_merge import fenced
from yesmerge.domain.leases import CALLER_SESSION_VARIABLE
from yesmerge.domain.stop_notices import session_link
from yesmerge.domain.turn_end import approval_pr
from yesmerge.models import FrozenModel, Project, YesMergeError
from yesmerge.models.board import BranchFacts, NeedsYouRow
from yesmerge.origins import claude, desktop
from yesmerge.platform import current_platform
from yesmerge.services.github_cache import PULL_REQUEST
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.projects import project_of_repo
from yesmerge.store.work import leases_of

#: The filters of the dashboard's group Needs you, which give that one group in its order.
NEEDS_YOU = Filters(show="needs-you", group_by="next")
#: What stands between two parts of a whole ask.
_PART_BREAK = "\n\n"
#: What ends the repository in a task id. No name of a repository holds one of the two characters.
_REPOSITORY_END = re.compile("[#:]")
#: The label of a merged row that waits for the human's step.
_MERGED_YOUR_STEP = DELIVERY_STATUSES["your step"][0]


class InteractiveSession(FrozenModel):
    """The live interactive session that works in a task's worktree, as the runner finds it."""

    session_id: str
    #: The session is the one that runs the command.
    calling: bool
    remote_control_url: str | None


class WaitingTask(FrozenModel):
    """One task that waits for the human, with what the human needs to answer it."""

    #: `<repository>#<number>` for a row with an issue or a PR, the issue first, and
    #: `<repository>:<branch>` for every other row.
    task: str
    row: TaskRow
    primary_checkout: Path
    #: The session of the branch's newest lease whose session has a transcript.
    session_id: str | None
    #: The text that tells the human what the task asks.
    whole_ask: str
    #: The Remote Control link of `session_id`.
    remote_control_url: str | None
    interactive_session: InteractiveSession | None

    @property
    def phone_link(self) -> str | None:
        """The Remote Control link of the session in which the human answers the task: the live
        interactive session, else the task's own session."""
        return (self.interactive_session or self).remote_control_url


#: The problems of a failed read of a task's own facts, which leave every task in the result: the
#: session list, the body of a task's PR and the Remote Control link of a task's session.
SESSION_LIST_PROBLEM = "the session list or the process table: no task names its interactive session: {error}"
PULL_BODY_PROBLEM = "PR #{pr}: the whole ask lacks the body: {error}"
REMOTE_CONTROL_PROBLEM = "session {session_id}: no Remote Control link: {error}"

#: Whether a failed read can leave out a waiting task: `board` for a failed read of a board, which
#: can leave out a task, and `task` for a failed read of a task's own facts, which keeps every task.
ProblemKind = Literal["board", "task"]


class InboxProblem(FrozenModel):
    """One read that failed, with its project and its kind."""

    repo: str
    kind: ProblemKind
    problem: str


class InboxJson(FrozenModel):
    """The whole output of `yesmerge inbox --json`."""

    tasks: tuple[WaitingTask, ...]
    problems: tuple[InboxProblem, ...]


def inbox_json(*, every_project: bool) -> int:
    """Print the waiting tasks as JSON, of every registered project with `every_project`."""
    print(read_inbox(every_project=every_project).model_dump_json())
    return 0


def read_inbox(*, every_project: bool) -> InboxJson:
    """The waiting tasks of the current project, or of every registered project with `every_project`."""
    boards = every_project_board() if every_project else (_current_board(),)
    with open_database() as connection:
        return waiting_tasks(connection, boards)


def open_task(task: str, *, interrupt: bool) -> int:
    """`yesmerge inbox open`: stop the live worker of the task's session, then open the session in the
    Claude desktop app on macOS, and print the command that resumes it on every other platform. The
    session is the task's own session, also after the human answered the task in another session, such as
    the session in which the skill `needs-me` listed the tasks. A task in whose worktree another
    interactive session works is refused."""
    repo = _REPOSITORY_END.split(task, maxsplit=1)[0]
    with open_database() as connection:
        project = project_of_repo(connection, repo)
        board = with_page_reads(connection, project_board(connection, project), {})
    if board.problem is not None:
        raise YesMergeError(f"the tasks of {project.repo} could not be read: {board.problem}")
    wanted = project.repo + task[len(repo) :]
    row = next((row for row in task_rows(board, datetime.now(UTC)) if task_id(row) == wanted), None)
    if row is None:
        raise YesMergeError(f"no task {wanted} is listed; `yesmerge inbox --all --json` lists the tasks with their ids")
    session_id = newest_session_of_branch(project, row.branch)
    _refuse_a_second_session(project, row, session_id)
    if session_id is None:
        page = f"; its page is {row.status_url}" if row.status_url else ""
        raise YesMergeError(f"{wanted} has no session to open{page}")
    try:
        stopped = stop_the_live_worker(project, session_id, interrupt=interrupt)
    except WorkerInATurnError as error:
        raise YesMergeError(f"{error}; `yesmerge inbox open {wanted} --interrupt` stops it") from error
    _show_session(session_id, "its worker is stopped" if stopped else "no worker ran")
    return 0


def _refuse_a_second_session(project: Project, row: TaskRow, session_id: str | None) -> None:
    """Refuse as `refuse_a_second_session` does. When the live session is the one that runs the command,
    the refusal says to answer the task there."""
    try:
        refuse_a_second_session(project, row.branch, session_id)
    except SecondSessionError as error:
        if error.session_id == os.environ.get(CALLER_SESSION_VARIABLE):
            raise YesMergeError(
                f"this session works in the worktree of {task_id(row)}; answer the task here"
            ) from error
        raise


def _show_session(session_id: str, worker_note: str) -> None:
    """Open the session in the app on macOS, and print its resume command on every other platform. A
    failed open names that command too. The line of macOS ends with `worker_note`."""
    resume_command = f"claude --resume {session_id}"
    if current_platform() != "macos":
        print(resume_command)
        return
    try:
        desktop.open_in_app(session_id, load_machine_config().call_timeout_seconds)
    except YesMergeError as error:
        raise YesMergeError(f"{error}; `{resume_command}` opens the session in a terminal") from error
    print(f"opened session {session_id} in the Claude app; {worker_note}")


def _current_board() -> ProjectBoard:
    with project_database() as (connection, project):
        return project_board(connection, project)


def waiting_tasks(connection: Connection, boards: tuple[ProjectBoard, ...]) -> InboxJson:
    """The rows of the group Needs you over `boards`, as `board_page` selects and orders them, each
    with its reads, and the problems of the boards and of the reads."""
    now = datetime.now(UTC)
    read = [with_page_reads(connection, board, {}) for board in boards]
    page = board_page(project_rows(read, now), NEEDS_YOU)
    (group,) = page.groups
    seen, seen_problems = _seen_processes(read)
    reads = _TaskReads(connection, seen, now)
    by_repo = {board.project.repo: board for board in read}
    tasks = tuple(reads.task(by_repo[row.repo], row) for row in group.rows)
    board_problems = (InboxProblem(repo=repo, kind="board", problem=problem) for repo, problem in page.problems)
    return InboxJson(tasks=tasks, problems=(*board_problems, *seen_problems, *reads.problems))


def _seen_processes(boards: Sequence[ProjectBoard]) -> tuple[SeenProcesses, tuple[InboxProblem, ...]]:
    """The session list and the process table, which the search for an interactive session reads. When
    the read fails, no session and no process, and the failure as a problem of each project."""
    timeout = load_machine_config().call_timeout_seconds
    try:
        return SeenProcesses.read(timeout), ()
    except YesMergeError as error:
        problem = SESSION_LIST_PROBLEM.format(error=error)
        return SeenProcesses(sessions=(), table=()), tuple(
            InboxProblem(repo=board.project.repo, kind="task", problem=problem) for board in boards
        )


def task_id(row: TaskRow) -> str:
    """The task id of the row: its issue, else its PR, else its branch. No issue and no PR has the
    number 0."""
    number = row.issue or row.pr
    return f"{row.repo}:{row.branch}" if number is None else f"{row.repo}#{number}"


@dataclass(frozen=True)
class AskSources:
    """What the whole ask of one row reads beside the row."""

    #: The facts of the row's branch, and empty facts for a branch that the board did not read.
    facts: BranchFacts
    #: The body of a PR, or empty when the read fails.
    pull_body: Callable[[int | None], str]
    #: The body of the row's backlog issue, or empty without one.
    issue_body: str


def whole_ask(row: TaskRow, sources: AskSources) -> str:
    """The whole ask by the ask of each item of the row, the higher-ranked first, or by its status label
    when the row has no ask. A merged row starts with the part of its delivery, because its items can
    ask for a later PR of the branch, such as for the yes on that PR. Two items of one branch can give
    the same text, such as the worker's last response of two answered items, and the text shows once."""
    if not row.asks:
        return _ask_of_the_status(row, sources)
    delivery = _delivery_part(row, sources.facts)
    detail = "" if delivery else row.status.detail
    texts = dict.fromkeys(_ask_of_the_item(ask.item, detail, sources).strip() for ask in row.asks)
    return _joined(delivery, *texts)


def _ask_of_the_item(item: NeedsYouRow, detail: str, sources: AskSources) -> str:
    """What one item asks. An item that asks the human to look gives `detail`, then the worker's last
    response."""
    match item.ask:
        case "Approve the spec" | "Approve the implementation":
            return _approval(item, sources)
        case "Decide a demoted PR":
            return _joined(_tier_reason(sources.facts), sources.pull_body(item.pr))
        case "Decide":
            return item.text
        case _:
            return _look(detail, sources.facts)


def _ask_of_the_status(row: TaskRow, sources: AskSources) -> str:
    """The whole ask of a row without an item: the issue of a step that only the human can do, the commands
    that finish a merged task, or what `_look` gives."""
    if row.status.label == "Your step":
        return _joined(sources.issue_body)
    if row.status.label == _MERGED_YOUR_STEP and sources.facts.delivery is not None:
        return _delivery_part(row, sources.facts)
    return _look(row.status.detail, sources.facts)


def _delivery_part(row: TaskRow, facts: BranchFacts) -> str:
    """The description line of a row whose branch has an open delivery, then the commands that finish the
    merged task when the row waits for the human's step. Empty for a row without an open delivery."""
    task = facts.delivery
    if task is None:
        return ""
    commands = task.commands if row.status.label == _MERGED_YOUR_STEP else ()
    return _joined(row.status.detail, *map(fenced, commands))


def _approval(item: NeedsYouRow, sources: AskSources) -> str:
    """The worker's last response when its turn ended at the approval stop of the item's PR, and
    otherwise the body of the PR."""
    last = sources.facts.last_turn
    if last is not None and approval_pr(last.turn_end_line) == item.pr:
        return _joined(last.text)
    return _joined(sources.pull_body(item.pr))


def _look(detail: str, facts: BranchFacts) -> str:
    """The detail, then the worker's last response."""
    return _joined(detail, "" if facts.last_turn is None else facts.last_turn.text)


def _tier_reason(facts: BranchFacts) -> str:
    """The reason of the branch's newest tier change."""
    return "" if facts.tier is None else facts.tier.reason


def _facts_of(board: ProjectBoard, row: TaskRow) -> BranchFacts:
    """The facts of the row's branch, and empty facts for a branch that the board did not read."""
    branches = board.facts.branches | board.facts.other_work_branches
    return branches.get(row.branch, BranchFacts(branch=row.branch))


def _issue_body(board: ProjectBoard, row: TaskRow) -> str:
    return next((item.issue.body for item in board.backlog if item.issue.number == row.issue), "")


class _TaskReads:
    """The reads of each task of one run, with the problems that they found. A failed read leaves its
    part out of the task, and keeps the task."""

    def __init__(self, connection: Connection, seen: SeenProcesses, now: datetime) -> None:
        self.connection, self.seen, self.now = connection, seen, now
        self.problems: list[InboxProblem] = []
        self._runs: dict[str, GateRun] = {}
        self._caller = os.environ.get(CALLER_SESSION_VARIABLE)

    def task(self, board: ProjectBoard, row: TaskRow) -> WaitingTask:
        facts = _facts_of(board, row)
        return WaitingTask(
            task=task_id(row),
            row=row,
            primary_checkout=board.project.primary_checkout,
            session_id=facts.session,
            whole_ask=whole_ask(row, AskSources(facts, partial(self._pull_body, board), _issue_body(board, row))),
            remote_control_url=self._remote_control_url(board.project.repo, facts.session),
            interactive_session=self._interactive_session(board, row),
        )

    def _pull_body(self, board: ProjectBoard, pr: int | None) -> str:
        """The body of the PR through the GitHub cache, or empty when the read fails."""
        if pr is None:
            return ""
        try:
            return self._run(board).read(PULL_REQUEST, str(pr)).body
        except YesMergeError as error:
            problem = PULL_BODY_PROBLEM.format(pr=pr, error=error)
            self.problems.append(InboxProblem(repo=board.project.repo, kind="task", problem=problem))
            return ""

    def _run(self, board: ProjectBoard) -> GateRun:
        """The run that reads GitHub for the project of `board`, made at its first use."""
        repo = board.project.repo
        if repo not in self._runs:
            self._runs[repo] = new_run(self.connection, board.project, cached=True)
        return self._runs[repo]

    def _remote_control_url(self, repo: str, session_id: str | None) -> str | None:
        """The Remote Control link of the session, or None without a session, when the session has no
        link, or when its file cannot be read."""
        if session_id is None:
            return None
        try:
            found = claude.remote_control_id(session_id)
        except (YesMergeError, OSError, UnicodeError) as error:
            problem = REMOTE_CONTROL_PROBLEM.format(session_id=session_id, error=error)
            self.problems.append(InboxProblem(repo=repo, kind="task", problem=problem))
            return None
        return None if found is None else session_link(found).url

    def _interactive_session(self, board: ProjectBoard, row: TaskRow) -> InteractiveSession | None:
        """The interactive session that works in the row's worktree, the calling session among them, as
        the runner's search finds it."""
        if row.worktree is None or board.config is None:
            return None
        work_item = _facts_of(board, row).work_item
        leases = [] if work_item is None else leases_of(self.connection, work_item.id)
        search = InteractiveSearch(self.seen, self.now, board.config.runner.job_command_markers, left_out=None)
        found = interactive_session_in_the_worktree(row.worktree, leases, search)
        if found is None:
            return None
        return InteractiveSession(
            session_id=found.session_id,
            calling=found.session_id == self._caller,
            remote_control_url=self._remote_control_url(board.project.repo, found.session_id),
        )


def _joined(*parts: str) -> str:
    """The parts that hold text, each without its outer blank lines, a blank line between two."""
    return _PART_BREAK.join(filter(None, map(str.strip, parts)))
