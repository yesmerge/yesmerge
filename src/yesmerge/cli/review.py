"""`yesmerge review`: the review runs and findings of a PR, and the launch of one reviewer run. Each
command but `later-reviewer`, `reviewer-settings` and `fill-places` acts on the project whose
repository holds the current folder. `fill-places`, in `yesmerge.cli.finding_places`, acts on every
project. A command that names a PR finds the PR's work item through `work_item_of_pr` of
`yesmerge.cli.work_items`, and a check that makes no GitHub call through `numbered_work_item_of_pr`.
`later-reviewer` reads the Codex limits of the machine."""

import dataclasses
import shutil
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

from pydantic import BaseModel, TypeAdapter, ValidationError

from yesmerge import workers
from yesmerge.cli import approvals
from yesmerge.cli.challenge import SignalReadError, challenge_unanswered_events
from yesmerge.cli.direction_events import REVIEW_RECORD_SIGNALS
from yesmerge.cli.headless_runs import (
    arm_command,
    arm_environment,
    checked_start,
    checkout_arm_environment,
    fallback_role,
    found_servers_unavailable,
    last_message_file,
    log_no_first_output,
    stopped_at_usage_limit,
    store_claude_limits,
)
from yesmerge.cli.note import project_database
from yesmerge.cli.vendor_origins import VENDOR_ORIGINS
from yesmerge.cli.work_items import numbered_work_item_of_pr, project_human_list, work_item_of_pr
from yesmerge.config import load_machine_config
from yesmerge.domain import later_reviewer as later
from yesmerge.domain.complexity import is_high_risk
from yesmerge.domain.direction import MERGING_ANSWERS, challenge_command, first_round_head
from yesmerge.domain.display import local_time
from yesmerge.domain.failed_launch import (
    EarlierLaunches,
    FailedEnd,
    FailedRun,
    failed_end,
    launches_again,
    run_status,
    step_left,
    substitute_vendor,
)
from yesmerge.domain.kinds import backlog_issue
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE
from yesmerge.domain.protected_paths import unmatched_item
from yesmerge.domain.review_launch import (
    DIFF_FILE_NAME,
    REUSE_TAG,
    VENDOR_OUTAGE_POINTER,
    Arm,
    ArmRun,
    LaunchRequest,
    PostedFinding,
    PriorReview,
    PromptValues,
    ReviewerFinding,
    ReviewRequest,
    arm_of_round,
    coding_standards,
    comment_body,
    launch_independence,
    launch_refusal,
    pull_request_context,
    reviewer_prompt,
    unmatched_comment_with_item,
)
from yesmerge.domain.review_transcript import TranscriptEntry, build_transcript, comment_ref
from yesmerge.domain.runner import GIGABYTE
from yesmerge.domain.vendors import VENDORS
from yesmerge.entry import installing
from yesmerge.models import Project, YesMergeError, refused_file, validation_problems
from yesmerge.models.challenges import second_review_key
from yesmerge.models.github import ChangedFile, LineComment, PullRequest
from yesmerge.models.reviews import (
    MIN_SCORE,
    REUSE_ROLE,
    SERIOUS_SCORE,
    NewReviewRun,
    PriorRound,
    RecordedFinding,
    ReviewRecord,
    RunRole,
    RunStatus,
    TriageRecord,
    Vendor,
    vendor_of_model,
)
from yesmerge.models.usage import UsageByModel
from yesmerge.models.work import WorkItem
from yesmerge.names import TOOL_NAME
from yesmerge.origins import agent_clis, antigravity, codex, command, git, github, processes, transcripts
from yesmerge.platform import temporary_root
from yesmerge.project import load_project_config
from yesmerge.store.challenges import challenges_of_work_item
from yesmerge.store.complexity import checkpoints_of
from yesmerge.store.connection import Connection, DatabaseOperationalError, open_database, take_lock
from yesmerge.store.reviews import (
    add_review_run,
    comment_urls,
    findings_of,
    has_review_number,
    newest_finished_run,
    newest_review_1_holds_accepted_finding,
    review_runs_of,
    review_status,
)
from yesmerge.store.tool_runs import RunPurpose, log_spent_retries, log_unavailable_servers, log_usage_limit
from yesmerge.store.usage import newest_sample

_TRANSCRIPT = TypeAdapter(list[TranscriptEntry])
_FINDINGS = TypeAdapter(list[ReviewerFinding])
#: The folder that holds the folder of a reviewer run's findings file. A Claude reviewer's settings file
#: lets the reviewer write under this folder and nowhere in the worktree.
FINDINGS_ROOT = temporary_root()
#: The file in which a reviewer run hands in its findings.
FINDINGS_FILE_NAME = "findings.json"
#: The file beside a reviewer run's findings file that holds the PR and the backlog issue of its branch.
CONTEXT_FILE_NAME = "context.md"
#: The file beside the findings file of a reviewer run after round 1 that holds its findings history.
PRIOR_FILE_NAME = "prior.json"
#: The folder in the worktree's git folder that holds the launch files of the worktree's reviews. A
#: reviewer that writes in the worktree may remove a file it takes for one of its own, and `git
#: status` lists no file of the git folder.
LAUNCHES_FOLDER_NAME = "review-launches"
#: The end of the name of the file in which a launch writes what it knows of its reviewer run.
LAUNCH_FILE_SUFFIX = "_launch.json"
#: The end of the name of the file in the launch folder that holds the output of the launch of one
#: reviewer run of a round.
OUTPUT_SUFFIX = "_launch.out"
#: The end of the name of the mark file in the launch folder that a launch writes when its reviewer run
#: no longer reads the worktree.
READ_MARK_SUFFIX = ".read"
#: The seconds between two checks of whether another reviewer run of the round still reads the worktree.
READ_CHECK_SECONDS = 5.0
#: The second round of stage E.
SECOND_ROUND = 2
_NO_TOKENS = "the close of the work item counts none of this run's tokens"
#: The ends of a failed launch whose own step writes the failure at ERROR, so that the spent retries
#: of a run that ended so get no second ERROR line.
_ENDS_LOGGED_AT_ERROR: frozenset[FailedEnd] = frozenset({"start", "no-output"})
#: How often the launch reads the free memory while it waits to launch again a run that memory
#: pressure ended, and how long it waits at most.
MEMORY_CHECK_SECONDS = 60
MEMORY_WAIT_SECONDS = 60 * 60
#: The statuses that a triage file names in place of the status of a failed launch: `timeout` for a run
#: that the implementer stopped, and `auth` for a run whose log names a rejected token, which no code detects.
_STATUSES_BY_HAND: frozenset[RunStatus] = frozenset({"timeout", "auth"})
#: How often the launch checks whether a release still installs, before it reads the installed release.
INSTALL_CHECK_SECONDS = 10
#: The fields of a run's record that `yesmerge review record --launch` takes from the reviewer run's launch file.
LAUNCH_FIELDS = frozenset(
    {"vendor", "model", "effort", "head_sha", "review_started_at", "duration_s", "reviewer_session_id", "skip_reason"}
)
#: How a launch of one reviewer run replaces its process with the installed release, which starts the
#: next launch of the request's run after the earlier launches.
type Restart = Callable[[LaunchRequest, EarlierLaunches], NoReturn]


@dataclass(frozen=True)
class TranscriptRequest:
    """The file of prior findings to write: the findings of PR `pr` in the `prior` round, for a
    reviewer of the change that `implementer_model` wrote."""

    pr: int
    prior: PriorRound
    implementer_model: str
    out: Path


@dataclass(frozen=True)
class FindingsHistory:
    """The findings history to write: the findings of the `vendor`'s prior run on PR `pr` of `repo`,
    which the comment URLs `urls` name, and the replies under them, for a reviewer of the change that
    `implementer_model` wrote."""

    repo: str
    pr: int
    vendor: Vendor
    urls: list[str]
    implementer_model: str


@dataclass(frozen=True)
class PriorRun:
    """The prior run of a reviewer run after round 1: its findings history, and the head that it reviewed."""

    history: FindingsHistory
    head: str


@dataclass(frozen=True)
class PostTarget:
    """Where a reviewer's findings go: PR `pr` of `repo` at the commit `head`, each comment
    starting with `tag`, with `timeout` seconds for each call to GitHub."""

    repo: str
    pr: int
    head: str
    tag: str
    timeout: float


@dataclass(frozen=True)
class LaunchEnd:
    """How one launch of a reviewer run ended: `failed` is None when the launch posted the findings.
    The launch wrote the reviewer run's output to `log`, and what it knows of the run to `run_file`.
    `model` is the model that the reviewer run ran."""

    failed: FailedEnd | None
    log: Path
    run_file: Path
    model: str


def launch(request: LaunchRequest, earlier: EarlierLaunches, restart: Restart) -> int:
    """Launch the reviewer run of `request` after its `earlier` launches, and launch it again as
    `launches_again` says. When the last launch of a failed run of round 2 failed, launch the run of
    the other vendor as its substitute, unless the PATH does not find that vendor's agent CLI. Hand
    each launch after the first one of this process to the installed release through `restart`, as `_restart_as_the_installed_release` says. A process that
    starts while a release installs may load files of the old release, so it waits for the install
    and then hands the first launch to the installed release too. After the last failed launch,
    print how each launch ended and the step left for the implementer, and exit 1."""
    if _waited_for_the_install():
        print("the installed release starts the launch", flush=True)
        restart(request, earlier)
    failed = _launch_or_restart(request, earlier, restart)
    if failed is None:
        return 0
    run, ends = failed
    _mark_read(request, run_stem(run.vendor, reuse=run.reuse))
    vendor = substitute_vendor(run, ends)
    if vendor is not None and not _agent_cli_on_the_path(vendor):
        program = VENDORS[vendor].program
        print(f"round 2 starts no {vendor} reviewer run in place of the failed one: `{program}` is not on the PATH")
        vendor = None
    step = step_left(run, ends, substitute_starts=vendor is not None)
    if vendor is not None:
        print(
            f"round 2 launches the {vendor} reviewer run in place of the failed one. {step} "
            f"{VENDOR_OUTAGE_POINTER} the failed run.",
            flush=True,
        )
        substitute_request = dataclasses.replace(request, vendor=vendor)
        _restart_as_the_installed_release(substitute_request, EarlierLaunches(substitute=True, ends=()), restart)
    print(
        f"The failed launches of the {run_stem(run.vendor, reuse=run.reuse)} reviewer run ended: {', '.join(ends)}. "
        f"{step} "
        f"{VENDOR_OUTAGE_POINTER} the run."
    )
    return 1


def _agent_cli_on_the_path(vendor: Vendor) -> bool:
    """Whether the PATH of a reviewer run's environment finds the agent CLI of `vendor`, such as
    `codex`, so that a substitute of round 2 starts only on a machine that has its CLI. The check opens
    no database, because a delivery during the failed run can move the database to a migration that
    this process does not know."""
    checkout = git.primary_checkout(Path.cwd(), load_machine_config().call_timeout_seconds)
    return agent_clis.on_the_path(VENDORS[vendor].program, checkout_arm_environment(checkout))


def _launch_or_restart(
    request: LaunchRequest, earlier: EarlierLaunches, restart: Restart
) -> tuple[FailedRun, list[FailedEnd]] | None:
    """Launch the reviewer run of `request` after its `earlier` launches, and return None when the
    launch posted its findings. When `launches_again` allows another launch, keep the log and the
    launch file of the failed launch beside them, under the launch's number, such as `claude.1.log`.
    After a launch that ended under memory pressure, wait for free memory, as `_wait_for_memory`
    says. Then hand the next launch to the installed release, as `_restart_as_the_installed_release`
    says. Otherwise return the run with the end of each failed launch. Write the spent retries to the
    log of tool runs at ERROR, except after an end whose own step wrote it at ERROR: a failed start
    check and a run without first output. After a usage limit, write the limit at WARNING instead,
    because a launch after the reset of the limit can succeed. After an error whose printed answer
    says that the servers of the run's model were unavailable, write the spent retries at WARNING,
    because a launch after the servers recover can succeed. A run with a changed checkout keeps the
    ERROR, because no later run brings back its lost review."""
    assert request.vendor is not None, "a round names the vendor of each launch of one reviewer run"
    run = FailedRun(
        pr=request.pr,
        review_number=request.review_number,
        vendor=request.vendor,
        reuse=request.reuse,
        substitute=earlier.substitute,
    )
    end = _launch_once(request, earlier)
    _write_status(end)
    if end.failed is None:
        return None
    ends: list[FailedEnd] = [*earlier.ends, end.failed]
    if launches_again(run, ends, end.model):
        _before_the_next_launch(end, len(ends))
        _restart_as_the_installed_release(
            request, EarlierLaunches(substitute=run.substitute, ends=tuple(ends)), restart
        )
    purpose = _reviewer_purpose(run_stem(run.vendor, reuse=run.reuse), run.pr)
    if end.failed == "quota":
        log_usage_limit(purpose, ends, end.log)
    elif end.failed == "error" and found_servers_unavailable(end.model, end.log):
        log_unavailable_servers(purpose, ends, end.log)
    elif end.failed not in _ENDS_LOGGED_AT_ERROR:
        log_spent_retries(purpose, ends, end.log)
    return run, ends


def _write_status(end: LaunchEnd) -> None:
    """Write into the launch file of the launch that ended with `end` the status of the run's review
    record: `ok` for a launch that posted its findings, and `timeout` for a launch that YesMerge killed at
    its time limit, also when the checkout changed during the run. Any other failed launch writes the status of
    its failed end, as `run_status` says."""
    run = read_file(ArmRun, end.run_file)
    status: RunStatus = "ok" if end.failed is None else "timeout" if run.timed_out else run_status(end.failed)
    write_run(end.run_file, run.model_copy(update={"status": status}))


def _reviewer_purpose(stem: str, pr: int) -> RunPurpose:
    """The purpose of the reviewer run of `stem`, such as `codex`, on PR `pr` in the log of tool runs."""
    return RunPurpose(name=f"the {stem} reviewer run", pr=pr)


def _restart_as_the_installed_release(request: LaunchRequest, earlier: EarlierLaunches, restart: Restart) -> NoReturn:
    """Hand the next launch of `request` after its `earlier` launches to the installed release through
    `restart`, with no test of whether a delivery installed a new release meanwhile. A delivery may
    replace the files that the next launch reads, such as the prompt files, and migrate the database
    past the newest migration of the loaded code. Wait first while a release installs, as
    `_waited_for_the_install` says."""
    _waited_for_the_install()
    print("the installed release starts the next launch", flush=True)
    restart(request, earlier)


def _waited_for_the_install() -> bool:
    """Wait while the install marker of `yesmerge.entry` stands, checking every `INSTALL_CHECK_SECONDS`,
    and return whether the marker stood. The install rewrites the tool's files in place, so a read of
    the installed release meanwhile may find no release. The marker counts no more at its age limit,
    which ends the wait."""
    if not installing(datetime.now(UTC)):
        return False
    print("a release installs; the next launch waits for the end of the install", flush=True)
    while installing(datetime.now(UTC)):
        time.sleep(INSTALL_CHECK_SECONDS)
    return True


def _before_the_next_launch(end: LaunchEnd, number: int) -> None:
    """Keep the log and the launch file of the failed launch `number` under its number, and wait for
    free memory after a launch that ended under memory pressure."""
    kept_log = shutil.copyfile(end.log, end.log.with_suffix(f".{number}.log"))
    kept_run = shutil.copyfile(end.run_file, end.run_file.with_suffix(f".{number}.json"))
    print(f"launch {number} ended: {end.failed}, kept in {kept_log} and {kept_run}; the run starts again", flush=True)
    if end.failed == "memory":
        _wait_for_memory(load_machine_config().call_timeout_seconds)


def _wait_for_memory(timeout: float) -> None:
    """Wait until the free memory rises above its reading at the call, reading it every
    `MEMORY_CHECK_SECONDS`, and at most `MEMORY_WAIT_SECONDS`."""
    start = processes.physical_memory(timeout).free_bytes
    print(
        f"the kernel ended the reviewer run under memory pressure, with {start / GIGABYTE:.1f} GB free; the run "
        f"starts again when more memory is free, after {MEMORY_WAIT_SECONDS} s at the latest",
        flush=True,
    )
    for _ in range(MEMORY_WAIT_SECONDS // MEMORY_CHECK_SECONDS):
        time.sleep(MEMORY_CHECK_SECONDS)
        if processes.physical_memory(timeout).free_bytes > start:
            return


def _launch_once(request: LaunchRequest, earlier: EarlierLaunches) -> LaunchEnd:
    """Start one reviewer run from the current folder at its head after the `earlier` launches of the
    run, and wait for the reviewer run. The run starts on the model of the fallback role of its
    role, as `_arm_on_its_week` says. Write the reviewer run's
    output to `<vendor>.log` and what the launch knows of the run to `<vendor>_launch.json`, in the
    worktree's git folder, with the run's role and the status of each earlier failed launch. The
    reviewer run writes its findings to a file: a Claude reviewer run with a file-writing tool, a Codex reviewer run as the last message that `codex exec -o` writes, and an `agy` reviewer run
    as its printed answer, which this command writes to the file. A reviewer run reads
    the PR and its branch's issue in `CONTEXT_FILE_NAME` beside the findings file, because the sandbox
    of a Codex reviewer run refuses the network and a Claude reviewer run's settings allow no
    `gh issue view`. This command then waits until no other reviewer run of the round reads the worktree,
    as `wait_for_the_reads` says. It then posts each finding on the PR with the vendor's identity, writes each comment's URL to `<vendor>_launch.json` as the comment is
    posted, and removes the findings file's folder once every finding is posted. A reviewer run whose
    settings deny every command, such as an `agy` run, reads the PR's diff in `DIFF_FILE_NAME` beside
    the findings file. When the files of the checkout changed during such a run, the launch posts none
    of its findings and returns the end `changed-checkout`. When they changed during any other run, the
    launch prints a warning. The reuse reviewer
    writes `claude-reuse.log` and `claude-reuse_launch.json` beside the files of the Claude reviewer run, and
    its comments start with `REUSE_TAG`. A reviewer run that exited non-zero, or that wrote no findings file
    or a refused one, posts nothing, and the launch returns how the run failed. A reviewer run whose
    agent CLI fails the start check of `checked_start` never starts, and the launch returns the end
    `start`. A reviewer run still running
    at the machine config's headless run timeout is killed, and its `<vendor>_launch.json` holds
    `timed_out: true`. The launch kills a reviewer run whose log is still empty at the first-output
    limit of its vendor, and writes the run to the runner's error log. Its `<vendor>_launch.json`
    then holds `no_first_output: true`. A launch whose local head is not the PR's head on GitHub is refused. When the
    local head or the PR's head is another commit after the reviewer run ends, `<vendor>_launch.json` holds
    `head_moved: true`. A launch of a reviewer run whose earlier launch still runs is refused, as
    `sole_launch` says. A launch that `refuse_a_forbidden_launch` refuses is refused before any reviewer run
    runs. The request names the vendor, as `yesmerge.cli.review_round` names it in each launch of a
    round. After round 1, the launch hands the reviewer run its prior review, as
    `_vendor_and_prior_run` says, with the findings history in `PRIOR_FILE_NAME` beside the findings
    file."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = Path.cwd()
    head = git.head_commit(checkout, timeout)
    with project_database() as (connection, project):
        refuse_a_forbidden_launch(connection, project, request)
        vendor, prior_run = _vendor_and_prior_run(connection, project, request)
        environment = arm_environment(project)
        arm = _arm_on_its_week(
            connection,
            arm_of_round(vendor, request.review_number, spec_pr=request.spec_pr, new_session_id=str(uuid.uuid4())),
            earlier.ends,
        )
    pull_request = github.pull_request(project.repo, request.pr, timeout)
    if pull_request.head_sha != head:
        raise YesMergeError(
            f"PR #{request.pr} has the head {pull_request.head_sha} on GitHub, not the local head {head}; "
            "push the local head, or wait until GitHub shows the push, and launch again"
        )
    folder = launch_folder(checkout, request, timeout)
    stem = run_stem(arm.vendor, reuse=request.reuse)
    log = folder / f"{stem}.log"
    run_file = folder / f"{stem}{LAUNCH_FILE_SUFFIX}"
    with sole_launch(log) as lock_descriptor:
        findings_file = Path(tempfile.mkdtemp(prefix=f"{TOOL_NAME}-review-", dir=FINDINGS_ROOT)) / FINDINGS_FILE_NAME
        if VENDORS[arm.vendor].fetches_the_base:
            # A Codex reviewer run cannot fetch the ref that its diff reads, and the launch of an `agy` reviewer
            # run reads the ref to write the diff file. A launch of another vendor fetches nothing, so that the
            # launches of one round never wait on the ref's lock.
            git.fetch(project.primary_checkout, pull_request.base_branch, timeout)
        write_context(project, pull_request, findings_file.with_name(CONTEXT_FILE_NAME), timeout)
        tree_before = (
            before_a_run_without_commands(checkout, pull_request, findings_file, timeout)
            if VENDORS[arm.vendor].commands_denied
            else git.worktree_tree(checkout, timeout)
        )
        prior = _prior_review(prior_run, findings_file.parent, timeout)
        files = github.whole_file_list(github.files(project.repo, request.pr, timeout), request.pr)
        prompt = launch_prompt(
            dataclasses.replace(request, vendor=arm.vendor, prior=prior), project, pull_request, files, findings_file
        )
        argv = arm_command(arm, prompt, workers.REVIEWER_SETTINGS_FILE, last_message_file(arm.vendor, findings_file))
        started = datetime.now(UTC)
        failed_start = checked_start(argv[0], checkout, environment, log)
        purpose = _reviewer_purpose(stem, request.pr)
        exit_status, stopped = (
            (failed_start.exit_status, None)
            if failed_start is not None
            else _reviewer_exit(argv, checkout, environment, log, lock_descriptor, arm.vendor, purpose)
        )
        no_first_output = isinstance(stopped, command.NoFirstOutputError)
        if no_first_output:
            log_no_first_output(project.repo, purpose.text(), stopped)
        finished = datetime.now(UTC)
        run = ArmRun(
            vendor=arm.vendor,
            model=arm.model,
            effort=arm.effort,
            head_sha=head,
            review_started_at=started,
            finished_at=finished,
            duration_s=(finished - started).total_seconds(),
            exit_status=exit_status,
            reviewer_session_id=None
            if failed_start is not None
            else VENDOR_ORIGINS[arm.vendor].session_id(arm.session_id, log.read_text(encoding="utf-8")),
            comment_urls=[],
            timed_out=stopped is not None and not no_first_output,
            no_first_output=no_first_output,
            head_moved=False,
            role=_launch_role(request, earlier),
            earlier_statuses=[run_status(end) for end in earlier.ends],
        )
        write_run(run_file, run)
        # The run is on disk before the reads, so a failed read loses no run. GitHub shows a push some
        # seconds late, so a commit of the checkout during the reviewer run counts too.
        if git.head_commit(checkout, timeout) != head or _pull_request_head(project.repo, request.pr, timeout) != head:
            run = _with_moved_head(run, run_file, request.pr)
        print(f"{arm.vendor} {arm.model} exited {exit_status} after {run.duration_s:.0f} s: {run_file}, {log}")
        if failed_start is not None:
            return LaunchEnd("start", log, run_file, arm.model)
        dropped = changed_during_run(checkout, tree_before, timeout) and _drops_findings_of_changed_files(arm.vendor)
        # Dropped findings count before a timeout, so that no second launch of such a run reads the changed files.
        # Any other run that failed keeps its own end, and its second launch reads the changed files.
        if dropped or exit_status != 0:
            return LaunchEnd(
                "changed-checkout" if dropped else _failed_end(run, log.read_text(encoding="utf-8")),
                log,
                run_file,
                arm.model,
            )
        try:
            findings = read_findings(arm.vendor, log, findings_file)
        except YesMergeError as error:
            print(error)
            return LaunchEnd(_failed_end(run, log.read_text(encoding="utf-8")), log, run_file, arm.model)
        wait_for_the_reads(folder, stem, timeout)
        tag = REUSE_TAG if request.reuse else VENDORS[arm.vendor].identity
        _post_findings(PostTarget(project.repo, request.pr, head, tag, timeout), findings, run_file, run)
        shutil.rmtree(findings_file.parent)
        return LaunchEnd(None, log, run_file, arm.model)


def _with_moved_head(run: ArmRun, run_file: Path, pr: int) -> ArmRun:
    """`run` with `head_moved`, written to `run_file`, after a warning that the local head or the head of
    PR `pr` moved away from the reviewed head during the run."""
    print(
        f"warning: the local head or the head of PR #{pr} moved away from {run.head_sha} during the review: "
        "launch this reviewer run again at the new head"
    )
    moved = run.model_copy(update={"head_moved": True})
    write_run(run_file, moved)
    return moved


def _launch_role(request: LaunchRequest, earlier: EarlierLaunches) -> RunRole:
    """The role of the reviewer run of `request` after its `earlier` launches: `reuse` for the reuse
    reviewer, `substitute` for the run of round 2 that substitutes a failed run, and `scheduled` otherwise."""
    if request.reuse:
        return REUSE_ROLE
    return "substitute" if earlier.substitute else "scheduled"


def _arm_on_its_week(connection: Connection, arm: Arm, ends: Sequence[FailedEnd]) -> Arm:
    """`arm` on the model and at the effort of the fallback role of its model, as `fallback_role` says,
    after the failed launches `ends` of the run. An end at the usage limit among `ends` makes the run fall
    back, because only a run of a model with a fallback launches again after that end."""
    fallback = fallback_role(connection, arm.model, after_usage_limit="quota" in ends)
    if fallback is None:
        return arm
    return arm.model_copy(update={"model": MODEL_OF_ROLE[fallback], "effort": EFFORT_OF_ROLE[fallback]})


def _failed_end(run: ArmRun, log: str) -> FailedEnd:
    """How the failed launch of `run` ended, as `failed_end` says of the run and of the text of its
    `log`, as `text_of_log` of its vendor reads it. An error whose printed answer says that the run
    stopped at the usage limit, such as the answer of an `agy` run, ends at the usage limit instead."""
    text_of_log = VENDOR_ORIGINS[run.vendor].text_of_log
    end = failed_end(run, log if text_of_log is None else text_of_log(log))
    return "quota" if end == "error" and stopped_at_usage_limit(run.model, log) else end


def _reviewer_exit(  # noqa: PLR0913 -- a bundle of the run's options would serve only this call
    argv: list[str],
    checkout: Path,
    environment: dict[str, str],
    log: Path,
    lock_descriptor: int,
    vendor: Vendor,
    purpose: RunPurpose,
) -> tuple[int, command.RunTimedOutError | None]:
    """Run the reviewer run `argv` of `vendor` for `purpose` in `checkout` with `environment`, its
    output in `log`, and return its exit status and the error of the limit at which YesMerge killed
    it: the machine config's headless run timeout, or the first-output limit of `vendor`. The run
    inherits the descriptor of the launch's lock, as `sole_launch` says. A Claude run, also a killed
    one, stores the limits that it printed, as `store_claude_limits` says."""
    started_at = datetime.now(UTC)
    try:
        exit_status = command.run_to_log(
            argv,
            checkout,
            environment,
            log,
            purpose=purpose,
            time_limit=load_machine_config().headless_run_timeout_seconds(),
            first_output_limit=VENDOR_ORIGINS[vendor].first_output_seconds,
            inherited_descriptors=(lock_descriptor,),
        )
    except command.RunTimedOutError as error:
        print(error)
        return error.exit_status, error
    finally:
        store_claude_limits(vendor, log.read_text(encoding="utf-8"), started_at)
    return exit_status, None


def record(record_path: Path, launch_path: Path | None = None) -> int:
    """Write the review run and the findings of the JSON file at `record_path` in one transaction.
    With `launch_path`, the file at `record_path` holds the triage fields alone, and the run takes the
    fields of `LAUNCH_FIELDS` from the reviewer run's launch file at `launch_path`. Then warn when no Claude transcript,
    no Codex rollout and no kept Antigravity answer carries the reviewer's session id, because the close of the work item then
    counts none of the run's tokens, as `_no_tokens_warning` says. When the session is there, store the tokens of a Codex
    or Gemini run, as `_reviewer_usage` reads them. A second record of a stored run keeps the stored tokens, and writes the triage of its
    findings over the stored findings, as `add_review_run` says, so that the signal check runs the
    challenger on a finding that the new triage escalates. After the write, resolve each open review
    thread that a finding of the run starts and that holds a reply, and warn when the resolution
    fails. Then run the challenger on each event that holds no answer, and exit 1 when a challenge
    exits 1. When a read of the signals fails, print the run's id with the error and exit 0. An error
    of a challenge itself fails the command."""
    if launch_path is None:
        recorded = read_file(ReviewRecord, record_path)
    else:
        recorded = _launched_review_record(record_path, launch_path)
    timeout = load_machine_config().call_timeout_seconds
    with _work_item(recorded.run.pr, timeout) as (connection, project, item):
        fields = recorded.run.model_dump(exclude={"pr"}) | {"work_item_id": item.id, "recorded_at": datetime.now(UTC)}
        run = NewReviewRun.model_validate(fields)
        if (warning := _no_tokens_warning(run)) is None:
            run = run.model_copy(update={"usage": _reviewer_usage(run)})
        written = add_review_run(connection, run, recorded.findings)
        stored = written.run
        action = "updated the triage of" if written.retriaged else "recorded"
        print(f"{action} review run {stored.id} of PR #{recorded.run.pr} with {len(recorded.findings)} findings")
        if warning is not None:
            print(warning)
        try:
            resolved = _resolve_replied_threads(project.repo, recorded, timeout)
        except YesMergeError as error:
            print(f"warning: recorded run {stored.id}; record it again to resolve its replied review threads: {error}")
        else:
            if resolved:
                print(f"resolved {resolved} review threads that hold a reply")
    try:
        return challenge_unanswered_events(recorded.run.pr, REVIEW_RECORD_SIGNALS)
    except SignalReadError as error:
        print(f"warning: recorded run {stored.id}; the signal check failed: {error}")
    return 0


def _reviewer_usage(run: NewReviewRun) -> UsageByModel | None:
    """The tokens by model of the reviewer session of `run`, as the `session_usage` of its vendor reads
    them. None for a Claude run, whose session the usage records cover. None also for a run whose
    session YesMerge cannot read, with a warning, so that a lost count never loses the record."""
    read = VENDOR_ORIGINS[run.vendor].session_usage
    if read is None or run.reviewer_session_id is None:
        return None
    try:
        return read(run.reviewer_session_id, run.model)
    except (YesMergeError, OSError, ValidationError) as error:
        print(f"warning: YesMerge stores no tokens of the run in review_runs: {error}")
        return None


def _no_tokens_warning(run: NewReviewRun) -> str | None:
    """The warning that the close of the work item counts none of the tokens of `run`, because the
    run names no reviewer session id, or because no Claude transcript, no Codex rollout and no kept
    Antigravity answer carries the id. A run that the round skipped spent no tokens, and gets no
    warning."""
    session_id = run.reviewer_session_id
    if run.status == "skipped":
        return None
    if session_id is None:
        return f"warning: the run names no reviewer session id, so {_NO_TOKENS}"
    if not (
        transcripts.transcript_files(session_id)
        or codex.rollouts(session_id)
        or antigravity.answer_file(session_id).is_file()
    ):
        return (
            "warning: no Claude transcript, no Codex rollout and no kept Antigravity answer carries the reviewer "
            f"session id {session_id}, so {_NO_TOKENS}"
        )
    return None


def _resolve_replied_threads(repo: str, recorded: ReviewRecord, timeout: float) -> int:
    """Resolve each open review thread that a finding of `recorded` starts and that holds a reply of a
    trusted author, and return the count of the threads resolved. A stranger's reply leaves the
    thread open. A finding of the PR's conversation starts no thread."""
    finding_ids = {
        comment_id
        for finding in recorded.findings
        if finding.comment_url is not None
        for kind, comment_id in [comment_ref(finding.comment_url)]
        if kind == "diff"
    }
    if not finding_ids:
        return 0
    replied = [
        thread
        for thread in github.review_threads(repo, recorded.run.pr, timeout)
        if not thread.resolved and thread.first_comment_id in finding_ids and thread.trusted_comment_count > 1
    ]
    for thread in replied:
        github.resolve_review_thread(repo, thread.id, timeout)
    return len(replied)


def read_file[Model: BaseModel](model: type[Model], path: Path) -> Model:
    """The `model` that the JSON file at `path` holds, or the refusal that names the file."""
    try:
        return model.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as error:
        raise refused_file(path, error) from error


def _launched_review_record(triage_path: Path, launch_path: Path) -> ReviewRecord:
    """The record of the triage fields and the findings of the file at `triage_path`, with the
    fields of `LAUNCH_FIELDS` of the launch file at `launch_path`. The run takes the status that the
    triage file names, or else the status of the launch file. A triage file replaces the status of a
    failed launch only with a status of `_STATUSES_BY_HAND`. The run takes its role from the launch
    file, as `_launch_file_role` says, and the status of each earlier failed launch into its
    `independence_note`. Each finding takes the facts of
    its comment in the launch file, as `_with_posted_facts` says. When the launch file holds posted
    findings, a finding whose comment URL names none of them is refused. A launch file of an earlier
    YesMerge holds none, and its findings keep no facts. A timed-out launch needs the status
    `timeout`, and a launch that exited non-zero needs a status other than `ok`. A launch that the
    round skipped needs the status `skipped`, and the status `skipped` needs such a launch. A triage file that
    names no `independence` gets the independence that `launch_independence` reads from the launch
    files of the launch file's folder, the reviewer runs of the round."""
    launched = read_file(ArmRun, launch_path)
    triage = read_file(TriageRecord, triage_path)
    status = triage.run.status or launched.status
    if status is None:
        raise YesMergeError(
            f"neither {triage_path} nor its launch file {launch_path} names the status of the run; a launch file "
            "of an earlier YesMerge names none, so write the status in the triage file"
        )
    if launched.status not in (None, status) and (launched.status == "ok" or status not in _STATUSES_BY_HAND):
        raise YesMergeError(
            f"{triage_path} gives the status {status} to the launch of {launch_path}, whose launch file holds the "
            f"status {launched.status}; a triage file replaces the status of a failed launch only with timeout, "
            "for a run that you stopped, or with auth, for a rejected token"
        )
    if (launched.timed_out and status != "timeout") or (launched.exit_status != 0 and status == "ok"):
        raise YesMergeError(
            f"{triage_path} gives the status {status} to the launch of {launch_path}, which holds exit_status "
            f"{launched.exit_status} and timed_out {str(launched.timed_out).lower()}; a timed-out launch takes the "
            "status timeout, and a launch that exited non-zero takes a status other than ok"
        )
    if (launched.skip_reason is None) == (status == "skipped"):
        end = "started" if launched.skip_reason is None else "the round skipped"
        raise YesMergeError(
            f"{triage_path} gives the status {status} to the launch of {launch_path}, which {end}; "
            "a launch that the round skipped takes the status skipped, and only such a launch"
        )
    independence = triage.run.independence
    if independence is None:
        round_runs = [read_file(ArmRun, path) for path in launch_path.parent.glob(f"*{LAUNCH_FILE_SUFFIX}")]
        independence = launch_independence(launched, round_runs)
        if independence == "unknown":
            print(
                f"independence unknown: another reviewer run of the round posted comments and ended before the run "
                f"of {launch_path} started"
            )
    run = (
        triage.run.model_dump()
        | launched.model_dump(include=set(LAUNCH_FIELDS))
        | {
            "status": status,
            "role": _launch_file_role(launched, launch_path),
            "independence": independence,
            "independence_note": _independence_note(triage.run.independence_note, launched.earlier_statuses),
        }
    )
    posted = {finding.comment_url: finding for finding in launched.posted_findings}
    unposted = [finding.comment_url for finding in triage.findings if posted and finding.comment_url not in posted]
    if unposted:
        raise YesMergeError(
            f"{triage_path} names comment URLs that no posted finding of {launch_path} holds: {', '.join(map(str, unposted))}; "
            "copy each comment_url from comment_urls of the launch file"
        )
    findings = [_with_posted_facts(finding, posted.get(finding.comment_url or "")) for finding in triage.findings]
    try:
        return ReviewRecord.model_validate({"run": run, "findings": findings})
    except ValidationError as error:
        problems = validation_problems(error)
        raise YesMergeError(f"{triage_path} with the launch file {launch_path} is refused: {problems}") from error


def _launch_file_role(launched: ArmRun, launch_path: Path) -> RunRole:
    """The role of the run of the launch file `launched` at `launch_path`. A launch file of an earlier
    YesMerge names no role: the launch file of the reuse reviewer then gives `reuse`, and every other
    launch file gives `scheduled`."""
    if launched.role is not None:
        return launched.role
    reuse_file_name = f"{run_stem(launched.vendor, reuse=True)}{LAUNCH_FILE_SUFFIX}"
    return REUSE_ROLE if launch_path.name == reuse_file_name else "scheduled"


def _independence_note(triage_note: str | None, earlier_statuses: Sequence[RunStatus]) -> str | None:
    """The `independence_note` of a recorded run: the note of its triage file, then the status of each
    earlier failed launch of the run. None when the two hold nothing."""
    earlier_note = f"earlier failed launches: {', '.join(earlier_statuses)}" if earlier_statuses else None
    return "; ".join(note for note in (triage_note, earlier_note) if note) or None


def _with_posted_facts(finding: RecordedFinding, posted: PostedFinding | None) -> dict[str, object]:
    """The fields of the triaged `finding`, with the path, the line and the Principle of `posted`, the
    launch's comment of the finding, when the launch file holds one. The reviewer's tag writes
    `severity_claimed`, which names that tag, when the reviewer gave one."""
    fields = finding.model_dump()
    if posted is None:
        return fields
    fields |= posted.model_dump(include={"path", "line", "principle"})
    if posted.tag is not None:
        fields["severity_claimed"] = posted.tag
    return fields


def status(pr: int, head: str) -> int:
    """Print as JSON whether a run of stage E that finished and was not contaminated reviewed the
    head, and the head of each vendor's newest run of stage E that finished."""
    with _work_item(pr, load_machine_config().call_timeout_seconds) as (connection, _, item):
        answer = review_status(connection, item.id, head)
    print(answer.model_dump_json())
    return 0


def transcript(request: TranscriptRequest) -> int:
    """Write the file of prior findings, and exit 1 with "no recorded findings" when the prior
    round holds none for the vendor and the role. A work item without a run of the prior round's
    review number is refused."""
    prior = request.prior
    timeout = load_machine_config().call_timeout_seconds
    with _work_item(request.pr, timeout) as (connection, project, item):
        if not has_review_number(connection, item.id, prior.review_number):
            raise YesMergeError(f"PR #{request.pr} holds no run of review {prior.review_number}")
        urls = comment_urls(connection, item.id, prior)
    if not urls:
        print("no recorded findings for that vendor, round and role — nothing to hand the reviewer")
        return 1
    history = FindingsHistory(project.repo, request.pr, prior.vendor, urls, request.implementer_model)
    _write_findings_history(history, request.out, timeout)
    return 0


def _write_findings_history(history: FindingsHistory, out: Path, timeout: float) -> None:
    """Write the findings history to `out`, and print the counts of its findings and its replies."""
    comments = github.pull_request_comments(history.repo, history.pr, timeout)
    entries = build_transcript(comments, history.urls, history.vendor, vendor_of_model(history.implementer_model))
    out.write_bytes(_TRANSCRIPT.dump_json(entries, indent=2))
    findings = sum(entry.kind == "finding" for entry in entries)
    print(f"{out}: {findings} findings, {len(entries) - findings} replies")


def _prior_review(prior_run: PriorRun | None, folder: Path, timeout: float) -> PriorReview | None:
    """The prior review of a reviewer run, with its findings history written to `PRIOR_FILE_NAME` in
    `folder`. A reviewer run without a prior run gets the round-1 request."""
    if prior_run is None:
        return None
    out = folder / PRIOR_FILE_NAME
    _write_findings_history(prior_run.history, out, timeout)
    return PriorReview(transcript=out, head=prior_run.head)


def _vendor_and_prior_run(
    connection: Connection, project: Project, request: LaunchRequest
) -> tuple[Vendor, PriorRun | None]:
    """The vendor that the request names, and the findings history of the reviewer run's prior run.
    Review k reads its prior run in review k - 1: the newest run of the vendor in that review that
    finished. Review 1 has no prior run, and neither has a vendor without such a run. A prior run that
    recorded no finding gives an empty findings history."""
    number = request.review_number
    vendor = request.vendor
    if vendor is None:
        raise AssertionError("`yesmerge.cli.review_round` launches a request without a vendor as a round")
    if number == 1:
        return vendor, None
    item = numbered_work_item_of_pr(connection, project, request.pr)
    run = newest_finished_run(connection, item.id, number - 1, vendor=vendor)
    if run is None:
        print(
            f"{vendor} has no finished run in review {number - 1}, so the reviewer run gets the round-1 request "
            "and no findings history; say so in the run's independence_note"
        )
        return vendor, None
    urls = [finding.comment_url for finding in findings_of(connection, run.id) if finding.comment_url is not None]
    if not urls:
        print(
            f"{vendor} recorded no finding in review {number - 1}, so the reviewer run gets an empty findings "
            "history; say so in the run's independence_note"
        )
    history = FindingsHistory(project.repo, request.pr, vendor, urls, run.implementer_model)
    return vendor, PriorRun(history, run.head_sha)


def later_vendor(connection: Connection, work_item_id: int, request: LaunchRequest) -> Vendor:
    """The vendor of a round after round 1 whose launch names no vendor. Review 2 runs the vendor that
    `later_reviewer` picks by the Codex limits, as `yesmerge review later-reviewer` does. A later review
    runs again the vendor of the newest run of the review before it that finished."""
    number = request.review_number
    if number == SECOND_ROUND:
        settings = load_machine_config().usage
        reviewer = later.later_reviewer(newest_sample(connection, "codex"), datetime.now(UTC), settings)
        print(f"review {number} runs {reviewer.vendor}: {reviewer.reason}")
        return reviewer.vendor
    run = newest_finished_run(connection, work_item_id, number - 1, vendor=None)
    if run is None:
        raise YesMergeError(
            f"review {number} runs the vendor of review {number - 1} again, and PR #{request.pr} holds no run of "
            f"review {number - 1} that finished; name the vendor in --vendor"
        )
    print(f"review {number} runs {run.vendor}, the vendor of review {number - 1}")
    return run.vendor


def later_reviewer(vendor: Vendor | None) -> int:
    """Print the vendor, the model and the effort of the reviewer of a round after round
    1, on one line, and the reason for the choice on stderr. A named `vendor` skips the Codex limits."""
    if vendor is not None:
        reviewer = later.named_later_reviewer(vendor)
    else:
        settings = load_machine_config().usage
        with open_database() as connection:
            reviewer = later.later_reviewer(newest_sample(connection, "codex"), datetime.now(UTC), settings)
    print(" ".join(field for field in (reviewer.vendor, reviewer.model, reviewer.effort) if field is not None))
    print(reviewer.reason, file=sys.stderr)
    return 0


def reviewer_settings() -> int:
    """Print the path of the settings file that a Claude reviewer starts with."""
    print(workers.REVIEWER_SETTINGS_FILE)
    return 0


def refuse_a_forbidden_launch(connection: Connection, project: Project, request: LaunchRequest) -> None:
    """Refuse a launch whose flags `launch_refusal` refuses, and a review after review 1 that *Round
    policy* of the `independent-review` skill forbids. Review 2 needs a finding of the newest review 1
    that scored `SERIOUS_SCORE` or more, passed every gate and was fixed. On a high-risk PR, a finding
    of any score does. A review of stage E after review 2 needs the challenger's answer keep or change, rewrite at
    the signal `second-review` after the newest round 1. A review after review 1 that the human authorized
    runs on the human's message that `request.authorization` quotes, checked as `yesmerge approve` checks a
    quote. A re-run of stage E after the human's changes starts again at review 1, which `review_runs` keys
    by the new head."""
    refusal = launch_refusal(request)
    if refusal is not None:
        raise YesMergeError(refusal)
    pr, number = request.pr, request.review_number
    if number == 1:
        return
    if request.authorization is not None:
        words = approvals.checked_words_of_project(project, request.authorization)
        print(f"review {number} of PR #{pr} runs on the human's message of {local_time(words.said_at)}")
        return
    item = numbered_work_item_of_pr(connection, project, pr)
    if number == SECOND_ROUND:
        _refuse_review_2_without_a_fix(connection, project, item)
    if number > SECOND_ROUND and not _newest_cycle_allows_review_3(connection, item.id):
        raise YesMergeError(
            f"review {number} of PR #{pr} runs only after the challenger answered keep or change, rewrite at the "
            f"signal second-review after the newest round 1, and PR #{pr} holds no such answer; "
            f"run `{challenge_command(pr, 'second-review', None)}` first. When the human authorized the review, "
            "such as after the challenger answered `change`, pass --quote with the human's whole message"
        )


def _refuse_review_2_without_a_fix(connection: Connection, project: Project, item: WorkItem) -> None:
    """Refuse review 2 unless the newest review 1 holds a finding that passed every gate and was fixed,
    with a score of `SERIOUS_SCORE` or more on a PR that is not high-risk."""
    test_paths = load_project_config(project.primary_checkout).test_paths
    high_risk = is_high_risk(checkpoints_of(connection, item.id), test_paths)
    if newest_review_1_holds_accepted_finding(connection, item.id, MIN_SCORE if high_risk else SERIOUS_SCORE):
        return
    subject = ", a high-risk PR," if high_risk else ""
    finding = "a finding that" if high_risk else f"a finding that scored {SERIOUS_SCORE} or more,"
    raise YesMergeError(
        f"review 2 of stage E of PR #{item.pr_number}{subject} runs only when the newest review 1 holds {finding} "
        "passed every gate and was fixed, and it holds none; a re-run of stage E after the human's changes starts "
        "again at review 1 at the new head"
    )


def _newest_cycle_allows_review_3(connection: Connection, work_item_id: int) -> bool:
    """Whether the event of the signal `second-review` of the newest cycle of stage E holds the answer keep
    or change, rewrite. An answer of an earlier cycle names the key of that cycle's event."""
    round_1_head = first_round_head(review_runs_of(connection, work_item_id))
    if round_1_head is None:
        return False
    key = second_review_key(round_1_head)
    return any(
        row.names_event("second-review", key) and row.answer in MERGING_ANSWERS["second-review"]
        for row in challenges_of_work_item(connection, work_item_id)
    )


def launch_prompt(  # noqa: PLR0913
    request: LaunchRequest, project: Project, pull_request: PullRequest, files: list[ChangedFile], findings_file: Path
) -> str:
    """The prompt of the reviewer run of `request.vendor`, as `reviewer_prompt` joins it from `files`,
    the files under review, and the project's config. The run reads the context file beside
    `findings_file`. A bundle of the five parameters would serve the launch and the replay alone, so
    the function takes five."""
    config = load_project_config(project.primary_checkout)
    slots = ReviewRequest(
        pr=request.pr,
        repository=project.repo,
        review_number=request.review_number,
        files=request.files or ", ".join(file.path for file in files),
        coding_standards=coding_standards(config.review.coding_standards),
        prior=request.prior,
    )
    assert request.vendor is not None, "the launch picks the vendor before it builds the prompt"
    values = PromptValues(
        vendor=request.vendor,
        slots=slots,
        reuse=request.reuse,
        template=request.prompt,
        changed_files=files,
        protected_prefixes=config.guard.protected_paths,
        findings_file=findings_file,
        context_file=findings_file.with_name(CONTEXT_FILE_NAME),
        base_branch=pull_request.base_branch,
    )
    return reviewer_prompt(values)


def before_a_run_without_commands(  # noqa: PLR0913 -- a bundle of the four would serve this one call alone
    checkout: Path, pull_request: PullRequest, findings_file: Path, timeout: float
) -> str:
    """Prepare a reviewer run whose settings deny every command, such as an `agy` run: write the diff
    of `git diff origin/<base branch>...HEAD` into `DIFF_FILE_NAME` beside `findings_file`, because the
    run cannot run `git diff`. Return the tree of the files of `checkout`, which `changed_during_run`
    compares after the run, because the run has no sandbox that refuses writes. The diff ends at the
    head of `checkout`, which a launch checks against the PR's head on GitHub."""
    head = git.head_commit(checkout, timeout)
    base = git.merge_base(checkout, f"origin/{pull_request.base_branch}", head, timeout)
    findings_file.with_name(DIFF_FILE_NAME).write_text(git.diff(checkout, base, head, timeout), encoding="utf-8")
    return git.worktree_tree(checkout, timeout)


def changed_during_run(checkout: Path, tree_before: str | None, timeout: float) -> bool:
    """Whether the files of `checkout` form a tree other than `tree_before`, the tree before a reviewer
    run, and print the changed files when they do. The two trees cannot say who changed the files. False
    for a replayed run whose `tree_before` is None."""
    if tree_before is None or (tree_after := git.worktree_tree(checkout, timeout)) == tree_before:
        return False
    files = ", ".join(git.files_between(checkout, tree_before, tree_after, timeout))
    print(
        f"files of {checkout} changed during the reviewer run: {files}; the run, the implementer or another process "
        "changed them"
    )
    return True


def _drops_findings_of_changed_files(vendor: Vendor) -> bool:
    """Whether the launch drops the findings of a run of `vendor` during which the files of the checkout
    changed, and print what the change means for the findings. The launch drops them when no sandbox kept
    the run itself from the change."""
    if VENDORS[vendor].commands_denied:
        print(
            "error: the findings of the run count for nothing, because no sandbox kept the run itself from the "
            "change; read the log before the next launch"
        )
        return True
    print("warning: the run may have read the changed files, so check each finding that it posts against the head")
    return False


def write_context(project: Project, pull_request: PullRequest, context_file: Path, timeout: float) -> None:  # noqa: PLR0913
    """Write `pull_request`, the backlog issue of its branch and each PR comment that says an own item
    does not match the PR, with the words and the paths of that item, into `context_file`, which a
    reviewer run reads in place of `gh`. A bundle of the four parameters would serve this one call
    alone, so the function takes four."""
    number = backlog_issue(pull_request.head_branch)
    issue = None if number is None else (number, github.issue(project.repo, number, timeout))
    comments = github.conversation_comments(project.repo, pull_request.number, timeout)
    unmatched = [comment for comment in comments if unmatched_item(comment.body) is not None]
    quoted: list[str] = []
    if unmatched:
        human_list = project_human_list(load_project_config(project.primary_checkout))
        quoted = [unmatched_comment_with_item(comment, human_list) for comment in unmatched]
    context_file.write_text(pull_request_context(pull_request, issue, quoted), encoding="utf-8")


@contextmanager
def sole_launch(log: Path) -> Generator[int]:
    """Hold an exclusive lock on the reviewer run's `log` while the reviewer run lasts and its findings are posted, and
    yield the descriptor of the lock for the reviewer run to inherit. A second launch of the reviewer run, such as after
    a lost background call, would otherwise write its output into the same log and the same launch
    file, so it is refused before it truncates the log. The lock lasts until both the launch and the
    reviewer run have exited, even when the launch is killed, because the reviewer run shares the locked descriptor.
    The replay of `yesmerge.cli.review_replay` holds the same lock on the log of each replayed run."""
    with log.open("a", encoding="utf-8") as file:
        try:
            take_lock(file, 0)
        except DatabaseOperationalError:
            raise YesMergeError(
                f"another launch of this reviewer run still runs and writes {log}; wait for it to exit"
            ) from None
        yield file.fileno()


def _mark_read(request: LaunchRequest, stem: str) -> None:
    """Write the mark file of the failed reviewer run of `stem` after its last launch. A substitute of round 2
    runs in the same process, which still holds the output file of the failed run. Without the mark, the
    substitute would wait for the failed run, and so for itself."""
    folder = launch_folder(Path.cwd(), request, load_machine_config().call_timeout_seconds)
    (folder / f"{stem}{READ_MARK_SUFFIX}").touch()


def wait_for_the_reads(folder: Path, stem: str, timeout: float) -> None:
    """Write the mark file of the reviewer run of `stem` in the launch `folder`. Then wait until each other
    reviewer run of the round has its mark file or no launch that runs, as `still_reads` says. A finding
    that reaches the PR while another reviewer run still reads the worktree invites a fix of the worktree.
    The other run then reviews changed files. `timeout` limits each call of `lsof`."""
    (folder / f"{stem}{READ_MARK_SUFFIX}").touch()
    for output in sorted(folder.glob(f"*{OUTPUT_SUFFIX}")):
        other = output.name.removesuffix(OUTPUT_SUFFIX)
        if other == stem or not still_reads(folder, other, timeout):
            continue
        print(f"the findings wait until the {other} reviewer run of the round ends", flush=True)
        while still_reads(folder, other, timeout):
            time.sleep(READ_CHECK_SECONDS)


def still_reads(folder: Path, stem: str, timeout: float) -> bool:
    """Whether the reviewer run of `stem` may still read the worktree: it has no mark file in the launch
    `folder`, and a process still holds the output file of its launch open. The process of a launch holds
    the file from the round's start of the run to its last launch. It also holds the file between two
    launches of a failed run, because each next launch replaces the process and keeps its files."""
    if (folder / f"{stem}{READ_MARK_SUFFIX}").is_file():
        return False
    return bool(processes.holders(folder / f"{stem}{OUTPUT_SUFFIX}", timeout))


def run_stem(vendor: Vendor, *, reuse: bool) -> str:
    """The start of the names of a reviewer run's files in the launch folder: the vendor, or
    `claude-reuse` for the reuse reviewer."""
    return f"{vendor}-reuse" if reuse else vendor


def launch_folder(checkout: Path, request: LaunchRequest, timeout: float) -> Path:
    """Create and return the folder of the launch files of `request`'s review, in the git folder of
    `checkout`."""
    name = f"pr-{request.pr}-review-{request.review_number}"
    folder = git.git_folder(checkout, timeout) / LAUNCHES_FOLDER_NAME / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _post_findings(target: PostTarget, findings: list[ReviewerFinding], run_file: Path, run: ArmRun) -> None:  # noqa: PLR0913
    """Post each finding of `findings` on the target PR, and write `run` with each comment's URL and
    the facts of its finding to `run_file` as the comment is posted. The function takes `run` as a
    fourth parameter, because the smaller alternative read the run back from `run_file`, a read that
    could fail after the reviewer run succeeded."""
    urls: list[str] = []
    posted: list[PostedFinding] = []
    for finding in findings:
        url = _post(target, finding)
        urls.append(url)
        posted.append(PostedFinding.model_validate(finding.model_dump(exclude={"body"}) | {"comment_url": url}))
        write_run(run_file, run.model_copy(update={"comment_urls": urls, "posted_findings": posted}))
    print(f"posted {len(urls)} findings on PR #{target.pr}")


def _pull_request_head(repo: str, pr: int, timeout: float) -> str:
    return github.pull_request(repo, pr, timeout).head_sha


def write_run(path: Path, run: ArmRun) -> Path:
    path.write_text(run.model_dump_json(indent=2), encoding="utf-8")
    return path


def read_findings(vendor: Vendor, log: Path, path: Path) -> list[ReviewerFinding]:
    """The findings of a reviewer's findings file at `path`. For a vendor whose run prints its answer,
    such as `agy`, write the file first from the run's `log`. A reviewer that wrote no file failed."""
    if (write_last_message := VENDOR_ORIGINS[vendor].writes_last_message) is not None:
        write_last_message(log.read_text(encoding="utf-8"), path)
    if not path.is_file():
        raise YesMergeError(f"the reviewer wrote no findings file at {path}")
    try:
        return _FINDINGS.validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as error:
        raise refused_file(path, error) from error


def _post(target: PostTarget, finding: ReviewerFinding) -> str:
    """Post the finding on the target PR and return the comment's URL. A finding on a diff line goes
    on that line at the target's head. When GitHub refuses the line, such as a line outside the diff,
    the finding goes to the PR's conversation instead."""
    if finding.path is not None and finding.line is not None:
        body = comment_body(finding, in_conversation=False, tag=target.tag)
        line = LineComment(path=finding.path, line=finding.line, commit=target.head, body=body)
        try:
            url = github.add_line_comment(target.repo, target.pr, line, target.timeout)
        except github.LineRefusedError as error:
            print(f"GitHub refused {finding.path}:{finding.line}, so the finding goes to the conversation: {error}")
        else:
            print(url)
            return url
    url = github.add_comment(
        target.repo, target.pr, comment_body(finding, in_conversation=True, tag=target.tag), target.timeout
    )
    print(url)
    return url


@contextmanager
def _work_item(pr: int, timeout: float) -> Generator[tuple[Connection, Project, WorkItem]]:
    """The database, the project whose repository holds the current folder, and the work item of
    the project's PR `pr`."""
    with project_database() as (connection, project):
        yield connection, project, work_item_of_pr(connection, project, pr, timeout)
