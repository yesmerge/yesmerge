"""The child processes of macOS, Linux and WSL2, through process groups, sessions and signals.
`yesmerge.origins.child_processes` describes each function and holds the one caller."""

import contextlib
import os
import select
import signal
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, NoReturn

from yesmerge.origins.child_processes import SHELL_SIGNAL_BASE, GroupSettings, StartOptions

#: How much `nice` lowers the priority of a run at low priority. `taskpolicy -b` of macOS would keep
#: the run on the efficiency cores and throttle its disk, so a test suite would run several times
#: slower.
LOW_PRIORITY_NICENESS = 10
#: The most bytes that `output_lines` reads from the program's output at once.
_READ_SIZE = 65536


@dataclass(frozen=True)
class PosixGroup[Output: (str, bytes)]:
    """The process group that `process` leads."""

    process: subprocess.Popen[Output]

    def end(self, grace_seconds: float = 0.0) -> None:
        """A `grace_seconds` above 0 sends SIGTERM first and waits the grace for the group's child.
        SIGKILL follows, also when the child exited within the grace, because a process that ignores
        SIGTERM outlives the child."""
        if grace_seconds > 0:
            _signal_group(self.process.pid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.process.communicate(timeout=grace_seconds)
        _signal_group(self.process.pid, signal.SIGKILL)

    def close(self, *, wait_until: float | None = None) -> None:
        """Do nothing: the system holds nothing for the group, and a lock that the run inherits lasts as
        long as its last process."""


def _signal_group(group: int, signal_number: signal.Signals) -> None:
    """Send `signal_number` to the process group `group`. A group whose every process has exited
    already is no error. macOS answers EPERM, and not ESRCH, for a group whose every process is a
    zombie that no parent has reaped yet."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(group, signal_number)


def runnable(command: Sequence[str], environment: Mapping[str, str] | None) -> list[str] | str:
    del environment
    return list(command)


def at_low_priority(command: Sequence[str]) -> list[str]:
    """`command` under `nice`, so that the program and each of its children run at the niceness
    `LOW_PRIORITY_NICENESS` above this process's. A machine without `nice` cannot start the command,
    and the launcher's error names `nice`."""
    return ["nice", "-n", str(LOW_PRIORITY_NICENESS), *command]


def group_options(settings: GroupSettings) -> StartOptions:
    options: StartOptions = {"start_new_session": True} if settings.own_session else {"process_group": 0}
    if settings.inherited_descriptors:
        options["pass_fds"] = settings.inherited_descriptors
    return options


def joined_group[Output: (str, bytes)](
    process: subprocess.Popen[Output], command: Sequence[str], settings: GroupSettings
) -> PosixGroup[Output]:
    """The group that `process` leads since its start."""
    del command, settings
    return PosixGroup(process)


def replace_this_process(program: str, arguments: Sequence[str]) -> NoReturn:
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(program, list(arguments))


def detached_options() -> StartOptions:
    return {"start_new_session": True}


def start_wrapper(wrapper: Sequence[str], folder: Path, output: IO[str]) -> int:
    return subprocess.run(
        wrapper,
        stdin=subprocess.DEVNULL,
        stdout=output,
        stderr=subprocess.STDOUT,
        cwd=folder,
        check=False,
        **detached_options(),
    ).returncode


def forked_and_is_the_parent() -> bool:
    return os.fork() != 0


def without_window() -> StartOptions:
    return {}


def is_signal_status(shell_status: int) -> bool:
    return shell_status > SHELL_SIGNAL_BASE


def output_lines(output: IO[bytes], deadline: float) -> Iterator[bytes]:
    pending = b""
    while True:
        ready, _, _ = select.select([output], [], [], max(deadline - time.monotonic(), 0))
        if not ready:
            raise TimeoutError
        chunk = os.read(output.fileno(), _READ_SIZE)
        if not chunk:
            return
        *lines, pending = (pending + chunk).split(b"\n")
        yield from lines
