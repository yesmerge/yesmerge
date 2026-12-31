"""The readings of the processes and of the memory on Linux, WSL2 and Windows, through `psutil`. On Linux
and WSL2 some readings come from `/proc`, and on Windows `yesmerge.origins.file_holders` reads the
holders of a file. `yesmerge.origins.processes` describes each reading and holds the one caller. No
reading here starts a program, so none uses its `timeout`."""

import os
from collections.abc import Callable, Container, Iterator, Sequence
from datetime import UTC, datetime
from itertools import repeat
from pathlib import Path

import psutil
from pydantic import BaseModel

from yesmerge.models import PhysicalMemory, ProcessRow
from yesmerge.origins import file_holders
from yesmerge.platform import current_platform

#: The folder of the kernel's files of each process on Linux and WSL2, such as `/proc/42/wchan`.
_PROC = Path("/proc")
#: The text of the link `/proc/<pid>/fd/0` of a standard input that is a socket, such as `socket:[48213]`.
_SOCKET_LINK_PREFIX = "socket:"
#: The top frame that `stack_tops` gives a wait in a read of a Unix socket, as `sample` names it,
#: by the name that `/proc/<pid>/wchan` gives the kernel function of the wait on Linux. Which of the
#: two names shows depends on the kernel's version.
_TOP_OF_A_WAIT: dict[str, str] = dict.fromkeys(("unix_stream_data_wait", "unix_stream_read_generic"), "read")


class PsutilProcess(BaseModel):
    """The fields of one process that `psutil.process_iter` read. psutil gives None for a field that
    it may not read, such as the command line of a protected process on Windows, or the fields of a
    zombie process on Linux."""

    pid: int
    ppid: int | None
    create_time: float | None
    cmdline: list[str] | None
    name: str | None


#: The fields of `PsutilProcess`, in the names of `psutil`.
_PROCESS_FIELDS = list(PsutilProcess.model_fields)


def process_table(timeout: float) -> list[ProcessRow]:
    """Every process on the machine that `psutil_row` can read, from `psutil.process_iter`. One
    reading of the machine's TCP sockets marks each process that listens. That reading names only
    the processes of this user on Linux, and every process on Windows."""
    del timeout
    listening = {socket.pid for socket in psutil.net_connections("tcp") if socket.status == psutil.CONN_LISTEN}
    read = (PsutilProcess.model_validate(process.info) for process in psutil.process_iter(_PROCESS_FIELDS))
    return [row for row in map(psutil_row, read, repeat(listening)) if row is not None]


def psutil_row(fields: PsutilProcess, listening: Container[int | None]) -> ProcessRow | None:
    """The row of the process table for the fields that psutil read, marked as listening when
    `listening` holds its pid. The start time is cut to the second, as `ps` prints it. The command
    is the process's name when psutil read no command line, as for a kernel thread. None when psutil
    read no parent, no start time or no name, because a row needs them."""
    if fields.ppid is None or fields.create_time is None or fields.name is None:
        return None
    return ProcessRow(
        pid=fields.pid,
        parent_pid=fields.ppid,
        started_at=datetime.fromtimestamp(int(fields.create_time), UTC),
        command=" ".join(fields.cmdline) if fields.cmdline else fields.name,
        listens=fields.pid in listening,
    )


def working_folders(timeout: float) -> dict[int, Path]:
    del timeout
    return _read_each_own(lambda process: Path(process.cwd()))


def socket_inputs(timeout: float) -> set[int]:
    """The pid of each process of this user whose link `/proc/<pid>/fd/0` names a socket. Windows gives
    no such reading, so the set is empty there."""
    del timeout
    if current_platform() == "windows":
        return set()
    links = _read_each_own(lambda process: str((_PROC / str(process.pid) / "fd" / "0").readlink()))
    return {pid for pid, link in links.items() if link.startswith(_SOCKET_LINK_PREFIX)}


def stack_tops(pids: Sequence[int], timeout: float) -> dict[int, str]:
    """The top frames from `/proc/<pid>/wchan`, the kernel function in which the process waits: `read`
    for a wait in a read of a socket, and the function's name for any other wait, such as
    `hrtimer_nanosleep`. The file gives `0` for a process that waits in no kernel function. Windows
    gives no such reading, so the map is empty there."""
    del timeout
    if current_platform() == "windows":
        return {}
    tops: dict[int, str] = {}
    for pid in pids:
        try:
            wait = (_PROC / str(pid) / "wchan").read_text(encoding="utf-8").strip()
        except FileNotFoundError, ProcessLookupError:
            continue
        tops[pid] = _TOP_OF_A_WAIT.get(wait, wait)
    return tops


def holders(file: Path, timeout: float) -> set[int]:
    """The holders among the processes of this user. On Windows the file system's list of the file's
    holders gives the pids. On Linux and WSL2, `_held_by` tests each process."""
    del timeout
    if current_platform() == "windows":
        user = psutil.Process().username()
        return {pid for pid in file_holders.pids_using(file) if _user_of(pid) == user}
    return {pid for pid, holds in _read_each_own(_held_by(file)).items() if holds}


def footprints(timeout: float) -> dict[int, int]:
    """The unique set size of each process of this user, the memory that the process alone holds."""
    del timeout
    return _read_each_own(lambda process: process.memory_full_info().uss)


def physical_memory(timeout: float) -> PhysicalMemory:
    """The physical memory, and the memory that `psutil` counts as available as the free memory."""
    del timeout
    memory = psutil.virtual_memory()
    return PhysicalMemory(free_bytes=memory.available, total_bytes=memory.total)


def memory_pressure(timeout: float) -> None:
    """None, because Linux and Windows have no level that matches the one of macOS."""
    del timeout


def _own_processes() -> Iterator[psutil.Process]:
    """Each process of this user. The readers read only these, as `lsof` does on macOS, so that a
    caller never ends a process of another user, such as one that an elevated reading on Windows
    could see."""
    user = psutil.Process().username()
    return (process for process in psutil.process_iter(["username"]) if process.info["username"] == user)


def _user_of(pid: int) -> str | None:
    """The user of the process `pid`, or None when the process has exited or this user may not read
    it, such as a service of the system."""
    try:
        return psutil.Process(pid).username()
    except psutil.NoSuchProcess, psutil.AccessDenied:
        return None


def _read_each_own[Reading](read: Callable[[psutil.Process], Reading]) -> dict[int, Reading]:
    """`read` of each process of this user, by pid. The readings leave out a process that exits
    during its reading, and one whose file under `/proc` is missing, such as a standard input that
    is closed. They also leave out a process that this user may not read, such as a `sudo` that this
    user started."""
    readings: dict[int, Reading] = {}
    for process in _own_processes():
        try:
            readings[process.pid] = read(process)
        except psutil.NoSuchProcess, psutil.AccessDenied, FileNotFoundError, PermissionError:
            continue
    return readings


def _held_by(file: Path) -> Callable[[psutil.Process], bool]:
    """Whether a process holds `file` open or runs it as its program, from the paths that `psutil`
    reads. The paths compare in the case of the platform."""
    target = os.path.normcase(file.resolve())

    def holds(process: psutil.Process) -> bool:
        paths = [process.exe(), *(opened.path for opened in process.open_files())]
        return any(os.path.normcase(path) == target for path in paths if path)

    return holds
