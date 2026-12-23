"""The headless runs, which are the reviewer runs, the challengers, the inventors and judges, and the rule test:
the command line and the environment of a run, the start check of its agent CLI, the start of one run
and its report and tokens, the store of the Claude limits that a run printed, the retry of a failed
run, the store of a failed run of the direction check, and the post of a report on a pull request or
an issue."""

import dataclasses
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from yesmerge import workers
from yesmerge.cli import usage
from yesmerge.cli.note import project_database
from yesmerge.cli.sql import hidden_tables_environment
from yesmerge.cli.vendor_origins import VENDOR_ORIGINS, VendorOrigin
from yesmerge.cli.worker_start import worker_environment
from yesmerge.config import load_machine_config
from yesmerge.domain.direction import ReportRefusedError
from yesmerge.domain.model_fallback import (
    FALLBACK_OF_ROLE,
    GROUP_OF_ROLE,
    USAGE_LIMIT_REASON,
    full_week_reason,
    role_with_fallback,
)
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, ModelRole
from yesmerge.domain.review_launch import Arm
from yesmerge.domain.turn_end import without_turn_end_line
from yesmerge.domain.vendors import VENDORS
from yesmerge.hooks.stop import MODE_VARIABLE
from yesmerge.models import FrozenModel, Project, YesMergeError
from yesmerge.models.challenges import ChallengeSubject, NewFailedChallengeRun
from yesmerge.models.reviews import Vendor, vendor_of_model
from yesmerge.models.usage import UsageByModel
from yesmerge.origins import agent_clis, claude, codex, command, github
from yesmerge.platform import temporary_root
from yesmerge.project import load_project_config
from yesmerge.store.challenges import add_failed_challenge_runs
from yesmerge.store.connection import Connection
from yesmerge.store.runner_errors import log_runner_error
from yesmerge.store.tool_runs import RunPurpose, log_lost_connection, log_spent_retries, log_unavailable_servers
from yesmerge.store.usage import newest_group_sample

#: The folder that holds the material folder of a run. The settings file of a run lets it read there.
MATERIAL_ROOT = temporary_root()
#: The folder in the worktree's git folder that holds the logs of the worktree's runs.
LOGS_FOLDER_NAME = "challenges"
#: How often `run_until_answered` starts a run that failed before it gives up.
RUN_TRIES = 2
#: The failure of a run that YesMerge killed, by the limit at which YesMerge killed it.
STOP_FAILURES: dict[command.StopLimit, str] = {
    "timeout": "the run did not finish within its time limit",
    "no-output": "the run wrote no output within its first-output limit",
}
#: The tables that a reviewer run must not read: the findings of the reviews, which a reviewer of round 1
#: must not see.
REVIEWER_HIDDEN_TABLES = ("review_findings",)
#: The tables that an inventor, the judge and the shadow run of the designs must not read: the reports
#: with their models, the models of the failed runs, the judgments of earlier judges, and the ranked
#: lists of earlier shadow runs.
DESIGNS_HIDDEN_TABLES = (
    "challenges",
    "failed_challenge_runs",
    "judged_reports",
    "ranked_entries",
    "ranked_entry_reports",
    "ranked_choices",
    "shadow_rankings",
)
#: The line that heads each part of a split comment, and the characters that each part keeps for it.
_PART_LINE = "*Part {index} of {count}*\n\n"
_PART_LINE_ROOM = 40


class RunReport(FrozenModel):
    """What one run left: its model, its session, its exit status, its report and its log.
    `start_failed` marks a run that never started, because its agent CLI failed the start check.
    `stopped` names the limit at which YesMerge killed the run, or None for a run that ended by
    itself."""

    model: str
    session_id: str | None
    exit_status: int
    report: str
    log: Path
    started_at: datetime
    ended_at: datetime
    start_failed: bool = False
    stopped: command.StopLimit | None = None
    #: The tokens of a run of `run_challenger`, as `run_usage` counts them. None for a Claude run, and
    #: for a run that another function started.
    usage: UsageByModel | None = None

    @property
    def no_second_start(self) -> bool:
        """True for a run that gets no second start: a failed start check, or a kill at a limit. A
        second run after a kill at the time limit would double the wait for the answer."""
        return self.start_failed or self.stopped is not None


@dataclass(frozen=True)
class Attempt[Read]:
    """One run and what its answer lines say, or the reason it failed."""

    run: RunReport
    answer: Read | None
    failure: str | None


@dataclass(frozen=True)
class ChallengeRun:
    """How each run of one challenge starts: the role of its model, its prompt, the checkout and the
    environment it runs in, the folder of its logs, and its purpose in the log of tool runs.
    `time_limit_seconds` is the time limit of each run, or None for the machine config's headless run
    timeout."""

    role: ModelRole
    prompt: str
    checkout: Path
    environment: dict[str, str]
    logs: Path
    purpose: RunPurpose
    time_limit_seconds: float | None = None


@dataclass(frozen=True)
class HeadlessCommand:
    """The command line of one run, the model and the session id it names, the file of its last
    message when the run writes its report there instead of printing it, and its purpose in the log
    of tool runs. `time_limit_seconds` is the time limit of the run, or None for the machine config's
    headless run timeout. The run inherits the open file descriptors of `inherited_descriptors`, such
    as the descriptor of a lock that must last as long as the run."""

    model: str
    session_id: str | None
    argv: list[str]
    last_message: Path | None
    purpose: RunPurpose
    time_limit_seconds: float | None = None
    inherited_descriptors: tuple[int, ...] = ()


#: A function that starts one run of a challenge with a log, waits for it, and returns its report.
type StartRun = Callable[[ChallengeRun, Path], RunReport]


def arm_command(arm: Arm, prompt: str, settings: Path, last_message: Path | None = None) -> list[str]:  # noqa: PLR0913
    """The command line that starts the headless reviewer run `arm` on `prompt`, by the row of its
    vendor in `VENDOR_ORIGINS`. A Claude run starts with the settings file `settings`. A Codex run
    writes its last message to the file `last_message` when the call names one, such as the findings
    file of a reviewer run. The function takes four parameters, because a model
    that groups `settings` and `last_message` would serve only this call."""
    return VENDOR_ORIGINS[arm.vendor].command(arm, prompt, settings, last_message)


def report_command(arm: Arm, prompt: str, settings: Path, last_message: Path | None) -> list[str]:  # noqa: PLR0913
    """The command line that starts the headless run `arm` that writes a report, such as a challenger,
    by the row of its vendor in `VENDOR_ORIGINS`. The four parameters are those of `arm_command`."""
    return VENDOR_ORIGINS[arm.vendor].report_command(arm, prompt, settings, last_message)


def arm_environment(project: Project) -> dict[str, str]:
    """The environment of a read-only headless run, a reviewer run or a challenger: a worker's, with
    the Stop hook off, because the run edits nothing and the hook must not hold it to work it may
    not do."""
    return checkout_arm_environment(project.primary_checkout)


def blind_arm_environment(project: Project, hidden_tables: Sequence[str]) -> dict[str, str]:
    """The environment of `arm_environment`, in which `yesmerge sql` refuses to read `hidden_tables`."""
    return arm_environment(project) | hidden_tables_environment(hidden_tables)


def checkout_arm_environment(checkout: Path) -> dict[str, str]:
    """The environment of `arm_environment` for the project of the primary checkout `checkout`, read
    without the database."""
    environment_file = load_project_config(checkout).runner.environment_file
    return worker_environment(checkout, environment_file) | {MODE_VARIABLE: "off"}


def run_headless(started: HeadlessCommand, checkout: Path, environment: dict[str, str], log: Path) -> RunReport:  # noqa: PLR0913
    """Run the command line of `started` in `checkout`, wait for it, and return its report: the file
    of its last message when `started` names one, or else what it printed. A Claude run stores the
    limits that it printed, as `store_claude_limits` says. The run writes its
    standard error to the file that `command.error_log_of` names beside `log`. The session id is the
    one that `started` names, or else the one that Codex prints on its standard error. `run_to_log`
    kills a run still going at the time limit of `started`, and a run whose logs are still empty at
    the first-output limit of its vendor. The report of a killed run names the limit in `stopped`.
    After a kill at the first-output limit, this function also writes the run to the runner's error
    log. The function takes four parameters, because `HeadlessCommand` holds what the vendor decides,
    and the checkout, the environment and the log come from the caller's run. A run whose agent CLI
    fails the start check, as `checked_start` says, never starts, its standard-error file is empty,
    and its report has no session id."""
    if started.last_message is not None:
        started.last_message.unlink(missing_ok=True)
    error_log = command.error_log_of(log)
    started_at = datetime.now(UTC)
    failed = checked_start(started.argv[0], checkout, environment, log)
    if failed is not None:
        # The file of an earlier run with the same log would read as the standard error of this one.
        error_log.write_text("", encoding="utf-8")
        return RunReport(
            model=started.model,
            session_id=None,
            exit_status=failed.exit_status,
            report="",
            log=log,
            started_at=started_at,
            ended_at=datetime.now(UTC),
            start_failed=True,
        )
    vendor = vendor_of_model(started.model)
    time_limit = (
        load_machine_config().headless_run_timeout_seconds()
        if started.time_limit_seconds is None
        else started.time_limit_seconds
    )
    stopped: command.StopLimit | None = None
    try:
        exit_status = command.run_to_log(
            started.argv,
            checkout,
            environment,
            log,
            purpose=started.purpose,
            time_limit=time_limit,
            first_output_limit=None if vendor is None else VENDOR_ORIGINS[vendor].first_output_seconds,
            inherited_descriptors=started.inherited_descriptors,
            error_log=error_log,
        )
    except command.NoFirstOutputError as error:
        log_no_first_output(None, f"the headless run on {started.model}", error)
        exit_status, stopped = error.exit_status, "no-output"
    except command.RunTimedOutError as error:
        exit_status, stopped = error.exit_status, "timeout"
    ended_at = datetime.now(UTC)
    printed = log.read_text(encoding="utf-8")
    store_claude_limits(vendor, printed, started_at)
    last_message = started.last_message
    report = (
        printed
        if last_message is None
        else (last_message.read_text(encoding="utf-8") if last_message.is_file() else "")
    )
    return RunReport(
        model=started.model,
        session_id=started.session_id or codex.session_id_of_log(error_log.read_text(encoding="utf-8")),
        exit_status=exit_status,
        report=report,
        log=log,
        started_at=started_at,
        ended_at=ended_at,
        stopped=stopped,
    )


def store_claude_limits(vendor: Vendor | None, printed: str, started_at: datetime) -> None:
    """Store the Claude limits that the headless run of `vendor` that started at `started_at` printed
    as `printed`, as `usage.store_run_limits` says. A run of another vendor prints no such limits."""
    if vendor == "claude":
        usage.store_run_limits(printed, started_at)


def checked_start(  # noqa: PLR0913 -- one model of the run's place would serve only the two callers
    program: str, checkout: Path, environment: Mapping[str, str], log: Path
) -> agent_clis.FailedStart | None:
    """Run the start check of the agent CLI `program` before the agent run whose output goes to `log`,
    as `agent_clis.failed_start` says, after `agent_clis.clear_quarantine`. On a failed check, write
    the failure and the output of the check to `log`, and write the failure to the runner's error log
    at ERROR, because the run gets no second launch. Return the failure, or None."""
    agent_clis.clear_quarantine(program, environment)
    failed = agent_clis.failed_start(program, checkout, environment)
    if failed is None:
        return None
    log.write_text(f"the start check failed: {failed.message}\n{failed.output}\n", encoding="utf-8")
    log_runner_error(
        None,
        f"the agent CLI `{program}` failed its start check, exit {failed.exit_status}, so the agent run of "
        f"{log} never started: {failed.message}",
    )
    return failed


def log_no_first_output(project: str | None, purpose: str, error: command.NoFirstOutputError) -> None:
    """Write the run of `purpose` that `error` stopped to the runner's error log, a health source, at
    ERROR, because the run gets no second launch. `project` is the repository of the run's project, or
    None when the caller does not know it."""
    log_runner_error(project, f"{purpose} stopped: {error}; exit status {error.exit_status}, no second launch")


def new_arm(vendor: Vendor, model: str, effort: str | None) -> Arm:
    """The headless run of `model` of `vendor` at `effort`, with a new session id when the vendor's CLI
    starts with the id that YesMerge gives it, such as Claude."""
    session_id = str(uuid.uuid4()) if VENDORS[vendor].session_id_at_start else None
    return Arm(vendor=vendor, model=model, effort=effort, session_id=session_id)


def last_message_file(vendor: Vendor, report_file: Path) -> Path | None:
    """`report_file` when the run of `vendor` hands in its report as the file of its last message, such
    as Codex, and None otherwise."""
    return report_file if VENDOR_ORIGINS[vendor].reports_in_last_message else None


def run_challenger(started: ChallengeRun, log: Path) -> RunReport:
    """Start one run of `started` on the model of its role in its checkout, wait for it, and return
    its report. A Claude run starts with the settings file of a run, and its report is the text of its
    result line, as `claude.printed_text` reads it. A Codex run writes its last message to a file
    beside the log, and its report is that file. An `agy` run prints its answer, and its report stands in that answer. The vendor tables
    decide the session id and where the report stands. The report drops the turn-end line that the
    project's standards have the run end with, and the report carries the tokens of the run, as
    `run_usage` counts them."""
    role = started.role
    model = MODEL_OF_ROLE[role]
    vendor = vendor_of_model(model)
    assert vendor is not None, f"the role {role} names a model of no vendor"
    origin = VENDOR_ORIGINS[vendor]
    arm = new_arm(vendor, model, EFFORT_OF_ROLE[role])
    report_of_log = origin.report_of_log
    last_message = None if report_of_log is not None else last_message_file(vendor, log.with_suffix(".report.md"))
    argv = report_command(arm, started.prompt, workers.CHALLENGER_SETTINGS_FILE, last_message)
    headless = HeadlessCommand(
        model=model,
        session_id=arm.session_id,
        argv=argv,
        last_message=last_message,
        purpose=started.purpose,
        time_limit_seconds=started.time_limit_seconds,
    )
    run = run_headless(headless, started.checkout, started.environment, log)
    if report_of_log is not None:
        # The session id of such a run stands in its printed answer, and the origin keeps the answer for the tokens.
        session_id = run.session_id or origin.session_id(None, run.report)
        run = run.model_copy(update={"report": report_of_log(run.report), "session_id": session_id})
    return run.model_copy(update={"report": without_turn_end_line(run.report), "usage": run_usage(run)})


def run_usage(run: RunReport) -> UsageByModel | None:
    """The tokens of a run that the usage records of Claude Code do not cover: of a Codex run, from
    the rollout of its session, and of an `agy` run, from the answer that YesMerge kept of it. None for
    a Claude run, whose session the usage records cover. A run without a session id, such as a run
    whose start check failed, counts no tokens. A rollout or an answer that is missing, not the only
    match or not readable counts no tokens, with a warning, so that a lost count never loses the report
    of the run. A model of no vendor raises, because YesMerge cannot count its tokens."""
    vendor = vendor_of_model(run.model)
    if vendor is None:
        raise YesMergeError(f"yesmerge counts no tokens of a run of the direction check on the model {run.model}")
    read = VENDOR_ORIGINS[vendor].session_usage
    if read is None:
        return None
    if run.session_id is None:
        return {}
    try:
        return read(run.session_id, run.model)
    except (YesMergeError, OSError) as error:
        print(f"warning: YesMerge stores no tokens of the run on {run.model}, log `{run.log}`: {error}")
        return {}


def store_failed_runs[Read](subject: ChallengeSubject, attempts: Sequence[Attempt[Read]]) -> None:
    """Write each failed run of `attempts` on `subject` into `failed_challenge_runs`, with why it
    failed and its tokens."""
    failed = [
        NewFailedChallengeRun(
            **subject.model_dump(),
            model=attempt.run.model,
            session_id=attempt.run.session_id,
            failure=attempt.failure,
            usage=attempt.run.usage,
            started_at=attempt.run.started_at,
            ended_at=attempt.run.ended_at,
        )
        for attempt in attempts
        if attempt.failure is not None
    ]
    if failed:
        with project_database() as (connection, _):
            add_failed_challenge_runs(connection, failed)


def run_until_answered[Read](
    started: ChallengeRun, read: Callable[[str], Read], start: StartRun | None = None
) -> list[Attempt[Read]]:
    """Start the run, and once more after a failed run, as `answered_attempts` says. When every run
    failed, write the spent retries to the log of tool runs, as `log_spent_tries` says."""
    attempts = answered_attempts(started, read, start)
    log_spent_tries(started.purpose, attempts)
    return attempts


def answered_attempts[Read](
    started: ChallengeRun, read: Callable[[str], Read], start: StartRun | None = None
) -> list[Attempt[Read]]:
    """Start the run, and once more after a failed run. A failed run is a run that exited with an
    error, a run that YesMerge killed at a limit, or a report whose answer lines `read` refuses. A run
    whose agent CLI failed the start check and a killed run get no second start. `start` starts each
    run, and `run_challenger` starts it when the call names no `start`. Each start may run on the
    fallback role of the run's role, as `_on_its_week` says, such as the second start after a run of
    `gemini-strong` that stopped at the usage limit."""
    started.logs.mkdir(parents=True, exist_ok=True)
    attempts: list[Attempt[Read]] = []
    for number in range(1, RUN_TRIES + 1):
        log = started.logs / f"run-{number}.log"
        started = _on_its_week(started, attempts[-1].run if attempts else None)
        run = (start or run_challenger)(started, log)
        attempts.append(_attempt(run, read))
        if attempts[-1].answer is not None or run.no_second_start:
            break
    return attempts


def _on_its_week(started: ChallengeRun, failed: RunReport | None) -> ChallengeRun:
    """`started` on the fallback role of its role, as `fallback_role` says, or `started` as it is.
    `failed` is the failed run before this run, or None before the first run. A role without a fallback
    opens no database."""
    model = MODEL_OF_ROLE[started.role]
    if role_with_fallback(model) is None:
        return started
    after_usage_limit = failed is not None and stopped_at_usage_limit(
        failed.model, failed.log.read_text(encoding="utf-8")
    )
    with project_database() as (connection, _):
        fallback = fallback_role(connection, model, after_usage_limit=after_usage_limit)
    return started if fallback is None else dataclasses.replace(started, role=fallback)


def stopped_at_usage_limit(model: str, log: str) -> bool:
    """Whether the run of `model` whose log holds the text `log` stopped at the usage limit, as the
    answer that the vendor's CLI printed says. False for a vendor whose printed answer says no such
    thing, such as Claude."""
    origin = _vendor_origin(model)
    reads = None if origin is None else origin.at_usage_limit
    return reads is not None and reads(log)


def found_servers_unavailable(model: str, log: Path) -> bool:
    """Whether the run of `model` whose log is the file `log` found the servers of its model
    unavailable, as the answer that the vendor's CLI printed says. False, without a read of `log`, for a
    vendor whose printed answer says no such thing, such as Claude."""
    origin = _vendor_origin(model)
    reads = None if origin is None else origin.servers_unavailable
    return reads is not None and reads(log.read_text(encoding="utf-8"))


def _vendor_origin(model: str) -> VendorOrigin | None:
    """How YesMerge reads the runs of the vendor of `model`, or None for a model of no vendor."""
    vendor = vendor_of_model(model)
    return None if vendor is None else VENDOR_ORIGINS[vendor]


def fallback_role(connection: Connection, model: str, *, after_usage_limit: bool) -> ModelRole | None:
    """The role whose model runs a run of `model` in its place, as `yesmerge.domain.model_fallback` says,
    and print why. The run falls back after an earlier launch of the run that ended at the usage limit,
    with `after_usage_limit`, and while the newest Gemini reading of the group of the role of `model`
    leaves less than one run. None when the run starts on `model`: a model of no role with a fallback,
    and a reading that is missing or that failed."""
    role = role_with_fallback(model)
    if role is None:
        return None
    week = newest_group_sample(connection, GROUP_OF_ROLE[role])
    reason = USAGE_LIMIT_REASON if after_usage_limit else full_week_reason(role, week, datetime.now(UTC))
    if reason is None:
        return None
    fallback = FALLBACK_OF_ROLE[role]
    print(f"the run of {model} runs on {MODEL_OF_ROLE[fallback]}, because {reason}", flush=True)
    return fallback


def log_spent_tries[Read](purpose: RunPurpose, attempts: Sequence[Attempt[Read]]) -> None:
    """When every run of `attempts` failed, write the spent retries to the log of tool runs at ERROR.
    Write them at WARNING instead when YesMerge did not kill the newest run, the run exited with a
    non-zero status, and its whole report is the Claude CLI's answer that the run found no connection
    to the API. A run after the connection comes back can succeed. A report that only quotes the
    answer keeps the ERROR, also after an outside signal: the Claude CLI exits 143 on SIGTERM. Write
    them at WARNING also when such a run printed the answer that the servers of its model were
    unavailable, as `found_servers_unavailable` says, because a run after the servers recover can
    succeed. After a failed start check and after a kill at the first-output limit, write nothing,
    because `checked_start` and `run_headless` write at ERROR themselves."""
    last = attempts[-1]
    if last.answer is not None or last.run.start_failed or last.run.stopped == "no-output":
        return
    ends = [_end_text(attempt.run) for attempt in attempts]
    failed_with_an_error = last.run.stopped is None and last.run.exit_status != 0
    if failed_with_an_error and claude.NO_API_CONNECTION.fullmatch(last.run.report.strip()):
        log_lost_connection(purpose, ends, last.run.log)
    elif failed_with_an_error and found_servers_unavailable(last.run.model, last.run.log):
        log_unavailable_servers(purpose, ends, last.run.log)
    else:
        log_spent_retries(purpose, ends, last.run.log)


def _end_text(run: RunReport) -> str:
    """How a failed run ended, for the line of spent retries."""
    if run.stopped == "timeout":
        return "a timeout"
    return f"exit {run.exit_status}" if run.exit_status else "a refused report"


def _attempt[Read](run: RunReport, read: Callable[[str], Read]) -> Attempt[Read]:
    if run.start_failed:
        return Attempt(run=run, answer=None, failure="the agent CLI failed its start check")
    if run.stopped is not None:
        return Attempt(run=run, answer=None, failure=STOP_FAILURES[run.stopped])
    if run.exit_status != 0:
        return Attempt(run=run, answer=None, failure=f"the run exited {run.exit_status}")
    try:
        return Attempt(run=run, answer=read(run.report), failure=None)
    except ReportRefusedError as error:
        return Attempt(run=run, answer=None, failure=str(error))


def failures_text[Read](attempts: Sequence[Attempt[Read]]) -> str:
    """One line for each failed run, with the logs of its standard output and its standard error."""
    return "\n".join(
        f"- {attempt.failure}, logs `{attempt.run.log}` and `{command.error_log_of(attempt.run.log)}`"
        for attempt in attempts
    )


def post_comment(repo: str, number: int, body: str, timeout: float) -> bool:  # noqa: PLR0913
    """Post the body on the pull request or the issue, as several comments when the body is over
    GitHub's limit. Print the URL of each comment, and print a failed post, which leaves out the later
    parts. True when every part was posted."""
    parts = _comment_parts(body)
    for index, part in enumerate(parts, start=1):
        text = part if len(parts) == 1 else _PART_LINE.format(index=index, count=len(parts)) + part
        try:
            print(github.add_comment(repo, number, text, timeout))
        except YesMergeError as error:
            print(f"the comment on #{number} was not posted: {error}", file=sys.stderr)
            return False
    return True


def print_missed_report(author: str, number: int, answer_id: int) -> None:
    """Print that the report of the `author`, such as "the judge", stored as answer `answer_id`, did
    not reach #`number` in full, with the command that reads the stored report."""
    print(
        f"error: {author}'s report did not reach #{number} in full; read it with "
        f'`yesmerge sql --readonly "SELECT report FROM challenges WHERE id = {answer_id}"`',
        file=sys.stderr,
    )


def _comment_parts(body: str) -> list[str]:
    """The body whole when it fits GitHub's limit. Otherwise the body cut into parts that each leave
    room for the line that numbers the part. A part ends before its last line end, which the cut
    drops, or at the room's end when the part has no line end."""
    if len(body) <= github.COMMENT_LENGTH_LIMIT:
        return [body]
    length = github.COMMENT_LENGTH_LIMIT - _PART_LINE_ROOM
    parts: list[str] = []
    rest = body
    while len(rest) > length:
        line_end = rest.rfind("\n", 0, length)
        cut, skip = (line_end, 1) if line_end > 0 else (length, 0)
        parts.append(rest[:cut])
        rest = rest[cut + skip :]
    parts.append(rest)
    return parts
