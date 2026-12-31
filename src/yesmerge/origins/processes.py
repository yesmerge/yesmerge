"""The operating-system origin: the process table, the working folders, the holders of a file, the
processes whose standard input is a socket, the top frame of a process's stack, the footprint of a
process tree, the end of a process, and the memory readings. The module `macos_processes` holds the
readings of macOS, and `psutil_processes` those of Linux, WSL2 and Windows. Only this module chooses
between the two. What follows from a reading, such as the process tree, stands here once."""

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Protocol

import psutil

from yesmerge.models import MemoryPressure, PhysicalMemory, ProcessRow, YesMergeError
from yesmerge.origins import macos_processes, psutil_processes
from yesmerge.platform import current_platform


class ProcessReadings(Protocol):
    """What each module of readings gives, such as the module `yesmerge.origins.macos_processes`."""

    def process_table(self, timeout: float) -> list[ProcessRow]: ...

    def working_folders(self, timeout: float) -> dict[int, Path]: ...

    def socket_inputs(self, timeout: float) -> set[int]: ...

    def stack_tops(self, pids: Sequence[int], timeout: float) -> dict[int, str]: ...

    def holders(self, file: Path, timeout: float) -> set[int]: ...

    def footprints(self, timeout: float) -> dict[int, int]: ...

    def physical_memory(self, timeout: float) -> PhysicalMemory: ...

    def memory_pressure(self, timeout: float) -> MemoryPressure | None: ...


def _readings() -> ProcessReadings:
    """The module of readings of this platform."""
    return macos_processes if current_platform() == "macos" else psutil_processes


def process_table(timeout: float) -> list[ProcessRow]:
    """Every process on the machine that this platform lets this user read. A row says whether its
    process listens on a TCP port."""
    return _readings().process_table(timeout)


def working_folders(timeout: float) -> dict[int, Path]:
    """The working folder of every process of this user, by pid."""
    return _readings().working_folders(timeout)


def socket_inputs(timeout: float) -> set[int]:
    """The pid of each process of this user whose standard input is a socket. Windows gives no such
    reading, so the set is empty there, and the stop hook finds no process that waits on its input."""
    return _readings().socket_inputs(timeout)


def stack_tops(pids: Sequence[int], timeout: float) -> dict[int, str]:
    """The top frame of the main thread of each process of `pids`, by pid, such as `read` for a
    process that waits in a read of a socket. A process that exited before its reading has no entry.
    Windows gives no such reading, so the map is empty there."""
    return _readings().stack_tops(pids, timeout)


def holders(file: Path, timeout: float) -> set[int]:
    """The pid of each process that holds the file open or runs it as its program. On macOS the reading
    covers every process that this user may read, and elsewhere the processes of this user. A file that
    does not exist has none."""
    return _readings().holders(file, timeout)


def lineage(pid: int, processes: Iterable[ProcessRow]) -> set[int]:
    """The process `pid` and every process above it. While processes exit, `ps` can list a parent
    that is its own descendant, so each pid counts once."""
    parents = {row.pid: row.parent_pid for row in processes}
    found: set[int] = set()
    while pid not in found:
        found.add(pid)
        if pid not in parents:
            break
        pid = parents[pid]
    return found


def end(pids: Collection[int], grace_seconds: float) -> None:
    """Ask each process to exit, by SIGTERM on macOS and Linux, then kill each that still runs after
    `grace_seconds`. A process that exits on its own before its signal counts as ended. Windows has no
    such request, so the first call ends the process there at once."""
    started = [found for pid in pids if (found := _signalled(pid, psutil.Process.terminate)) is not None]
    _gone, alive = psutil.wait_procs(started, timeout=grace_seconds)
    for process in alive:
        _signalled(process.pid, psutil.Process.kill)


def _signalled(pid: int, send: Callable[[psutil.Process], None]) -> psutil.Process | None:
    """The process `pid` after `send`, or None when it has exited. A process that this user may not
    end, such as one of another user, raises."""
    try:
        process = psutil.Process(pid)
        send(process)
    except psutil.NoSuchProcess:
        return None
    except psutil.AccessDenied as error:
        raise YesMergeError(f"could not end the process {pid}: permission denied") from error
    return process


def runs(pid: int) -> bool:
    """Whether a process with the pid `pid` runs, also one of another user. `psutil.pid_exists`
    sends signal 0 on macOS and Linux, and asks Windows by other means, because `os.kill` with
    signal 0 sends Ctrl+C there."""
    return psutil.pid_exists(pid)


def start_time(pid: int, timeout: float) -> datetime | None:
    """When the process `pid` started, or None when no process has that pid."""
    return next((row.started_at for row in process_table(timeout) if row.pid == pid), None)


def is_alive(pid: int, started_at: datetime, timeout: float) -> bool:
    """Whether the process that `start_time` read as started at `started_at` still runs. The start
    time tells it apart from a later process that reuses its pid."""
    if started_at.tzinfo is None:
        raise ValueError(f"{started_at} carries no time zone, so it never equals a start time `ps` gave")
    return start_time(pid, timeout) == started_at


def footprints(timeout: float) -> dict[int, int]:
    """The memory in bytes that a process holds, by pid: the physical footprint of every process on the
    machine on macOS, and the unique set size of each process of this user elsewhere."""
    return _readings().footprints(timeout)


def tree_footprint_bytes(root: int, processes: Sequence[ProcessRow], footprint_of: Mapping[int, int]) -> int:
    """The physical footprint of the process `root` and of every process under it. A worker is a tree
    of processes: its session, the shells it runs and the reviewers its review round starts. A
    process that `footprint_of` lacks exited between the `ps` call and the `top` call, and counts 0."""
    return sum(footprint_of.get(pid, 0) for pid in tree(root, processes))


def tree(root: int, processes: Iterable[ProcessRow]) -> set[int]:
    """The process `root` and every process under it, when `processes` lists `root`. While processes
    exit, `ps` can list a parent that is its own descendant, so each pid counts once."""
    children: defaultdict[int, list[int]] = defaultdict(list)
    listed: set[int] = set()
    for row in processes:
        children[row.parent_pid].append(row.pid)
        listed.add(row.pid)
    unvisited = [root] if root in listed else []
    found: set[int] = set()
    while unvisited:
        pid = unvisited.pop()
        if pid not in found:
            found.add(pid)
            unvisited.extend(children[pid])
    return found


def physical_memory(timeout: float) -> PhysicalMemory:
    """The physical memory, and the memory that the kernel counts as free."""
    return _readings().physical_memory(timeout)


def memory_pressure(timeout: float) -> MemoryPressure | None:
    """The kernel's memory pressure level. It sees memory that no process of the tool holds. None off
    macOS, because Linux and Windows have no level that matches the one of macOS."""
    return _readings().memory_pressure(timeout)
