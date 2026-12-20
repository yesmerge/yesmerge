"""The supervisor step of a runner pass, which follows the launches and comes before the launch
notices:
the facts of every subject of the project, a branch with an open work item, an open PR, a launch note
or an open delivery, the state of each, and the state's action. A state past its deadline sends one
notice per subject. Each action, each notice and each error goes to the supervisor log.
A subject whose facts cannot be read, a failed write of the supervisor log and a failed delete of the
notices go to the runner's error log.
A dry run prints each subject's state and what the step would do, and writes nothing."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import TypedDict

from pydantic import BaseModel

from yesmerge.cli.approvals import resolution_of
from yesmerge.cli.backlog import (
    BacklogItem,
    MergedBranch,
    close_the_delivered_issue,
    close_the_finished_parent_of_branch,
    file_issue,
    file_the_after_the_merge_commands,
)
from yesmerge.cli.backlog_line import blocking_items
from yesmerge.cli.board_facts import SeenProcesses, last_turn, last_turn_of_session
from yesmerge.cli.closing import work_item_closing
from yesmerge.cli.error_log import PassErrors, has_github_cause
from yesmerge.cli.gate import GateRun, cached_issue_read
from yesmerge.cli.launch_notices import send_launch_notice
from yesmerge.cli.lease import late_worker_of_branch
from yesmerge.cli.sessions import rest_began
from yesmerge.cli.sweep import has_worktree
from yesmerge.domain import board as board_rules
from yesmerge.domain.after_the_merge import after_the_merge_commands, fenced
from yesmerge.domain.approvals import covering_kinds, standing_yes
from yesmerge.domain.backlog import BacklogBody, parse_body
from yesmerge.domain.deliveries import (
    OBSERVATION_DEADLINE,
    OBSERVATION_HOURS,
    OBSERVATION_SOURCE,
    is_blocking,
    is_stuck,
    production_check_title,
)
from yesmerge.domain.display import pass_line
from yesmerge.domain.inbox import STALLED_AFTER
from yesmerge.domain.kinds import backlog_issue
from yesmerge.domain.launch_notes import FINISHED_OUTCOMES, closed_after_note
from yesmerge.domain.leases import IDLE_INTERACTIVE_TAKEOVER, RUNNER_WORKER, no_worker_started, stale_lease_reason
from yesmerge.domain.markdown import markdown_quote
from yesmerge.domain.supervision import (
    HOLDERS_AT_REST,
    Answer,
    BacklogField,
    DeliveryField,
    HolderField,
    NoteAge,
    NoteField,
    PullRequestField,
    RestedFor,
    State,
    SubjectFacts,
    TierField,
    TurnEndLineField,
    WorkItemField,
    holder_of_session,
    holder_without_session,
    is_runner_worker,
    state_of,
)
from yesmerge.domain.tiers import labelled_auto
from yesmerge.domain.turn_end import DONE_TURN_END_LINE, WAITING_PREFIX, approval_pr, waited_job
from yesmerge.domain.wedge import STALL, at_rest, wedge_verdict
from yesmerge.models import ClaudeSession, ProcessRow, YesMergeError
from yesmerge.models.board import BoardFacts, BoardRow
from yesmerge.models.deliveries import DeliveryFacts, DeliveryStep
from yesmerge.models.github import BacklogIssue
from yesmerge.models.launch_notes import LaunchNote
from yesmerge.models.notice_clocks import SUPERVISOR_KEY_PREFIX, NoticeClock, supervisor_item_key, supervisor_key_branch
from yesmerge.models.notices import Notice, NoticeClass
from yesmerge.models.work import Lease, LeaseChangedError, Outcome, WorkItem, WorkItemChangedError
from yesmerge.notices import send_notice
from yesmerge.origins import claude, git, github
from yesmerge.services.github_cache import PULL_REQUEST
from yesmerge.store.connection import DatabaseError
from yesmerge.store.deliveries import open_deliveries_of_project
from yesmerge.store.launch_notes import clear_launch_note, launch_notes_of_project, put_launch_note, settle_launch_note
from yesmerge.store.logs import LoggedLine, LogLevel, append_log_line
from yesmerge.store.notice_clocks import delete_notice_clocks, notice_clocks_of_project
from yesmerge.store.work import (
    close_work_item,
    end_lease,
    find_open_work_item,
    leases_of,
    open_work_items,
    work_items_of_branch,
)

#: The log of every action and every failed action, `supervisor-<year>-<month>.jsonl`.
SUPERVISOR_LOG = "supervisor"
ENDED_WITHOUT_A_PR = "the worker ended without a PR"
#: Why an open work item closes as dropped when nothing holds it.
NOTHING_HOLDS_THE_ITEM = "no PR, no lease and no worktree"
#: The subject of every line the step prints.
_STEP = "supervisor"
#: A holder that rests this long counts as idle, the row "idle interactive holder".
_IDLE_REST = timedelta(minutes=60)
#: A launch note this old is due its notice, the row "throttled".
_OLD_NOTE = timedelta(hours=24)
#: Work idle this long is due its notice, the rows "PR gone, item open" and "idle work".
_IDLE_WORK = timedelta(hours=24)
#: The states that have no action and no notice. A later task of the plan builds the action of each
#: other state without an action or a notice.
_LEFT_ALONE = frozenset(
    {State.TRIED_BY_THE_PASS, State.DELIVERY_IN_PROGRESS, State.WAITS_FOR_THE_HUMAN, State.CAPPED, State.MOVING}
)
#: The errors of one subject that the step prints before it goes on with the next subject.
_STEP_ERRORS = (YesMergeError, OSError, DatabaseError)
_DONE = "done"
#: The result of an action that found its work done already. The step prints and logs no line for it, because
#: the state, and so the action, holds on every pass until the subject leaves the state.
_NOTHING_DONE = "nothing done"
_NOTICE_SENT = "notice sent"
_NOTICE_FAILED = "a send of the notice failed, as the notices log says"
#: The states whose notice the step logs at level WARNING, because each is a state to watch that the
#: health monitor counts. The step logs the notice of every other state at level INFO.
_WATCHED_STATES = frozenset({State.STALLED_PR, State.WEDGED_AT_A_HUMAN_STOP, State.STUCK_DELIVERY})
#: The errors of a write that found its row changed by another command since the step read the row.
#: The next pass reads the row again and acts on what it finds.
_CHANGED_SINCE_READ = (WorkItemChangedError, LeaseChangedError)


class _ReadFields(TypedDict, total=False):
    """The fields of `SubjectFacts` that the step reads only on a condition."""

    holder: HolderField
    rested_for: RestedFor
    turn_end_line: TurnEndLineField
    wedged: Answer
    note_age: NoteAge
    work_finished_after_note: Answer
    delivery: DeliveryField
    tier: TierField
    moved_within_3_hours: Answer
    issue_waits: Answer
    ended_without_a_pr_before: Answer
    has_worktree: Answer
    worker_started: Answer
    waited_90_minutes: Answer


@dataclass(frozen=True)
class _LongWait:
    """The wait of the row "long wait": the holder's session, the job that its last turn-end line
    names, and when that turn ended."""

    session_id: str
    job: str
    since: datetime


@dataclass(frozen=True)
class PassReads:
    """What the step reads of the pass: the run, the board facts, the board's rows, the branches the
    pass tried to launch or resume, the open issues that carry the label `backlog`, and the pass's
    error log."""

    run: GateRun
    facts: BoardFacts
    rows: Sequence[BoardRow]
    tried: frozenset[str]
    issues: Sequence[BacklogIssue]
    #: How long a runner's lease holds while its worker starts.
    bind_timeout: timedelta
    errors: PassErrors


@dataclass(frozen=True)
class _Subject:
    branch: str
    #: Every work item of the branch, the oldest first.
    items: Sequence[WorkItem]
    item: WorkItem | None
    #: The open lease of the open work item, or None.
    lease: Lease | None
    note: LaunchNote | None
    #: The open PR's number, or None.
    open_pr: int | None
    #: The PR of the branch's newest open delivery, or None.
    delivered_pr: int | None
    facts: SubjectFacts
    #: When the holder's rest began, else when the open work item's newest lease ended, as
    #: `_idle_since` reads it. None without an open work item.
    idle_since: datetime | None
    #: The holder's wait of 90 minutes or more at `GATE: waiting`, or None.
    long_wait: _LongWait | None

    @property
    def name(self) -> str:
        """`#<n>` for a subject with an open PR, the branch for every other subject."""
        return self.branch if self.open_pr is None else f"#{self.open_pr}"

    @cached_property
    def state(self) -> State:
        """The state of the first row of the table whose detection holds for the subject's facts."""
        return state_of(self.facts)

    @property
    def heading(self) -> str:
        """The start of each line the step prints about the subject."""
        return f'{self.name} is "{self.state}"'

    @property
    def notice_key(self) -> str:
        """The key of the subject's notice in its state."""
        return supervisor_item_key(self.state, self.branch)

    @property
    def open_item(self) -> WorkItem:
        if self.item is None:
            raise YesMergeError(f"{self.branch} has no open work item")
        return self.item

    @property
    def open_lease(self) -> Lease:
        if self.lease is None:
            raise YesMergeError(f"{self.branch} has no open lease")
        return self.lease


@dataclass(frozen=True)
class _Done:
    """What an action did, as a line in the past tense, and the result and the level of its log line.
    An action that returns logs at level INFO, except the notice of a watched state, at level WARNING.
    A failed send of a notice keeps the level of its state, because the notices log holds the error of
    that send."""

    said: str
    result: str = _DONE
    level: LogLevel = "INFO"


@dataclass(frozen=True)
class _Action:
    """A state's action: what it does, as a dry run names it, and the function that does it."""

    does: str
    act: Callable[[GateRun, _Subject], _Done]


class _LogLine(BaseModel):
    project: str
    branch: str
    state: State
    action: str
    result: str


class SupervisorLogLine(LoggedLine):
    """A line of the supervisor log as a reader reads it: the project, the branch, the state of the
    branch and the result of the action. The state is text, so that a line of a state that a later
    version renamed still reads."""

    project: str
    branch: str
    state: str
    result: str


def supervise(reads: PassReads, *, dry_run: bool) -> None:
    """Take the state of every subject of the project and run the state's action or send its due
    notice, or with `dry_run` print each subject's state and what the step would do. A subject whose
    facts cannot be read is printed and logged, the failure of an action is logged, and the step goes on
    with the next subject.
    Last, delete the notice of each state that a subject left."""
    gathered = _SharedReads(reads)
    computed: set[str] = set()
    unread: set[str] = set()
    for branch in gathered.subject_branches():
        try:
            subject = gathered.subject(branch)
        except _STEP_ERRORS as error:
            failure = f"{branch}: could not read its facts: {error}"
            if dry_run:
                pass_line(_STEP, failure)
            else:
                _report_failure(reads, failure)
            unread.add(branch)
            continue
        computed.add(subject.notice_key)
        action = _action_of(subject, gathered.notified, reads.run.now)
        if dry_run:
            pass_line(_STEP, f"{subject.heading}: {_dry_run_text(subject.state, action)}")
        elif action is not None:
            _act(reads, subject, action)
    if not dry_run:
        left = {key for key in gathered.supervisor_notice_keys - computed if supervisor_key_branch(key) not in unread}
        _delete_the_notices(reads, left)


def _action_of(subject: _Subject, notified: frozenset[str], now: datetime) -> _Action | None:
    """The action of the subject's state, else the sending of its notice when the state's deadline
    passed and its notice did not go out yet. None when the step leaves the subject alone."""
    action = _ACTIONS.get(subject.state)
    if action is not None:
        return action
    rule = _NOTICE_RULES.get(subject.state)
    if rule is None or subject.notice_key in notified or not rule.deadline_passed(subject, now):
        return None
    return _SEND_THE_NOTICE


def _act(reads: PassReads, subject: _Subject, action: _Action) -> None:
    run = reads.run
    try:
        done = action.act(run, subject)
    except _STEP_ERRORS as error:
        done = _Done(said=f"could not {action.does}: {error}", result=str(error), level=_level_of(error))
    if done.result == _NOTHING_DONE:
        return
    pass_line(_STEP, f"{subject.heading}: {done.said}")
    line = _LogLine(
        project=run.project.repo, branch=subject.branch, state=subject.state, action=action.does, result=done.result
    )
    try:
        append_log_line(SUPERVISOR_LOG, datetime.now(UTC), done.level, line)
    except OSError as error:
        _report_failure(reads, f"{subject.name}: could not write the supervisor log: {error}")


def _level_of(error: Exception) -> LogLevel:
    """WARNING for a GitHub failure that the runner's error log logs in one line per pass. WARNING also
    for a write that found its row changed since the step read the row. ERROR for every other failure."""
    if isinstance(error, _CHANGED_SINCE_READ) or has_github_cause(str(error)):
        return "WARNING"
    return "ERROR"


def _dry_run_text(state: State, action: _Action | None) -> str:
    if action is not None:
        return f"would {action.does}"
    return "nothing to do" if state in _LEFT_ALONE or state in _NOTICE_RULES else "no action yet"


def _delete_the_notices(reads: PassReads, item_keys: set[str]) -> None:
    """Delete the notices of the states that their subjects left, so that a later return of a subject
    to the state sends a new notice."""
    try:
        delete_notice_clocks(reads.run.connection, reads.run.project.id, item_keys)
    except DatabaseError as error:
        _report_failure(reads, f"could not delete the notices of the states that their subjects left: {error}")


def _report_failure(reads: PassReads, failure: str) -> None:
    """Print the failure of the step and write it to the pass's error log."""
    pass_line(_STEP, failure)
    reads.errors.log(reads.run.project.repo, f"the supervisor: {failure}")


class _SharedReads:
    """What the facts of every subject share, each read once, after the pass's launches."""

    def __init__(self, reads: PassReads) -> None:
        self.reads, self.run = reads, reads.run
        connection, project_id = self.run.connection, self.run.project.id
        self.open_pulls = {pull.head_branch: pull for pull in reads.facts.open_pull_requests}
        self.notes = {note.branch: note for note in launch_notes_of_project(connection, project_id)}
        self.deliveries = open_deliveries_of_project(connection, project_id)
        self.open_items = {item.branch: item for item in open_work_items(connection, project_id)}
        notices = [row for row in notice_clocks_of_project(connection, project_id) if _is_a_supervisor_notice(row)]
        self.supervisor_notice_keys = frozenset(row.item_key for row in notices)
        #: The keys of the notices that went out.
        self.notified = frozenset(row.item_key for row in notices if row.notified_at is not None)

    def subject_branches(self) -> list[str]:
        """The branches with an open work item, an open PR, a launch note or an open delivery."""
        deliveries = {row.branch for row in self.deliveries}
        return sorted({*self.open_items, *self.open_pulls, *self.notes, *deliveries})

    @cached_property
    def seen(self) -> SeenProcesses:
        """The sessions and the processes after the pass's stops and launches, as one read saw them."""
        return SeenProcesses.read(self.run.timeout)

    @cached_property
    def sessions(self) -> dict[str, ClaudeSession]:
        return {session.session_id: session for session in self.seen.sessions}

    @cached_property
    def worktrees(self) -> dict[str, Path]:
        return git.worktrees(self.run.project.primary_checkout, self.run.timeout)

    @property
    def process_table(self) -> Sequence[ProcessRow]:
        return self.seen.table

    @cached_property
    def wanting_a_yes(self) -> frozenset[int]:
        return board_rules.wanting_a_yes(self.reads.facts)

    def subject(self, branch: str) -> _Subject:
        connection, run = self.run.connection, self.run
        items = work_items_of_branch(connection, run.project.id, branch)
        item = self.open_items.get(branch)
        note = self.notes.get(branch)
        # An open item answers only for its own PR, never for the PR of an earlier item of the branch.
        items_naming_the_pr = items if item is None else [item]
        pull_request, read_fields = self._pull_request(branch, items_naming_the_pr)
        backlog, backlog_fields = self._backlog(branch, items)
        read_fields.update(backlog_fields)
        lease = holder = idle_since = long_wait = None
        if item is not None:
            leases = leases_of(connection, item.id)
            lease = next((lease for lease in leases if lease.ended_at is None), None)
            holder, holder_fields = self._holder(branch, leases, lease)
            read_fields.update(holder_fields)
            # The read condition of `waited_90_minutes` in `read_fields` of `domain/supervision.py`.
            if holder_fields.get("turn_end_line") == TurnEndLineField.WAITING:
                long_wait = self._long_wait(holder)
                read_fields["waited_90_minutes"] = _answer(long_wait is not None)
            # The read condition of `has_worktree` and `worker_started` in `read_fields` of `domain/supervision.py`.
            if pull_request == PullRequestField.NONE and holder_fields.get("holder") == HolderField.NONE:
                read_fields["has_worktree"] = _answer(has_worktree(self.worktrees, branch))
                read_fields["worker_started"] = _answer(not no_worker_started(leases))
            resting = holder if holder_fields.get("holder") in HOLDERS_AT_REST else None
            idle_since = _idle_since(item, leases, resting)
        if note is not None:
            read_fields.update(_note_facts(note, items, run.now))
        facts = SubjectFacts(
            work_item=WorkItemField.NONE if item is None else WorkItemField.OPEN,
            pull_request=pull_request,
            backlog=backlog,
            note=NoteField.NONE if note is None else NoteField(note.kind),
            tried_by_this_pass=_answer(branch in self.reads.tried),
            **read_fields,
        )
        open_pull = self.open_pulls.get(branch)
        open_pr = None if open_pull is None else open_pull.number
        return _Subject(
            branch=branch,
            items=items,
            item=item,
            lease=lease,
            note=note,
            open_pr=open_pr,
            delivered_pr=self._delivered_pr(branch),
            facts=facts,
            idle_since=idle_since,
            long_wait=long_wait,
        )

    def _long_wait(self, holder: ClaudeSession | None) -> _LongWait | None:
        """The wait of the live `holder` when the newest turn of its own session ended at
        `GATE: waiting` `STALL` or more ago, and no model response came after that turn. Else None, also
        without a live holder, such as a lease that holds for its starting worker."""
        if holder is None:
            return None
        turn = last_turn_of_session(holder.session_id)
        if turn is None or not turn.last_response or not turn.turn_end_line.startswith(WAITING_PREFIX):
            return None
        if self.run.now - turn.at < STALL:
            return None
        return _LongWait(session_id=holder.session_id, job=waited_job(turn.turn_end_line), since=turn.at)

    def _pull_request(self, branch: str, items: Sequence[WorkItem]) -> tuple[PullRequestField, _ReadFields]:
        """The state of the branch's PR: the open PR, else the PR of the branch's open delivery, else
        the newest PR that `items` names. A delivery is read only for a merged PR and for a PR that
        is gone from GitHub."""
        open_pull = self.open_pulls.get(branch)
        if open_pull is not None:
            moved = self.run.now - self._moved_at(branch, open_pull.updated_at) < STALLED_AFTER
            tier = _tier_field(any(row.tier == "auto" for row in self.reads.rows if row.branch == branch))
            return PullRequestField.OPEN, {"tier": tier, "moved_within_3_hours": _answer(moved)}
        deliveries = self._deliveries_of(branch)
        numbered = [item.pr_number for item in items if item.pr_number]
        number = self._delivered_pr(branch) or (numbered[-1] if numbered else None)
        if number is None:
            return PullRequestField.NONE, {}
        try:
            pull = self.run.read(PULL_REQUEST, str(number))
        except github.PullRequestGoneError:
            return PullRequestField.GONE, {"delivery": self._delivery(deliveries)}
        if pull.state == "CLOSED":
            return PullRequestField.CLOSED, {}
        if pull.state == "OPEN":
            # A PR that opened after the board's read of the open PRs has just moved.
            tier = _tier_field(labelled_auto(pull.labels))
            return PullRequestField.OPEN, {"tier": tier, "moved_within_3_hours": Answer.YES}
        return PullRequestField.MERGED, {"delivery": self._delivery(deliveries)}

    def _moved_at(self, branch: str, updated_at: datetime) -> datetime:
        """When the branch's open PR last moved: its last update on GitHub, or the human's standing yes
        of the PR or of an issue above it when the yes came later. The delivering session merges
        approved PRs one at a time, so an approved PR waits for its delivery without an update on
        GitHub."""
        said_at = self._yes_said_at(branch)
        return updated_at if said_at is None else max(updated_at, said_at)

    def _yes_said_at(self, branch: str) -> datetime | None:
        """The time of the yes that approves the branch's PR, from a walk of the issues above it through
        the cache. A walk that fails falls back to the PR's own rows. While `approve_every_pr` is true,
        a yes on an issue approves no PR."""
        own = standing_yes(self.reads.facts.branches[branch].approvals)
        fallback = None if own is None else own.said_at
        item = find_open_work_item(self.run.connection, self.run.project.id, branch)
        if item is None:
            return fallback
        try:
            resolution = resolution_of(self.run.connection, item, cached_issue_read(self.run))
        except YesMergeError:
            return fallback
        yes = resolution.kind in covering_kinds(self.run.config.tiers.approve_every_pr)
        return resolution.row.said_at if yes and resolution.row is not None else None

    def _deliveries_of(self, branch: str) -> list[DeliveryFacts]:
        """The open deliveries of the branch, in the order that the store lists them."""
        return [row for row in self.deliveries if row.branch == branch]

    def _delivered_pr(self, branch: str) -> int | None:
        """The PR of the branch's newest open delivery, or None."""
        deliveries = self._deliveries_of(branch)
        return deliveries[-1].pr_number if deliveries else None

    def _delivery(self, deliveries: Sequence[DeliveryFacts]) -> DeliveryField:
        if not deliveries:
            return DeliveryField.NONE
        row = deliveries[-1]
        if is_blocking(row):
            stuck = is_stuck(row, self.run.now, self.run.config.deliver.time_limit())
            return DeliveryField.STUCK if stuck else DeliveryField.OPEN
        if row.stage != DeliveryStep.VERIFIED:
            return DeliveryField.OPEN
        if not is_stuck(row, self.run.now, OBSERVATION_DEADLINE):
            return DeliveryField.OWES_AN_OBSERVATION
        title = production_check_title(row.pr_number)
        # An open issue with the title leaves the delivery to that issue's worker.
        if title in self.run.backlog_titles and title not in self.run.open_backlog_titles:
            return DeliveryField.OBSERVATION_ISSUE_CLOSED
        return DeliveryField.OVERDUE

    def _backlog(self, branch: str, items: Sequence[WorkItem]) -> tuple[BacklogField, _ReadFields]:
        """The state of the branch's backlog issue, read through the pass's open backlog issues, and
        through one read of the issue when it is not among them."""
        number = backlog_issue(branch)
        if number is None:
            return BacklogField.NOT_A_BACKLOG_BRANCH, {}
        listed = next((issue for issue in self.reads.issues if issue.number == number), None)
        if listed is not None:
            body = listed.body
        else:
            try:
                issue = github.issue(self.run.project.repo, number, self.run.timeout)
            except github.IssueGoneError:
                return BacklogField.ISSUE_GONE, {}
            if issue.state == "closed":
                return BacklogField.ISSUE_CLOSED, {}
            body = issue.body
        ended_before = any(_ended_without_a_pr(self.run, item) for item in items)
        return BacklogField.ISSUE_OPEN, {
            "issue_waits": _answer(_issue_waits(self.run, parse_body(body))),
            "ended_without_a_pr_before": _answer(ended_before),
        }

    def _holder(
        self, branch: str, leases: Sequence[Lease], lease: Lease | None
    ) -> tuple[ClaudeSession | None, _ReadFields]:
        """The live session of the open `lease`, with the facts of the holder: who it is, how long it
        rests, whether it is wedged, and the turn-end line of the work item. A runner worker is a
        background session whose lease the runner opened. A runner's lease with no live listed
        session reads as a runner worker in a turn while the lease holds for its starting worker."""
        facts: _ReadFields = {"turn_end_line": _turn_end_line_field(leases, self.wanting_a_yes)}
        session = None if lease is None else self._session_of(branch, lease)
        if lease is None or session is None or not claude.has_live_process(session):
            starting = lease is not None and self._worker_starts(lease)
            facts["holder"] = holder_without_session(starting)
            if starting:
                facts["wedged"] = Answer.NO
            return None, facts
        by_runner = lease.acquired_by in RUNNER_WORKER
        markers = self.run.config.runner.job_command_markers
        if is_runner_worker(session.kind, by_runner):
            progress = claude.last_progress_of(session)
            verdict = wedge_verdict(session, progress, self.process_table, self.run.now, project_markers=markers)
            facts["wedged"] = _answer(verdict is not None)
        resting = at_rest(session, self.process_table, markers)
        facts["holder"] = holder_of_session(session.kind, by_runner, at_rest=resting)
        if not resting:
            return session, facts
        rested = self.run.now - rest_began(session, lease.started_at) >= _IDLE_REST
        facts["rested_for"] = RestedFor.SIXTY_MINUTES_OR_MORE if rested else RestedFor.UNDER_60_MINUTES
        return session, facts

    def _session_of(self, branch: str, lease: Lease) -> ClaudeSession | None:
        """The session that the lease names, else the late worker of a runner's lease that its launch
        did not bind, which the sweep binds later. None when no such session is listed."""
        if lease.session_id is not None:
            return self.sessions.get(lease.session_id)
        checkout, sessions = self.run.project.primary_checkout, list(self.sessions.values())
        found = late_worker_of_branch(checkout, branch, sessions, self.run.timeout)
        return None if found is None else self.sessions[found]

    def _worker_starts(self, lease: Lease) -> bool:
        """Whether the lease still holds while its runner's worker starts, by `stale_lease_reason`."""
        running = claude.running_session_ids(list(self.sessions.values()))
        return stale_lease_reason(lease, running, self.run.now, self.reads.bind_timeout) is None


def _is_a_supervisor_notice(row: NoticeClock) -> bool:
    return row.item_key.startswith(SUPERVISOR_KEY_PREFIX)


def _idle_since(item: WorkItem, leases: Sequence[Lease], resting: ClaudeSession | None) -> datetime:
    """When the resting holder's rest began, else when the item's newest lease ended, or began when it
    is still open, or when the item started without a lease."""
    if not leases:
        return item.started_at
    newest = leases[-1]
    if resting is not None:
        return rest_began(resting, newest.started_at)
    return newest.ended_at or newest.started_at


def _turn_end_line_field(leases: Sequence[Lease], wanting: frozenset[int]) -> TurnEndLineField:
    turn = last_turn(leases)
    line = None if turn is None else turn.turn_end_line
    if line is None:
        return TurnEndLineField.NONE
    if board_rules.is_human_stop(line, wanting):
        return TurnEndLineField.DECISION_OR_HOLD if approval_pr(line) is None else TurnEndLineField.APPROVAL
    if line == DONE_TURN_END_LINE:
        return TurnEndLineField.DONE
    return TurnEndLineField.WAITING if line.startswith(WAITING_PREFIX) else TurnEndLineField.OTHER


def _note_facts(note: LaunchNote, items: Sequence[WorkItem], now: datetime) -> _ReadFields:
    old = now - note.since >= _OLD_NOTE
    return {
        "note_age": NoteAge.TWENTY_FOUR_HOURS_OR_MORE if old else NoteAge.UNDER_24_HOURS,
        "work_finished_after_note": _answer(closed_after_note(note, items, FINISHED_OUTCOMES) is not None),
    }


def _answer(holds: bool) -> Answer:
    return Answer.YES if holds else Answer.NO


def _tier_field(auto: bool) -> TierField:
    return TierField.AUTO if auto else TierField.HUMAN


def _issue_waits(run: GateRun, body: BacklogBody) -> bool:
    """Whether the backlog issue waits in its line: its not-before time has not come, or its After
    line names an item that holds the issue back. An observation worker that finds no run to observe
    moves the not-before line and ends without a PR. The row "blocked issue" then reads that ending,
    so the ending does not count toward the cap of the row "ended without a PR"."""
    if body.not_before is not None and run.now < body.not_before:
        return True
    return bool(blocking_items(run, body.after))


def _ended_without_a_pr(run: GateRun, item: WorkItem) -> bool:
    """Whether the work item closed as dropped without a PR, after a worker started on it. The row
    "no worker started" closes an item whose every launch failed before its worker started, and such
    an item counts toward no cap."""
    if item.outcome != "dropped" or item.pr_number is not None:
        return False
    return not no_worker_started(leases_of(run.connection, item.id))


def _close(run: GateRun, item: WorkItem, outcome: Outcome) -> None:
    """Close the work item with the outcome. The next sweep removes the branch's worktree."""
    connection = run.connection
    close_work_item(connection, work_item_closing(connection, item, outcome, datetime.now(UTC)))


def _close_as_resolved(run: GateRun, subject: _Subject) -> _Done:
    """Close the work item of the closed issue as `resolved` and settle its note."""
    _close(run, subject.open_item, "resolved")
    settle_launch_note(run.connection, run.project.id, subject.branch)
    return _Done("closed its work item as resolved and settled its note, because its issue closed")


def _close_the_item_of_the_gone_issue(run: GateRun, subject: _Subject) -> _Done:
    """Close the work item of the gone issue as `dropped` and settle its note, so that the issue
    rejoins the backlog line when GitHub shows the issue again."""
    _close(run, subject.open_item, "dropped")
    settle_launch_note(run.connection, run.project.id, subject.branch)
    return _Done("closed its work item as dropped and settled its note, because GitHub holds no issue of the branch")


def _close_as_completed(run: GateRun, subject: _Subject) -> _Done:
    """End the task of a PR that merged outside `yesmerge deliver`: file the commands that no session ran
    and close the issue of the backlog branch. The work item closes last, so that the next pass
    tries again after a failed GitHub call."""
    item = subject.open_item
    if item.pr_number is None:
        raise YesMergeError(f"the work item of {subject.branch} names no PR")
    merged = MergedBranch(repo=run.project.repo, timeout=run.timeout, pr=item.pr_number, branch=subject.branch)
    said = file_the_after_the_merge_commands(merged)
    closed = close_the_delivered_issue(merged, f"Closed: #{merged.pr} merged.")
    if closed is not None:
        said.append(closed)
    close_the_finished_parent_of_branch(merged.repo, merged.branch, merged.timeout)
    _close(run, item, "completed")
    return _Done("; ".join([*said, "closed its work item as completed, because its PR merged"]))


def _close_as_abandoned(run: GateRun, subject: _Subject) -> _Done:
    _close(run, subject.open_item, "abandoned")
    return _Done("closed its work item as abandoned, because its PR closed")


def _close_as_dropped(run: GateRun, subject: _Subject) -> _Done:
    _close(run, subject.open_item, "dropped")
    return _Done(f"closed its work item as dropped, because it has {NOTHING_HOLDS_THE_ITEM}")


def _clear_the_capped_note(run: GateRun, subject: _Subject) -> _Done:
    clear_launch_note(run.connection, run.project.id, subject.branch)
    return _Done("cleared its capped note, because its work finished")


def _close_the_blocked_item(run: GateRun, subject: _Subject) -> _Done:
    _close(run, subject.open_item, "dropped")
    return _Done("closed its work item as dropped, so its issue waits in its line")


def _end_the_idle_lease(run: GateRun, subject: _Subject) -> _Done:
    """End the lease of the interactive session that rests on the tier-auto PR. The
    session goes on, and its next write in the worktree takes the lease back."""
    end_lease(run.connection, subject.open_lease, IDLE_INTERACTIVE_TAKEOVER, datetime.now(UTC))
    return _Done(
        "ended the lease of its interactive session, which rested an hour or more, so the next pass starts a worker "
        "on the PR"
    )


def _close_the_unstarted_item(run: GateRun, subject: _Subject) -> _Done:
    _close(run, subject.open_item, "dropped")
    return _Done("closed its work item as dropped and kept its note, because no launch started its worker")


def _settle_the_failed_note(run: GateRun, subject: _Subject) -> _Done:
    settle_launch_note(run.connection, run.project.id, subject.branch)
    return _Done("settled its failed note, because its work ended")


def _return_or_cap(run: GateRun, subject: _Subject) -> _Done:
    """Close as dropped the open backlog item whose worker ended without a PR, so that its issue
    rejoins the backlog line, and settle the branch's throttled or failed note. At the second such
    ending on the branch, write a capped note first, which keeps the issue out of the line until the
    human clears the note, and send the note's one notice."""
    connection, project, item = run.connection, run.project, subject.open_item
    capped = None
    if subject.facts.ended_without_a_pr_before == Answer.YES:
        endings = 1 + sum(_ended_without_a_pr(run, earlier) for earlier in subject.items)
        capped = put_launch_note(connection, _capped_note(item, endings))
    else:
        settle_launch_note(connection, project.id, item.branch)
    try:
        _close(run, item, "dropped")
    except WorkItemChangedError:
        if capped is not None:
            clear_launch_note(connection, project.id, item.branch)
        raise
    if capped is None:
        return _Done(f"closed its work item as dropped, because {ENDED_WITHOUT_A_PR}")
    # The close came after the note, so the notices of later passes skip the note.
    sent = send_launch_notice(connection, project, capped, run.timeout)
    return _Done(f"capped: {capped.reason}", _NOTICE_SENT if sent else _DONE)


def _capped_note(item: WorkItem, endings: int) -> LaunchNote:
    """The capped note of a backlog item whose worker ended without a PR `endings` times."""
    return LaunchNote(
        project_id=item.project_id,
        branch=item.branch,
        kind="capped",
        reason=f"{ENDED_WITHOUT_A_PR} {endings} times; the runner stops starting its issue",
        since=datetime.now(UTC),
    )


def _file_the_observation_issue(run: GateRun, subject: _Subject) -> _Done:
    """File the production-check issue of the overdue delivery, unless a backlog issue with its
    production-check title exists. A delivery whose every issue with that title closed takes
    the state "observation issue closed, delivery open" instead, so only an open issue reaches the
    skip. The issue quotes the PR's body as what to look for, and names each command of the section
    "After the merge", which can still wait for the human. For a PR that is gone from GitHub, the
    issue points to the merge commit in place of the PR's title and body."""
    pr = subject.delivered_pr
    if pr is None:
        raise YesMergeError(f"{subject.branch} has no open delivery")
    title = production_check_title(pr)
    if title in run.backlog_titles:
        # The step prints no line for this result.
        return _Done("", _NOTHING_DONE)
    owed = (
        f"The delivery of #{pr} owes a production check more than {OBSERVATION_HOURS} hours after its merge, and "
        "no production-check issue names it."
    )
    try:
        pull = run.read(PULL_REQUEST, str(pr))
    except github.PullRequestGoneError:
        why = f"{owed} GitHub shows no PR #{pr}, so read in its merge commit what the change does."
        where = f"the merge commit of #{pr} on the default branch, and its change in production"
    else:
        why = f"{owed} Look in production for what the PR's body says the change does:\n\n{_quoted(pull.body)}"
        why += _commands_to_see(pr, after_the_merge_commands(pull.body))
        where = f'the change of #{pr}, "{pull.title}", in production'
    item = BacklogItem(
        title=title,
        why=why,
        where=where,
        source=OBSERVATION_SOURCE,
        labels=(),
        after=(),
        from_pr=pr,
    )
    filed = file_issue(run.project.repo, run.timeout, item)
    return _Done(f"filed #{filed.number}: {title}")


def _commands_to_see(pr: int, commands: Sequence[str]) -> str:
    """The paragraph that tells the worker of a production-check issue to finish the commands of the
    section "After the merge" of PR `pr` in their order, before the check. Empty without a command."""
    if not commands:
        return ""
    told = (
        f'Before you check production, finish the commands below of the section "After the merge" of #{pr}, in '
        f"their order. Go on to the next command only when a comment on #{pr} or a read of production shows that "
        "this one succeeded. When production shows that a command has not run yet, run the command, or ask the "
        "human to run it when the section marks it `(human)`. When a command failed, or when nothing shows whether "
        "it ran, run no command, and stop with a decision brief and `GATE: decision`."
    )
    return "\n\n" + "\n\n".join([told, *(fenced(command) for command in commands)])


def _quoted(text: str) -> str:
    """The text as a Markdown quote, one `>` per line."""
    return markdown_quote(text.strip() or "The PR's body is empty.")


_ACTIONS: dict[State, _Action] = {
    State.OBSERVATION_OVERDUE: _Action(
        "file its production-check issue, unless one exists", _file_the_observation_issue
    ),
    State.MERGED_ITEM_OPEN: _Action(
        "file the commands that no session ran, then close its backlog issue and its work item as completed",
        _close_as_completed,
    ),
    State.ISSUE_DROPPED_ITEM_OPEN: _Action("close its work item as resolved and settle its note", _close_as_resolved),
    State.PR_CLOSED_ITEM_OPEN: _Action("close its work item as abandoned", _close_as_abandoned),
    State.NO_PR_NO_LEASE_NO_WORKTREE: _Action("close its work item as dropped", _close_as_dropped),
    State.CAPPED_WORK_FINISHED: _Action("clear its capped note", _clear_the_capped_note),
    State.BLOCKED_ISSUE: _Action("close its work item as dropped", _close_the_blocked_item),
    State.NO_WORKER_STARTED: _Action("close its work item as dropped and keep its note", _close_the_unstarted_item),
    State.ENDED_WITHOUT_A_PR: _Action("close its work item as dropped, or cap its issue", _return_or_cap),
    State.ISSUE_GONE_ITEM_OPEN: _Action(
        "close its work item as dropped and settle its note", _close_the_item_of_the_gone_issue
    ),
    State.IDLE_INTERACTIVE_HOLDER: _Action("end the lease of its interactive session", _end_the_idle_lease),
    State.FAILED_NOTE_WORK_ENDED: _Action("settle its failed note", _settle_the_failed_note),
}


def _send_the_notice(run: GateRun, subject: _Subject) -> _Done:
    notice_class = _NOTICE_RULES[subject.state].notice_class
    notice = Notice(item_key=subject.notice_key, text=_notice_text(run, subject), notice_class=notice_class)
    sent = send_notice(run.connection, run.project, notice, run.timeout)
    level: LogLevel = "WARNING" if subject.state in _WATCHED_STATES else "INFO"
    if sent:
        return _Done("sent its notice", _NOTICE_SENT, level)
    return _Done(_NOTICE_FAILED, _NOTICE_FAILED, level)


def _notice_text(run: GateRun, subject: _Subject) -> str:
    """The project, the branch, the state, and the one command that shows more. For a delivery whose
    observation issue closed, the two commands that close the delivery. For a long wait, the session,
    the waited job and the minutes of the wait. For a PR that is gone from GitHub, the command that
    closes the work item."""
    heading = f'{run.project.repo}: {subject.branch} is "{subject.state}".'
    if subject.state == State.LONG_WAIT:
        wait = subject.long_wait
        if wait is None:
            raise YesMergeError(f"{subject.branch} has no long wait")
        minutes = (run.now - wait.since) // timedelta(minutes=1)
        return (
            f"{heading} Session {wait.session_id} ended its last turn {minutes} minutes ago to wait for {wait.job}, "
            "and wrote nothing since."
        )
    if subject.state == State.PR_GONE_ITEM_OPEN:
        return (
            f"{heading} GitHub shows no PR #{subject.open_item.pr_number}. When the PR does not come back, close the "
            f"work item with yesmerge work close {subject.branch} --outcome resolved."
        )
    if subject.state == State.OBSERVATION_ISSUE_CLOSED:
        pr = subject.delivered_pr
        if pr is None:
            raise YesMergeError(f"{subject.branch} has no open delivery")
        return (
            f'{heading} Close its delivery with yesmerge complete {pr} --observed "<what you saw>", or with '
            f'yesmerge resolve {pr} --reason "<why>".'
        )
    if subject.state == State.STUCK_DELIVERY:
        command = "yesmerge awaiting"
    elif subject.state == State.THROTTLED:
        command = f"yesmerge note show {subject.branch}"
    elif subject.open_pr is not None:
        command = f"yesmerge gate check {subject.open_pr}"
    else:
        command = "yesmerge board"
    return f"{heading} {command} shows more."


def _at_once(_subject: _Subject, _now: datetime) -> bool:
    return True


def _idle_for_a_day(subject: _Subject, now: datetime) -> bool:
    return subject.idle_since is not None and now - subject.idle_since >= _IDLE_WORK


def _noted_a_day_ago(subject: _Subject, _now: datetime) -> bool:
    return subject.facts.note_age == NoteAge.TWENTY_FOUR_HOURS_OR_MORE


_SEND_THE_NOTICE = _Action("send its notice", _send_the_notice)


@dataclass(frozen=True)
class _NoticeRule:
    """Whether the deadline of a state that sends a notice passed, and the class of its notice."""

    deadline_passed: Callable[[_Subject, datetime], bool]
    notice_class: NoticeClass


#: The rule of each state that sends a notice. A state that no pass ends by itself has the class
#: Needs you, such as an open delivery whose observation issue closed. Every other state has the
#: class Watch, such as a PR that is gone, because GitHub can show the PR again.
_NOTICE_RULES: dict[State, _NoticeRule] = {
    State.WEDGED_AT_A_HUMAN_STOP: _NoticeRule(_at_once, NoticeClass.NEEDS_YOU),
    State.STUCK_DELIVERY: _NoticeRule(_at_once, NoticeClass.NEEDS_YOU),
    State.OBSERVATION_ISSUE_CLOSED: _NoticeRule(_at_once, NoticeClass.NEEDS_YOU),
    State.PR_GONE_ITEM_OPEN: _NoticeRule(_idle_for_a_day, NoticeClass.WATCH),
    State.IDLE_WORK: _NoticeRule(_idle_for_a_day, NoticeClass.WATCH),
    State.THROTTLED: _NoticeRule(_noted_a_day_ago, NoticeClass.WATCH),
    State.STALLED_PR: _NoticeRule(_at_once, NoticeClass.WATCH),
    # The row's own condition holds only after a wait of `STALL`.
    State.LONG_WAIT: _NoticeRule(_at_once, NoticeClass.WATCH),
    State.UNRECOGNISED: _NoticeRule(_at_once, NoticeClass.WATCH),
}
