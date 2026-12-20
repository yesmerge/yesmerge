"""`yesmerge runner pass` and the hand-off of `yesmerge complete`, for the project whose repository
holds the current folder. A pass holds the runner's lock and runs the connection check of
`yesmerge.origins.connection`. While the check answers offline, the pass prints one line and holds
the machine's launch block of `offline` open. It then runs only the tailer, the job
check, the footprint log and the cache prune, and writes the heartbeat. Online, the pass sweeps the leases,
renews the token of each GitHub App of `yesmerge.config.github_apps`, reads the Codex limits and the
Gemini limits, stores the tokens of the transcripts that grew, reports each scheduled job of YesMerge that does not run, logs the physical footprint of
each worker in a turn, removes the cached GitHub copies that no reader reads any more, runs the
start check of each agent CLI of `yesmerge.origins.agent_clis`, reads the
board with every GitHub fact read
live, holds back the launches of every project after a runner's worker failed on its sign-in token,
until the sign-in check of the workers passes and the pass has stopped the CLI's background host, stops the runner's workers that rest idle at a stop for the
human, at `GATE: done` or with no turn-end line, stops the runner's workers that stalled in a turn,
takes a Claude sample and holds the launch block of a stale sample open before the first launch of
the run, and tries each branch that waits, in order: the open PRs that read orphaned or waiting, then one backlog issue. A refusal about one
branch moves on to the next, and a refusal about the machine ends the launches. A pass that has run
`PASS_LAUNCH_BUDGET` of `yesmerge.domain.runner` starts no further launch. The pass then writes a
throttled note on each backlog issue that the pause of an open direction issue holds, and settles
the notes of the board's branches that no longer wait and of the branches whose work finished,
settles the throttled notes of the backlog branches that no pass tries, runs the supervisor step of
`yesmerge.cli.supervisor`, and sends the launch notices. Last, the pass of a project runs the health
step of `yesmerge.cli.health_monitor`, the vendor step of `yesmerge.cli.vendor_check`, the reviewer
step of `yesmerge.cli.reviewer_failures` and the pass steps of each usable add-on, also when an earlier
step of the project failed. The pass searches for the add-ons once, and logs each failed add-on once.
An exception that no step expects fails only the project of the step that raised the exception, and the error log
keeps the exception's traceback. After every project, the pass closes each launch block that the
pass did not hold open. A pass of the scheduled job then writes the heartbeat of
`yesmerge.cli.watchdog`, so a pass that crashes writes none. Each failure of a project and of a step
before the first project goes to standard error or standard output, and to
`runner-errors-<year>-<month>.jsonl` too, where the failures that say GitHub cannot be reached take
one line of the pass. A dry run takes no lock, writes nothing, stops no session, takes no sample,
reads no Codex limit, stores no transcript's tokens, logs no footprint, removes no cached copy,
runs no start check, opens and closes no block, launches nothing, logs no failure, and prints the state of each subject
of the supervisor step."""

import io
import os
import sys
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, redirect_stdout
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import repeat
from pathlib import Path
from typing import Protocol

from yesmerge import workers
from yesmerge.addons import LoadFailure, PassContext, PassStep
from yesmerge.cli.addons import failure_text, log_failure, usable_addons
from yesmerge.cli.backlog_line import BacklogLine, backlog_line_of, blocking_items, daily_cap_reason
from yesmerge.cli.board_facts import SeenProcesses, board_facts
from yesmerge.cli.error_log import GITHUB_SIGNED_OUT, PassErrors, log_signed_out_worker
from yesmerge.cli.gate import GateRun, new_run
from yesmerge.cli.health_monitor import HEALTH_MONITOR, monitor
from yesmerge.cli.job_check import check_the_jobs
from yesmerge.cli.launch_notices import PassStart, notify_project_launches
from yesmerge.cli.lease import naming_the_holder
from yesmerge.cli.machine_reading import log_worker_footprints
from yesmerge.cli.note import project_database
from yesmerge.cli.replacement import StuckIssue, replace_the_stuck_issue
from yesmerge.cli.reviewer_failures import REVIEWER_SOURCE, REVIEWER_STEP, notify_reviewer_failures
from yesmerge.cli.runner import SIGN_IN_BLOCK, Launch, LaunchRefusedError, MachineRefusalError, start
from yesmerge.cli.runner_lock import RunnerLockHeldError, runner_lock
from yesmerge.cli.sessions import rest_began_at_turn_end
from yesmerge.cli.supervisor import PassReads, supervise
from yesmerge.cli.sweep import run_sweep
from yesmerge.cli.usage import attribute_transcripts, read_codex, read_gemini, sample_reading, take_sample
from yesmerge.cli.vendor_check import VENDOR_SOURCE, VENDOR_STEP, check_vendors
from yesmerge.cli.watchdog import write_heartbeat
from yesmerge.cli.worker_start import WorkerStart, worker_start
from yesmerge.config import MachineConfig, load_machine_config
from yesmerge.domain import board as board_rules
from yesmerge.domain.backlog import URGENT_LABEL, numbers_text, parse_body
from yesmerge.domain.display import local_time, pass_line, took_text
from yesmerge.domain.kinds import backlog_branch, backlog_issue
from yesmerge.domain.launch_notes import FINISHED_OUTCOMES, closed_after_note
from yesmerge.domain.leases import RUNNER_WORKER
from yesmerge.domain.model_roles import MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.domain.pacing import rate_limited_refusal, stale_reason
from yesmerge.domain.runner import (
    PASS_LAUNCH_BUDGET,
    failed_on_its_sign_in,
    idle_stop_reason,
    stall_stop_reason,
    tier_labels_to_replace,
)
from yesmerge.domain.turn_end import standing_turn_end_line
from yesmerge.domain.wedge import at_rest, wedge_verdict
from yesmerge.models import ClaudeSession, ProcessRow, Project, YesMergeError
from yesmerge.models.board import BoardFacts, BoardRow, BranchFacts
from yesmerge.models.github import BACKLOG_LABEL, BacklogIssue, same_repository
from yesmerge.models.launch_notes import LaunchNote
from yesmerge.models.notices import Notice, NoticeClass
from yesmerge.models.usage import LaunchBlockScope
from yesmerge.models.work import BranchLease
from yesmerge.notices import send_notice
from yesmerge.origins import agent_clis, claude, github, transcripts
from yesmerge.origins import connection as network
from yesmerge.origins.agent_clis import AGENT_CLIS, CLAUDE_CLI
from yesmerge.origins.github_app_token import renew_every_app
from yesmerge.project import RunnerSection, format_duration, load_project_config
from yesmerge.project.settings import settings_of
from yesmerge.services.github_cache import BACKLOG_ISSUES, KINDS_READ_AT_ANY_AGE
from yesmerge.store.connection import Connection, DatabaseError, open_database
from yesmerge.store.launch_notes import (
    capped_branches,
    launch_notes_of_project,
    put_launch_note,
    settle_launch_note,
)
from yesmerge.store.notice_clocks import delete_notice_clocks
from yesmerge.store.obs_github import prune_observations
from yesmerge.store.projects import find_notice_project, list_projects, notice_project
from yesmerge.store.runner_errors import log_runner_error
from yesmerge.store.usage import close_launch_blocks, end_launch_block, newest_launch_block, open_launch_block
from yesmerge.store.work import (
    newest_lease_of_session,
    work_items_of_branch,
)

#: The item of the notice that gh is not signed in, which goes out once per sign-out.
SIGNED_OUT_NOTICE_KEY = "runner:gh-signed-out"
#: How long the pass keeps a cached GitHub copy of a kind that a reader reads only while young. A
#: removed copy costs one GitHub read.
CACHED_COPIES_KEPT_FOR = timedelta(days=1)
#: The start of the text of a failure that raised an exception no step expects, a bug.
UNEXPECTED_FAILURE = "an unexpected exception"
#: The errors that a step of the pass expects, whose message alone names the failure.
_EXPECTED_ERRORS = (YesMergeError, OSError, DatabaseError)
#: The machine's block that stays open while the connection check answers offline.
OFFLINE_BLOCK = LaunchBlockScope(cause="offline", project_id=None, branch=None)
#: The machine's launch block of a stale Claude sample, which refuses no launch.
STALE_BLOCK = LaunchBlockScope(cause="stale", project_id=None, branch=None)


@dataclass(frozen=True)
class _Candidates:
    """The branches a pass tries, in order, the backlog issue among them, every row of the board, the
    branches of the backlog line, which later passes try once their turn comes, among them the
    branches that the pause of a direction issue holds, the reason of each held branch, the merged PR
    of each open issue that cannot start because of that PR, and the open issues that carry the label
    `backlog`."""

    branches: tuple[str, ...]
    issue: int | None
    rows: tuple[BoardRow, ...]
    backlog_line: frozenset[str]
    waiting: Mapping[str, str]
    merged: Mapping[int, int]
    issues: tuple[BacklogIssue, ...]


@dataclass
class _Scope:
    """What the pass of every project reads in one run, when the run started, whether the machine
    still allows launches, and the scopes of the launch blocks that the run holds open: each block
    whose cause refused a launch in the run, and the block of a stale sample."""

    connection: Connection
    machine: MachineConfig
    dry_run: bool
    errors: PassErrors
    started: datetime
    #: The answer of the connection check at the start of the run.
    online: bool
    launching: bool = True
    #: Whether the run took its Claude sample and its pacing line, which come before its first launch.
    paced: bool = False
    held_open: set[LaunchBlockScope] = field(default_factory=set[LaunchBlockScope])
    #: The pass steps of the usable add-ons, each with its add-on's name, in name order.
    addon_steps: tuple[tuple[str, PassStep], ...] = ()


@dataclass(frozen=True)
class _Pass:
    """What every step of one pass reads. A dry run has no worker start."""

    run: GateRun
    machine: MachineConfig
    worker: WorkerStart | None
    facts: BoardFacts
    #: The sessions and the processes before the stops, as the board facts and the stops read them.
    seen: SeenProcesses
    #: The model of the project's workers, which a dry run's pacing rule reads too.
    model: str
    #: The error log of the pass, which every launch of the pass shares.
    errors: PassErrors
    #: The start of the run of every project, from which `PASS_LAUNCH_BUDGET` counts.
    started: datetime

    def launch(self, branch: str) -> Launch:
        """The launch of the branch now, with the pass's worker start, board and error log."""
        run = self.run
        now = datetime.now(UTC)
        return Launch(
            run.connection,
            run.project,
            run.config,
            self.machine,
            branch,
            now,
            self.worker,
            self.model,
            self.facts,
            errors=self.errors,
        )


def run_pass(dry_run: bool) -> int:
    """One pass over each registered project whose runner switch is on, in the order of their
    repository names, or with `dry_run` what it would do. A refusal about the machine ends the launches
    of every later project too. A sweep or a project that fails, also on an exception that no step
    expects, is printed and the pass goes on. A project that
    fails makes the command exit 1. Another process's hold of the runner's lock is printed, and the
    command exits 0. Any other failure outside a step and a project is printed and logged, and the
    command exits 1. Each launch block that the pass did not hold open ends at the start of the pass. A
    pass whose gh commands GitHub refused for the sign-in sends the human a notice. A pass whose
    connection check answers offline passes no project."""
    status = 0
    errors = PassErrors()
    try:
        machine = load_machine_config()
        with nullcontext() if dry_run else runner_lock(wait=False), open_database() as connection:
            started = datetime.now(UTC)
            scope = _Scope(connection, machine, dry_run, errors, started, online=network.is_online())
            if not scope.online:
                _hold_the_offline_block(scope)
            if not dry_run:
                _run_the_machine_steps(scope)
            projects = list_projects(connection) if scope.online else []
            scope.addon_steps = _addon_steps(scope)
            for project in projects:
                try:
                    _pass_project(scope, project)
                except Exception as error:  # noqa: BLE001 - a bug of one project fails only that project
                    _report_the_project_failure(scope, project, error)
                    status = 1
            if not dry_run:
                if scope.online:
                    _notify_or_settle_signed_out(scope)
                # Only a passed sign-in check and a stopped host end the block of a failed sign-in, also when a
                # project failed first.
                kept = [SIGN_IN_BLOCK, STALE_BLOCK] if _stale_without_pacing(scope) else [SIGN_IN_BLOCK]
                close_launch_blocks(connection, scope.held_open.union(kept), started)
                # Last, so that a pass that crashes on every run lets the heartbeat go stale.
                ended = datetime.now(UTC)
                write_heartbeat(ended, ended - started)
    except RunnerLockHeldError as held:
        pass_line("the pass", str(held))
    except (YesMergeError, OSError, DatabaseError) as error:
        print(f"yesmerge: the pass failed: {error}", file=sys.stderr)
        if not dry_run:
            errors.log(None, f"the pass failed: {error}")
        return 1
    return status


def _addon_steps(scope: _Scope) -> tuple[tuple[str, PassStep], ...]:
    """The pass steps of the usable add-ons. Print each failed add-on, and log it unless the pass is a
    dry run."""
    usable = usable_addons()
    for failure in usable.failures:
        _report_addon_failure(scope, failure)
    return tuple((loaded.name, step) for loaded in usable.addons for step in loaded.addon.pass_steps)


def _report_addon_failure(scope: _Scope, failure: LoadFailure) -> None:
    """Print the failure of an add-on's load, and log it unless the pass is a dry run."""
    pass_line("the add-ons", failure_text(failure))
    if not scope.dry_run:
        log_failure(failure)


def _report_the_project_failure(scope: _Scope, project: Project, error: Exception) -> None:
    """Print the failure of the project's pass to standard error, and log it unless the pass is a dry
    run. The printed line starts with `yesmerge: <owner>/<name>: `, which the health source of the
    job's standard error leaves to the error log, so one failure makes one signature."""
    printed, logged = _failure_texts(error)
    print(f"yesmerge: {project.repo}: {printed}", file=sys.stderr)
    if not scope.dry_run:
        scope.errors.log(project.repo, logged)


def _failure_texts(error: Exception) -> tuple[str, str]:
    """The printed and the logged text of a failure. Both are the message of an error that a step
    expects. An exception of another type prints `UNEXPECTED_FAILURE` with the exception's last line,
    and logs `UNEXPECTED_FAILURE` with the whole traceback."""
    if isinstance(error, _EXPECTED_ERRORS):
        return str(error), str(error)
    exception_line = traceback.format_exception_only(error)[-1].strip()
    traceback_text = "".join(traceback.format_exception(error)).rstrip()
    return f"{UNEXPECTED_FAILURE}: {exception_line}", f"{UNEXPECTED_FAILURE}:\n{traceback_text}"


def _hold_the_offline_block(scope: _Scope) -> None:
    """Print that the pass skips its network steps. Unless the pass is a dry run, hold the machine's
    block of `offline` open in the run, and open the block when no block of `offline` is open."""
    pass_line("the pass", "offline, network steps skipped")
    if scope.dry_run:
        return
    scope.held_open.add(OFFLINE_BLOCK)
    reason = f"offline since {local_time(scope.started)}, the pass skips its network steps"
    open_launch_block(scope.connection, OFFLINE_BLOCK, reason, scope.started)


def _run_the_machine_steps(scope: _Scope) -> None:
    """Run each step that comes before the first project. A run without the internet skips each step
    that needs the internet."""
    connection, machine, errors = scope.connection, scope.machine, scope.errors
    if scope.online:
        _run_pass_step("the sweep", lambda: _sweep(connection, machine, errors), errors)
    now = datetime.now(UTC)
    timeout = machine.call_timeout_seconds
    # Each step's name, the step, and whether the step needs the internet.
    steps: list[tuple[str, Callable[[], str], bool]] = [
        ("the Codex reader", lambda: read_codex(connection, machine, now), True),
        ("the Gemini reader", lambda: read_gemini(connection, machine, now), True),
        ("the tailer", lambda: attribute_transcripts(connection), False),
        ("the job check", lambda: check_the_jobs(now, timeout), False),
        ("the footprint log", lambda: log_worker_footprints(connection, timeout, now), False),
        ("the cache prune", lambda: _prune_the_cache(connection, now), False),
        ("the start check", _check_the_agent_cli_starts, True),
        ("the GitHub Apps", lambda: renew_every_app(timeout), True),
    ]
    for name, step, needs_the_internet in steps:
        if scope.online or not needs_the_internet:
            _run_pass_step(name, step, errors)


def _notify_or_settle_signed_out(scope: _Scope) -> None:
    """Send the notice that gh is not signed in after a pass whose gh commands GitHub refused for the
    sign-in. Otherwise, after a pass that logged no failure of a GitHub cause, delete the row of the
    notice."""
    connection, machine, errors = scope.connection, scope.machine, scope.errors
    if errors.signed_out:
        _run_pass_step("the sign-in notice", lambda: _notify_signed_out(connection, machine), errors)
    elif not errors.github_causes_logged:
        _run_pass_step("the sign-in settle", lambda: _settle_signed_out(connection, machine), errors)


def _notify_signed_out(connection: Connection, machine: MachineConfig) -> str:
    """Send the human the notice that gh is not signed in, through the project that `notice_project`
    picks, once until a pass finds gh signed in. The notice needs no gh command, so the notice goes
    out while gh is signed out."""
    project = notice_project(connection, machine.supervisor.home_repository)
    notice = Notice(item_key=SIGNED_OUT_NOTICE_KEY, text=GITHUB_SIGNED_OUT, notice_class=NoticeClass.URGENT)
    send_notice(connection, project, notice, machine.call_timeout_seconds)
    return ""


def _settle_signed_out(connection: Connection, machine: MachineConfig) -> str:
    """Delete the row of the notice that gh is not signed in, after a pass that logged no failure of a
    GitHub cause. The next sign-out then sends a new notice. A pass without a connection to GitHub,
    under its rate limit or with a server failure on a read cannot tell whether gh is signed in, so it
    keeps the row. A machine with no registered project has no such row."""
    project = find_notice_project(connection, machine.supervisor.home_repository)
    if project is not None:
        delete_notice_clocks(connection, project.id, [SIGNED_OUT_NOTICE_KEY])
    return ""


def _run_pass_step(name: str, step: Callable[[], str], errors: PassErrors) -> None:
    """Run one step that comes before the first project, and print each line it returns, then the
    seconds the step took. A failure is printed and logged to the pass's `errors`, and never fails the
    pass."""
    started = time.monotonic()
    try:
        lines = step().splitlines()
    except (YesMergeError, OSError, DatabaseError) as error:
        lines = [f"failed: {error}"]
        errors.log(None, f"{name} failed: {error}")
    for line in [*lines, took_text(started)]:
        pass_line(name, line)


def _prune_the_cache(connection: Connection, now: datetime) -> str:
    """Remove the cached GitHub copies older than `CACHED_COPIES_KEPT_FOR`, of the kinds that a reader
    reads only while young, and return the line of the count removed."""
    removed = prune_observations(connection, now - CACHED_COPIES_KEPT_FOR, KINDS_READ_AT_ANY_AGE)
    return f"cached copies removed: {removed}"


def _stale_without_pacing(scope: _Scope) -> bool:
    """Whether the run took no pacing line and the newest Claude sample is stale, so that the block
    of a stale sample that an earlier run opened stays open until a fresh sample comes."""
    if scope.paced:
        return False
    return stale_reason(sample_reading(scope.connection, scope.machine.usage, datetime.now(UTC))) is not None


def _sample_and_pace_once(scope: _Scope) -> None:
    """Take the Claude sample, and then the line of the pacing rule's answer, once in the run, before
    its first launch. The pass calls this only for a project with a branch that waits, so a run that
    wants no launch starts no turn for the Claude limits."""
    if scope.paced:
        return
    scope.paced = True
    now = datetime.now(UTC)
    _run_pass_step("the sampler", lambda: take_sample(scope.connection, scope.machine, now), scope.errors)
    _run_pass_step("the pacing", lambda: _report_the_pacing(scope, now), scope.errors)


def _report_the_pacing(scope: _Scope, now: datetime) -> str:
    """Return the line of the pacing rule's answer before the first launch. While the check
    `rate_limited` refuses, return its refusal, and hold no block of `stale`. Otherwise, while the
    newest Claude sample is stale, hold the machine's block of `stale` open, which refuses nothing,
    and return the line that says the pass launches unpaced. Log one WARNING line when the block
    opens. Return no line otherwise. The end of the pass closes each block that the pass holds no
    more."""
    reading = sample_reading(scope.connection, scope.machine.usage, now)
    refusal = rate_limited_refusal(reading)
    if refusal is not None:
        return f"launches refused: {refusal.reason}"
    reason = stale_reason(reading)
    if reason is None:
        return ""
    scope.held_open.add(STALE_BLOCK)
    if open_launch_block(scope.connection, STALE_BLOCK, reason, now):
        log_runner_error(None, f"the pass launches unpaced: {reason}", "WARNING")
    return f"launches unpaced: {reason}"


def _check_the_agent_cli_starts() -> str:
    """Run the start check of each agent CLI of `AGENT_CLIS` side by side, in the home folder and with
    this process's environment, after `agent_clis.clear_quarantine` of each CLI. A CLI that stops
    starting then shows within one pass, and not only at the next agent run. Log each failure at
    ERROR, and return one line for each failure. Leave out each CLI other than Claude Code that the
    PATH does not find, such as `agy` on a machine without Antigravity, because YesMerge runs without
    such a CLI and `yesmerge doctor` names it."""
    programs = [cli.name for cli in AGENT_CLIS if cli is CLAUDE_CLI or agent_clis.on_the_path(cli.name, os.environ)]
    for program in programs:
        agent_clis.clear_quarantine(program, os.environ)
    with ThreadPoolExecutor(max_workers=len(programs)) as pool:
        ended = list(pool.map(agent_clis.failed_start, programs, repeat(Path.home()), repeat(os.environ)))
    lines: list[str] = []
    for program, failed in zip(programs, ended, strict=True):
        if failed is None:
            continue
        failure = f"`{program}` failed, exit {failed.exit_status}: {failed.message}"
        log_runner_error(None, f"the start check of the pass: the agent CLI {failure}")
        lines.append(failure)
    return "\n".join(lines)


def _sweep(connection: Connection, machine: MachineConfig, errors: PassErrors) -> str:
    """The sweep of `run_sweep`, which prints its own lines and logs each failure of a project to
    `errors`."""
    run_sweep(connection, machine, repair_tiers=False, errors=errors)
    return ""


def _pass_project(scope: _Scope, project: Project) -> None:
    """The pass of one project whose runner switch is on, and then the seconds the pass of the
    project took, also when the pass failed."""
    if not settings_of(scope.connection, project).runner_enabled:
        return
    runner = load_project_config(project.primary_checkout).runner
    started = time.monotonic()
    pass_line("the pass", project.repo)
    try:
        _pass_enabled_project(scope, project, runner)
    finally:
        pass_line("the pass", f"{project.repo} {took_text(started)}")


class _StepCall(Protocol):
    def __call__(self, run: GateRun, *, dry_run: bool) -> None: ...


@dataclass(frozen=True)
class _LastStep:
    """A step that runs after every other step of a project's pass: its name, the subject of its
    logged failure, and its call."""

    name: str
    subject: str
    call: _StepCall


def _pass_enabled_project(scope: _Scope, project: Project, runner: RunnerSection) -> None:
    """The pass of one project whose runner switch is on, which launches only while the machine
    allows launches. The health step, the vendor step, the reviewer step and then the steps of the
    add-ons run last, in a `finally`, so that a failure of an earlier step skips none of them."""
    run = new_run(scope.connection, project, cached=False)
    try:
        _launch_and_supervise(scope, run, runner)
    finally:
        addon_steps = (
            _LastStep(f"{name} {step.name}", f"the step {step.name} of the add-on {name}", _addon_step_call(step))
            for name, step in scope.addon_steps
        )
        for step in (
            _LastStep("health", HEALTH_MONITOR, monitor),
            _LastStep(VENDOR_STEP, VENDOR_SOURCE, check_vendors),
            _LastStep(REVIEWER_STEP, REVIEWER_SOURCE, notify_reviewer_failures),
            *addon_steps,
        ):
            _run_a_last_step(scope, run, step)


def _addon_step_call(step: PassStep) -> _StepCall:
    """The call of an add-on's pass step, with the context of the project's pass."""

    def call(run: GateRun, *, dry_run: bool) -> None:
        project = run.project
        context = PassContext(
            repository=project.repo,
            primary_checkout=project.primary_checkout,
            now=datetime.now(UTC),
            dry_run=dry_run,
            call_timeout=run.timeout,
            has_health=run.config.health is not None,
            gate_run=run,
        )
        step.run(context)

    return call


def _launch_and_supervise(scope: _Scope, run: GateRun, runner: RunnerSection) -> None:
    """Every step of the pass of one project before the health step: the stops, the Claude sample and
    the pacing line before the first launch of the run, the launches, the notes, the supervisor step
    and the launch notices."""
    machine, dry_run, project = scope.machine, scope.dry_run, run.project
    start = PassStart(scope.started, frozenset(launch_notes_of_project(scope.connection, project.id)))
    worker = _worker_start(project.primary_checkout, runner, machine.call_timeout_seconds, dry_run=dry_run)
    model = MODEL_OF_ROLE[WORKER_ROLE] if worker is None else worker.model
    seen = SeenProcesses.read(run.timeout)
    facts = board_facts(run, seen)
    the_pass = _Pass(run, machine, None if dry_run else worker, facts, seen, model, scope.errors, scope.started)
    _hold_back_until_a_sign_in_passes(scope, the_pass)
    _stop_the_idle_and_stalled_workers(the_pass, dry_run=dry_run)
    _replace_the_tier_labels(run, dry_run=dry_run)
    candidates = _candidates(the_pass)
    candidates = _replace_the_stuck_issues(the_pass, candidates, dry_run=dry_run)
    if scope.launching and candidates.branches and not dry_run:
        _sample_and_pace_once(scope)
    if scope.launching:
        launched, scope.launching = _launch_each(the_pass, candidates.branches, scope.held_open)
    else:
        launched = set[str]()
        pass_line("the pass", "launches nothing, because the machine refused a launch earlier in this pass")
    _note_the_waiting(the_pass, candidates.waiting, dry_run=dry_run)
    if not dry_run:
        _comment_on_the_started_issue(the_pass, candidates.issue, launched)
        _settle_the_notes(the_pass, candidates)
    reads = PassReads(
        run,
        the_pass.facts,
        candidates.rows,
        frozenset(candidates.branches),
        candidates.issues,
        machine.lease_bind_timeout(),
        scope.errors,
    )
    supervise(reads, dry_run=dry_run)
    if not dry_run:
        # After the step, so that a note the step settles or caps draws no second notice in this pass.
        notify_project_launches(scope.connection, project, machine.call_timeout_seconds, since=start)


@dataclass(frozen=True)
class _SignedOutWorker:
    """A runner's worker whose newest model response failed on the sign-in: its branch, its session,
    and the text that the CLI wrote in place of the response."""

    branch: str
    session_id: str
    text: str


def _hold_back_until_a_sign_in_passes(scope: _Scope, the_pass: _Pass) -> None:
    """While the block of a worker that failed on its sign-in token is open, run the sign-in check of
    the workers once in the run. Otherwise open the block when a runner's worker on the project failed
    on its sign-in token after the newest such block ended. Log the CRITICAL line when the block opens,
    and hold the block open in the run. The launches then refuse, as `yesmerge.cli.runner` says. A dry
    run prints what a pass would do, and runs no check."""
    if SIGN_IN_BLOCK in scope.held_open:
        return
    block = newest_launch_block(scope.connection, SIGN_IN_BLOCK)
    if block is not None and block.ended_at is None:
        _check_the_sign_in(scope, the_pass)
        return
    worker = _signed_out_worker(the_pass, since=None if block is None else block.ended_at)
    if worker is None:
        return
    if scope.dry_run:
        pass_line(worker.branch, "a pass would hold back every launch: its worker failed on its sign-in token")
        return
    reason = f"the worker of {worker.branch} failed on its sign-in token: {worker.text}"
    scope.held_open.add(SIGN_IN_BLOCK)
    if open_launch_block(scope.connection, SIGN_IN_BLOCK, reason, the_pass.run.now):
        log_signed_out_worker(worker.branch, worker.session_id)
    pass_line(worker.branch, f"holds back every launch until a sign-in passes: {reason}")


def _check_the_sign_in(scope: _Scope, the_pass: _Pass) -> None:
    """Run the headless prompt of Claude Code as the project's workers start: in the environment of
    the `claude --bg` call, with the workers' variables in the `env` of a settings file, which can
    hold the sign-in token. When the prompt passes, stop the CLI's background host, because the host
    may hold the token that failed. The next `claude --bg` then starts a new host in the workers'
    environment. End the block of the failed sign-in after the stop. Hold the block open in the run
    when the prompt or the stop fails. A dry run, which has no worker start, runs no prompt."""
    if the_pass.worker is None:
        pass_line("the pass", "a pass would run the sign-in check of the workers before it launches")
        return
    with claude.settings_with_variables(workers.SETTINGS_FILE, the_pass.worker.variables) as settings:
        cli = CLAUDE_CLI.model_copy(update={"prompt": (*CLAUDE_CLI.prompt, "--settings", str(settings))})
        failed = agent_clis.sign_in(cli, the_pass.worker.host_environment)
    if failed is None:
        try:
            claude.stop_host(scope.machine.call_timeout_seconds)
        except YesMergeError as error:
            scope.held_open.add(SIGN_IN_BLOCK)
            scope.errors.log(None, f"the stop of the Claude CLI's background host failed: {error}")
            pass_line("the pass", f"the stop of the background host failed, so the pass launches nothing: {error}")
            return
        end_launch_block(scope.connection, SIGN_IN_BLOCK, datetime.now(UTC))
        pass_line(
            "the pass",
            "the sign-in check of the workers passed, so the pass stopped the background host of the Claude CLI, "
            "and the launches go on",
        )
        return
    scope.held_open.add(SIGN_IN_BLOCK)
    pass_line("the pass", f"the sign-in check of the workers failed, so the pass launches nothing: {failed.message}")


def _signed_out_worker(the_pass: _Pass, since: datetime | None) -> _SignedOutWorker | None:
    """The first background session of the runner's worker on the project, under an open lease, whose
    newest model response failed on the sign-in after `since`, or at any time when `since` is None."""
    for session in the_pass.seen.sessions:
        if session.kind != "background":
            continue
        lease = _runner_lease(the_pass.run, session)
        if lease is None or lease.ended_at is not None:
            continue
        response = transcripts.newest_model_response(session.session_id)
        if response is None or not failed_on_its_sign_in(response.api_error, response.text):
            continue
        if since is None or response.at > since:
            return _SignedOutWorker(branch=lease.branch, session_id=session.session_id, text=response.text)
    return None


def _run_a_last_step(scope: _Scope, run: GateRun, step: _LastStep) -> None:
    """Run the step. A failure of any type is printed and logged, and never fails the pass, so the
    step raises no exception out of the `finally` of `_pass_enabled_project` in place of the failure
    of an earlier step."""
    try:
        step.call(run, dry_run=scope.dry_run)
    except Exception as error:  # noqa: BLE001 - a bug of a last step fails only that step
        printed, logged = _failure_texts(error)
        pass_line(step.name, f"failed: {printed}")
        if not scope.dry_run:
            scope.errors.log(run.project.repo, f"{step.subject} failed: {logged}")


def _replace_the_tier_labels(run: GateRun, *, dry_run: bool) -> None:
    """Give the mark to each open issue of a trusted author that carries a tier label, then remove
    the issue's tier labels, and print one line for each such issue. A stranger's issue keeps its
    tier label, because the backlog leaves it out. The pass does so before it reads the backlog,
    so that the backlog line holds the issue. The After lines later read the same list of open
    items, of which they use only the numbers. A dry run prints what a pass would replace."""
    repo = run.project.repo
    for item in run.open_items:
        replaced = tier_labels_to_replace(item)
        if not replaced:
            continue
        if not item.trusted:
            pass_line(f"#{item.number}", "leaves its tier label: a stranger's issue never joins the backlog")
            continue
        text = f"{', '.join(replaced)} with the label {BACKLOG_LABEL}"
        if dry_run:
            pass_line(f"#{item.number}", f"would replace {text}")
            continue
        if BACKLOG_LABEL not in item.labels:
            github.add_label(repo, item.number, BACKLOG_LABEL, run.timeout)
        for label in replaced:
            github.remove_label(repo, item.number, label, run.timeout)
        pass_line(f"#{item.number}", f"replaced {text}")


def _replace_the_stuck_issues(the_pass: _Pass, candidates: _Candidates, *, dry_run: bool) -> _Candidates:
    """Replace each stuck issue, a key of `candidates.merged`, by a new issue, which a later pass starts,
    and print one line for each. Return the candidates without the new issue of each replacement that
    failed, because that issue may still miss its parent or the human's hold. The step prints and logs
    a failure, and the next pass tries again. A dry run prints what a pass would replace."""
    failed: set[int] = set()
    for number, pr in candidates.merged.items():
        if dry_run:
            pass_line(backlog_branch(number), f"would replace #{number} by a new issue, because its PR #{pr} merged")
            continue
        try:
            text = replace_the_stuck_issue(the_pass.run, StuckIssue(number=number, merged_pr=pr))
        except YesMergeError as error:
            failed.add(number)
            text = f"could not replace #{number}, whose PR #{pr} merged: {error}"
            the_pass.errors.log(the_pass.run.project.repo, f"{backlog_branch(number)}: {text}")
        pass_line(backlog_branch(number), text)
    halfway = {backlog_branch(issue.number) for issue in candidates.issues if parse_body(issue.body).replaces in failed}
    return replace(candidates, branches=tuple(branch for branch in candidates.branches if branch not in halfway))


def _worker_start(checkout: Path, runner: RunnerSection, timeout: float, *, dry_run: bool) -> WorkerStart | None:  # noqa: PLR0913
    """How the pass starts its workers. A dry run whose worker start fails prints why a pass would
    refuse every launch, returns None, and then prints what each launch would do but for that."""
    try:
        started = worker_start(checkout, runner, timeout)
    except YesMergeError as error:
        if not dry_run:
            raise
        pass_line("the pass", f"a pass would refuse every launch: {error}")
        return None
    return started


def hand_off(pr: int, branch: str) -> None:
    """After `yesmerge complete` closed PR `pr` of `branch`: print the sub-issues that the merge
    unblocked, and run a pass. A failure is printed and logged, and never fails `complete`. A failed
    print of the sub-issues still lets the pass run."""
    try:
        with project_database() as (connection, project):
            _print_unblocked_sub_issues(new_run(connection, project, cached=False), pr, branch)
    except (YesMergeError, OSError, DatabaseError) as error:
        failure = f"could not print the sub-issues that #{pr} unblocked: {error}"
        print(failure, file=sys.stderr)
        PassErrors().log(None, failure)
    run_pass(dry_run=False)


@dataclass(frozen=True)
class _WorkerStop:
    """A worker that the idle-stop rule or the stall-stop rule stops: its session's short id, the
    branch of its newest lease and why."""

    short_id: str
    branch: str
    reason: str


def _stop_the_idle_and_stalled_workers(the_pass: _Pass, *, dry_run: bool) -> None:
    """Stop each live background worker of the runner on the project that the idle-stop rule or the
    stall-stop rule stops. The worker's SessionEnd hook ends its open lease, and the next sweep ends
    the lease when the hook did not. The launches of the same pass relaunch the branch of a stalled
    worker's open PR, which reads orphaned, under the relaunch cap. The supervisor step returns a
    backlog issue without a PR to the backlog line, and a later pass starts the issue. A stop that fails is printed and the pass goes on. A dry run prints what it
    would stop."""
    run, table = the_pass.run, the_pass.seen.table
    markers = run.config.runner.job_command_markers
    wanting = board_rules.wanting_a_yes(the_pass.facts)
    for session in the_pass.seen.sessions:
        if session.kind != "background" or not claude.has_live_process(session):
            continue
        if at_rest(session, table, markers):
            stop = _idle_stop(run, session, wanting)
        else:
            stop = _stall_stop(run, session, table)
        if stop is None:
            continue
        branch, session_id = stop.branch, session.session_id
        if dry_run:
            pass_line(branch, f"would stop session {session_id}: {stop.reason}")
            continue
        try:
            claude.stop(stop.short_id, run.timeout)
        except YesMergeError as error:
            failure = f"could not stop session {session_id}, {stop.reason}: {error}"
            pass_line(branch, failure)
            log_runner_error(run.project.repo, f"{branch}: {failure}")
            continue
        pass_line(branch, f"stopped session {session_id}: {stop.reason}")


def _idle_stop(run: GateRun, session: ClaudeSession, wanting: frozenset[int]) -> _WorkerStop | None:
    """The stop of a background session at rest when it is the runner's worker on the project and the
    idle-stop rule stops it. Its rest begins as `rest_began_at_turn_end` says."""
    lease = _runner_lease(run, session)
    if lease is None or session.short_id is None:
        return None
    turn_end = standing_turn_end_line(transcripts.response_texts(session.session_id))
    line = None if turn_end is None else turn_end.line
    rested = run.now - rest_began_at_turn_end(session, turn_end, lease.started_at)
    reason = idle_stop_reason(line, board_rules.is_human_stop(line, wanting), rested)
    return None if reason is None else _WorkerStop(short_id=session.short_id, branch=lease.branch, reason=reason)


def _stall_stop(run: GateRun, session: ClaudeSession, table: Sequence[ProcessRow]) -> _WorkerStop | None:
    """The stop of a background session in a turn when it is the runner's worker on the project, its
    wedge verdict under the project's job markers says it stalled, and the stall-stop rule stops it."""
    markers = run.config.runner.job_command_markers
    wedge = wedge_verdict(session, claude.last_progress_of(session), table, run.now, project_markers=markers)
    if wedge is None or session.short_id is None:
        return None
    lease = _runner_lease(run, session)
    if lease is None:
        return None
    turn_end = standing_turn_end_line(transcripts.response_texts(session.session_id))
    reason = stall_stop_reason(wedge, None if turn_end is None else turn_end.line)
    return None if reason is None else _WorkerStop(short_id=session.short_id, branch=lease.branch, reason=reason)


def _runner_lease(run: GateRun, session: ClaudeSession) -> BranchLease | None:
    """The newest lease of the session on the project when the runner's own worker holds it, or None."""
    lease = newest_lease_of_session(run.connection, run.project.id, session.session_id)
    return lease if lease is not None and lease.acquired_by in RUNNER_WORKER else None


def _candidates(the_pass: _Pass) -> _Candidates:
    """The branches that wait, in the order a pass tries them, without those whose capped launch note
    refuses every launch."""
    run = the_pass.run
    # A pass tries no branch that asks before a PR, and leaves the notes of such a branch to the supervisor step.
    rows = [row for row in board_rules.unplanned_rows(the_pass.facts) if row.pr is not None]
    resumable = (
        row
        for row in rows
        if row.state in board_rules.RESUMABLE and not _runs_its_job(the_pass.facts.branches[row.branch])
    )
    resumed = sorted(resumable, key=lambda row: row.pr or 0)
    issues = tuple(run.read(BACKLOG_ISSUES, ""))
    auto_start = settings_of(run.connection, run.project).backlog_auto_start
    line = backlog_line_of(run, issues) if auto_start else BacklogLine(issues=[])
    issue = _backlog_issue_to_start(the_pass, line.issues)
    backlog = [] if issue is None else [backlog_branch(issue)]
    listed = [row.branch for row in resumed] + backlog
    capped = capped_branches(run.connection, run.project.id)
    return _Candidates(
        branches=tuple(branch for branch in dict.fromkeys(listed) if branch not in capped),
        issue=issue,
        rows=tuple(rows),
        backlog_line=frozenset(backlog_branch(issue.number) for issue in line.issues).union(line.waiting),
        waiting=line.waiting,
        merged=line.merged,
        issues=issues,
    )


def _runs_its_job(facts: BranchFacts) -> bool:
    """Whether the live worker of the branch's session runs a job with no wedge verdict, such as a
    worker that waits at `GATE: waiting` on an open PR or a draft. The takeover refuses such a holder,
    so a pass tries no launch of the branch, and the supervisor step reads the wait. A wedged worker
    meets the stall stop of the pass, whose launches relaunch its branch."""
    holder = facts.holder
    return facts.worker_activity == "working" and holder is not None and holder.wedge is None


def _launch_each(the_pass: _Pass, branches: Sequence[str], refused: set[LaunchBlockScope]) -> tuple[set[str], bool]:
    """Try each branch in order, and return those whose worker started, or would start in a dry run,
    with whether the machine still allows launches. A refusal about the machine ends the launches.
    Add the scope of each refusal that holds a launch block to `refused`. Each branch gets one line,
    which ends with the seconds the launch took, and the lines that the launch printed follow it,
    indented. Once the run has lasted
    `PASS_LAUNCH_BUDGET`, the branches left wait for the next pass, so that the watchdog's threshold
    bounds the run."""
    if not branches:
        pass_line("the pass", "no branch waits")
    launched: set[str] = set()
    for index, branch in enumerate(branches):
        if datetime.now(UTC) - the_pass.started >= PASS_LAUNCH_BUDGET:
            budget = format_duration(PASS_LAUNCH_BUDGET)
            left = len(branches) - index
            noun = "branch" if left == 1 else "branches"
            pass_line(
                "the pass", f"the launch budget of {budget} ran out, so the next pass tries the {left} {noun} left"
            )
            break
        details = io.StringIO()
        started = time.monotonic()
        machine_refused = False
        try:
            with naming_the_holder(), redirect_stdout(details):
                text = start(the_pass.launch(branch), None)
        except MachineRefusalError as error:
            refused.add(error.scope)
            text = f"skipped: {_reason(branch, error)}; the machine refuses every further launch of this pass"
            machine_refused = True
        except LaunchRefusedError as error:
            refused.add(error.scope)
            text = f"skipped: {_reason(branch, error)}"
        except YesMergeError as error:
            text = f"skipped: {_reason(branch, error)}"
        else:
            launched.add(branch)
        pass_line(branch, f"{text}; {took_text(started)}", details.getvalue())
        if machine_refused:
            return launched, False
    return launched, True


def _note_the_waiting(the_pass: _Pass, waiting: Mapping[str, str], *, dry_run: bool) -> None:
    """Say why each backlog branch that the pause holds waits, and write its throttled note. A dry
    run writes no note."""
    run = the_pass.run
    for branch, reason in waiting.items():
        pass_line(branch, reason)
        if not dry_run:
            note = LaunchNote(
                project_id=run.project.id,
                branch=branch,
                kind="throttled",
                reason=reason,
                since=run.now,
            )
            put_launch_note(run.connection, note)


def _comment_on_the_started_issue(the_pass: _Pass, issue: int | None, launched: set[str]) -> None:
    if issue is not None and backlog_branch(issue) in launched:
        comment = f"Started automatically: worker on branch {backlog_branch(issue)}."
        github.add_comment(the_pass.run.project.repo, issue, comment, the_pass.run.timeout)


def _backlog_issue_to_start(the_pass: _Pass, line: Sequence[BacklogIssue]) -> int | None:
    """The first issue of the backlog `line`. While the daily cap holds, the pass passes over every
    backlog issue but an urgent one, which the line puts first, and says so in one line."""
    if not line:
        return None
    run = the_pass.run
    reason = daily_cap_reason(run.connection, run.project, run.now)
    if reason is None or URGENT_LABEL in line[0].labels:
        return line[0].number
    pass_line("the pass", f"passes over the backlog issues: {reason}")
    return None


def _settle_the_notes(the_pass: _Pass, candidates: _Candidates) -> None:
    """Settle the throttled and failed notes of the board's branches that no longer wait, and of the
    branches whose work finished after the note, which the board no longer shows. Settle the throttled
    note of a backlog branch that no pass tries, because no later launch of it would settle the note.
    A capped note is the supervisor step's."""
    connection, project_id = the_pass.run.connection, the_pass.run.project.id
    no_longer_waiting = {row.branch for row in candidates.rows if row.state not in board_rules.TRIED_BY_A_PASS}
    tried = candidates.backlog_line.union(candidates.branches)
    for note in launch_notes_of_project(connection, project_id):
        if note.kind == "capped":
            continue
        if note.branch in no_longer_waiting:
            reason = "it no longer waits"
        elif closed_after_note(note, work_items_of_branch(connection, project_id, note.branch), FINISHED_OUTCOMES):
            reason = "its work finished"
        elif note.kind == "throttled" and backlog_issue(note.branch) is not None and note.branch not in tried:
            reason = "no pass tries it"
        else:
            continue
        settle_launch_note(connection, project_id, note.branch)
        pass_line(note.branch, f"settled its {note.kind} note, because {reason}")


def _print_unblocked_sub_issues(run: GateRun, pr: int, branch: str) -> None:
    """Print the open sibling sub-issues whose `after` line names the issue of the `backlog/<n>`
    branch and no longer holds them back, such as `Plan #40: #52 unblocked #45, #46`. A parent of
    another repository is named with its repository, such as `Plan owner/name#40`. An issue without
    a parent prints nothing. A sibling of another repository than the branch's is left out, since the
    bare numbers of its `after` line name issues of that repository."""
    number = backlog_issue(branch)
    if number is None:
        return
    repo = run.project.repo
    parent = github.issue(repo, number, run.timeout).parent_reference(repo)
    if parent is None:
        return
    open_siblings = [
        sibling
        for sibling in github.sub_issues(parent.repo, parent.number, run.timeout)
        if sibling.closing is None and same_repository(sibling.repo, repo)
    ]
    open_after = {sibling.number: parse_body(sibling.body).after for sibling in open_siblings}
    waiting_on_issue = {sibling: after for sibling, after in open_after.items() if number in after}
    blocking = blocking_items(run, {item for after in waiting_on_issue.values() for item in after})
    unblocked = [sibling for sibling, after in waiting_on_issue.items() if blocking.isdisjoint(after)]
    print(f"Plan {parent.name_in(repo)}: #{pr} unblocked {numbers_text(unblocked) or 'nothing else'}")


def _reason(branch: str, error: YesMergeError) -> str:
    """The refusal without the branch's name, which the pass's line already starts with."""
    return str(error).removeprefix(f"{branch}: ").removeprefix(f"{branch} ")
