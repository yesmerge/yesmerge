import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Generator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from conftest import CALL_TIMEOUT, exited_pid
from platform_marks import only_on_macos
from programs import PYTHON_PROGRAM, SLEEPER, SLEEPER_THAT_IGNORES_SIGTERM, detached_process

from yesmerge.models import MemoryPressure, PhysicalMemory, ProcessRow, YesMergeError
from yesmerge.origins import file_holders, processes

not_on_windows = pytest.mark.skipif(sys.platform == "win32", reason="Windows gives no reading of a socket read")


@pytest.fixture(params=["this-platform", "windows"])
def readers(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The readers of this platform, and the `psutil` readers of Windows, which run on every platform."""
    if request.param == "windows":
        monkeypatch.setattr(processes, "current_platform", lambda: "windows")


@pytest.fixture
def windows_readers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(processes, "current_platform", lambda: "windows")


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "    1     0 Fri Sep 18 00:14:14 2026     /sbin/launchd",
            ProcessRow(
                pid=1,
                parent_pid=0,
                started_at=datetime(2026, 9, 17, 21, 14, 14, tzinfo=UTC),
                command="/sbin/launchd",
            ),
        ),
        (
            "  322     1 Fri Sep 18 00:14:32 2026     /usr/libexec/UserEventAgent (System)",
            ProcessRow(
                pid=322,
                parent_pid=1,
                started_at=datetime(2026, 9, 17, 21, 14, 32, tzinfo=UTC),
                command="/usr/libexec/UserEventAgent (System)",
            ),
        ),
        (
            "18186 17000 Fri Sep  4 07:11:19 2026     claude -p  two  spaces",
            ProcessRow(
                pid=18186,
                parent_pid=17000,
                started_at=datetime(2026, 9, 4, 4, 11, 19, tzinfo=UTC),
                command="claude -p  two  spaces",
            ),
        ),
    ],
    ids=["plain", "command-with-spaces", "single-digit-day"],
)
def test_a_ps_line_reads_as_a_row_in_utc(jerusalem_time: None, line: str, expected: ProcessRow) -> None:
    assert processes.parse_process_table(line) == [expected]


@pytest.mark.parametrize(
    ("output", "expected"),
    [("p620\nf10\nf11\np664\nf9", {620, 664}), ("", set[int]())],
    ids=["two-listening-processes", "none-listens"],
)
def test_the_listening_pids_read_from_the_pid_lines(output: str, expected: set[int]) -> None:
    assert processes.parse_listening_pids(output) == expected


def row(pid: int, parent_pid: int) -> ProcessRow:
    return ProcessRow(pid=pid, parent_pid=parent_pid, started_at=datetime.now(UTC), command="claude")


@pytest.mark.parametrize(
    ("root", "expected"),
    [(10, 100 + 20 + 3), (11, 20 + 3), (12, 3), (20, 5 + 6), (99, 0), (30, 7)],
    ids=["the-whole-tree", "a-subtree", "a-leaf", "a-cycle", "no-such-process", "a-child-gone-before-top"],
)
def test_the_footprint_of_a_tree_counts_each_process_under_the_root_once(root: int, expected: int) -> None:
    # 20 and 21 each list the other as their parent, as `ps` can while processes exit. 31 exited
    # between the `ps` call and the `top` call.
    table = [row(10, 1), row(11, 10), row(12, 11), row(13, 1), row(20, 21), row(21, 20), row(30, 1), row(31, 30)]
    footprint_of = {10: 100, 11: 20, 12: 3, 13: 50, 20: 5, 21: 6, 30: 7}
    assert processes.tree_footprint_bytes(root, table, footprint_of) == expected


TOP_HEADER = """Processes: 546 total, 5 running, 541 sleeping, 3680 threads
PhysMem: 15G used (2578M wired, 6310M compressor), 104M unused.

PID    MEM
"""


def test_the_footprints_read_from_the_rows_after_the_header_of_top() -> None:
    output = f"{TOP_HEADER}98474  276M \n99744  2672K\n1      3G+\n2      512B-\n\n"
    assert processes.parse_footprints(output) == {98474: 276 * 1024**2, 99744: 2672 * 1024, 1: 3 * 1024**3, 2: 512}


@pytest.mark.parametrize(
    ("root", "expected"),
    [(10, {10, 11, 12}), (12, {12}), (20, {20, 21}), (99, set[int]())],
    ids=["the-whole-tree", "a-leaf", "a-cycle", "no-such-process"],
)
def test_the_tree_holds_the_root_and_every_process_under_it(root: int, expected: set[int]) -> None:
    # 20 and 21 each list the other as their parent, as `ps` can while processes exit.
    table = [row(10, 1), row(11, 10), row(12, 11), row(13, 1), row(20, 21), row(21, 20)]
    assert processes.tree(root, table) == expected


def test_free_memory_is_the_kernel_percentage_of_the_physical_memory() -> None:
    expected = PhysicalMemory(free_bytes=17179869184 * 62 // 100, total_bytes=17179869184)
    assert processes.parse_physical_memory("62\n17179869184") == expected


@pytest.mark.parametrize(
    ("output", "expected"),
    [("1", MemoryPressure.NORMAL), ("2", MemoryPressure.WARNING), ("4", MemoryPressure.CRITICAL)],
    ids=["normal", "warning", "critical"],
)
def test_the_pressure_level_reads_as_the_kernel_names_it(output: str, expected: MemoryPressure) -> None:
    assert processes.parse_memory_pressure(output) == expected


PS = "`ps -A -ww -o pid=,ppid=,lstart=,command=` printed"
TOP = "`top -l 1 -stats pid,mem` printed"
MEMORY = "`sysctl -n kern.memorystatus_level hw.memsize` printed"
PRESSURE = "`sysctl -n kern.memorystatus_vm_pressure_level` printed"
WORKING_FOLDERS = "`lsof -nP -d cwd -Fn` printed"


@pytest.mark.parametrize(
    ("parse", "output", "command"),
    [
        pytest.param(processes.parse_listening_pids, "p620\nn*:5000", "lsof", id="listening-unknown-field"),
        pytest.param(processes.parse_listening_pids, "pabc", "lsof", id="listening-pid-not-a-number"),
        pytest.param(processes.parse_process_table, "    1     0 Fri Sep 18 00:14:14 2026", PS, id="ps-no-command"),
        pytest.param(processes.parse_process_table, "  pid     0 Fri Sep 18 00:14:14 2026     /sbin/launchd", PS, id="ps-pid-not-a-number"),
        pytest.param(processes.parse_process_table, "    1     x Fri Sep 18 00:14:14 2026     /sbin/launchd", PS, id="ps-parent-not-a-number"),
        pytest.param(processes.parse_process_table, "    1     0 jeu. 24 sept. 22:32:37 2026 /sbin/launchd", PS, id="ps-another-locale"),
        pytest.param(processes.parse_footprints, "PhysMem: 15G used\n98474  276M", TOP, id="top-no-header"),
        pytest.param(processes.parse_footprints, f"{TOP_HEADER}98474  276", TOP, id="top-no-unit"),
        pytest.param(processes.parse_footprints, f"{TOP_HEADER}98474  2.5M", TOP, id="top-a-fraction"),
        pytest.param(processes.parse_physical_memory, "", MEMORY, id="memory-empty"),
        pytest.param(processes.parse_physical_memory, "62", MEMORY, id="memory-one-line"),
        pytest.param(processes.parse_physical_memory, "62\n16G", MEMORY, id="memory-unit"),
        pytest.param(processes.parse_physical_memory, "62\n17179869184\n1", MEMORY, id="memory-three-lines"),
        pytest.param(processes.parse_memory_pressure, "", PRESSURE, id="pressure-empty"),
        pytest.param(processes.parse_memory_pressure, "3", PRESSURE, id="pressure-undefined-level"),
        pytest.param(processes.parse_memory_pressure, "normal", PRESSURE, id="pressure-word"),
        pytest.param(processes.parse_working_folders, "p620\nt DIR", WORKING_FOLDERS, id="working-folder-unknown-field"),
        pytest.param(processes.parse_working_folders, "pabc\nn/", WORKING_FOLDERS, id="working-folder-pid-not-a-number"),
    ],
)  # fmt: skip
def test_an_unreadable_output_raises_an_error_that_names_the_command(
    parse: Callable[[str], object], output: str, command: str
) -> None:
    with pytest.raises(YesMergeError, match=re.escape(command)):
        parse(output)


def test_a_start_time_without_a_zone_is_refused() -> None:
    with pytest.raises(ValueError, match="carries no time zone"):
        processes.is_alive(1, datetime(2026, 9, 24, 12, 0), CALL_TIMEOUT)  # noqa: DTZ001 -- the refusal under test


@pytest.mark.contract
def test_the_process_table_holds_this_process_under_its_parent() -> None:
    rows = {row.pid: row for row in processes.process_table(CALL_TIMEOUT)}
    assert rows[os.getpid()].parent_pid == os.getppid()
    assert "pytest" in rows[os.getpid()].command


@pytest.mark.contract
def test_the_process_table_marks_a_process_that_listens() -> None:
    with socket.create_server(("127.0.0.1", 0)):
        listening = {row.pid: row.listens for row in processes.process_table(CALL_TIMEOUT)}
    quiet = {row.pid: row.listens for row in processes.process_table(CALL_TIMEOUT)}
    assert (listening[os.getpid()], quiet[os.getpid()]) == (True, False)


@pytest.mark.contract
def test_a_pid_lives_only_with_its_own_start_time() -> None:
    started_at = processes.start_time(os.getpid(), CALL_TIMEOUT)
    assert started_at is not None
    assert processes.is_alive(os.getpid(), started_at, CALL_TIMEOUT)
    assert not processes.is_alive(os.getpid(), started_at + timedelta(seconds=1), CALL_TIMEOUT)


@pytest.mark.contract
def test_an_exited_process_has_no_start_time() -> None:
    child = subprocess.Popen([PYTHON_PROGRAM, "-c", "pass"])
    child.wait()
    assert processes.start_time(child.pid, CALL_TIMEOUT) is None


@pytest.mark.contract
@only_on_macos
def test_free_memory_is_part_of_the_physical_memory() -> None:
    memory = processes.physical_memory(CALL_TIMEOUT)
    assert 0 <= memory.free_bytes <= memory.total_bytes == os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


@pytest.mark.contract
@only_on_macos
def test_the_pressure_level_is_one_the_kernel_defines() -> None:
    assert processes.memory_pressure(CALL_TIMEOUT) in MemoryPressure


def test_the_working_folders_read_from_the_pid_and_name_lines() -> None:
    output = "p620\nfcwd\nn/Users/a/worktrees/x y\np664\nfcwd\nn/"
    assert processes.parse_working_folders(output) == {620: Path("/Users/a/worktrees/x y"), 664: Path("/")}


@pytest.mark.parametrize(
    ("pid", "expected"),
    [(12, {12, 11, 10, 1}), (13, {13, 1}), (20, {20, 21}), (99, {99})],
    ids=["a-chain", "a-child-of-the-root", "a-cycle", "no-such-process"],
)
def test_the_lineage_holds_the_process_and_every_process_above_it(pid: int, expected: set[int]) -> None:
    # 20 and 21 each list the other as their parent, as `ps` can while processes exit.
    table = [row(10, 1), row(11, 10), row(12, 11), row(13, 1), row(20, 21), row(21, 20)]
    assert processes.lineage(pid, table) == expected


@pytest.fixture
def stray(tmp_path: Path) -> Generator[int]:
    yield from detached_process(tmp_path, SLEEPER)


@pytest.fixture
def stubborn(tmp_path: Path) -> Generator[int]:
    yield from detached_process(tmp_path, SLEEPER_THAT_IGNORES_SIGTERM)


@pytest.mark.contract
@pytest.mark.usefixtures("readers")
def test_the_working_folders_hold_a_process_started_in_a_folder(tmp_path: Path, stray: int) -> None:
    assert processes.working_folders(CALL_TIMEOUT)[stray] == tmp_path.resolve()


@pytest.mark.usefixtures("readers")
def test_end_stops_a_process_on_sigterm_and_one_that_ignores_sigterm_on_sigkill(stray: int, stubborn: int) -> None:
    processes.end([stray, stubborn, exited_pid()], grace_seconds=0.5)
    time.sleep(0.2)  # the time for `launchd` to reap the processes it adopted
    assert (processes.runs(stray), processes.runs(stubborn)) == (False, False)


def refuse_every_signal(pid: int, signal_number: int) -> None:
    raise PermissionError(1, "Operation not permitted")


def test_ending_a_process_of_another_user_on_macos_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """The readers of macOS signal the process with `os.kill`."""
    monkeypatch.setattr(processes, "current_platform", lambda: "macos")
    monkeypatch.setattr(os, "kill", refuse_every_signal)
    with pytest.raises(YesMergeError, match="could not send SIGTERM to the process 4242"):
        processes.end([4242], grace_seconds=0)


@pytest.mark.contract
def test_this_process_has_a_footprint_and_its_tree_holds_at_least_that() -> None:
    footprint_of = processes.footprints(CALL_TIMEOUT)
    table = processes.process_table(CALL_TIMEOUT)
    assert 0 < footprint_of[os.getpid()] <= processes.tree_footprint_bytes(os.getpid(), table, footprint_of)


@pytest.mark.parametrize(("output", "expected"), [("", set[int]()), ("12\n345", {12, 345})], ids=["none", "two"])
def test_the_holders_are_the_pids_that_lsof_prints(output: str, expected: set[int]) -> None:
    assert processes.parse_holders(output) == expected


def test_holders_output_that_is_no_pid_raises() -> None:
    with pytest.raises(YesMergeError, match="cannot read"):
        processes.parse_holders("p12")


@pytest.fixture(params=["this-platform", "linux"])
def holder_readers(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reader of the holders of this platform, and the `psutil` reader of Linux and WSL2, which
    runs on every platform. The reader of Windows runs only on Windows."""
    if request.param == "linux":
        monkeypatch.setattr(processes, "current_platform", lambda: "linux")


@pytest.mark.contract
@pytest.mark.usefixtures("holder_readers")
def test_the_holders_of_a_file_are_the_processes_that_hold_it_open(tmp_path: Path) -> None:
    log = tmp_path / "job.log"
    with log.open("w") as output:
        job = subprocess.Popen([PYTHON_PROGRAM, "-c", SLEEPER], stdout=output)
    with job:
        assert job.pid in processes.holders(log, CALL_TIMEOUT)
        job.kill()
    assert processes.holders(log, CALL_TIMEOUT) == set()
    assert processes.holders(tmp_path / "missing.log", CALL_TIMEOUT) == set()


@pytest.mark.usefixtures("holder_readers")
def test_the_holders_of_a_program_file_hold_the_process_that_runs_it() -> None:
    assert os.getpid() in processes.holders(Path(PYTHON_PROGRAM), CALL_TIMEOUT)


#: The pids that the fake `psutil.Process` of the Windows holders test gives a user, and a pid of a
#: process that has exited.
OWN_PID, OTHER_USERS_PID, EXITED_PID = 41, 42, 43


class FakeProcess:
    """A process of `psutil` whose user is `me` for `OWN_PID` and for this process, and `other` for
    `OTHER_USERS_PID`. Any other pid has exited."""

    def __init__(self, pid: int | None = None) -> None:
        if pid not in {None, OWN_PID, OTHER_USERS_PID}:
            raise psutil.NoSuchProcess(pid or 0)
        self.pid = pid

    def username(self) -> str:
        return "other" if self.pid == OTHER_USERS_PID else "me"


@pytest.mark.usefixtures("windows_readers")
def test_the_holders_on_windows_are_the_listed_processes_of_this_user(monkeypatch: pytest.MonkeyPatch) -> None:
    def pids_using(_file: Path) -> set[int]:
        return {OWN_PID, OTHER_USERS_PID, EXITED_PID}

    monkeypatch.setattr(file_holders, "pids_using", pids_using)
    monkeypatch.setattr(psutil, "Process", FakeProcess)
    assert processes.holders(Path("job.log"), CALL_TIMEOUT) == {OWN_PID}


SAMPLE_OF_CAT = """Analysis of sampling cat (pid 26831) every 1 millisecond

Call graph:
    1 Thread_69398744   DispatchQueue_1: com.apple.main-thread  (serial)
      1 start  (in dyld) + 6992  [0x1843304e4]
        1 ???  (in cat)  load address 0x102f44000 + 0x738  [0x102f44738]
          1 read  (in libsystem_kernel.dylib) + 8  [0x1846b891c]

Total number in stack (recursive counted multiple, when >=5):
"""
#: A Python process with a second thread, so `sample` draws the tree with `+` and `!`.
SAMPLE_OF_TWO_THREADS = """Call graph:
    1 Thread_69429471   DispatchQueue_1: com.apple.main-thread  (serial)
    + 1 start  (in dyld) + 6992  [0x1843304e4]
    +   1 _Py_read  (in libpython3.13.dylib) + 140  [0x105b576a0]
    +     1 read  (in libsystem_kernel.dylib) + 8  [0x1846b891c]
    1 Thread_69429472
      1 thread_start  (in libsystem_pthread.dylib) + 8  [0x1846f6c1c]
        1 __semwait_signal  (in libsystem_kernel.dylib) + 8  [0x1846bb308]

Binary Images:
"""
SAMPLE_OF_NO_FRAME = """Call graph:
    1 Thread_1   DispatchQueue_1: com.apple.main-thread  (serial)
    1 Thread_2
      1 thread_start  (in libsystem_pthread.dylib) + 8  [0x1846f6c1c]

"""
#: The whole file of a `sleep` that exited during the run, as `sample` wrote it on macOS 27.
SAMPLE_OF_AN_EXITED_PROCESS = """Analysis of sampling sleep (pid 53211) every 1 millisecond
Call graph:

Total number in stack (recursive counted multiple, when >=5):

Sort by top of stack, same collapsed (when >= 5):
"""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (SAMPLE_OF_CAT, "read"),
        (SAMPLE_OF_TWO_THREADS, "read"),
        (SAMPLE_OF_NO_FRAME, None),
        (SAMPLE_OF_AN_EXITED_PROCESS, None),
    ],
    ids=["one-thread", "the-main-thread-of-two", "no-frame", "exited-during-the-run"],
)
def test_the_stack_top_is_the_last_frame_of_the_main_thread(text: str, expected: str | None) -> None:
    assert processes.parse_stack_top(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Sampling process 1 for 1 second",
        "Call graph:",
        "Call graph:\n    stack",
        "Call graph:\n  9 Thread_1\n    nine read",
    ],
    ids=["no-call-graph", "nothing-after-the-heading", "no-thread", "a-frame-without-a-count"],
)
def test_a_sample_file_that_is_no_call_graph_raises(text: str) -> None:
    with pytest.raises(YesMergeError, match="cannot read"):
        processes.parse_stack_top(text)


def test_the_socket_inputs_are_the_pids_whose_standard_input_has_a_socket_type() -> None:
    output = "p10\nf0\ntunix\np11\nf0\ntCHR\np12\nf0\ntIPv4\np13\nf0\ntPIPE\np14"
    assert processes.parse_socket_inputs(output) == {10, 12}


def test_socket_inputs_output_with_another_field_raises() -> None:
    with pytest.raises(YesMergeError, match=re.escape("`lsof -nP -d 0 -Ft` printed")):
        processes.parse_socket_inputs("p10\nn/dev/null")


@pytest.fixture
def socket_readers() -> Generator[tuple[int, int]]:
    """A `cat` that waits on its standard input, a socket from which nothing comes, and a `sleep`
    with the same standard input, which never reads it."""
    ours, theirs = socket.socketpair()
    with ours, theirs:
        cat = subprocess.Popen(["cat"], stdin=theirs.fileno(), stdout=subprocess.DEVNULL)
        sleeper = subprocess.Popen(["sleep", "600"], stdin=theirs.fileno())
        with cat, sleeper:
            try:
                deadline = time.monotonic() + CALL_TIMEOUT
                while processes.stack_tops([cat.pid], CALL_TIMEOUT).get(cat.pid) != "read":
                    assert time.monotonic() < deadline, "cat never reached its read"
                yield cat.pid, sleeper.pid
            finally:
                cat.kill()
                sleeper.kill()


@pytest.mark.contract
@not_on_windows
def test_the_reader_of_a_socket_waits_in_a_read_and_the_sleeper_elsewhere(
    socket_readers: tuple[int, int],
) -> None:
    cat, sleeper = socket_readers
    assert {cat, sleeper} <= processes.socket_inputs(CALL_TIMEOUT)
    tops = processes.stack_tops([cat, sleeper, exited_pid()], CALL_TIMEOUT)
    assert tops.keys() == {cat, sleeper}
    assert tops[cat] == "read"
    assert tops[sleeper] != "read"


@pytest.fixture
def sample_that_writes_no_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """A `sample` that exits 0 and writes no file, as it does in some runs on a process that ends
    during the run."""

    def sample(_command: Sequence[str], _timeout: float, *, none_on: Collection[int]) -> str:
        return ""

    monkeypatch.setattr(processes, "current_platform", lambda: "macos")
    monkeypatch.setattr(processes, "answer_or_none", sample)


@pytest.fixture
def zombie() -> Generator[int]:
    """A child that has exited and that this process has not reaped yet."""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    deadline = time.monotonic() + CALL_TIMEOUT
    while psutil.Process(child.pid).status() != psutil.STATUS_ZOMBIE:
        assert time.monotonic() < deadline, "the child never became a zombie"
    yield child.pid
    child.wait()


@not_on_windows
@pytest.mark.usefixtures("sample_that_writes_no_file")
def test_a_process_that_ended_without_a_sample_file_has_no_entry(zombie: int) -> None:
    assert processes.stack_tops([exited_pid(), zombie], CALL_TIMEOUT) == {}


@pytest.mark.usefixtures("sample_that_writes_no_file")
def test_a_running_process_without_a_sample_file_raises() -> None:
    with pytest.raises(YesMergeError, match=f"wrote no file for the process {os.getpid()}"):
        processes.stack_tops([os.getpid()], CALL_TIMEOUT)


def test_no_pid_needs_no_sample() -> None:
    assert processes.stack_tops([], CALL_TIMEOUT) == {}


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            processes.PsutilProcess(pid=7, ppid=1, create_time=1790000000.75, cmdline=["claude", "-p", "go"], name="claude"),
            ProcessRow(pid=7, parent_pid=1, started_at=datetime.fromtimestamp(1790000000, UTC), command="claude -p go"),
        ),
        (
            processes.PsutilProcess(pid=2, ppid=0, create_time=1790000000.0, cmdline=[], name="kthreadd"),
            ProcessRow(pid=2, parent_pid=0, started_at=datetime.fromtimestamp(1790000000, UTC), command="kthreadd"),
        ),
        (
            processes.PsutilProcess(pid=4, ppid=0, create_time=1790000000.0, cmdline=None, name="System"),
            ProcessRow(pid=4, parent_pid=0, started_at=datetime.fromtimestamp(1790000000, UTC), command="System"),
        ),
        (processes.PsutilProcess(pid=9, ppid=None, create_time=1.0, cmdline=["x"], name="x"), None),
        (processes.PsutilProcess(pid=9, ppid=1, create_time=None, cmdline=["x"], name="x"), None),
        (processes.PsutilProcess(pid=9, ppid=1, create_time=1.0, cmdline=["x"], name=None), None),
    ],
    ids=["a-command-line", "a-kernel-thread", "a-command-line-psutil-may-not-read", "no-parent", "no-start", "no-name"],
)  # fmt: skip
def test_a_psutil_row_holds_the_command_line_or_the_name_and_the_start_to_the_second(
    fields: processes.PsutilProcess, expected: ProcessRow | None
) -> None:
    assert processes.psutil_row(fields, set[int]()) == expected


@pytest.mark.usefixtures("windows_readers")
def test_windows_gives_no_pressure_level_and_no_reading_of_a_socket_read() -> None:
    assert processes.memory_pressure(CALL_TIMEOUT) is None
    assert processes.socket_inputs(CALL_TIMEOUT) == set()
    assert processes.stack_tops([os.getpid()], CALL_TIMEOUT) == {}


@pytest.mark.usefixtures("windows_readers")
def test_psutil_reads_the_memory_the_folder_and_the_footprint_of_this_process() -> None:
    memory = processes.physical_memory(CALL_TIMEOUT)
    assert 0 < memory.free_bytes <= memory.total_bytes
    assert processes.working_folders(CALL_TIMEOUT)[os.getpid()] == Path.cwd()
    assert processes.footprints(CALL_TIMEOUT)[os.getpid()] > 0


def tcp_sockets_with_this_process_listening(kind: str) -> list[SimpleNamespace]:
    """The TCP reading of a machine on which this process and a process of another user listen."""
    return [
        SimpleNamespace(pid=os.getpid(), status=psutil.CONN_LISTEN),
        SimpleNamespace(pid=None, status=psutil.CONN_LISTEN),
        SimpleNamespace(pid=os.getppid(), status=psutil.CONN_ESTABLISHED),
    ]


@pytest.mark.usefixtures("windows_readers")
def test_the_psutil_process_table_holds_this_process_under_its_parent_and_marks_its_listening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """macOS gives the TCP reading only to root, so the test fakes it."""
    monkeypatch.setattr(psutil, "net_connections", tcp_sockets_with_this_process_listening)
    rows = {row.pid: row for row in processes.process_table(CALL_TIMEOUT)}
    assert (rows[os.getpid()].parent_pid, rows[os.getpid()].listens) == (os.getppid(), True)
    assert not rows[os.getppid()].listens
    assert rows[os.getpid()].command == " ".join(psutil.Process().cmdline())


@pytest.fixture
def proc_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder in place of `/proc`, read by the readers of Linux."""
    monkeypatch.setattr(processes, "current_platform", lambda: "linux")
    monkeypatch.setattr(processes, "_PROC", tmp_path)
    return tmp_path


def test_on_linux_a_process_whose_standard_input_links_to_a_socket_has_a_socket_input(proc_folder: Path) -> None:
    """This process's standard input links to a socket. Every other process of this user has no
    folder, as a process that exited."""
    descriptors = proc_folder / str(os.getpid()) / "fd"
    descriptors.mkdir(parents=True)
    (descriptors / "0").symlink_to("socket:[48213]")
    assert processes.socket_inputs(CALL_TIMEOUT) == {os.getpid()}
    (descriptors / "0").unlink()
    (descriptors / "0").symlink_to("pipe:[48214]")
    assert processes.socket_inputs(CALL_TIMEOUT) == set()


def test_on_linux_the_stack_top_is_read_for_a_wait_in_a_socket_read_and_the_wait_elsewhere(proc_folder: Path) -> None:
    waits = {10: "unix_stream_data_wait", 11: "unix_stream_read_generic", 12: "hrtimer_nanosleep", 13: "0"}
    for pid, wait in waits.items():
        (proc_folder / str(pid)).mkdir()
        (proc_folder / str(pid) / "wchan").write_text(f"{wait}\n")
    tops = processes.stack_tops([10, 11, 12, 13, 14], CALL_TIMEOUT)
    assert tops == {10: "read", 11: "read", 12: "hrtimer_nanosleep", 13: "0"}


def test_psutil_tells_a_running_process_from_an_exited_one() -> None:
    assert (processes.runs(os.getpid()), processes.runs(exited_pid())) == (True, False)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no process 1 of root")
def test_a_running_process_of_another_user_runs() -> None:
    """The process 1 belongs to root on macOS and Linux."""
    assert processes.runs(1)


def refuse_every_end(process: psutil.Process) -> None:
    raise psutil.AccessDenied(process.pid)


@pytest.mark.usefixtures("windows_readers")
def test_ending_a_process_that_psutil_may_not_end_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(psutil.Process, "terminate", refuse_every_end)
    with pytest.raises(YesMergeError, match=f"could not end the process {os.getpid()}"):
        processes.end([os.getpid()], grace_seconds=0)
