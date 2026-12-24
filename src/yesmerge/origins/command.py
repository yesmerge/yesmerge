"""The one way an origin module runs a program. Git and gh run with their prompts off, as
`_PROMPTS_OFF` says, except under `run_to_log` and `run_or_leave_running`. Each long run, each
timeout and each kill by a signal gets a line in the log of tool runs, as `yesmerge.store.tool_runs`
says. On Windows, each program runs as `runnable` gives it. No process of an agent CLI of another
vendor gets the sign-in token of Claude Code, as `_without_claude_token` says."""

import contextlib
import errno
import math
import os
import queue
import re
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Literal, NoReturn, TypedDict

from yesmerge.config import CLAUDE_TOKEN_VARIABLE
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.platform import current_platform, program_on_path
from yesmerge.store.tool_runs import EndedRun, RunPurpose, log_ended_run

_WHITESPACE = re.compile(r"\s+")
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
#: The exit status of a run that this process ends on Windows, where a kill gives no negative status.
#: A POSIX shell reports a run that SIGKILL ended by the same number, 128 + 9.
KILLED_EXIT_STATUS = 137
#: The start options of a Windows process, by their names in the Windows API.
_CREATE_SUSPENDED = 0x00000004
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_CREATE_NO_WINDOW = 0x08000000
#: The start options of a Windows process that outlives this process: no console, a process group
#: of its own, and no place in the Job object of this process.
_DETACHED_FLAGS = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP | _CREATE_BREAKAWAY_FROM_JOB
#: The endings of a Windows program that only `cmd` runs, such as the npm shim `codex.cmd`.
_CMD_SCRIPT_SUFFIXES = frozenset({".cmd", ".bat"})
#: The characters that `cmd.exe` reads in an argument of `cmd /c`, so that the shim would get another
#: argument or `cmd.exe` would run another command: a line break ends the command, `%` and `!` expand
#: a variable, and the rest quote, chain or redirect.
_CMD_SPECIAL_CHARACTERS = frozenset('\r\n"%!&|<>^')
#: The command line by which a shim of npm starts its node script, such as
#: `"%_prog%"  "%dp0%\node_modules\@openai\codex\bin\codex.js" %*`. `_prog` is `node.exe` beside the
#: shim, or else `node` by the PATH, and `dp0` is the shim's folder. A shim that passes node an
#: option of the script's first line puts the option between the two quoted parts, so it does not
#: match.
_NPM_SHIM_SCRIPT = re.compile(r'"%_prog%"[ \t]+"%dp0%\\(?P<script>[^"%\r\n]+)" %\*[ \t]*\r?$', re.MULTILINE)
#: The program file of node on Windows. With the ending, `shutil.which` finds no `node.js` file,
#: which npm's shim keeps out of its own search too.
_NODE_PROGRAM = "node.exe"
#: How often `close_group` looks whether a Job object still holds a process.
_GROUP_CHECK_SECONDS = 0.5
#: How much `nice` lowers the priority of a run at low priority on POSIX. `taskpolicy -b` of macOS
#: would keep the run on the efficiency cores and throttle its disk, so a test suite would run
#: several times slower.
LOW_PRIORITY_NICENESS = 10


def runnable(command: Sequence[str], environment: Mapping[str, str] | None = None) -> list[str] | str:
    """`command` as this platform starts it. On POSIX, `command` itself. On Windows, the program by
    the full path that the PATH of `environment`, or of this process, gives, as `program_on_path`
    finds it without the current folder, because Windows starts only a program file by itself. A
    `.cmd` or `.bat` shim that npm wrote for a node script, such as `codex.cmd`, runs as node on the
    script, as `_npm_node_command` says, so that a prompt of many lines reaches the script unchanged.
    Every other shim runs through `cmd /c`, as `_through_cmd` says. A program that the PATH does not
    hold raises `FileNotFoundError`, as its start would raise it. Windows would search the current
    folder for the bare name of such a program."""
    if current_platform() != "windows":
        return list(command)
    path = None if environment is None else environment.get("PATH")
    found = program_on_path(command[0], path)
    if found is None:
        raise _not_on_the_path(command[0])
    if Path(found).suffix.lower() not in _CMD_SCRIPT_SUFFIXES:
        return [found, *command[1:]]
    node_command = _npm_node_command(Path(found), path)
    if node_command is not None:
        return [*node_command, *command[1:]]
    return _through_cmd([found, *command[1:]])


def _npm_node_command(shim: Path, path: str | None) -> list[str] | None:
    """The program and the script with which the npm shim `shim` starts its node script, as
    `_NPM_SHIM_SCRIPT` reads them: `node.exe` beside the shim, or else `node.exe` by the PATH `path`,
    and the script under the shim's folder. A node that the PATH does not hold raises
    `FileNotFoundError`, as `runnable` says. Return None for a shim of another form, such as a shim of pnpm, and for a
    shim whose script is no file."""
    named = _NPM_SHIM_SCRIPT.search(shim.read_text(encoding="utf-8", errors="replace"))
    if named is None:
        return None
    script = shim.parent.joinpath(*named["script"].split("\\"))
    if not script.is_file():
        return None
    beside = shim.parent / _NODE_PROGRAM
    node = str(beside) if beside.is_file() else program_on_path(_NODE_PROGRAM, path)
    if node is None:
        raise _not_on_the_path(_NODE_PROGRAM)
    return [node, str(script)]


def _not_on_the_path(program: str) -> FileNotFoundError:
    """The error of the start of `program`, which no folder of the PATH holds."""
    return FileNotFoundError(errno.ENOENT, "no folder of the PATH holds the program", program)


def _through_cmd(found_command: Sequence[str]) -> str:
    """The shim command `found_command`, whose first part is the shim's full path, as one command
    line, `cmd /d /s /c "<the command line>"`, with `cmd` by the path of `COMSPEC`, so that no
    `cmd.exe` of the current folder runs. `/d` keeps the `AutoRun` command of the registry from
    writing into the output or changing the folder, and with `/s` `cmd.exe` strips the outer pair of
    quotes and keeps the quotes of a path or an argument with a space. A shim path or argument that
    holds a character of `_CMD_SPECIAL_CHARACTERS`, such as the line break of a prompt, raises
    `YesMergeError`, because `cmd.exe` would change it."""
    if special := _CMD_SPECIAL_CHARACTERS.intersection("".join(found_command)):
        raise YesMergeError(
            f"`{found_command[0]}` runs through cmd, which would change a part that holds {sorted(special)}"
        )
    return f'"{os.environ["COMSPEC"]}" /d /s /c "{subprocess.list2cmdline(found_command)}"'


class GroupOptions(TypedDict, total=False):
    """The start options of `subprocess.Popen` that `new_group` gives."""

    process_group: int
    start_new_session: bool
    creationflags: int


def new_group(*, own_session: bool = False, low_priority: bool = False) -> GroupOptions:
    """The start options of a child in a group of its own, which `join_group` then completes. On
    POSIX, the child leads a process group of its own, or a session of its own with `own_session`.
    On Windows, the child starts suspended and without a console window, so that `join_group` puts
    it in a Job object of its own before it starts a child itself. With `low_priority`, the Windows
    child starts at the below-normal priority class, which each of its children inherits. On POSIX,
    `at_low_priority` lowers the priority instead."""
    if current_platform() == "windows":
        priority = _BELOW_NORMAL_PRIORITY_CLASS if low_priority else 0
        return {"creationflags": _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW | _CREATE_SUSPENDED | priority}
    return {"start_new_session": True} if own_session else {"process_group": 0}


def at_low_priority(command: Sequence[str]) -> list[str]:
    """`command` under `nice` on POSIX, so that the program and each of its children run at the
    niceness `LOW_PRIORITY_NICENESS` above this process's. On Windows, `command` itself, because
    `new_group` sets the priority there. A machine without `nice` cannot start the command, and the
    launcher's error names `nice`."""
    if current_platform() == "windows":
        return list(command)
    return ["nice", "-n", str(LOW_PRIORITY_NICENESS), *command]


@dataclass(frozen=True)
class ChildGroup[Output: (str, bytes)]:
    """A child that runs in a group of its own with every process that it starts: on POSIX the
    process group that `process` leads, and on Windows the Job object of the handle `job`."""

    process: subprocess.Popen[Output]
    job: int | None


def join_group[Output: (str, bytes)](
    process: subprocess.Popen[Output], command: Sequence[str], *, allow_breakaway: bool = True
) -> ChildGroup[Output]:
    """The group of `process`, which started with the options of `new_group`. On Windows, put the
    suspended `process` in a new Job object and resume it. With `allow_breakaway`, a child that asks
    to break away, such as a detached run, leaves the Job object. When that fails, end `process` and
    raise `YesMergeError` naming the `command` and the Windows error."""
    if current_platform() != "windows":
        return ChildGroup(process, None)
    from yesmerge.origins import job_objects  # noqa: PLC0415 -- the guard, which imports this module, loads no ctypes

    try:
        job = job_objects.job_of_suspended(process.pid, allow_breakaway=allow_breakaway)
    except OSError as error:
        process.kill()
        process.wait()
        raise YesMergeError(f"`{shown_command(command)}` could not join a Job object: {error}") from error
    return ChildGroup(process, job)


def end_group[Output: (str, bytes)](group: ChildGroup[Output], grace_seconds: float = 0.0) -> None:
    """End every process of `group`. On POSIX, a `grace_seconds` above 0 sends SIGTERM first and
    waits the grace for the group's child, and SIGKILL follows, also when the child exited within the
    grace, because a process that ignores SIGTERM outlives the child. On Windows, every process of
    the Job object ends with `KILLED_EXIT_STATUS`, and a process can still run for some milliseconds
    after the call. The Job object counts no process from the call on, so `close_group` does not wait
    for such a process."""
    if group.job is not None:
        from yesmerge.origins import job_objects  # noqa: PLC0415 -- as in `join_group`

        job_objects.end_job(group.job, KILLED_EXIT_STATUS)
        return
    if grace_seconds > 0:
        signal_process_group(group.process.pid, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            group.process.communicate(timeout=grace_seconds)
    signal_process_group(group.process.pid, signal.SIGKILL)


def close_group[Output: (str, bytes)](group: ChildGroup[Output], *, wait_until: float | None) -> None:
    """Close the Job object of `group` on Windows, which ends each process that it still holds. With
    `wait_until`, a time of the monotonic clock, first wait until the Job object holds no process or
    the clock passes `wait_until`. So a lock that the caller holds for the run lasts as long as every
    process of the run, as a lock that the run inherits does on POSIX. On POSIX, do nothing."""
    if group.job is None:
        return
    from yesmerge.origins import job_objects  # noqa: PLC0415 -- as in `join_group`

    while wait_until is not None and time.monotonic() < wait_until and job_objects.active_processes(group.job) > 0:
        time.sleep(_GROUP_CHECK_SECONDS)
    job_objects.close_job(group.job)


def replace_this_process(program: str, arguments: Sequence[str]) -> NoReturn:
    """Run `program` with `arguments`, whose first is the program's name, in place of this process.
    On POSIX the new program keeps this process's id. On Windows, where a replaced process gets a new
    id, this process runs the program as a child, waits for it, and exits with its exit status."""
    sys.stdout.flush()
    sys.stderr.flush()
    if current_platform() == "windows":
        sys.exit(subprocess.run(arguments, executable=program, check=False).returncode)
    os.execv(program, list(arguments))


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
            **_detached_options(),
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
#: The exit status above which a shell reports a command that a signal killed: the base plus the
#: signal's number.
_SHELL_SIGNAL_BASE = 128
#: The exit status that a shell reports for a program that does not exist, and for one that cannot run.
_NOT_FOUND_STATUS = 127
_CANNOT_RUN_STATUS = 126
#: The Windows error of a start that an outer Job object refuses, because it forbids a breakaway.
_ACCESS_DENIED = 5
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
            if current_platform() == "windows":
                _start_detached_on_windows(wrapper, folder, file)
                return
            started = subprocess.run(
                wrapper,
                stdin=subprocess.DEVNULL,
                stdout=file,
                stderr=subprocess.STDOUT,
                cwd=folder,
                check=False,
                **_detached_options(),
            )
        except OSError as error:
            raise _could_not_start(command, error) from error
    if started.returncode != 0:
        raise _failed(command, started.returncode, output.read_text(encoding="utf-8"))


def _detached_options() -> GroupOptions:
    """The start options of a process that outlives this process: a session of its own on POSIX, and
    `_DETACHED_FLAGS` on Windows."""
    if current_platform() == "windows":
        return {"creationflags": _DETACHED_FLAGS}
    return {"start_new_session": True}


def _start_detached_on_windows(wrapper: Sequence[str], folder: Path, output: IO[str]) -> None:
    """Start `wrapper` in `folder` with `_DETACHED_FLAGS`, its output in `output`, and return at once.
    An outer Job object that forbids a breakaway refuses that start, so the wrapper then starts
    inside the outer Job object, and lives only as long as the Job object."""

    def start(creationflags: int) -> None:
        subprocess.Popen(
            wrapper,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            cwd=folder,
            creationflags=creationflags,
        )

    try:
        start(_DETACHED_FLAGS)
    except PermissionError as error:
        if getattr(error, "winerror", None) != _ACCESS_DENIED:
            raise
        start(_DETACHED_FLAGS & ~_CREATE_BREAKAWAY_FROM_JOB)


def run_detached(arguments: Sequence[str]) -> None:
    """The wrapper of `start_detached`, which runs its `arguments`: the `DetachedStart` of the command
    as JSON, and the command. On POSIX the wrapper forks first, and its first process exits at once,
    so that the starter waits for that process alone, and the command runs outside the starter's
    process tree. The wrapper then runs the command, writes the line of its end to the log of tool
    runs, as `log_detached_end` says, and prints the line of `DETACHED_EXIT_LINE` with the exit status
    as a shell gives it: 128 + n for a kill by the signal n, 127 for a program that does not exist,
    and 126 for a program that cannot run, whose error the wrapper prints first."""
    start_text, *command = arguments
    if current_platform() != "windows" and os.fork() != 0:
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
            creationflags=_CREATE_NO_WINDOW if current_platform() == "windows" else 0,
        ).returncode
    except OSError as error:
        print(f"{command[0]}: {error}", file=sys.stderr, flush=True)
        return _NOT_FOUND_STATUS if isinstance(error, FileNotFoundError) else _CANNOT_RUN_STATUS
    return _SHELL_SIGNAL_BASE - status if status < 0 else status


def detached_exit_status(line: str) -> int | None:
    """The exit status that `line` names when it is the line of `DETACHED_EXIT_LINE`, the last line
    that a command of `start_detached` writes to its output, or None for any other line."""
    found = _DETACHED_EXIT.search(line)
    return None if found is None else int(found[1])


def log_detached_end(arguments: Sequence[str]) -> None:
    """Write the line of a command of `start_detached` that ended to the log of tool runs. The
    `arguments` are the command's `DetachedStart` as JSON and the exit status in the form of a shell.
    On POSIX, a status above `_SHELL_SIGNAL_BASE` is a kill by a signal. Windows has no signals, so
    there every status is an exit."""
    start_text, status = arguments
    start = DetachedStart.model_validate_json(start_text)
    shell_status = int(status)
    killed = shell_status > _SHELL_SIGNAL_BASE and current_platform() != "windows"
    exit_status = _SHELL_SIGNAL_BASE - shell_status if killed else shell_status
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
    as `new_group` says, write its standard output to `log`, and return its exit status. The program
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
    children run at low OS priority, as `at_low_priority` and `new_group` say."""
    windows = current_platform() == "windows"
    launched_command = at_low_priority(command) if low_priority else command
    with log.open("w", encoding="utf-8") as output, contextlib.ExitStack() as files:
        errors = subprocess.STDOUT if error_log is None else files.enter_context(error_log.open("w", encoding="utf-8"))
        try:
            process = subprocess.Popen(
                runnable(launched_command, environment),
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=errors,
                env=_without_claude_token(command[0], environment),
                cwd=folder,
                pass_fds=() if windows else inherited_descriptors,
                **new_group(low_priority=low_priority),
            )
        except OSError as error:
            raise _could_not_start(launched_command, error) from error
        group = join_group(process, command)
        logs = [log] if error_log is None else [log, error_log]
        run = _WatchedRun(
            program=command[0],
            purpose=purpose,
            logs=logs,
            time_limit=time_limit,
            first_output_limit=first_output_limit,
        )
        lock_end = run.started + (math.inf if time_limit is None else time_limit)
        files.callback(close_group, group, wait_until=lock_end if inherited_descriptors else None)
        try:
            exit_status = _waited_exit(process, run)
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
    end_group(group)
    return group.process.wait()


def signal_process_group(group: int, signal_number: signal.Signals) -> None:
    """Send `signal_number` to the process group `group`. A group whose every process has exited
    already is no error. macOS answers EPERM, and not ESRCH, for a group whose every process is a
    zombie that no parent has reaped yet."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(group, signal_number)


def run_allowing_exits(command: Sequence[str], timeout: float, folder: Path, allowed: Collection[int]) -> str:  # noqa: PLR0913
    """Run the command in `folder`, for a program whose exit status in `allowed` is an answer and not
    a failure, and return the program's standard error. A program that cannot start, a timeout and
    any other exit status each raise `YesMergeError` naming the command."""
    completed = _completed(command, timeout, folder=folder)
    if completed.returncode not in allowed:
        raise _failed(command, completed.returncode, completed.stderr or completed.stdout)
    return completed.stderr


#: The most bytes that `answer_line` reads from the program's output at once.
_READ_SIZE = 65536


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
    process of the program's group, as `end_group` says, so that no child holds the output open."""
    deadline = time.monotonic() + timeout
    try:
        process = subprocess.Popen(
            runnable(command),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_without_claude_token(command[0], None),
            **new_group(own_session=True),
        )
    except OSError as error:
        raise _could_not_start(command, error) from error
    group = join_group(process, command)
    try:
        line = _answer_to_requests(process, requests, deadline, is_answer)
    except CommandTimedOutError:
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
    output first, such as a program that exited at its start."""
    assert process.stdin is not None and process.stdout is not None, "the program starts with two pipes"
    try:
        process.stdin.write(requests.encode())
        process.stdin.flush()
    except BrokenPipeError:
        return None
    if current_platform() == "windows":
        return _first_answer(_lines_by_thread(process.stdout, deadline), is_answer)
    return _first_answer(_lines_by_select(process.stdout.fileno(), deadline), is_answer)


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
    end_group(group)
    process.wait()
    close_group(group, wait_until=None)
    process.stdout.close()
    return killed


def _first_answer(lines: Iterable[bytes], is_answer: Callable[[str], bool]) -> str | None:
    """The first line, stripped, of `lines` for which `is_answer` holds, or None when the lines end
    first. A byte that is not UTF-8 reads as the replacement character, so that `is_answer` judges
    the line."""
    texts = (line.decode(errors="replace").strip() for line in lines)
    return next((text for text in texts if is_answer(text)), None)


def _lines_by_select(output: int, deadline: float) -> Iterator[bytes]:
    """The lines of the file descriptor `output` until the output ends. A last line without a line
    end counts as no line. Raise `CommandTimedOutError` when the monotonic clock passes `deadline`
    first."""
    pending = b""
    while True:
        ready, _, _ = select.select([output], [], [], max(deadline - time.monotonic(), 0))
        if not ready:
            raise CommandTimedOutError
        chunk = os.read(output, _READ_SIZE)
        if not chunk:
            return
        *lines, pending = (pending + chunk).split(b"\n")
        yield from lines


def _lines_by_thread(output: IO[bytes], deadline: float) -> Iterator[bytes]:
    """The lines of `_lines_by_select`, read from the pipe `output` by a thread of its own, because
    `select` on Windows takes only sockets. The thread ends at the end of the output."""
    lines: queue.Queue[bytes] = queue.Queue()

    def read() -> None:
        # The close of `output` after the answer ends a read that still runs with `ValueError`.
        with contextlib.suppress(ValueError):
            for line in output:
                lines.put(line)
        lines.put(b"")

    threading.Thread(target=read, daemon=True).start()
    while True:
        try:
            line = lines.get(timeout=max(deadline - time.monotonic(), 0))
        except queue.Empty:
            raise CommandTimedOutError from None
        if not line.endswith(b"\n"):
            return
        yield line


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
    of its group, as `end_group` says. So the caller does not wait for a program that takes long to exit
    after its work, such as `claude -p`. A program that cannot start, or that exits before `is_done`
    holds, raises `YesMergeError` naming the command. A program that is not done within `timeout` seconds
    is killed, gets a line in the log of tool runs, and raises `CommandTimedOutError`."""
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as output:
        given.write(stdin.encode(_TEXT_ENCODING))
        given.seek(0)
        try:
            process = subprocess.Popen(
                runnable(command, environment),
                stdin=given,
                stdout=output,
                stderr=subprocess.STDOUT,
                env=_without_claude_token(command[0], environment),
                cwd=folder,
                **new_group(own_session=True),
            )
        except OSError as error:
            raise _could_not_start(command, error) from error
        group = join_group(process, command)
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
            end_group(group)
            process.wait()
            close_group(group, wait_until=None)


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
        process = subprocess.Popen(
            runnable(command, environment),
            stdin=None if stdin is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding=_TEXT_ENCODING,
            errors=_TEXT_ERRORS,
            env=_without_claude_token(command[0], _without_prompts(command[0], environment)),
            cwd=folder,
            **new_group(own_session=True),
        )
    except OSError as error:
        raise _could_not_start(command, error) from error
    group = join_group(process, command)
    try:
        stdout, stderr = process.communicate(stdin, timeout=timeout)
    except BaseException as error:
        end_group(group)
        # A process in a session of its own, such as an SSH control master, outlives the group and
        # can hold the output open, so the read of what is left stops after a short wait.
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.communicate(timeout=_GROUP_CHECK_SECONDS)
        process.wait()
        if isinstance(error, subprocess.TimeoutExpired):
            raise _timed_out(command, timeout, "finish") from error
        raise
    finally:
        close_group(group, wait_until=None)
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


def shown_command(command: Sequence[str]) -> str:
    """The command as an error names it, on one line: its words joined by a space, with each run of
    whitespace inside a word, such as the lines of a GraphQL query, written as one space."""
    return _WHITESPACE.sub(" ", " ".join(command)).strip()
