"""The operating-system origin: the process table, the working folders, the holders of a file, the
processes whose standard input is a socket, the top frame of a process's stack, the footprint of a
process tree, the end of a process, and the memory readings. On macOS the readers call `ps`, `lsof`,
`sample`, `top` and `sysctl`. On Linux, WSL2 and Windows they read through `psutil`, and on Linux and
WSL2 also from `/proc`. On Windows, `yesmerge.origins.file_holders` reads the holders of a file."""

import os
import re
import signal
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable, Collection, Container, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from itertools import repeat, takewhile
from pathlib import Path

import psutil
from pydantic import BaseModel

from yesmerge.models import MemoryPressure, PhysicalMemory, ProcessRow, YesMergeError
from yesmerge.origins import file_holders
from yesmerge.origins.command import answer_or_none, run, unreadable
from yesmerge.platform import current_platform

_PS = ("ps", "-A", "-ww", "-o", "pid=,ppid=,lstart=,command=")
#: `lstart` in the C locale, such as `Thu Sep 24 22:32:37 2026`, in local time. Another locale
#: changes the words and their order, so `ps` runs with `LC_ALL=C`.
_START_FORMAT = "%a %b %d %H:%M:%S %Y"
#: The pid, the parent pid and the five words of `lstart`.
_FIELDS_BEFORE_COMMAND = 7
#: One line per listening process, `p<pid>`, each followed by `f<descriptor>` lines. `lsof` exits 1
#: when no process listens.
_LISTENING = ("lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fp")
_PID_FIELD = "p"
_DESCRIPTOR_FIELD = "f"
#: One `p<pid>` line per process of this user, each followed by `fcwd` and `n<working folder>`.
_WORKING_FOLDERS = ("lsof", "-nP", "-d", "cwd", "-Fn")
_NAME_FIELD = "n"
#: One `p<pid>` line per process of this user, each followed by `f0` and `t<type of the file>` of its
#: standard input. A process whose standard input is closed gets only its `p<pid>` line.
_STANDARD_INPUTS = ("lsof", "-nP", "-d", "0", "-Ft")
_STANDARD_INPUT_RECORD = r"p(?P<pid>\d+)\n(?:f0\nt(?P<type>.*)\n)?"
_STANDARD_INPUT_RECORDS = re.compile(f"(?:{_STANDARD_INPUT_RECORD})*")
#: The types that `lsof` gives a socket.
_SOCKET_TYPES = frozenset({"unix", "IPv4", "IPv6", "sock"})
#: `sample` with a duration of 0 records the stack of each thread of a process once and writes the
#: call graph to the file after `-file`. The run took 0.1 to 0.5 seconds on a loaded machine, and a
#: run of one second took 1.1 seconds, and once more than 2 seconds. `-mayDie` reads the symbols at the start, so that a
#: process that exits during the run still gets its call graph.
_SAMPLE = ("sample", "{pid}", "0", "-mayDie", "-file", "{file}")
#: `sample` exits 255 when no process has the pid. It exits 0 and writes no file in some runs on a
#: process that ends during the run, with `Failed to create CSSymbolicatorRef` on its error output.
_SAMPLE_NO_PROCESS = 255
#: The call graph of a `sample` file starts after this line, with one line per thread, the main
#: thread first, such as `876 Thread_69398744   DispatchQueue_1: com.apple.main-thread  (serial)`.
#: Each frame of the thread follows on its own line, one level deeper per call, such as
#: `+ 876 read  (in libsystem_kernel.dylib) + 8  [0x1846b891c]`. The number counts the samples. The
#: characters `+!:|` draw the tree when the process has two or more threads. A blank line ends the
#: call graph. The blank line follows this line at once when the process exited during the run.
_CALL_GRAPH = "\nCall graph:\n"
_THREAD_LINE = re.compile(r"\s*\d+ Thread_.*")
_FRAME_LINE = re.compile(r"[\s+!:|]*\d+ (?P<symbol>\S+).*")
#: One pid per line of each process that holds the file named after `--`. `lsof` exits 1 when no
#: process does, and on an error such as a file that does not exist.
_HOLDERS = ("lsof", "-t", "--")
#: How often `end` checks whether the processes it signalled have exited.
_EXIT_POLL_SECONDS = 0.1
#: Not `vm_stat`: its free pages leave out the memory macOS reclaims under pressure. The kernel's
#: `kern.memorystatus_level` is the free percentage that `memory_pressure` and Activity Monitor
#: show.
_FREE_MEMORY = ("sysctl", "-n", "kern.memorystatus_level", "hw.memsize")
_PRESSURE = ("sysctl", "-n", "kern.memorystatus_vm_pressure_level")
#: Not the resident memory of `ps`: it leaves out the pages macOS compressed. The `mem` column of
#: `top` is the physical footprint that `footprint` and Activity Monitor show. `ps` has no such column.
_FOOTPRINT = ("top", "-l", "1", "-stats", "pid,mem")
_FOOTPRINT_HEADER = re.compile(r"PID\s+MEM")
#: A process row of `top`, such as `98474  276M`. A unit is a power of 1024. A sign marks a change
#: since the last sample.
_FOOTPRINT_ROW = re.compile(r"(?P<pid>\d+)\s+(?P<amount>\d+)(?P<unit>[BKMG])[+-]?")
_UNIT_BYTES = {"B": 1, "K": 1024, "M": 1024**2, "G": 1024**3}
#: The folder of the kernel's files of each process on Linux and WSL2, such as `/proc/42/wchan`.
_PROC = Path("/proc")
#: The text of the link `/proc/<pid>/fd/0` of a standard input that is a socket, such as `socket:[48213]`.
_SOCKET_LINK_PREFIX = "socket:"
#: The top frame that `stack_tops` gives a wait in a read of a Unix socket, as `sample` names it,
#: by the name that `/proc/<pid>/wchan` gives the kernel function of the wait on Linux. Which of the
#: two names shows depends on the kernel's version.
_TOP_OF_A_WAIT: dict[str, str] = dict.fromkeys(("unix_stream_data_wait", "unix_stream_read_generic"), "read")


def process_table(timeout: float) -> list[ProcessRow]:
    """Every process on the machine. On macOS the rows come from one `ps` call, so every row
    describes the same moment, and one `lsof` call right after it marks the processes that listen on
    a TCP port. Elsewhere `_psutil_process_table` reads the rows."""
    if current_platform() != "macos":
        return _psutil_process_table()
    rows = parse_process_table(run(_PS, timeout, environment={**os.environ, "LC_ALL": "C"}))
    listening = parse_listening_pids(answer_or_none(_LISTENING, timeout) or "")
    return [row.model_copy(update={"listens": True}) if row.pid in listening else row for row in rows]


def working_folders(timeout: float) -> dict[int, Path]:
    """The working folder of every process of this user, by pid."""
    if current_platform() != "macos":
        return _read_each_own(lambda process: Path(process.cwd()))
    return parse_working_folders(run(_WORKING_FOLDERS, timeout))


def socket_inputs(timeout: float) -> set[int]:
    """The pid of each process of this user whose standard input is a socket. Windows gives no such
    reading, so the set is empty there, and the stop hook finds no process that waits on its input."""
    match current_platform():
        case "macos":
            return parse_socket_inputs(run(_STANDARD_INPUTS, timeout))
        case "linux" | "wsl":
            return _proc_socket_inputs()
        case "windows":
            return set()


def stack_tops(pids: Sequence[int], timeout: float) -> dict[int, str]:
    """The top frame of the main thread of each process of `pids`, by pid, such as `read` for a
    process that waits in a read of a socket. A process that exited before its reading has no entry.
    On macOS, one `sample` run of one sample per process gives the frame, and the runs run at the
    same time. A process whose main thread shows no frame has no entry there. On Linux and WSL2,
    `_proc_stack_tops` gives the frame. Windows gives no such reading, so the map is empty there."""
    match current_platform():
        case "macos":
            return _sample_stack_tops(pids, timeout)
        case "linux" | "wsl":
            return _proc_stack_tops(pids)
        case "windows":
            return {}


def _sample_stack_tops(pids: Sequence[int], timeout: float) -> dict[int, str]:
    """The top frames of `stack_tops` on macOS, from the `sample` runs."""
    with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=max(len(pids), 1)) as pool:
        runs = {pid: pool.submit(_stack_top, pid, Path(folder) / f"{pid}.txt", timeout) for pid in pids}
        tops = {pid: run.result() for pid, run in runs.items()}
    return {pid: top for pid, top in tops.items() if top is not None}


def _stack_top(pid: int, file: Path, timeout: float) -> str | None:
    """The top frame of the main thread of the process `pid`, as `parse_stack_top` gives it. None
    also when no process has the pid, and when the process ended during the run and `sample` wrote
    no file. A missing file of a process that still runs raises."""
    command = [part.format(pid=pid, file=file) for part in _SAMPLE]
    if answer_or_none(command, timeout, none_on=(_SAMPLE_NO_PROCESS,)) is None:
        return None
    if not file.exists():
        if _ended(pid):
            return None
        raise YesMergeError(f"`sample` wrote no file for the process {pid}, which still runs")
    return parse_stack_top(file.read_text(encoding="utf-8"))


def _ended(pid: int) -> bool:
    """Whether the process `pid` has ended, also as a zombie that its parent has not reaped yet."""
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def holders(file: Path, timeout: float) -> set[int]:
    """The pid of each process that holds the file open or runs it as its program. On macOS `lsof`
    reads every process that this user may read. On Windows the file system's list of the file's
    holders gives the pids, and the reading keeps the processes of this user. On Linux and WSL2 the
    reading covers the processes of this user, as `_held_by` says."""
    match current_platform():
        case "macos":
            return parse_holders(answer_or_none((*_HOLDERS, str(file)), timeout) or "")
        case "windows":
            user = psutil.Process().username()
            return {pid for pid in file_holders.pids_using(file) if _user_of(pid) == user}
        case "linux" | "wsl":
            return {pid for pid, holds in _read_each_own(_held_by(file)).items() if holds}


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
    """Send each process SIGTERM, then SIGKILL to each that still runs after `grace_seconds`. A
    process that exits on its own before its signal counts as ended. Off macOS, `_psutil_end` ends
    the processes."""
    if current_platform() != "macos":
        _psutil_end(pids, grace_seconds)
        return
    for pid in pids:
        _signal(pid, signal.SIGTERM)
    deadline = time.monotonic() + grace_seconds
    running = [pid for pid in pids if runs(pid)]
    while running and time.monotonic() < deadline:
        time.sleep(_EXIT_POLL_SECONDS)
        running = [pid for pid in running if runs(pid)]
    for pid in running:
        _signal(pid, signal.SIGKILL)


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
    """The physical footprint in bytes of every process on the machine, by pid, from one `top` call
    on macOS. Elsewhere the footprint of each process of this user is its unique set size, the
    memory that the process alone holds."""
    if current_platform() != "macos":
        return _read_each_own(lambda process: process.memory_full_info().uss)
    return parse_footprints(run(_FOOTPRINT, timeout, environment={**os.environ, "LC_ALL": "C"}))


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
    """The physical memory, and the memory the kernel counts as free: on macOS its free percentage of
    it, and elsewhere the memory that `psutil` counts as available."""
    if current_platform() != "macos":
        memory = psutil.virtual_memory()
        return PhysicalMemory(free_bytes=memory.available, total_bytes=memory.total)
    return parse_physical_memory(run(_FREE_MEMORY, timeout))


def memory_pressure(timeout: float) -> MemoryPressure | None:
    """The kernel's memory pressure level. It sees memory that no process of the tool holds. None off
    macOS, because Linux and Windows have no level that matches the one of macOS."""
    if current_platform() != "macos":
        return None
    return parse_memory_pressure(run(_PRESSURE, timeout))


def parse_process_table(output: str) -> list[ProcessRow]:
    return [_process_row(line) for line in output.splitlines()]


def parse_footprints(output: str) -> dict[int, int]:
    """The physical footprint in bytes of each process by pid, from the rows after the `PID MEM`
    header of `top`. Output without that header, or a row that is not a pid and an amount, raises."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    header = next((index for index, line in enumerate(lines) if _FOOTPRINT_HEADER.fullmatch(line)), None)
    if header is None:
        raise unreadable(_FOOTPRINT, output)
    footprint_of: dict[int, int] = {}
    for line in lines[header + 1 :]:
        match = _FOOTPRINT_ROW.fullmatch(line)
        if match is None:
            raise unreadable(_FOOTPRINT, line)
        footprint_of[int(match["pid"])] = int(match["amount"]) * _UNIT_BYTES[match["unit"]]
    return footprint_of


def parse_listening_pids(output: str) -> set[int]:
    pids: set[int] = set()
    for line in output.splitlines():
        field, value = line[:1], line[1:]
        if field == _PID_FIELD and value.isdigit():
            pids.add(int(value))
        elif field != _DESCRIPTOR_FIELD:
            raise unreadable(_LISTENING, line)
    return pids


def parse_socket_inputs(output: str) -> set[int]:
    """The pids of the `p<pid>` lines whose `t<type>` line names a socket type."""
    records = f"{output}\n" if output else ""
    if _STANDARD_INPUT_RECORDS.fullmatch(records) is None:
        raise unreadable(_STANDARD_INPUTS, output)
    return {int(pid) for pid, kind in re.findall(_STANDARD_INPUT_RECORD, records) if kind in _SOCKET_TYPES}


def parse_stack_top(text: str) -> str | None:
    """The top frame of the main thread in the call graph of a `sample` file of one sample, such as
    `read` for a thread that waits in a read. None when the main thread shows no frame, and when the
    call graph is empty, because the process exited during the run. A file without a call graph, or
    whose call graph starts with no thread, raises."""
    _, heading, after_heading = f"\n{text}".partition(_CALL_GRAPH)
    if heading and after_heading.startswith("\n"):
        return None
    graph = after_heading.partition("\n\n")[0].splitlines()
    if not graph or _THREAD_LINE.fullmatch(graph[0]) is None:
        raise unreadable(_SAMPLE, text)
    main_thread = takewhile(lambda line: _THREAD_LINE.fullmatch(line) is None, graph[1:])
    frames = [_frame(line) for line in main_thread]
    return frames[-1]["symbol"] if frames else None


def _frame(line: str) -> re.Match[str]:
    """The match of a frame line of a `sample` call graph. Another line raises."""
    if (frame := _FRAME_LINE.fullmatch(line)) is None:
        raise unreadable(_SAMPLE, line)
    return frame


def parse_holders(output: str) -> set[int]:
    """The pids of `lsof -t`, one per line. A line that is no pid raises."""
    lines = output.splitlines()
    if not all(line.isdigit() for line in lines):
        raise unreadable(_HOLDERS, output)
    return {int(line) for line in lines}


def parse_working_folders(output: str) -> dict[int, Path]:
    folders: dict[int, Path] = {}
    pid: int | None = None
    for line in output.splitlines():
        field, value = line[:1], line[1:]
        if field == _PID_FIELD and value.isdigit():
            pid = int(value)
        elif field == _NAME_FIELD and pid is not None:
            folders[pid] = Path(value)
        elif field != _DESCRIPTOR_FIELD:
            raise unreadable(_WORKING_FOLDERS, line)
    return folders


def parse_physical_memory(output: str) -> PhysicalMemory:
    try:
        free_percent, total_bytes = (int(line) for line in output.splitlines())
    except ValueError as error:
        raise unreadable(_FREE_MEMORY, output) from error
    return PhysicalMemory(free_bytes=total_bytes * free_percent // 100, total_bytes=total_bytes)


def parse_memory_pressure(output: str) -> MemoryPressure:
    try:
        return MemoryPressure(int(output))
    except ValueError as error:
        raise unreadable(_PRESSURE, output) from error


def _process_row(line: str) -> ProcessRow:
    fields = line.split(maxsplit=_FIELDS_BEFORE_COMMAND)
    if len(fields) <= _FIELDS_BEFORE_COMMAND:
        raise unreadable(_PS, line)
    pid, parent_pid, *start, command = fields
    try:
        started_at = datetime.strptime(" ".join(start), _START_FORMAT).astimezone(UTC)
        return ProcessRow(pid=int(pid), parent_pid=int(parent_pid), started_at=started_at, command=command)
    except ValueError as error:
        raise unreadable(_PS, line) from error


def _signal(pid: int, signal_number: signal.Signals) -> None:
    """Send the signal. A process that has exited needs none. A process of another user raises."""
    try:
        os.kill(pid, signal_number)
    except ProcessLookupError:
        pass
    except PermissionError as error:
        raise YesMergeError(f"could not send {signal_number.name} to the process {pid}: {error}") from error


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


def _psutil_process_table() -> list[ProcessRow]:
    """Every process on the machine that `psutil_row` can read, from `psutil.process_iter`. One
    reading of the machine's TCP sockets marks each process that listens. That reading names only
    the processes of this user on Linux, and every process on Windows."""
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


def _psutil_end(pids: Collection[int], grace_seconds: float) -> None:
    """The end of `end` off macOS: `Process.terminate` of each process, then `Process.kill` of each
    that still runs after `grace_seconds`. On Windows both calls end the process at once."""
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
        raise YesMergeError(f"could not end the process {pid}: {error}") from error
    return process


def _proc_socket_inputs() -> set[int]:
    """The pid of each process of this user whose link `/proc/<pid>/fd/0` names a socket."""
    links = _read_each_own(lambda process: str((_PROC / str(process.pid) / "fd" / "0").readlink()))
    return {pid for pid, link in links.items() if link.startswith(_SOCKET_LINK_PREFIX)}


def _proc_stack_tops(pids: Sequence[int]) -> dict[int, str]:
    """The top frames of `stack_tops` on Linux and WSL2, from `/proc/<pid>/wchan`, the kernel
    function in which the process waits: `read` for a wait in a read of a socket, and the
    function's name for any other wait, such as `hrtimer_nanosleep`. The file gives `0` for a
    process that waits in no kernel function."""
    tops: dict[int, str] = {}
    for pid in pids:
        try:
            wait = (_PROC / str(pid) / "wchan").read_text(encoding="utf-8").strip()
        except FileNotFoundError, ProcessLookupError:
            continue
        tops[pid] = _TOP_OF_A_WAIT.get(wait, wait)
    return tops
