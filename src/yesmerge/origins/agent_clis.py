"""The agent CLIs of this machine that YesMerge starts headless, or that the human wants to start
headless: Claude Code (`claude`), Codex (`codex`) and Antigravity (`agy`). Each CLI has its own
upgrade command, and one headless prompt whose reply shows that the CLI still signs in with the
sign-in of the workers. Each step returns None when it passed, or the line that the health monitor
reads. The start check before an agent run calls the version of the CLI that the run starts, and
each runner pass calls the version of Claude Code and of every other CLI on the PATH. Before each
start check, YesMerge removes an unapproved quarantine flag from the program files of the CLI, as
`clear_quarantine` says."""

import re
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.origins import antigravity, codex, processes, quarantine
from yesmerge.origins.child_processes import KILLED_EXIT_STATUS, shown_command
from yesmerge.origins.command import (
    DETACHED_EXIT_LINE,
    CommandTimedOutError,
    detached_exit_status,
    run_to_its_end,
    start_detached,
)
from yesmerge.origins.connection import LOST_CONNECTION, NETWORK_PROBE_TIMEOUT_SECONDS
from yesmerge.origins.log_sources import COMMAND_TIMEOUT_SECONDS
from yesmerge.platform import current_platform, program_on_path
from yesmerge.store.logs import log_folder
from yesmerge.store.quarantine_flags import QuarantineFlagLine, log_quarantine_flag, quarantine_lock
from yesmerge.store.runner_errors import log_runner_error
from yesmerge.store.tool_runs import RunPurpose

#: The end of the message of a step whose command could not run, such as a command that timed out.
_COULD_NOT_RUN = "could not run"
#: The end of the message of a sign-in prompt that stopped at the usage limit. The message holds no
#: reset time, so that the health monitor groups each such stop under one signature.
_AT_USAGE_LIMIT = "stopped at the usage limit"
#: The end of the message of an upgrade that failed on the network. The health monitor counts each such
#: line under one signature, and the weekly report shows the count of each week, so a failure that
#: returns on each check stays at WARNING.
_ON_THE_NETWORK = "failed on the network"
#: How the last error line of a failed upgrade names a network failure that a later run repairs. `agy`
#: is a Go program, and the installer of Codex prints the errors of curl. The exit codes 6, 18 and 28 of
#: curl mean a failed name lookup, a broken download and a timeout, whatever text follows. Claude Code prints the error
#: code of Node.js, or `canceled` after its own timeout, as version 2.1.358 did on 2026-12-28 against a
#: server that never answered. A refused connection matches nothing here, because a wrong proxy
#: setting causes one too, and no later run repairs the setting.
_NETWORK_FAILURE = re.compile(
    rf"{LOST_CONNECTION}|Client\.Timeout|\": context deadline exceeded|network is unreachable"
    r"|\b(?:ETIMEDOUT|ECONNRESET|ENOTFOUND|EAI_AGAIN|ENETUNREACH)\b|after \d+ attempt\(s\): canceled"
    r"|curl: \((?:6|18|28)\)",
    re.IGNORECASE,
)
#: The starts of the lines that can follow the last error line of a failed upgrade: the exit line, the
#: advice of Claude Code, and the line that the installer of Codex prints after each failed read of
#: GitHub's release metadata.
_AFTER_THE_ERROR = (
    DETACHED_EXIT_LINE,
    'Try running "claude doctor"',
    "Could not fetch GitHub release metadata for Codex",
)
#: The prompt of the sign-in check, and the reply that shows a signed-in CLI.
PROMPT = "Reply with exactly: OK"
REPLY = "OK"
#: How long one `lsof` call may take that finds the processes that hold a file open.
PROCESS_CALL_SECONDS = 5.0
#: The most such calls of one step: one for the output file of the upgrade, and one for the file of
#: a CLI whose upgrade replaces that file.
_PROCESS_CALLS = 2
#: How often the upgrade step reads the output file of the upgrade for its exit status.
_EXIT_CHECK_SECONDS = 1.0
#: The part of the command source's timeout that the start of `yesmerge` takes.
_START_MARGIN_SECONDS = 15.0
#: The steps of one check run side by side, one step per CLI, after the connection check of
#: `yesmerge.origins.connection`. Without the internet, Claude Code retries until the step's timeout,
#: so a step that timed out cannot tell a lost network from a broken CLI. Each step may
#: take the rest of the command source's timeout. A prompt took from 3 to 10 seconds on 2026-11-14.
#: The upgrade of a new version downloads more than 100 MB: on 2026-12-09, at 2.3 MB/s, Claude Code
#: took 48 seconds alone and Codex 71 seconds alone.
STEP_TIMEOUT_SECONDS = (
    COMMAND_TIMEOUT_SECONDS
    - _START_MARGIN_SECONDS
    - NETWORK_PROBE_TIMEOUT_SECONDS
    - _PROCESS_CALLS * PROCESS_CALL_SECONDS
)

#: How long the version call of the start check may take. A healthy call took 0.2 to 2 seconds on
#: 2026-11-14, and on that day a call to a Codex that macOS held at its start never returned.
START_CHECK_SECONDS = 20.0
#: The option by which each agent CLI prints its version and exits.
_VERSION_OPTION = "--version"
#: The exit status of a start check whose call this process killed at `START_CHECK_SECONDS`.
_KILLED_STATUS = KILLED_EXIT_STATUS if current_platform() == "windows" else -signal.SIGKILL
#: The exit status of a start check whose program could not start, the status by which a shell
#: reports a program that it cannot find.
_NOT_STARTED_STATUS = 127
#: The upgrade of Codex: OpenAI's standalone installer, in the words that `codex update` of Codex
#: 0.169.0 runs for a standalone install. The installer downloads with curl, so the new binary carries
#: no `com.apple.quarantine` flag. `brew upgrade --cask codex` flags each new binary, and Gatekeeper
#: then holds every start of the binary from a process without a window, such as a worker.
CODEX_UPGRADE = (
    "sh",
    "-c",
    's=$(curl -fsSL https://chatgpt.com/codex/install.sh) && CODEX_NON_INTERACTIVE=1 eval "$s"',
)


class AgentCli(FrozenModel):
    """One agent CLI: its program, its upgrade command and its sign-in prompt."""

    name: str
    upgrade: tuple[str, ...]
    prompt: tuple[str, ...]
    #: Whether the upgrade deletes or rewrites the file of the installed version, as `agy update`
    #: does. A process that still runs such a file can fail when it starts the file again. The upgrade
    #: of such a CLI waits while a process runs the CLI. The upgrades of Claude Code and of Codex
    #: install each version into a folder of its own and move a link, so they never wait. The
    #: installer of Codex deletes an old version only when no process runs the version.
    upgrade_replaces_the_file: bool
    #: The Team ID of the vendor's Developer ID certificate, which signs each program file of the CLI,
    #: as `codesign -dv` printed it on 2026-11-16.
    team_id: str
    #: How many folders the install folder of the CLI stands above the folder of the CLI's real file.
    #: Codex has 1: its real file is `bin/codex`, and its helpers, such as `codex-path/rg`, stand in
    #: the folder above `bin`. None for a CLI whose install is its one file. The folder of Claude
    #: Code's file holds its earlier versions, and the folder of `agy`, `~/.local/bin`, holds the
    #: programs of other vendors.
    install_folder_above: int | None
    #: The level of a sign-in prompt that exited non-zero or replied without `REPLY`. Claude Code has
    #: CRITICAL, because every worker runs on Claude Code, so such a prompt stops every worker until
    #: the human signs in again. Each other CLI has ERROR, because only some agent runs, such as a
    #: reviewer run, start it. A prompt that could not run, such as one that timed out, keeps ERROR.
    sign_in_failure_level: Literal["CRITICAL", "ERROR"]
    #: The reader that says from the output of a failed prompt whether the prompt stopped at the usage
    #: limit of the CLI's plan, or None for a CLI without such a reader. The usage limit resets on its
    #: own, so such a stop is no lost sign-in.
    at_usage_limit: Callable[[str], bool] | None


AGENT_CLIS = (
    AgentCli(
        name="claude",
        upgrade=("claude", "update"),
        prompt=("claude", "-p", PROMPT),
        upgrade_replaces_the_file=False,
        team_id="Q6L2SF6YDW",
        install_folder_above=None,
        sign_in_failure_level="CRITICAL",
        at_usage_limit=None,
    ),
    AgentCli(
        name="codex",
        upgrade=CODEX_UPGRADE,
        prompt=("codex", "exec", "--skip-git-repo-check", "-s", codex.SANDBOX, PROMPT),
        upgrade_replaces_the_file=False,
        team_id="2DC432GLL2",
        install_folder_above=1,
        sign_in_failure_level="ERROR",
        at_usage_limit=codex.at_usage_limit,
    ),
    AgentCli(
        name="agy",
        upgrade=("agy", "update"),
        # The prompt prints its answer as JSON, which `antigravity.at_usage_limit` reads. The answer of
        # `agy` 1.5.13 on 2026-11-21 held the reply in its field `response`.
        prompt=("agy", "-p", PROMPT, "--output-format", "json"),
        upgrade_replaces_the_file=True,
        team_id="EQHXZ8M8AV",
        install_folder_above=None,
        sign_in_failure_level="ERROR",
        at_usage_limit=antigravity.at_usage_limit,
    ),
)
#: Claude Code, the CLI of the runner's workers.
CLAUDE_CLI = next(cli for cli in AGENT_CLIS if cli.name == "claude")


class StepLine(FrozenModel):
    """The line of a step that did not pass: its level, its message, and the output that names the
    cause. The message holds no output of the CLI, because the output holds ids that change on each
    run, and the health monitor groups the lines by their message."""

    level: Literal["CRITICAL", "ERROR", "WARNING"]
    message: str
    output: str


class FailedStart(FrozenModel):
    """A start check that failed: the exit status of the version call, the message that names the
    failure without the output of the call, and that output."""

    exit_status: int
    message: str
    output: str


def on_the_path(program: str, environment: Mapping[str, str]) -> bool:
    """Whether the PATH of `environment` finds the agent CLI `program`."""
    return program_on_path(program, environment.get("PATH")) is not None


def failed_start(program: str, folder: Path, environment: Mapping[str, str]) -> FailedStart | None:
    """Run `<program> --version` in `folder` with `environment`, such as the folder and the environment
    of the agent run to come. Return None when the call exits 0 within `START_CHECK_SECONDS`, and the
    failure otherwise. A CLI that hangs at its start, such as a program that Gatekeeper holds, hangs
    at this call too."""
    version_call = (program, _VERSION_OPTION)
    try:
        completed = run_to_its_end(version_call, START_CHECK_SECONDS, folder, environment=environment)
    except CommandTimedOutError as error:
        return FailedStart(exit_status=_KILLED_STATUS, message=str(error), output="")
    except YesMergeError as error:
        return FailedStart(exit_status=_NOT_STARTED_STATUS, message=str(error), output="")
    if completed.returncode != 0:
        message = f"`{shown_command(version_call)}` exited {completed.returncode}"
        return FailedStart(exit_status=completed.returncode, message=message, output=_output(version_call, completed))
    return None


def clear_quarantine(program: str, environment: Mapping[str, str]) -> None:
    """Before the start check of the agent CLI `program`, read the quarantine flag of each program file
    of the CLI, found on the PATH of `environment`. Remove each flag that lacks the approval bit from a
    file that passes the signature check for the vendor's team, and log the removal at WARNING. Log a
    file that fails the check at CRITICAL, and leave its flag, because the file is not the vendor's
    program. The function skips a program that is not on the PATH, because the start check reports
    it. A step that could not run goes to the runner's error log at ERROR, and the start check still
    runs. The step holds the lock of the quarantine flags, because two agent runs can start at once.
    The step runs only on macOS, the one platform with the flag."""
    cli = {cli.name: cli for cli in AGENT_CLIS}[program]
    found = program_on_path(program, environment.get("PATH"))
    if found is None or current_platform() != "macos":
        return
    try:
        with quarantine_lock():
            failures = _clear_each(cli, _program_files(cli, Path(found).resolve()))
    except (YesMergeError, OSError) as error:
        failures = [str(error)]
    if failures:
        joined = "; ".join(failures)
        log_runner_error(None, f"the quarantine flags of the agent CLI `{program}` could not be cleared: {joined}")


def _clear_each(cli: AgentCli, files: list[Path]) -> list[str]:
    """Clear the unapproved flag of each of `files`, and return the failure of each file whose step
    could not run. A file that fails leaves each later file to its own step."""
    failures: list[str] = []
    for file in files:
        try:
            if quarantine.unapproved(file):
                _clear_the_flag(cli, file)
        except (YesMergeError, OSError) as error:
            failures.append(str(error))
    return failures


def _program_files(cli: AgentCli, real_file: Path) -> list[Path]:
    """The program files of `cli` whose real file is `real_file`: the Mach-O files of its install
    folder, or `real_file` alone for a CLI whose install is its one file."""
    if cli.install_folder_above is None:
        return [real_file]
    return quarantine.program_files(real_file.parents[cli.install_folder_above])


def _clear_the_flag(cli: AgentCli, file: Path) -> None:
    """Remove the unapproved flag of `file` when the file passes the signature check for the team of
    `cli`, and log what happened."""
    if not quarantine.signed_by(file, cli.team_id):
        message = (
            f"the program file {file} of the agent CLI `{cli.name}` keeps its unapproved quarantine flag, "
            f"because it fails the signature check for the team {cli.team_id}"
        )
        log_quarantine_flag(QuarantineFlagLine(program=cli.name, file=str(file), message=message), "CRITICAL")
        return
    quarantine.remove_flag(file)
    message = (
        f"removed the unapproved quarantine flag from the program file {file} of the agent CLI `{cli.name}`, "
        f"signed by the team {cli.team_id}"
    )
    log_quarantine_flag(QuarantineFlagLine(program=cli.name, file=str(file), message=message), "WARNING")


def upgrade(cli: AgentCli) -> StepLine | None:
    """Upgrade the CLI with its own upgrade command, as `_upgrade` says. A step that could not run,
    such as a step whose output file cannot be read, gets ERROR, so that the other steps of the
    check still print their lines."""
    step = f"the upgrade of {cli.name}"
    try:
        return _upgrade(cli, step)
    except (YesMergeError, OSError) as error:
        return StepLine(level="ERROR", message=f"{step} {_COULD_NOT_RUN}", output=str(error))


def _upgrade(cli: AgentCli, step: str) -> StepLine | None:
    """Start the upgrade command of `cli` with `start_detached`, outside this process, with its
    output and its exit status in the file of `_upgrade_output`. The step starts no upgrade when
    `_held_back` returns a line. An upgrade that still runs at the step's timeout, such as a slow
    download, runs on to its end, and the step logs WARNING. The next check then reads the end of
    that upgrade from its file."""
    output = _upgrade_output(cli)
    held_back = _held_back(cli, step, output)
    if held_back is not None:
        return held_back
    start_detached(cli.upgrade, Path.home(), output, purpose=RunPurpose(name=step))
    deadline = time.monotonic() + STEP_TIMEOUT_SECONDS
    while _exit_status(output) is None:
        if time.monotonic() >= deadline:
            message = f"{step} still runs after {STEP_TIMEOUT_SECONDS:.0f} s, and the next check reads its end"
            return StepLine(level="WARNING", message=message, output="")
        time.sleep(_EXIT_CHECK_SECONDS)
    return _ended(step, cli.upgrade, output)


def _held_back(cli: AgentCli, step: str, output: Path) -> StepLine | None:
    """The line of an upgrade that the step does not start, or None. The step reads the upgrade of
    an earlier check first, so that its line names its own cause, also when that upgrade removed the
    CLI. Such an upgrade whose run still holds `output` open, a day later, gets ERROR. Such an
    upgrade that failed after that check's timeout gets the line of `_ended`. The upgrade of a CLI
    whose upgrade replaces the file of the installed version waits for the next check while a
    process runs that file, at WARNING."""
    if output.is_file():
        if processes.holders(output, PROCESS_CALL_SECONDS):
            output_text = f"a process of an earlier check still holds {output} open"
            return StepLine(level="ERROR", message=f"{step} of an earlier check still runs", output=output_text)
        ended = _ended(step, cli.upgrade, output)
        if ended is not None:
            return ended
    running = len(processes.holders(_installed_file(cli), PROCESS_CALL_SECONDS)) if cli.upgrade_replaces_the_file else 0
    if running:
        message = f"{step} waits for the next check, because {running} processes run it"
        return StepLine(level="WARNING", message=message, output="")
    return None


def _ended(step: str, upgrade_command: tuple[str, ...], output: Path) -> StepLine | None:
    """The line of the upgrade `upgrade_command` that ended with its output in `output`: WARNING for an
    upgrade that failed on the network, ERROR for every other non-zero exit status, and None for 0 or
    for a file without an exit status, such as the file of an upgrade that a restart of the machine
    killed. The function removes the file, so that no later check reads the same end again."""
    status = _exit_status(output)
    text = output.read_text(encoding="utf-8", errors="replace").strip()
    output.unlink()
    if not status:
        return None
    shown_output = f"`{shown_command(upgrade_command)}`\n{text}"
    if _failed_on_the_network(text):
        return StepLine(level="WARNING", message=f"{step} {_ON_THE_NETWORK}", output=shown_output)
    return StepLine(level="ERROR", message=f"{step} failed", output=shown_output)


def _failed_on_the_network(text: str) -> bool:
    """Whether the last error line of the failed upgrade's output `text` names a network failure. An
    earlier line does not count, because the installer of Codex goes on after a failed download, with
    a second server, and can then fail on another cause, such as a wrong checksum."""
    errors = [line for line in text.splitlines() if line.strip() and not line.startswith(_AFTER_THE_ERROR)]
    return bool(errors) and _NETWORK_FAILURE.search(errors[-1]) is not None


def _upgrade_output(cli: AgentCli) -> Path:
    """The output file of the upgrade of `cli`, in the folder of YesMerge's logs."""
    folder = log_folder()
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"agent-cli-upgrade-{cli.name}.log"


def _exit_status(output: Path) -> int | None:
    """The exit status that ends `output`, or None while the upgrade still runs."""
    lines = output.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    return detached_exit_status(lines[-1]) if lines else None


def sign_in(cli: AgentCli, environment: Mapping[str, str]) -> StepLine | None:
    """Run the CLI's headless prompt with `environment`, the environment of a worker, and check that
    the standard output holds `REPLY`. For `agy`, the standard output is the whole JSON answer. A worker signs in with the long-lived token
    of its environment, and never with the human's login of the Keychain. A prompt that exited
    non-zero or replied without `REPLY`
    gets the CLI's `sign_in_failure_level`. Such a prompt gets WARNING instead when the CLI's
    `at_usage_limit` reads a stop at the usage limit in its output, because the limit resets on its
    own. The output names the reset time. A prompt that could not run, such as one that timed out,
    keeps the level ERROR, because the check cannot tell whether the next day's check repairs it."""
    step = f"the headless prompt of {cli.name}"
    ran = _run_in_a_temporary_folder(step, cli.prompt, environment)
    if isinstance(ran, StepLine) and ran.message.endswith(_COULD_NOT_RUN):
        return ran
    failed = ran if isinstance(ran, StepLine) else _without_the_reply(step, cli.prompt, ran)
    if failed is None:
        return None
    if cli.at_usage_limit is not None and cli.at_usage_limit(failed.output):
        return StepLine(level="WARNING", message=f"{step} {_AT_USAGE_LIMIT}", output=failed.output)
    return failed.model_copy(update={"level": cli.sign_in_failure_level})


def _without_the_reply(
    step: str, prompt: tuple[str, ...], completed: subprocess.CompletedProcess[str]
) -> StepLine | None:
    """The line of the finished prompt `completed` when its reply lacks `REPLY`, at level ERROR, or
    None when the reply holds it."""
    if REPLY in completed.stdout:
        return None
    return StepLine(level="ERROR", message=f"{step} replied without {REPLY}", output=_output(prompt, completed))


def _installed_file(cli: AgentCli) -> Path:
    """The file that the CLI's program on the PATH runs, after each link."""
    found = program_on_path(cli.name)
    if found is None:
        raise YesMergeError(f"no program {cli.name} is on the PATH")
    return Path(found).resolve()


def _run_in_a_temporary_folder(
    step: str, command: tuple[str, ...], environment: Mapping[str, str]
) -> subprocess.CompletedProcess[str] | StepLine:
    """Run the step's command in a new temporary folder, so that a prompt reads no project's
    settings, with `environment`. Return the finished run, or the line of a run that could not run
    or exited non-zero, at level ERROR."""
    with tempfile.TemporaryDirectory() as folder:
        try:
            completed = run_to_its_end(command, STEP_TIMEOUT_SECONDS, Path(folder), environment=environment)
        except YesMergeError as error:
            return StepLine(level="ERROR", message=f"{step} {_COULD_NOT_RUN}", output=str(error))
    if completed.returncode != 0:
        return StepLine(
            level="ERROR", message=f"{step} exited {completed.returncode}", output=_output(command, completed)
        )
    return completed


def _output(command: tuple[str, ...], completed: subprocess.CompletedProcess[str]) -> str:
    """The command, then its standard output and its standard error. Claude Code prints a missing
    sign-in on its standard output, and Codex prints it on its standard error."""
    return f"`{shown_command(command)}`\n{completed.stdout.strip()}\n{completed.stderr.strip()}".strip()
