"""The mechanisms by which this platform starts, groups, detaches and ends a child process. The module
`posix_children` holds them for macOS, Linux and WSL2, and `windows_children` for Windows. Only this
module chooses between the two, so that a caller, such as `yesmerge.origins.command`, never asks for
the platform."""

import re
import subprocess
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, NoReturn, Protocol, TypedDict

from yesmerge.platform import current_platform

_WHITESPACE = re.compile(r"\s+")
#: The exit status of a run that this process ends on Windows, where a kill gives no negative status.
#: A POSIX shell reports a run that SIGKILL ended by the same number, 128 + 9.
KILLED_EXIT_STATUS = 137
#: The exit status above which a shell reports a command that a signal killed: the base plus the
#: signal's number.
SHELL_SIGNAL_BASE = 128


class StartOptions(TypedDict, total=False):
    """The start options of `subprocess.Popen` that depend on the platform."""

    process_group: int
    start_new_session: bool
    pass_fds: Sequence[int]
    creationflags: int


@dataclass(frozen=True, kw_only=True)
class GroupSettings:
    """What a caller of `start_group` asks of the group. On POSIX, the child leads a process group, or
    a session with `own_session`, and inherits `inherited_descriptors`. Windows has no such session
    and passes no descriptor. With `low_priority`, the group runs at low OS priority, when the command
    also comes from `at_low_priority`. With `allow_breakaway`, a child of the group that asks to break
    away on Windows, such as a detached run, leaves the group."""

    own_session: bool = False
    low_priority: bool = False
    allow_breakaway: bool = True
    inherited_descriptors: Sequence[int] = ()


class ChildGroup[Output: (str, bytes)](Protocol):
    """A child that runs in a group of its own with every process that it starts."""

    @property
    def process(self) -> subprocess.Popen[Output]: ...

    def end(self, grace_seconds: float = 0.0) -> None:
        """End every process of the group. A `grace_seconds` above 0 first gives the processes that time
        to exit, on a platform that can ask a process to exit."""
        ...

    def close(self, *, wait_until: float | None = None) -> None:
        """Give back what the platform holds for the group. A caller that holds a lock for the run gives
        `wait_until`, a time of the monotonic clock. The lock then lasts until the last process of the
        group ends or the clock passes `wait_until`, also where a child inherits no lock."""
        ...


class ChildProcesses(Protocol):
    """What each platform's module gives, such as the module `yesmerge.origins.posix_children`."""

    def runnable(self, command: Sequence[str], environment: Mapping[str, str] | None) -> list[str] | str: ...

    def at_low_priority(self, command: Sequence[str]) -> list[str]: ...

    def group_options(self, settings: GroupSettings) -> StartOptions: ...

    def joined_group[Output: (str, bytes)](
        self, process: subprocess.Popen[Output], command: Sequence[str], settings: GroupSettings
    ) -> ChildGroup[Output]: ...

    def replace_this_process(self, program: str, arguments: Sequence[str]) -> NoReturn: ...

    def detached_options(self) -> StartOptions: ...

    def start_wrapper(self, wrapper: Sequence[str], folder: Path, output: IO[str]) -> int: ...

    def forked_and_is_the_parent(self) -> bool: ...

    def without_window(self) -> StartOptions: ...

    def is_signal_status(self, shell_status: int) -> bool: ...

    def output_lines(self, output: IO[bytes], deadline: float) -> Iterator[bytes]: ...


def _mechanisms() -> ChildProcesses:
    """The module of this platform. The guard imports this module at each call of a tool, so the import
    of the platform's module waits until a program starts. On POSIX nothing loads `ctypes`."""
    if current_platform() == "windows":
        from yesmerge.origins import windows_children  # noqa: PLC0415 -- see the docstring

        return windows_children
    from yesmerge.origins import posix_children  # noqa: PLC0415 -- see the docstring

    return posix_children


def start_group[Output: (str, bytes)](
    start: Callable[[StartOptions], subprocess.Popen[Output]], command: Sequence[str], settings: GroupSettings
) -> ChildGroup[Output]:
    """The group of the child that `start` starts with the options that it gets. `start` must hand every
    option to `subprocess.Popen`. On Windows the child starts suspended, and this call resumes it once it
    stands in its group. The caller ends with `close` of the group. An `OSError` of `start` passes
    through. A child that cannot join its group is killed, and raises `YesMergeError` naming the
    `command`."""
    mechanisms = _mechanisms()
    return mechanisms.joined_group(start(mechanisms.group_options(settings)), command, settings)


def runnable(command: Sequence[str], environment: Mapping[str, str] | None = None) -> list[str] | str:
    """`command` as this platform starts it: `command` itself on POSIX, and on Windows the command that
    `yesmerge.origins.windows_programs` finds by the PATH of `environment`, or of this process."""
    return _mechanisms().runnable(command, environment)


def at_low_priority(command: Sequence[str]) -> list[str]:
    """`command` in the form that runs at low OS priority in a group with `low_priority`."""
    return _mechanisms().at_low_priority(command)


def replace_this_process(program: str, arguments: Sequence[str]) -> NoReturn:
    """Run `program` with `arguments`, whose first is the program's name, in place of this process.
    On POSIX the new program keeps this process's id. On Windows, where a replaced process gets a new
    id, this process runs the program as a child, waits for it, and exits with its exit status."""
    _mechanisms().replace_this_process(program, arguments)


def detached_options() -> StartOptions:
    """The start options of a process that outlives this process."""
    return _mechanisms().detached_options()


def start_wrapper(wrapper: Sequence[str], folder: Path, output: IO[str]) -> int:
    """Start the wrapper of `command.start_detached` in `folder`, outside the group of this process,
    with its output in `output`. Return the exit status of its first process on POSIX. On Windows,
    return 0 at once, because the call does not wait for the wrapper."""
    return _mechanisms().start_wrapper(wrapper, folder, output)


def forked_and_is_the_parent() -> bool:
    """Fork this process on POSIX, and return True in the parent and False in the child. The parent, the
    first process of a detached wrapper, must then exit at once, and the wrapper goes on in the child,
    outside the starter's process tree. On Windows nothing forks, and the call returns False."""
    return _mechanisms().forked_and_is_the_parent()


def without_window() -> StartOptions:
    """The start options of a child of a wrapper that has no console."""
    return _mechanisms().without_window()


def is_signal_status(shell_status: int) -> bool:
    """Whether `shell_status`, an exit status in the form of a shell, stands for a kill by a signal."""
    return _mechanisms().is_signal_status(shell_status)


def output_lines(output: IO[bytes], deadline: float) -> Iterator[bytes]:
    """The lines of the pipe `output` until the output ends. A last line without a line end counts as no
    line. Raise `TimeoutError` when the monotonic clock passes `deadline` first."""
    return _mechanisms().output_lines(output, deadline)


def shown_command(command: Sequence[str]) -> str:
    """The command as an error names it, on one line: its words joined by a space, with each run of
    whitespace inside a word, such as the lines of a GraphQL query, written as one space."""
    return _WHITESPACE.sub(" ", " ".join(command)).strip()
