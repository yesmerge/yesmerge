"""The readings of the processes and of the memory on macOS, from `ps`, `lsof`, `sample`, `top` and
`sysctl`. `yesmerge.origins.processes` describes each reading and holds the one caller."""

import os
import re
import tempfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from itertools import takewhile
from pathlib import Path

import psutil

from yesmerge.models import MemoryPressure, PhysicalMemory, ProcessRow, YesMergeError
from yesmerge.origins.command import answer_or_none, run, unreadable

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


def process_table(timeout: float) -> list[ProcessRow]:
    """The rows of one `ps` call, so every row describes the same moment. One `lsof` call right after it
    marks the processes that listen on a TCP port."""
    rows = parse_process_table(run(_PS, timeout, environment={**os.environ, "LC_ALL": "C"}))
    listening = parse_listening_pids(answer_or_none(_LISTENING, timeout) or "")
    return [row.model_copy(update={"listens": True}) if row.pid in listening else row for row in rows]


def working_folders(timeout: float) -> dict[int, Path]:
    return parse_working_folders(run(_WORKING_FOLDERS, timeout))


def socket_inputs(timeout: float) -> set[int]:
    return parse_socket_inputs(run(_STANDARD_INPUTS, timeout))


def stack_tops(pids: Sequence[int], timeout: float) -> dict[int, str]:
    """The top frames from one `sample` run of one sample per process. The runs run at the same time. A
    process whose main thread shows no frame has no entry."""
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
    """The holders among every process that this user may read, from `lsof`."""
    return parse_holders(answer_or_none((*_HOLDERS, str(file)), timeout) or "")


def footprints(timeout: float) -> dict[int, int]:
    """The physical footprint of every process on the machine, from one `top` call."""
    return parse_footprints(run(_FOOTPRINT, timeout, environment={**os.environ, "LC_ALL": "C"}))


def physical_memory(timeout: float) -> PhysicalMemory:
    """The physical memory, and the kernel's free percentage of it as the free memory."""
    return parse_physical_memory(run(_FREE_MEMORY, timeout))


def memory_pressure(timeout: float) -> MemoryPressure:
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
