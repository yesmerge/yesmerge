"""`yesmerge runner launch`: start a worker on one branch now. The command waits for the runner's
lock, refuses what a pass refuses, claims the branch before it stops a session or runs stage A, runs
stage A in the branch's worktree, refuses a worktree whose session would not load the plugin once
the guard's entry is gone from the user settings file, starts the worker with `claude --bg` on the model of `[runner]
worker_model` and with the prompt of the branch's kind, and binds the lease once the session list
shows the worker. It acts on the project whose repository holds the current folder. A pass launches
each branch through `start`. A launch runs the pacing rule after the memory check. Outside a dry
run, each refusal by the worker cap, the memory check, the relaunch cap or the pacing rule opens a
launch block. While the block of a worker that failed on its sign-in token is open, every launch
refuses, until the runner pass ends the block."""

import os
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Literal

from yesmerge import workers
from yesmerge.cli import plugin_check
from yesmerge.cli.answers import read_human_marks
from yesmerge.cli.approvals import live_issue_read, resolution_of
from yesmerge.cli.backlog_line import daily_cap_reason
from yesmerge.cli.board_facts import SeenProcesses, board_facts, newest_lease_with_transcript
from yesmerge.cli.deliveries import owner_lives
from yesmerge.cli.error_log import PassErrors
from yesmerge.cli.gate import new_run
from yesmerge.cli.lease import bind_a_late_worker, naming_the_holder
from yesmerge.cli.machine_reading import machine_reading
from yesmerge.cli.runner_lock import runner_lock
from yesmerge.cli.sessions import rest_began_at_turn_end
from yesmerge.cli.usage import pacing_now
from yesmerge.cli.work import find_or_create_worktree
from yesmerge.cli.work_items import work_item_of_branch
from yesmerge.cli.worker_sessions import archive_new_worker
from yesmerge.cli.worker_start import WorkerStart, worker_start
from yesmerge.config import MachineConfig, load_machine_config
from yesmerge.domain.approvals import covering_kinds
from yesmerge.domain.backlog import URGENT_LABEL, parse_body
from yesmerge.domain.board import answers_the_stop, is_human_stop, wanting_a_yes
from yesmerge.domain.direction import DIRECTION_LABEL
from yesmerge.domain.display import local_time
from yesmerge.domain.kinds import backlog_issue
from yesmerge.domain.leases import (
    CALLER_SESSION_VARIABLE,
    IDLE_INTERACTIVE_TAKEOVER,
    LAUNCH_FAILED,
    RUNNER_WORKER,
    START_OUTCOME_UNKNOWN,
    Holder,
    stale_lease_reason,
    takeover,
)
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, WORKER_ROLE
from yesmerge.domain.runner import (
    RELAUNCHES_PER_DAY,
    after_wait_end,
    machine_refusal,
    relaunch_limit,
)
from yesmerge.domain.turn_end import TurnEndLine, approval_pr, standing_turn_end_line
from yesmerge.domain.wedge import at_rest
from yesmerge.models import ClaudeSession, Project, YesMergeError
from yesmerge.models.approvals import ApprovalResolution
from yesmerge.models.board import BoardFacts
from yesmerge.models.github import Comment, DiffComment, NamedItemState
from yesmerge.models.launch_notes import LaunchNote, LaunchNoteKind
from yesmerge.models.usage import BRANCH_CAUSES, LaunchBlockScope, LaunchCause
from yesmerge.models.work import BranchLease, Claim, Lease, LeaseEnd, LeaseHeldError, WorkItem
from yesmerge.names import TOOL_NAME
from yesmerge.origins import claude, github, transcripts
from yesmerge.origins.claude import BackgroundWorker
from yesmerge.origins.git import git_folder, primary_checkout, worktree_of_branch
from yesmerge.project import ProjectConfig, default_branch_of, load_project_config
from yesmerge.project.commands import run_step
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.deliveries import open_deliveries_of_project
from yesmerge.store.human_answers import newest_answer
from yesmerge.store.launch_notes import find_launch_note, put_launch_note, settle_launch_note
from yesmerge.store.projects import registered_project
from yesmerge.store.runner_errors import log_runner_error
from yesmerge.store.usage import newest_launch_block, open_launch_block
from yesmerge.store.work import (
    bind_lease,
    claim,
    end_lease,
    find_open_work_item,
    leases_of,
    open_lease_of_branch,
)

#: How many times, and how far apart, the launch reads the session list for the worker it started.
_BIND_READS = 15
_BIND_READ_INTERVAL_SECONDS = 2.0
STOP_FAILED = f"{LAUNCH_FAILED}the holder could not be stopped"
#: The settings file of the branch's worker, in the git folder of the branch's worktree. The worker's
#: session reads the file after `claude --bg` returns, and the file goes when `git worktree remove`
#: removes the worktree. `yesmerge uninstall` removes the file of a worktree that stayed.
WORKER_SETTINGS_NAME = f"{TOOL_NAME}-worker-settings.json"
#: The machine's launch block of a worker that failed on its sign-in token.
SIGN_IN_BLOCK = LaunchBlockScope(cause="sign_in", project_id=None, branch=None)
#: The options of a `claude` command that runs one prompt and exits, with no human in the session.
PRINT_OPTIONS = frozenset({"-p", "--print"})


class LaunchRefusedError(YesMergeError):
    """A refusal of a cause of a launch block. `scope` names the block that the refusal holds open."""

    def __init__(self, message: str, scope: LaunchBlockScope) -> None:
        super().__init__(message)
        self.scope = scope


class MachineRefusalError(LaunchRefusedError):
    """A refusal of a machine cause, which refuses every further launch of a pass too."""


@dataclass(frozen=True)
class Launch:
    """What every step of one launch reads."""

    connection: Connection
    project: Project
    config: ProjectConfig
    machine: MachineConfig
    branch: str
    now: datetime
    #: None in a dry run, which writes nothing, stops no session and starts no worker.
    worker: WorkerStart | None
    #: The model of the worker, which the pacing rule reads in a dry run too.
    model: str
    #: The board of the pass. A launch alone reads the board when a holder's turn-end line needs it.
    board: BoardFacts | None = None
    #: True for `yesmerge runner launch` and the dashboard's Start now, whose new input passes the
    #: hour window of the relaunch cap.
    by_hand: bool = False
    #: The error log of the pass, which logs one line for every failure of the pass that cannot reach
    #: GitHub. A launch by hand logs into an error log of its own.
    errors: PassErrors = field(default_factory=PassErrors)

    @property
    def timeout(self) -> float:
        return self.machine.call_timeout_seconds

    @cached_property
    def wanting_a_yes(self) -> frozenset[int]:
        """The open PRs whose gate's approval check fails, as the board reads them."""
        facts = (
            self.board
            if self.board is not None
            else board_facts(new_run(self.connection, self.project, cached=False), SeenProcesses.read(self.timeout))
        )
        return wanting_a_yes(facts)


@dataclass(frozen=True)
class _BranchStart:
    """How a launch starts the branch: the kind of the start and the worker's prompt. A backlog issue
    starts an untiered work item, and the head branch of an open PR has its work item already. An
    urgent backlog issue passes the daily cap. A resumed worker gets the comments of the branch's
    backlog `issue` and of its open `pull`."""

    kind: Literal["backlog issue", "open PR"]
    prompt: str
    urgent: bool = False
    issue: int | None = None
    pull: int | None = None
    #: When the After wait of the backlog issue ended, as `after_wait_end` reads it. None for an issue
    #: without an After line, while an item of the line is open, and for a branch that is no backlog branch.
    after_wait_ended_at: datetime | None = None


def launch(branch: str, prompt: str | None) -> int:
    """Launch a worker on the branch with the prompt of the branch's kind, or with `prompt` in its
    place, or refuse and say why."""
    return launch_in(primary_checkout(Path.cwd(), load_machine_config().call_timeout_seconds), branch, prompt)


def launch_in(checkout: Path, branch: str, prompt: str | None) -> int:
    """`launch` for the project whose primary checkout is `checkout`, as the dashboard's Start now
    runs it from a folder of its own. Every launcher waits here for the runner's lock."""
    machine = load_machine_config()
    config = load_project_config(checkout)
    worker = worker_start(checkout, config.runner, machine.call_timeout_seconds)
    with runner_lock(wait=True), open_database() as connection, naming_the_holder():
        project = registered_project(connection, checkout)
        now = datetime.now(UTC)
        start(Launch(connection, project, config, machine, branch, now, worker, worker.model, by_hand=True), prompt)
    return 0


def start(run: Launch, prompt: str | None) -> str:
    """Refuse the branch on every refusal of a pass, or claim it and start its worker, and say what
    the launch did. A dry run says what the launch would do after the refusals."""
    worktree = worktree_of_branch(run.project.primary_checkout, run.branch, run.timeout)
    _refuse_the_primary_checkout(run, worktree)
    begin = _start_of_branch(run)
    request, resume = _claim_or_refuse(run, begin, worktree)
    ended = "" if request.ends is None else f" after ending lease {request.ends.lease.id}: {request.ends.reason}"
    resuming = "" if resume is None else f", resuming session {resume}"
    if run.worker is None:
        return f"would open a lease for the runner{ended}{resuming}"
    lease = claim(run.connection, request)
    print(f"{run.branch}: opened lease {lease.id} for the runner{ended}")
    for session_id in _sessions_to_stop(request, resume):
        _stop_a_live_session(run, lease, session_id)
    with _ending_a_failed_launch(run, lease):
        worktree = _stage_a(run, run.worker.environment)
        plugin_check.refuse_without_plugin(worktree, run.worker.plugin_check_environment, run.timeout)
        new_comments = _comments_since_the_last_prompt(run, begin, resume)
        all_new_comments = [comment for comments in new_comments.values() for comment in comments]
        marks = read_human_marks(run.connection, run.machine.human_account(), all_new_comments)
        task_prompt = workers.after_the_new_comments(new_comments, begin.prompt if prompt is None else prompt, marks)
        worker = BackgroundWorker(
            name=run.branch,
            prompt=task_prompt,
            resume=resume,
            folder=worktree,
            environment=run.worker.host_environment,
            settings=workers.SETTINGS_FILE,
            variables=run.worker.variables,
            session_settings=git_folder(worktree, run.timeout) / WORKER_SETTINGS_NAME,
            model=run.model,
            effort=EFFORT_OF_ROLE[WORKER_ROLE],
        )
        short_id = claude.start_background(worker, run.timeout)
    print(f"{run.branch}: started worker {short_id}{resuming}")
    session_id = _bind(run, lease, short_id)
    archive_new_worker(session_id, worktree)
    settle_launch_note(run.connection, run.project.id, run.branch)
    print(f"{run.branch}: lease {lease.id} is bound to session {session_id}")
    return f"launched worker {short_id} in lease {lease.id}"


def _claim_or_refuse(run: Launch, begin: _BranchStart, worktree: Path | None) -> tuple[Claim, str | None]:
    """The claim of the branch, and the session a relaunch resumes. Refuses the launch on every
    refusal of a pass, and a refusal of the daily cap, the relaunch cap, the machine or the pacing
    rule writes its launch note first. A machine and a pacing rule that both pass settle a throttled
    note. Refuses the launch also while a delivery of
    the branch's PR runs, while another interactive session works in the branch's `worktree`, and
    while a worker's failed sign-in holds back every launch, which writes no launch note."""
    note = find_launch_note(run.connection, run.project.id, run.branch)
    if note is not None and note.kind == "capped":
        raise YesMergeError(
            f"{run.branch} carries a capped launch note: {note.reason}\n"
            f'  only the human clears it  yesmerge note clear {run.branch} --reason "<why>"\n'
            f"  or, inside a Claude session, quote the human's message  yesmerge note clear {run.branch} "
            f'--reason "<why>" --quote "<the human\'s whole message>"'
        )
    item = (
        find_open_work_item(run.connection, run.project.id, run.branch)
        if begin.kind != "open PR"
        else work_item_of_branch(run.connection, run.project, run.branch)
    )
    if item is None and begin.kind == "backlog issue" and not begin.urgent:
        _refuse_over_the_daily_cap(run)
    leases = [] if item is None else leases_of(run.connection, item.id)
    if item is not None:
        _refuse_a_running_delivery(run, item)
    seen = SeenProcesses.read(run.timeout)
    held = open_lease_of_branch(run.connection, run.project.id, run.branch)
    end = None if held is None else _end_of_the_holder(run, held, seen, begin.pull)
    _refuse_an_interactive_session_in_the_worktree(run, worktree, seen, leases)
    if leases:
        _refuse_over_the_relaunch_cap(run, leases, begin.after_wait_ended_at)
    _refuse_until_a_sign_in_passes(run)
    _refuse_a_busy_machine(run, seen)
    _refuse_by_the_pacing_rule(run)
    note = find_launch_note(run.connection, run.project.id, run.branch)
    if note is not None and note.kind == "throttled" and run.worker is not None:
        settle_launch_note(run.connection, run.project.id, run.branch)
    request = Claim(
        project_id=run.project.id,
        branch=run.branch,
        session_id=None,
        acquired_by="runner",
        at=run.now,
        untiered=begin.kind == "backlog issue",
        ends=end,
    )
    return request, _resumed_session(leases)


def _refuse_a_running_delivery(run: Launch, item: WorkItem) -> None:
    """Refuse the branch while a `yesmerge deliver` of its PR runs, so that the PR has one deliverer.
    A delivery whose process has ended holds nothing, so a worker resumes a delivery that stopped."""
    for row in open_deliveries_of_project(run.connection, run.project.id):
        if row.work_item_id == item.id and owner_lives(row, run.timeout):
            raise YesMergeError(
                f"{run.branch}: `yesmerge deliver {row.pr_number}` runs as process {row.owner_pid}, and that "
                "delivery carries the PR"
            )


def _refuse_the_primary_checkout(run: Launch, worktree: Path | None) -> None:
    """Refuse the branch when its worktree is the project's primary checkout, because a worker never
    runs in the primary checkout."""
    checkout = run.project.primary_checkout
    if worktree is not None and worktree.resolve() == checkout.resolve():
        default_branch = default_branch_of(run.config.project, checkout, run.timeout)
        raise YesMergeError(
            f"{run.branch} is checked out in the primary checkout {checkout}; switch the primary checkout back to "
            f"{default_branch} before a worker can start"
        )


@dataclass(frozen=True)
class InteractiveSearch:
    """What the search for an interactive session in a worktree reads, beside the worktree and the
    leases of its work item."""

    seen: SeenProcesses
    now: datetime
    #: The `[runner] job_command_markers` of the project.
    markers: Sequence[str]
    #: The session that the search leaves out, such as the session that calls a launch. None leaves
    #: out no session.
    left_out: str | None


def interactive_session_in_the_worktree(
    worktree: Path, leases: Sequence[Lease], search: InteractiveSearch
) -> ClaudeSession | None:
    """The live interactive session other than `search.left_out` that works in the worktree, or None.
    An interactive session that holds no lease shows only in the session list and in its transcript.
    A print session, such as a reviewer that a worker starts, lists as interactive too, and counts for
    nothing. So does a session at rest whose newest lease of the work item's `leases` the supervisor
    step ended as an idle interactive holder."""
    worktree = worktree.resolve()
    since = search.now - transcripts.RECENT_WORK_WINDOW
    seen = search.seen
    commands = {row.pid: row.command for row in seen.table}
    left_idle = _left_idle_by_the_supervisor(leases)
    return next(
        (
            session
            for session in seen.sessions
            if session.kind == "interactive"
            and session.session_id != search.left_out
            and claude.has_live_process(session)
            and not _is_print_session(session, commands)
            and not (session.session_id in left_idle and at_rest(session, seen.table, search.markers))
            and _works_in(session, worktree, since)
        ),
        None,
    )


def _refuse_an_interactive_session_in_the_worktree(  # noqa: PLR0913
    run: Launch, worktree: Path | None, seen: SeenProcesses, leases: Sequence[Lease]
) -> None:
    """Refuse the branch while a live interactive session other than the caller works in its
    worktree, as `interactive_session_in_the_worktree` finds it."""
    if worktree is None:
        return
    search = InteractiveSearch(
        seen, run.now, run.config.runner.job_command_markers, os.environ.get(CALLER_SESSION_VARIABLE)
    )
    working = interactive_session_in_the_worktree(worktree, leases, search)
    if working is not None:
        raise YesMergeError(
            f"{run.branch}: the interactive session {working.session_id} works in the worktree {worktree.resolve()}\n"
            f"  that session claims the branch with  yesmerge work start {run.branch}, or it ends, before a worker "
            "can start"
        )


def _left_idle_by_the_supervisor(leases: Sequence[Lease]) -> frozenset[str]:
    """The sessions whose newest lease of `leases`, oldest first, ended as an idle interactive
    holder."""
    newest = {lease.session_id: lease for lease in leases if lease.session_id is not None}
    return frozenset(session for session, lease in newest.items() if lease.end_reason == IDLE_INTERACTIVE_TAKEOVER)


def _is_print_session(session: ClaudeSession, commands: Mapping[int, str]) -> bool:
    """Whether the command of the session's process, in `commands` by pid, runs one prompt and exits."""
    command = "" if session.pid is None else commands.get(session.pid, "")
    return bool(PRINT_OPTIONS.intersection(command.split()))


def _works_in(session: ClaudeSession, worktree: Path, since: datetime) -> bool:
    """Whether the session's listed folder, the folder it works in now, or a folder it worked in at
    `since` or later lies inside the resolved `worktree`. The transcript is read only when the
    listed folder lies outside."""
    if session.cwd.resolve().is_relative_to(worktree):
        return True
    folders = transcripts.folders_worked_in(session.session_id, since)
    return any(folder.resolve().is_relative_to(worktree) for folder in folders)


def _start_of_branch(run: Launch) -> _BranchStart:
    """The start of the branch by its kind. When the branch's open PR holds the human's yes, the
    paragraph of the yes goes before the prompt, so that the worker delivers the PR. The paragraph
    names the issue that holds the yes, when the yes is on an issue."""
    begin = _start_by_kind(run)
    if begin.pull is None:
        return begin
    yes = _standing_yes(run)
    if yes is None:
        return begin
    issue_name = None if yes.issue is None else yes.issue.name_in(run.project.repo)
    return replace(begin, prompt=f"{workers.standing_yes_paragraph(begin.pull, issue_name)}\n\n{begin.prompt}")


def _standing_yes(run: Launch) -> ApprovalResolution | None:
    """The yes that the PR of the branch's open work item holds, its own or one on an issue above it,
    under no hold, from a live walk of the issues above the PR. None stands for no yes, and a walk that
    fails gives no yes. While `approve_every_pr` is true, a yes on an issue gives no yes, because it
    covers no PR."""
    item = find_open_work_item(run.connection, run.project.id, run.branch)
    if item is None:
        return None
    try:
        resolution = resolution_of(run.connection, item, live_issue_read(run.timeout))
    except YesMergeError as error:
        run.errors.log(
            run.project.repo, f"{run.branch}: the approval stays unread, so the worker starts without the yes: {error}"
        )
        return None
    return resolution if resolution.kind in covering_kinds(run.config.tiers.approve_every_pr) else None


def _start_by_kind(run: Launch) -> _BranchStart:
    """The branch as the branch of an open backlog issue, or as the head branch of an open PR, in that
    order. Refuses a branch of neither kind, and a branch whose every PR closed, as a live read tells."""
    pulls = github.branches(run.project.repo, [run.branch], run.timeout)[run.branch].pull_requests
    if pulls and all(pull.closed_at is not None for pull in pulls):
        raise YesMergeError(f"{run.branch}: its PR #{pulls[0].number} is no longer open")
    open_prs = [pull for pull in pulls if pull.closed_at is None]
    open_pr_number = open_prs[0].number if open_prs else None
    issue = backlog_issue(run.branch)
    if issue is not None and (start := _backlog_start(run, issue, open_pr_number)) is not None:
        return start
    if open_prs:
        prompt = workers.resumed_pull_request_prompt(open_prs[0], run.branch)
        return _BranchStart("open PR", prompt, pull=open_pr_number)
    raise YesMergeError(f"{run.branch} is no backlog/<n> of an open issue and no head branch of an open PR")


def _backlog_start(run: Launch, number: int, open_pr_number: int | None) -> _BranchStart | None:
    """A backlog start, which reads no label of issue `number` for a tier and has no intake, or None
    when the issue closed or is a PR. A direction issue gets the prompt of a direction issue. An issue
    with the urgent label passes the daily cap. `open_pr_number` names the open PR of the branch, if any."""
    issue = github.issue(run.project.repo, number, run.timeout)
    if issue.state != "open" or issue.pull_request:
        return None
    after = {item: github.named_item(run.project.repo, item, run.timeout) for item in parse_body(issue.body).after}
    ended_at = after_wait_end(after.values())
    if DIRECTION_LABEL in issue.labels:
        prompt = workers.direction_issue_prompt(number, issue, run.branch)
        return _BranchStart("backlog issue", prompt, issue=number, pull=open_pr_number, after_wait_ended_at=ended_at)
    named: dict[int, NamedItemState] = {item: github.state_of_named_item(read) for item, read in after.items()}
    prompt = workers.backlog_issue_prompt(number, issue, run.branch, named)
    return _BranchStart(
        "backlog issue",
        prompt,
        urgent=URGENT_LABEL in issue.labels,
        issue=number,
        pull=open_pr_number,
        after_wait_ended_at=ended_at,
    )


def _end_of_the_holder(  # noqa: PLR0913 -- one model of `seen` and `pull` would serve only this call
    run: Launch, held: BranchLease, seen: SeenProcesses, pull: int | None
) -> LeaseEnd:
    """The end that the claim writes on the branch's open lease: `session-gone` or the end of a
    claim no session took, or the takeover of the runner's own idle worker. A runner's claim is
    first bound to the worker its launch stopped waiting for, so the takeover rule judges that
    worker as any other holder. A stop for the human that a recorded answer on the branch's issue or
    on its open PR `pull` answers is no stop for the human. A holder that the takeover rule protects
    refuses the launch."""
    sessions = seen.sessions
    held = bind_a_late_worker(run.connection, held, sessions, run.machine)
    stale = stale_lease_reason(held, claude.running_session_ids(sessions), run.now, run.machine.lease_bind_timeout())
    if stale is not None:
        return LeaseEnd(lease=held, reason=stale)
    session = next((session for session in sessions if session.session_id == held.session_id), None)
    if session is None or session.pid is None:
        raise LeaseHeldError(held, of_session=False)
    turn_end = standing_turn_end_line(transcripts.response_texts(session.session_id))
    line = None if turn_end is None else turn_end.line
    markers = run.config.runner.job_command_markers
    # Only an approval line needs the board, which a launch outside a pass reads whole.
    wanting = run.wanting_a_yes if line is not None and approval_pr(line) is not None else frozenset[int]()
    holder = Holder(
        lease=held,
        idle=at_rest(session, seen.table, markers),
        turn_end_line=line,
        human_stop=is_human_stop(line, wanting) and not (turn_end is not None and _answered(run, turn_end, pull)),
        rested=run.now - rest_began_at_turn_end(session, turn_end, held.started_at),
    )
    return takeover(holder)


def _answered(run: Launch, turn_end: TurnEndLine, pull: int | None) -> bool:
    """Whether the newest answer of `yesmerge answer` on the issue of the branch `backlog/<n>` or on
    the branch's open PR `pull` answers the worker's stop `turn_end`, as `answers_the_stop` says."""
    numbers = [number for number in (backlog_issue(run.branch), pull) if number is not None]
    answer = newest_answer(run.connection, run.project.id, numbers) if numbers else None
    return answers_the_stop(turn_end, None if answer is None else answer.said_at)


def _refuse_over_the_daily_cap(run: Launch) -> None:
    """Refuse a new backlog work item once the project's daily cap of the runner's starts in the local
    day opened a PR or still run, and write a throttled note that names the next local midnight."""
    reason = daily_cap_reason(run.connection, run.project, run.now)
    if reason is None:
        return
    _put_note(run, "throttled", reason)
    raise YesMergeError(f"{run.branch}: {reason}")


def _refuse_over_the_relaunch_cap(run: Launch, leases: Sequence[Lease], after_wait_ended_at: datetime | None) -> None:
    """Refuse a relaunch by the pass within an hour of the last, unless the After wait of the branch's
    issue ended at `after_wait_ended_at`, after that relaunch started. Refuse the fourth relaunch of the
    local day too, and write a throttled note that names the next local midnight."""
    limit = relaunch_limit(leases, run.now, run.now if run.by_hand else after_wait_ended_at)
    if limit is None:
        return
    reason = (
        f"relaunched {limit.relaunches_today} of {RELAUNCHES_PER_DAY} times today, "
        f"next after {local_time(limit.next_at)}"
    )
    if limit.window == "day":
        _log_the_first_refusal_of_the_day(run, reason)
        _put_note(run, "throttled", reason)
    raise _open_the_block_and_refuse(run, "relaunch_cap", reason, f"{run.branch}: {reason}")


def _log_the_first_refusal_of_the_day(run: Launch, reason: str) -> None:
    """Log the refusal of the day window at level ERROR when the branch does not yet carry a note of
    `reason`, which names the next local midnight. Workers that failed to finish three times in one day
    are a state to fix, and the health step files the line as an issue. A later pass of the same day
    finds that note and logs nothing. A dry run logs nothing."""
    if run.worker is None:
        return
    note = find_launch_note(run.connection, run.project.id, run.branch)
    if note is None or note.reason != reason:
        log_runner_error(run.project.repo, f"{run.branch}: {reason}")


def _refuse_until_a_sign_in_passes(run: Launch) -> None:
    """Refuse the launch while the block of a worker that failed on its sign-in token is open. The
    runner pass ends the block once the sign-in check of the workers passes and the pass has stopped
    the CLI's background host."""
    block = newest_launch_block(run.connection, SIGN_IN_BLOCK)
    if block is not None and block.ended_at is None:
        message = f"{run.branch} waits for a sign-in: {block.reason}; the next runner pass checks the sign-in again"
        raise MachineRefusalError(message, SIGN_IN_BLOCK)


def _refuse_a_busy_machine(run: Launch, seen: SeenProcesses) -> None:
    """Refuse the launch with a throttled note at the worker cap or short of memory."""
    reading = machine_reading(run.connection, run.machine, run.now, seen)
    refusal = machine_refusal(reading, run.machine)
    if refusal is not None:
        _put_note(run, "throttled", refusal.reason)
        raise _open_the_block_and_refuse(
            run, refusal.cause, refusal.reason, f"{run.branch} is throttled: {refusal.reason}"
        )


def _refuse_by_the_pacing_rule(run: Launch) -> None:
    """Refuse the launch with a throttled note when the pacing rule refuses."""
    refusal = pacing_now(run.connection, run.machine.usage, run.model, run.now).refusal
    if refusal is None:
        return
    _put_note(run, "throttled", refusal.reason)
    raise _open_the_block_and_refuse(run, refusal.check, refusal.reason, f"{run.branch} is throttled: {refusal.reason}")


def _open_the_block_and_refuse(run: Launch, cause: LaunchCause, reason: str, message: str) -> LaunchRefusedError:  # noqa: PLR0913
    """The error that refuses the launch for `cause`, after it opens the launch block of `cause`. A
    dry run opens no block."""
    on_branch = cause in BRANCH_CAUSES
    scope = LaunchBlockScope(
        cause=cause, project_id=run.project.id if on_branch else None, branch=run.branch if on_branch else None
    )
    if run.worker is not None:
        open_launch_block(run.connection, scope, reason, run.now)
    return LaunchRefusedError(message, scope) if on_branch else MachineRefusalError(message, scope)


def _comments_since_the_last_prompt(
    run: Launch, begin: _BranchStart, resume: str | None
) -> dict[int, list[Comment | DiffComment]]:
    """The comments on the issue and the PR of `begin` that GitHub dates at or after the last prompt
    of the session that the launch resumes, by item. The session read the items at that prompt, and a
    later comment may have come after the session's last read. A launch that resumes no session gets
    none."""
    last_prompt_at = None if resume is None else transcripts.last_prompt_at(resume)
    if last_prompt_at is None:
        return {}
    newer = {
        number: [comment for comment in comments if comment.created_at >= last_prompt_at]
        for number, comments in _comments_of_the_branch(run, begin).items()
    }
    return {number: comments for number, comments in newer.items() if comments}


def _comments_of_the_branch(run: Launch, begin: _BranchStart) -> dict[int, list[Comment | DiffComment]]:
    """The conversation of the branch's issue, and the conversation and the diff comments of its PR,
    by item, oldest first."""
    comments: dict[int, list[Comment | DiffComment]] = {}
    if begin.issue is not None:
        comments[begin.issue] = [*github.conversation_comments(run.project.repo, begin.issue, run.timeout)]
    if begin.pull is not None:
        comments[begin.pull] = github.pull_request_comments(run.project.repo, begin.pull, run.timeout).oldest_first()
    return comments


def _resumed_session(leases: Sequence[Lease]) -> str | None:
    """The session a relaunch resumes: that of the newest lease whose session has a transcript, when
    that lease is the runner's own worker's. `claude --bg --resume` fails on a session without one."""
    newest = newest_lease_with_transcript(leases)
    return newest.session_id if newest is not None and newest.acquired_by in RUNNER_WORKER else None


def _sessions_to_stop(request: Claim, resume: str | None) -> list[str]:
    """The sessions a launch stops while their processes live: the session it resumes, because
    `claude --bg --resume` starts a copy of a running session, and the session of the runner's own
    worker whose lease the claim ends. A launch resumes no session without a transcript, so the
    two sessions can differ."""
    ended = None if request.ends is None else request.ends.lease
    holder = None if ended is None or ended.acquired_by not in RUNNER_WORKER else ended.session_id
    return list(dict.fromkeys(session for session in (resume, holder) if session is not None))


def _stop_a_live_session(run: Launch, lease: Lease, session_id: str) -> None:
    """Stop the session while its process lives. A stop that fails ends the new lease."""
    sessions = claude.session_list(run.timeout)
    running = next((s for s in sessions if s.session_id == session_id and claude.has_live_process(s)), None)
    if running is None:
        return
    try:
        claude.stop_session(running, run.timeout)
    except YesMergeError as error:
        end_lease(run.connection, lease, STOP_FAILED, datetime.now(UTC))
        raise YesMergeError(f"{run.branch}: {STOP_FAILED}: {error}") from error
    print(f"{run.branch}: stopped session {session_id}")


@contextmanager
def _ending_a_failed_launch(run: Launch, lease: Lease) -> Generator[None]:
    """A failed stage A or dispatch writes a failed note, goes to the error log of `run`, and ends the
    claim as `launch-failed`, or as `START_OUTCOME_UNKNOWN` when the worker may run."""
    try:
        yield
    except YesMergeError as error:
        prefix = START_OUTCOME_UNKNOWN if isinstance(error, claude.StartOutcomeUnknownError) else LAUNCH_FAILED
        reason = f"{prefix}{error}"
        _put_note(run, "failed", str(error))
        run.errors.log(run.project.repo, f"{run.branch}: {reason}")
        end_lease(run.connection, lease, reason, datetime.now(UTC))
        raise


def _stage_a(run: Launch, environment: dict[str, str]) -> Path:
    """The branch's worktree, with the plugin enabled for a branch older than the project's enabling
    commit, then every `[setup]` step in it, in order."""
    checkout = run.project.primary_checkout
    worktree = find_or_create_worktree(checkout, run.branch, run.config.project, run.timeout)
    # The primary checkout may have switched to the branch since `start` checked it.
    _refuse_the_primary_checkout(run, worktree)
    default_branch = default_branch_of(run.config.project, checkout, run.timeout)
    plugin_check.enable_on_an_old_branch(worktree, default_branch, run.timeout)
    for step in run.config.setup.steps:
        run_step(step, worktree, environment=environment)
        print(f"step {step.name}: done")
    return worktree


def _bind(run: Launch, lease: Lease, short_id: str) -> str:
    """Bind the lease to the worker's session once the session list shows the worker's short id.
    The session list can show a new worker before its process. The lease rule keeps the runner's
    lease for the bind timeout while the process is missing, then ends it as `session-gone`."""
    for read in range(_BIND_READS):
        if read:
            time.sleep(_BIND_READ_INTERVAL_SECONDS)
        sessions = claude.session_list(run.timeout)
        worker = next((session for session in sessions if session.short_id == short_id), None)
        if worker is not None:
            bind_lease(run.connection, lease, worker.session_id)
            return worker.session_id
    raise YesMergeError(
        f"the session list does not show worker {short_id}; the sweep binds lease {lease.id} to the worker "
        f"once the list shows it, or bind it now with  yesmerge lease bind {run.branch} --session <its session id>"
    )


def _put_note(run: Launch, kind: LaunchNoteKind, reason: str) -> None:
    if run.worker is None:
        return
    note = LaunchNote(project_id=run.project.id, branch=run.branch, kind=kind, reason=reason, since=run.now)
    put_launch_note(run.connection, note)
