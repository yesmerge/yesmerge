"""The child processes of Windows, through Job objects and start flags.
`yesmerge.origins.child_processes` describes each function and holds the one caller."""

import contextlib
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, NoReturn

from yesmerge.models import YesMergeError
from yesmerge.origins import job_objects, windows_programs
from yesmerge.origins.child_processes import KILLED_EXIT_STATUS, GroupSettings, StartOptions, shown_command

#: The start options of a process, by their names in the Windows API.
_CREATE_SUSPENDED = 0x00000004
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_CREATE_NO_WINDOW = 0x08000000
#: The start options of a process that outlives this process: no console, a process group of its own,
#: and no place in the Job object of this process.
_DETACHED_FLAGS = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP | _CREATE_BREAKAWAY_FROM_JOB
#: The Windows error of a start that an outer Job object refuses, because it forbids a breakaway.
_ACCESS_DENIED = 5
#: How often `close` looks whether a Job object still holds a process.
_GROUP_CHECK_SECONDS = 0.5


@dataclass(frozen=True)
class JobGroup[Output: (str, bytes)]:
    """The Job object of the handle `job`, which holds `process` and every process that it starts."""

    process: subprocess.Popen[Output]
    job: int

    def end(self, grace_seconds: float = 0.0) -> None:
        """End every process of the Job object with `KILLED_EXIT_STATUS`, and give no grace, because
        Windows has no signal that asks for an exit. A process can still run for some milliseconds after
        the call. The Job object no longer counts such a process, so `close` does not wait for it."""
        del grace_seconds
        job_objects.end_job(self.job, KILLED_EXIT_STATUS)

    def close(self, *, wait_until: float | None = None) -> None:
        """Close the Job object, which ends each process that it still holds. With `wait_until`, first
        wait until the Job object holds no process or the monotonic clock passes `wait_until`. So a lock
        that the caller holds for the run lasts as long as every process of the run."""
        while wait_until is not None and time.monotonic() < wait_until and job_objects.active_processes(self.job) > 0:
            time.sleep(_GROUP_CHECK_SECONDS)
        job_objects.close_job(self.job)


def runnable(command: Sequence[str], environment: Mapping[str, str] | None) -> list[str] | str:
    return windows_programs.runnable(command, environment)


def at_low_priority(command: Sequence[str]) -> list[str]:
    """`command` itself, because `group_options` sets the priority."""
    return list(command)


def group_options(settings: GroupSettings) -> StartOptions:
    """Start the child suspended and without a console window, so that `joined_group` puts it in a Job
    object of its own before it starts a child itself. At low priority, the child starts at the
    below-normal priority class, which each of its children inherits."""
    priority = _BELOW_NORMAL_PRIORITY_CLASS if settings.low_priority else 0
    return {"creationflags": _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW | _CREATE_SUSPENDED | priority}


def joined_group[Output: (str, bytes)](
    process: subprocess.Popen[Output], command: Sequence[str], settings: GroupSettings
) -> JobGroup[Output]:
    """Put the suspended `process` in a new Job object and resume it. When that fails, end `process` and
    raise `YesMergeError` naming the `command` and the Windows error."""
    try:
        job = job_objects.job_of_suspended(process.pid, allow_breakaway=settings.allow_breakaway)
    except OSError as error:
        process.kill()
        process.wait()
        raise YesMergeError(f"`{shown_command(command)}` could not join a Job object: {error}") from error
    return JobGroup(process, job)


def replace_this_process(program: str, arguments: Sequence[str]) -> NoReturn:
    sys.stdout.flush()
    sys.stderr.flush()
    sys.exit(subprocess.run(arguments, executable=program, check=False).returncode)


def detached_options() -> StartOptions:
    return {"creationflags": _DETACHED_FLAGS}


def start_wrapper(wrapper: Sequence[str], folder: Path, output: IO[str]) -> int:
    """An outer Job object that forbids a breakaway refuses the start with `_DETACHED_FLAGS`, so the
    wrapper then starts inside the outer Job object, and lives only as long as the Job object."""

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
    return 0


def forked_and_is_the_parent() -> bool:
    return False


def without_window() -> StartOptions:
    return {"creationflags": _CREATE_NO_WINDOW}


def is_signal_status(shell_status: int) -> bool:
    """False for every status, because Windows has no signals."""
    del shell_status
    return False


def output_lines(output: IO[bytes], deadline: float) -> Iterator[bytes]:
    """Read the pipe `output` by a thread of its own, because `select` on Windows takes only sockets. The
    thread ends at the end of the output."""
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
            raise TimeoutError from None
        if not line.endswith(b"\n"):
            return
        yield line
