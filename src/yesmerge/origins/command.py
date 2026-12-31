"""The one way an origin module runs a program. Git and gh run with their prompts off, as
`_PROMPTS_OFF` says, except under `run_to_log` and `run_or_leave_running`. Each long run, each
timeout and each kill by a signal gets a line in the log of tool runs, as `yesmerge.store.tool_runs`
says. `yesmerge.origins.child_processes` holds what depends on the platform. No process of an agent
CLI of another vendor gets the sign-in token of Claude Code, as `_without_claude_token` says."""

import contextlib
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from yesmerge.config import CLAUDE_TOKEN_VARIABLE
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.origins.child_processes import (
    SHELL_SIGNAL_BASE,
    ChildGroup,
    GroupSettings,
    at_low_priority,
    detached_options,
    forked_and_is_the_parent,
    is_signal_status,
    output_lines,
    runnable,
    shown_command,
    start_group,
    start_wrapper,
    without_window,
)
from yesmerge.store.tool_runs import EndedRun, RunPurpose, log_ended_run

#: The encoding of a call that reads or writes a program's input and output as text. The programs
#: that YesMerge runs, such as git, gh and claude, write UTF-8. Without this encoding, the call reads
#: the text in the code page of Windows, such as cp1252, which turns the middle dot of `claude --bg`
#: into two other characters.
_TEXT_ENCODING = "utf-8"
#: The handling of a byte that is not UTF-8: it reads as the replacement character, and raises nothing.
_TEXT_ERRORS = "replace"
#: The variables, by program, that keep the program from asking a question on the terminal. A
#: question waits for an answer until the timeout, and the timeout then reads as a network failure.
#: Git asks for credentials over HTTPS. With these variables, git and gh fail at once instead, also
#: when the environment holds another value of the variable.
_PROMPTS_OFF: Mapping[str, Mapping[str, str]] = {
    "git": {"GIT_TERMINAL_PROMPT": "0"},
    "gh": {"GH_PROMPT_DISABLED": "1"},
}
#: The programs of the agent CLIs of other vendors: Codex and Antigravity. A process of such a program
#: never gets `CLAUDE_TOKEN_VARIABLE`, so that no transcript of its run can show the token.
OTHER_VENDOR_AGENT_PROGRAMS = frozenset({"codex", "agy"})
#: The variable that names the SSH command of git, which asks about an unknown host key or for a
#: passphrase. Git runs the environment's own SSH command, or `ssh`, with the batch-mode option
#: added, so that a human's own option, such as a key file, stays.
_GIT_SSH_COMMAND = "GIT_SSH_COMMAND"
_SSH_BATCH_MODE = "-o BatchMode=yes"
#: How long a short call that ended waits for the rest of its output.
_REST_OF_OUTPUT_SECONDS = 0.5


def run(  # noqa: PLR0913
    command: Sequence[str],
    timeout: float,
    *,
    environment: Mapping[str, str] | None = None,
    folder: Path | None = None,
    stdin: str | None = None,
) -> str:
    """The command's standard output, stripped, from `run_unstripped`."""
    return run_unstripped(command, timeout, environment=environment, folder=folder, stdin=stdin).strip()


def run_unstripped(  # noqa: PLR0913
    command: Sequence[str],
    timeout: float,
    *,
    environment: Mapping[str, str] | None = None,
    folder: Path | None = None,
    stdin: str | None = None,
) -> str:
    """The command's standard output as the program wrote it, for an output whose whitespace
    carries meaning, such as a diff whose last line is a blank context line. A program that cannot
    start, a timeout and a non-zero exit each raise `YesMergeError` naming the command, never an
    empty answer. The program runs in `folder` with `environment` and reads `stdin` on its standard
    input. By default it runs in this process's folder with its environment and its standard
    input. Git and gh run with their prompts off, as `_without_prompts` says."""
    completed = _completed(command, timeout, environment=environment, folder=folder, stdin=stdin)
    if completed.returncode != 0:
        raise _failed(command, completed.returncode, completed.stderr)
    return completed.stdout


def run_or_leave_running(command: Sequence[str], wait: float) -> None:
    """Start the command in a session of its own, with no standard input or output, and wait up to
    `wait` seconds for it to exit. A program that cannot start and a non-zero exit within the wait
    each raise `YesMergeError` naming the command. A program still running after the wait keeps
    running after this process ends, without its standard error, and the call returns."""
    try:
        process = subprocess.Popen(
            runnable(command),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            encoding=_TEXT_ENCODING,
            errors=_TEXT_ERRORS,
            env=_without_claude_token(command[0], None),
            **detached_options(),
        )
    except OSError as error:
        raise _could_not_start(command, error) from error
    try:
        _, stderr = process.communicate(timeout=wait)
    except subprocess.TimeoutExpired:
        assert process.stderr is not None, "the program starts with a pipe on its standard error"
        process.stderr.close()
        return
    _log_a_signal_kill(command, process.returncode)
    if process.returncode != 0:
        raise _failed(command, process.returncode, stderr)


#: The start of the line that `start_detached` writes after the command's output, followed by the
#: command's exit status.
DETACHED_EXIT_LINE = "exit status"
_DETACHED_EXIT = re.compile(rf"{DETACHED_EXIT_LINE} (\d+)$")
#: The code with which the wrapper of `start_detached` runs its arguments: the `DetachedStart` of the
#: command as JSON, and the command.
_DETACHED_WRAPPER_CODE = "import sys; from yesmerge.origins.command import run_detached; run_detached(sys.argv[1:])"
#: The exit status that a shell reports for a program that does not exist, and for one that cannot run.
_NOT_FOUND_STATUS = 127
_CANNOT_RUN_STATUS = 126
#: The file descriptors of the standard input, output and error of a process.
_STANDARD_INPUT, _STANDARD_OUTPUT, _STANDARD_ERROR = 0, 1, 2


class DetachedStart(FrozenModel):
    """What the wrapper of `start_detached` hands `log_detached_end`: the command's program, its
    purpose, its start time in seconds since the epoch, and its output file."""

    program: str
    purpose: RunPurpose
    started: float
    output: Path


def start_detached(  # noqa: PLR0913 -- one model of the four would serve only the one caller
    command: Sequence[str], folder: Path, output: Path, *, purpose: RunPurpose
) -> None:
    """Start the command in `folder` with no standard input, outside the process tree of this
    process, and return without waiting for it. The command writes its standard output and its
    standard error to `output`. A Python wrapper runs the command, as `run_detached` says: after the
    command ends, the wrapper writes the line of its end, with `purpose`, to the log of tool runs, and
    then the line of `DETACHED_EXIT_LINE` with the command's exit status to `output`. The kill of this
    process, of its process group or of its process tree does not reach the command. The command
    holds `output` open until the command ends. A wrapper that cannot start raises `YesMergeError`
    naming the command. On POSIX, a wrapper that exits non-zero raises it too. On Windows the call
    does not wait for the wrapper, so a wrapper that fails leaves `output` without the line of
    `DETACHED_EXIT_LINE`."""
    start = DetachedStart(program=command[0], purpose=purpose, started=time.time(), output=output)
    wrapper = [sys.executable, "-I", "-c", _DETACHED_WRAPPER_CODE, start.model_dump_json(), *command]
    with output.open("w", encoding="utf-8") as file:
        try:
            exit_status = start_wrapper(wrapper, folder, file)
        except OSError as error:
            raise _could_not_start(command, error) from error
    if exit_status != 0:
        raise _failed(command, exit_status, output.read_text(encoding="utf-8"))


def run_detached(arguments: Sequence[str]) -> None:
    """The wrapper of `start_detached`, which runs its `arguments`: the `DetachedStart` of the command
    as JSON, and the command. On POSIX the wrapper forks first, and its first process exits at once,
    so that the starter waits for that process alone, and the command runs outside the starter's
    process tree. The wrapper then runs the command, writes the line of its end to the log of tool
    runs, as `log_detached_end` says, and prints the line of `DETACHED_EXIT_LINE` with the exit status
    as a shell gives it: 128 + n for a kill by the signal n, 127 for a program that does not exist,
    and 126 for a program that cannot run, whose error the wrapper prints first."""
    start_text, *command = arguments
    if forked_and_is_the_parent():
        return
    status = _shell_status(command)
    log_detached_end([start_text, str(status)])
    print(f"{DETACHED_EXIT_LINE} {status}", flush=True)


def _shell_status(command: Sequence[str]) -> int:
    """Run `command` with the standard input and outputs of this process, and return its exit status
    as `run_detached` says. The start names the three streams, because Windows hands a child the
    streams of its parent only when the start names them. On Windows, the command gets no console
    window, because the wrapper has no console."""
    try:
        status = subprocess.run(
            runnable(command),
            stdin=_STANDARD_INPUT,
            stdout=_STANDARD_OUTPUT,
            stderr=_STANDARD_ERROR,
            check=False,
            env=_without_claude_token(command[0], None),
            **without_window(),
        ).returncode
    except OSError as error:
        print(f"{command[0]}: {error}", file=sys.stderr, flush=True)
        return _NOT_FOUND_STATUS if isinstance(error, FileNotFoundError) else _CANNOT_RUN_STATUS
    return SHELL_SIGNAL_BASE - status if status < 0 else status


def detached_exit_status(line: str) -> int | None:
    """The exit status that `line` names when it is the line of `DETACHED_EXIT_LINE`, the last line
    that a command of `start_detached` writes to its output, or None for any other line."""
    found = _DETACHED_EXIT.search(line)
    return None if found is None else int(found[1])


def log_detached_end(arguments: Sequence[str]) -> None:
    """Write the line of a command of `start_detached` that ended to the log of tool runs. The
    `arguments` are the command's `DetachedStart` as JSON and the exit status in the form of a shell.
    On POSIX, a status above `SHELL_SIGNAL_BASE` is a kill by a signal. Windows has no signals, so
    there every status is an exit."""
    start_text, status = arguments
    start = DetachedStart.model_validate_json(start_text)
    shell_status = int(status)
    exit_status = SHELL_SIGNAL_BASE - shell_status if is_signal_status(shell_status) else shell_status
    log_ended_run(
        EndedRun(
            program=start.program,
            purpose=start.purpose,
            end="exit",
            exit_status=exit_status,
            duration_s=time.time() - start.started,
            logs=[start.output],
        )
    )


class CommandTimedOutError(YesMergeError):
    """A command of `run`, `run_unstripped`, `run_allowing_exits`, `answer_or_none`, `run_until` or
    `yesmerge.origins.uv_tool.required` that did not finish within its timeout, and that this process
    killed."""


class RunTimedOutError(YesMergeError):
    """A logged run that did not finish within its time limit, and whose process group was killed.
    `exit_status` is the status of the killed program."""

    def __init__(self, message: str, exit_status: int) -> None:
        super().__init__(message)
        self.exit_status = exit_status


class NoFirstOutputError(RunTimedOutError):
    """A logged run whose logs were still empty at its first-output limit, and whose process group was
    killed, such as a run whose program hangs at its start."""


#: How often `run_to_log` looks at the logs of a run for its first output. The seconds to the first
#: output in the log of tool runs are at most this late.
_OUTPUT_CHECK_SECONDS = 1.0

#: The end that a limit gives a logged run: its time limit, or its first-output limit.
type StopLimit = Literal["timeout", "no-output"]
#: A limit of a logged run, by the end that the limit gives the run, and the limit in seconds.
type _Limit = tuple[StopLimit, float]


class _LimitReachedError(Exception):
    """A logged run that reached its time limit or its first-output limit, as `limit` names it."""

    def __init__(self, limit: _Limit) -> None:
        super().__init__(limit[0])
        self.limit = limit


@dataclass(kw_only=True)
class _WatchedRun:
    """What `run_to_log` knows of a run: its program, its purpose and its logs, its time limit and its
    first-output limit, None for no limit, when it started by the monotonic clock, and its seconds to
    the first output, None while its logs are empty."""

    program: str
    purpose: RunPurpose
    logs: Sequence[Path]
    time_limit: float | None
    first_output_limit: float | None
    started: float = field(default_factory=time.monotonic)
    first_output_s: float | None = None

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def see_output(self) -> None:
        """Record the seconds to the first output when a log holds output for the first time."""
        if self.first_output_s is None and any(log.stat().st_size > 0 for log in self.logs):
            self.first_output_s = self.elapsed()

    def ended(self, exit_status: int, limit: _Limit | None = None) -> EndedRun:
        """The run as it ended now with `exit_status`: by itself, or killed at `limit`."""
        return EndedRun(
            program=self.program,
            purpose=self.purpose,
            end="exit" if limit is None else limit[0],
            exit_status=exit_status,
            duration_s=self.elapsed(),
            first_output_s=self.first_output_s,
            logs=self.logs,
            limit_s=None if limit is None else limit[1],
        )

    def nearest_limit(self) -> _Limit | None:
        """The nearest limit still in force: the time limit, and the first-output limit while the logs
        are empty. The time limit wins a tie."""
        limits: list[tuple[StopLimit, float | None]] = [("timeout", self.time_limit)]
        if self.first_output_s is None:
            limits.append(("no-output", self.first_output_limit))
        return min(((end, limit) for end, limit in limits if limit is not None), key=lambda pair: pair[1], default=None)


def run_to_log(  # noqa: PLR0913 -- a bundle of the run's options would change every caller for one keyword
    command: Sequence[str],
    folder: Path,
    environment: Mapping[str, str],
    log: Path,
    *,
    purpose: RunPurpose,
    time_limit: float | None = None,
    first_output_limit: float | None = None,
    inherited_descriptors: Sequence[int] = (),
    error_log: Path | None = None,
    low_priority: bool = False,
) -> int:
    """Run the command in `folder` with `environment` and no standard input, in a group of its own,
    as `start_group` says, write its standard output to `log`, and return its exit status. The program
    writes its standard error to `error_log`, or to `log` when `error_log` is None. On POSIX, the
    program inherits the open file descriptors of `inherited_descriptors` and no other. Windows
    passes no descriptor, so there the call returns after the program's exit only once its Job object
    holds no process or the time limit passes, and a lock of a descriptor that the caller closes
    after the call lasts as long as on POSIX. A program that cannot start raises `YesMergeError`
    naming the command. A run whose logs are still empty after `first_output_limit` seconds has its group ended and raises
    `NoFirstOutputError`. A run still going after `time_limit` seconds has its group ended and raises
    `RunTimedOutError`. Both errors name the program and the logs but not the program's arguments. A
    limit of None sets no limit. A `first_output_limit` at or past `time_limit` sets no limit either.
    When this call ends in any other exception, the group is ended too, so that no run outlives the
    call. A run that ended or that YesMerge killed at a limit gets its line, with `purpose`, in the
    log of tool runs, as `log_ended_run` says. With `low_priority`, the program and each of its
    children run at low OS priority, as `GroupSettings` says."""
    launched_command = at_low_priority(command) if low_priority else command
    with log.open("w", encoding="utf-8") as output, contextlib.ExitStack() as files:
        errors = subprocess.STDOUT if error_log is None else files.enter_context(error_log.open("w", encoding="utf-8"))
        try:
            group = start_group(
                lambda options: subprocess.Popen(
                    runnable(launched_command, environment),
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=errors,
                    env=_without_claude_token(command[0], environment),
                    cwd=folder,
                    **options,
                ),
                command,
                GroupSettings(low_priority=low_priority, inherited_descriptors=inherited_descriptors),
            )
        except OSError as error:
            raise _could_not_start(launched_command, error) from error
        logs = [log] if error_log is None else [log, error_log]
        run = _WatchedRun(
            program=command[0],
            purpose=purpose,
            logs=logs,
            time_limit=time_limit,
            first_output_limit=first_output_limit,
        )
        lock_end = run.started + (math.inf if time_limit is None else time_limit)
        files.callback(group.close, wait_until=lock_end if inherited_descriptors else None)
        try:
            exit_status = _waited_exit(group.process, run)
        except _LimitReachedError as reached:
            exit_status = _ended_group(group)
            log_ended_run(run.ended(exit_status, reached.limit))
            raise _limit_error(run, reached.limit, exit_status) from reached
        except BaseException:
            _ended_group(group)
            raise
        log_ended_run(run.ended(exit_status))
        return exit_status


def _waited_exit(process: subprocess.Popen[bytes], run: _WatchedRun) -> int:
    """Wait for `process` to exit and return its exit status. Look at the logs of `run` for the first
    output every `_OUTPUT_CHECK_SECONDS`, at each limit and at the exit. Raise `_LimitReachedError` at
    the nearest limit still in force, unless a last look at the limit finds the process exited, such as
    a process that exited while this process was not scheduled."""
    while True:
        run.see_output()
        limit = run.nearest_limit()
        wait = _OUTPUT_CHECK_SECONDS if limit is None else min(_OUTPUT_CHECK_SECONDS, limit[1] - run.elapsed())
        try:
            exit_status = process.wait(timeout=max(wait, 0))
        except subprocess.TimeoutExpired:
            if limit is not None and wait <= 0:
                raise _LimitReachedError(limit) from None
            continue
        run.see_output()
        return exit_status


def _limit_error(run: _WatchedRun, limit: _Limit, exit_status: int) -> RunTimedOutError:
    """The error of `run`, killed at `limit` with `exit_status`. The message names the program alone,
    because the words of a headless run hold its whole prompt."""
    end, seconds = limit
    shown_logs = " and ".join(map(str, run.logs))
    if end == "timeout":
        return RunTimedOutError(
            f"`{run.program}` did not finish within {seconds} s; its output is in {shown_logs}", exit_status
        )
    return NoFirstOutputError(
        f"`{run.program}` wrote no output within {seconds} s; its logs are {shown_logs}", exit_status
    )


def error_log_of(log: Path) -> Path:
    """The file beside `log` that holds the standard error of a run whose standard output is in
    `log`: `<log>.err`."""
    return log.with_name(f"{log.name}.err")


def _ended_group(group: ChildGroup[bytes]) -> int:
    """End every process of `group` at once, reap its child, and return the child's exit status."""
    group.end()
    return group.process.wait()


def run_allowing_exits(command: Sequence[str], timeout: float, folder: Path, allowed: Collection[int]) -> str:  # noqa: PLR0913
    """Run the command in `folder`, for a program whose exit status in `allowed` is an answer and not
    a failure, and return the program's standard error. A program that cannot start, a timeout and
    any other exit status each raise `YesMergeError` naming the command."""
    completed = _completed(command, timeout, folder=folder)
    if completed.returncode not in allowed:
        raise _failed(command, completed.returncode, completed.stderr or completed.stdout)
    return completed.stderr


def answer_line(  # noqa: PLR0913 -- a model of the requests and the answer's test would serve only the one caller
    command: Sequence[str], requests: str, timeout: float, is_answer: Callable[[str], bool]
) -> str:
    """The first line, stripped, that the command writes to its standard output and for which
    `is_answer` holds. The command reads `requests` on its standard input, which stays open until
    that line comes, because a server such as `codex app-server` exits at the end of its input
    before it answers. The program then gets the end of its input and the rest of the `timeout` to
    exit, and a kill after that. The program writes its standard error nowhere. A program that
    cannot start or that exits before the line raises `YesMergeError` naming the command. A program
    that writes no such line within `timeout` seconds is killed, gets a line in the log of tool
    runs, and raises `CommandTimedOutError`. After the answer, and after a kill, the call ends every
    process of the program's group, so that no child holds the output open."""
    deadline = time.monotonic() + timeout
    try:
        group = start_group(
            lambda options: subprocess.Popen(
                runnable(command),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=_without_claude_token(command[0], None),
                **options,
            ),
            command,
            GroupSettings(own_session=True),
        )
    except OSError as error:
        raise _could_not_start(command, error) from error
    process = group.process
    try:
        line = _answer_to_requests(process, requests, deadline, is_answer)
    except TimeoutError:
        raise _timed_out(command, timeout, "answer") from None
    finally:
        killed = _ended(group, deadline)
    if not killed:
        _log_a_signal_kill(command, process.returncode)
    if line is None:
        raise _failed(command, process.returncode, "the output ended before the answer")
    return line


def _answer_to_requests(  # noqa: PLR0913 -- the step of `answer_line` takes its four values for the same reason
    process: subprocess.Popen[bytes], requests: str, deadline: float, is_answer: Callable[[str], bool]
) -> str | None:
    """Write `requests` to the input of `process`, and return the first line of its output for
    which `is_answer` holds, as `_first_answer` says. None when the program closed its input or its
    output first, such as a program that exited at its start. Raise `TimeoutError` when the monotonic
    clock passes `deadline` first."""
    assert process.stdin is not None and process.stdout is not None, "the program starts with two pipes"
    try:
        process.stdin.write(requests.encode())
        process.stdin.flush()
    except BrokenPipeError:
        return None
    return _first_answer(output_lines(process.stdout, deadline), is_answer)


def _ended(group: ChildGroup[bytes], deadline: float) -> bool:
    """Close the pipes of the child of `group`, wait for it to exit until the monotonic clock passes
    `deadline`, and then end its group, which ends a process that the child left too. Return whether
    the end of the group killed the child."""
    process = group.process
    assert process.stdin is not None and process.stdout is not None, "the program starts with two pipes"
    with contextlib.suppress(BrokenPipeError):
        process.stdin.close()
    killed = False
    try:
        process.wait(timeout=max(deadline - time.monotonic(), 0))
    except subprocess.TimeoutExpired:
        killed = True
    group.end()
    process.wait()
    group.close()
    process.stdout.close()
    return killed


def _first_answer(lines: Iterable[bytes], is_answer: Callable[[str], bool]) -> str | None:
    """The first line, stripped, of `lines` for which `is_answer` holds, or None when the lines end
    first. A byte that is not UTF-8 reads as the replacement character, so that `is_answer` judges
    the line."""
    texts = (line.decode(errors="replace").strip() for line in lines)
    return next((text for text in texts if is_answer(text)), None)


#: How often `run_until` asks whether the command did its work.
_DONE_CHECK_SECONDS = 0.1


def run_until(  # noqa: PLR0913 -- a model of the input, the folder and the environment would serve only the one caller
    command: Sequence[str],
    is_done: Callable[[], bool],
    timeout: float,
    *,
    stdin: str,
    folder: Path,
    environment: Mapping[str, str],
) -> None:
    """Run the command in `folder` on the input `stdin` until `is_done` holds, and then end every process
    of its group. So the caller does not wait for a program that takes long to exit after its work,
    such as `claude -p`. A program that cannot start, or that exits before `is_done`
    holds, raises `YesMergeError` naming the command. A program that is not done within `timeout` seconds
    is killed, gets a line in the log of tool runs, and raises `CommandTimedOutError`."""
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as output:
        given.write(stdin.encode(_TEXT_ENCODING))
        given.seek(0)
        try:
            group = start_group(
                lambda options: subprocess.Popen(
                    runnable(command, environment),
                    stdin=given,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    env=_without_claude_token(command[0], environment),
                    cwd=folder,
                    **options,
                ),
                command,
                GroupSettings(own_session=True),
            )
        except OSError as error:
            raise _could_not_start(command, error) from error
        process = group.process
        try:
            while True:
                # The exit is read first, so that `is_done` also sees what the program wrote just before it.
                exited = process.poll() is not None
                if is_done():
                    return
                if exited:
                    _log_a_signal_kill(command, process.returncode)
                    output.seek(0)
                    printed = output.read().decode(_TEXT_ENCODING, _TEXT_ERRORS)
                    raise _failed(command, process.returncode, printed)
                if time.monotonic() >= deadline:
                    raise _timed_out(command, timeout, "finish")
                time.sleep(_DONE_CHECK_SECONDS)
        finally:
            group.end()
            process.wait()
            group.close()


def run_to_its_end(  # noqa: PLR0913 -- a second function with the environment would repeat this one
    command: Sequence[str], timeout: float, folder: Path, *, environment: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the command in `folder` with an empty standard input, and return its exit status and both
    of its outputs, for a check whose answer is the exit status, such as a check that a program still
    works. The program runs with `environment`, and with this process's environment when it is None.
    A program that cannot start and a timeout each raise `YesMergeError` naming the command."""
    return _completed(command, timeout, environment=environment, folder=folder, stdin="")


def answer_or_none(command: Sequence[str], timeout: float, *, none_on: Collection[int] = (1,)) -> str | None:
    """The command's standard output, stripped, or None when the program exits with a status in
    `none_on`, by default 1, as a program such as `git rev-parse --verify --quiet` does to answer that
    nothing matches. Every other failure raises as it does in `run`."""
    completed = _completed(command, timeout)
    if completed.returncode in none_on:
        return None
    if completed.returncode != 0:
        raise _failed(command, completed.returncode, completed.stderr)
    return completed.stdout.strip()


def unreadable(command: Sequence[str], printed: str) -> YesMergeError:
    """The error for output of `command` that this YesMerge cannot read."""
    return YesMergeError(f"`{shown_command(command)}` printed what this YesMerge cannot read: {printed!r}")


def _completed(  # noqa: PLR0913
    command: Sequence[str],
    timeout: float,
    *,
    environment: Mapping[str, str] | None = None,
    folder: Path | None = None,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """The short call of `command`, as `run_unstripped` says. A timeout and a kill by a signal each
    get a line in the log of tool runs. A call that ended by itself gets none. The program runs in a
    group of its own, so that the end at a timeout or an interruption reaches every process that
    holds the program's output open."""
    try:
        group = start_group(
            lambda options: subprocess.Popen(
                runnable(command, environment),
                stdin=None if stdin is None else subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                encoding=_TEXT_ENCODING,
                errors=_TEXT_ERRORS,
                env=_without_claude_token(command[0], _without_prompts(command[0], environment)),
                cwd=folder,
                **options,
            ),
            command,
            GroupSettings(own_session=True),
        )
    except OSError as error:
        raise _could_not_start(command, error) from error
    process = group.process
    try:
        stdout, stderr = process.communicate(stdin, timeout=timeout)
    except BaseException as error:
        group.end()
        # A process in a session of its own, such as an SSH control master, outlives the group and
        # can hold the output open, so the read of what is left stops after a short wait.
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.communicate(timeout=_REST_OF_OUTPUT_SECONDS)
        process.wait()
        if isinstance(error, subprocess.TimeoutExpired):
            raise _timed_out(command, timeout, "finish") from error
        raise
    finally:
        group.close()
    _log_a_signal_kill(command, process.returncode)
    return subprocess.CompletedProcess(list(command), process.returncode, stdout, stderr)


def _timed_out(command: Sequence[str], timeout: float, missed: str) -> CommandTimedOutError:
    """Write the timeout of the short call of `command` to the log of tool runs, and return its error,
    which says that the program did not `missed`, such as "finish", within `timeout` seconds."""
    log_ended_run(
        EndedRun(program=command[0], purpose=None, end="timeout", exit_status=None, duration_s=timeout, limit_s=timeout)
    )
    return CommandTimedOutError(f"`{shown_command(command)}` did not {missed} within {timeout} s")


def _log_a_signal_kill(command: Sequence[str], exit_status: int) -> None:
    """Write the short call of `command` to the log of tool runs when a signal killed it, as a
    negative `exit_status` says."""
    if exit_status < 0:
        log_ended_run(EndedRun(program=command[0], purpose=None, end="exit", exit_status=exit_status, duration_s=None))


def _without_prompts(program: str, environment: Mapping[str, str] | None) -> Mapping[str, str] | None:
    """`environment`, or this process's environment when it is None, with the variables of
    `_PROMPTS_OFF` for `program`, and for git with the batch-mode option in its SSH command.
    `environment` unchanged for a program that `_PROMPTS_OFF` does not name."""
    prompts_off = _PROMPTS_OFF.get(program)
    if prompts_off is None:
        return environment
    inherited = os.environ if environment is None else environment
    if program == "git":
        ssh_command = f"{inherited.get(_GIT_SSH_COMMAND, 'ssh')} {_SSH_BATCH_MODE}"
        return {**inherited, **prompts_off, _GIT_SSH_COMMAND: ssh_command}
    return {**inherited, **prompts_off}


def _without_claude_token(program: str, environment: Mapping[str, str] | None) -> Mapping[str, str] | None:
    """`environment`, or this process's environment when it is None, without `CLAUDE_TOKEN_VARIABLE`
    for a program of `OTHER_VENDOR_AGENT_PROGRAMS`. The program counts by the name of its file
    without the ending, so that a path such as `/opt/homebrew/bin/codex` and a Windows shim such as
    `codex.cmd` count too. `environment` unchanged for any other program."""
    if Path(program).stem not in OTHER_VENDOR_AGENT_PROGRAMS:
        return environment
    inherited = os.environ if environment is None else environment
    return {name: value for name, value in inherited.items() if name != CLAUDE_TOKEN_VARIABLE}


def _could_not_start(command: Sequence[str], error: OSError) -> YesMergeError:
    return YesMergeError(f"`{shown_command(command)}` could not start: {error}")


def _failed(command: Sequence[str], exit_status: int, stderr: str) -> YesMergeError:
    return YesMergeError(f"`{shown_command(command)}` exited {exit_status}: {stderr.strip()}")
