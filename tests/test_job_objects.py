"""The Job objects of Windows: the calls of `yesmerge.origins.job_objects` against a fake `kernel32`
on every platform, and the child groups of `yesmerge.origins.command` on Windows itself, which the
run of the suite on Windows runs."""

import ctypes
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from programs import ends_within

from yesmerge.origins import job_objects
from yesmerge.origins.child_processes import KILLED_EXIT_STATUS
from yesmerge.origins.command import RunTimedOutError, run_to_log
from yesmerge.store.tool_runs import RunPurpose

only_on_windows = pytest.mark.skipif(sys.platform != "win32", reason="Job objects exist only on Windows")
#: The handles that the fake `kernel32` gives a Job object, a process and a thread.
JOB, PROCESS, THREAD = 41, 42, 43
#: The answer of `ResumeThread` on a failure.
RESUME_FAILED = 0xFFFFFFFF


class FakeKernel:
    """The functions of `kernel32` that `job_objects` calls, which record each call by its name and
    its plain arguments, and fail the call named `failing`, as Windows does, by an answer of 0."""

    def __init__(self, failing: str | None = None) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.failing = failing
        self.limit_flags: int | None = None

    def _answer(self, call: tuple[object, ...], answer: int) -> int:
        self.calls.append(call)
        if call[0] != self.failing:
            return answer
        return RESUME_FAILED if call[0] == "ResumeThread" else 0

    def CreateJobObjectW(self, _attributes: None, _name: None) -> int:  # noqa: N802 -- the name of the Windows API
        return self._answer(("CreateJobObjectW",), JOB)

    def SetInformationJobObject(self, job: int, kind: int, limits: object, _size: int) -> int:  # noqa: N802
        self.limit_flags = limits._obj.BasicLimitInformation.LimitFlags  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
        return self._answer(("SetInformationJobObject", job, kind), 1)

    def OpenProcess(self, _access: int, _inherit: bool, pid: int) -> int:  # noqa: N802
        return self._answer(("OpenProcess", pid), PROCESS)

    def AssignProcessToJobObject(self, job: int, process: int) -> int:  # noqa: N802
        return self._answer(("AssignProcessToJobObject", job, process), 1)

    def OpenThread(self, _access: int, _inherit: bool, thread: int) -> int:  # noqa: N802
        return self._answer(("OpenThread", thread), THREAD)

    def ResumeThread(self, thread: int) -> int:  # noqa: N802
        return self._answer(("ResumeThread", thread), 1)

    def TerminateJobObject(self, job: int, exit_status: int) -> int:  # noqa: N802
        return self._answer(("TerminateJobObject", job, exit_status), 1)

    def QueryInformationJobObject(self, job: int, kind: int, accounting: object, _size: int, _length: None) -> int:  # noqa: N802, PLR0913 -- the parameters of the Windows API
        accounting._obj.ActiveProcesses = 2  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
        return self._answer(("QueryInformationJobObject", job, kind), 1)

    def CloseHandle(self, handle: int) -> int:  # noqa: N802
        return self._answer(("CloseHandle", handle), 1)


def windows_error(code: int) -> OSError:
    return OSError(code, "Access is denied")


@pytest.fixture
def fake_kernel(monkeypatch: pytest.MonkeyPatch) -> FakeKernel:
    """A fake `kernel32` that answers each call, with the error functions of `ctypes` on Windows."""
    kernel = FakeKernel()
    monkeypatch.setattr(job_objects, "_kernel32", lambda: kernel)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(ctypes, "WinError", windows_error, raising=False)
    monkeypatch.setattr(psutil, "Process", lambda _pid: SimpleNamespace(threads=lambda: [SimpleNamespace(id=THREAD)]))  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    return kernel


@pytest.mark.parametrize(
    ("allow_breakaway", "flags"), [(True, 0x2000 | 0x0800), (False, 0x2000)], ids=["breakaway", "none"]
)
def test_a_suspended_process_joins_a_job_object_that_ends_it_on_close_and_lets_it_break_away_if_allowed(
    fake_kernel: FakeKernel, allow_breakaway: bool, flags: int
) -> None:
    assert job_objects.job_of_suspended(7, allow_breakaway=allow_breakaway) == JOB
    assert fake_kernel.limit_flags == flags
    assert fake_kernel.calls == [
        ("CreateJobObjectW",),
        ("SetInformationJobObject", JOB, 9),
        ("OpenProcess", 7),
        ("AssignProcessToJobObject", JOB, PROCESS),
        ("CloseHandle", PROCESS),
        ("OpenThread", THREAD),
        ("ResumeThread", THREAD),
        ("CloseHandle", THREAD),
    ]


@pytest.mark.parametrize(
    ("failing", "closed"),
    [("AssignProcessToJobObject", [PROCESS, JOB]), ("ResumeThread", [PROCESS, THREAD, JOB])],
    ids=["assignment", "resume"],
)
def test_a_failed_join_closes_each_handle_and_raises_the_windows_error(
    fake_kernel: FakeKernel, failing: str, closed: list[int]
) -> None:
    fake_kernel.failing = failing
    with pytest.raises(OSError, match="Access is denied"):
        job_objects.job_of_suspended(7, allow_breakaway=True)
    assert [call[1] for call in fake_kernel.calls if call[0] == "CloseHandle"] == closed


def no_threads() -> list[object]:
    return []


def denied_threads() -> list[object]:
    raise psutil.AccessDenied(7)


@pytest.mark.parametrize("threads", [no_threads, denied_threads], ids=["not-one-thread", "access-denied"])
def test_a_failed_read_of_the_thread_closes_the_job_object_and_raises_os_error(
    monkeypatch: pytest.MonkeyPatch, fake_kernel: FakeKernel, threads: Callable[[], list[object]]
) -> None:
    monkeypatch.setattr(psutil, "Process", lambda _pid: SimpleNamespace(threads=threads))  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    with pytest.raises(OSError, match="could not read the one thread of the suspended process 7"):
        job_objects.job_of_suspended(7, allow_breakaway=True)
    assert ("CloseHandle", JOB) in fake_kernel.calls


def test_a_job_object_ends_reads_its_processes_and_closes(fake_kernel: FakeKernel) -> None:
    job_objects.end_job(JOB, KILLED_EXIT_STATUS)
    assert job_objects.active_processes(JOB) == 2
    job_objects.close_job(JOB)
    assert fake_kernel.calls == [
        ("TerminateJobObject", JOB, KILLED_EXIT_STATUS),
        ("QueryInformationJobObject", JOB, 1),
        ("CloseHandle", JOB),
    ]


PURPOSE = RunPurpose(name="the test run")
#: How long a test waits for the end of a process of a closed Job object.
END_SECONDS = 5.0
#: A program that starts a grandchild of `seconds` seconds, writes the grandchild's id, and exits
#: after `seconds` seconds itself, or at once with `exits`.
_FAMILY = (
    "import subprocess, sys, time; "
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep({seconds})']); "
    "print(child.pid, flush=True); "
    "time.sleep(0 if {exits} else {seconds})"
)


@only_on_windows
def test_a_logged_run_past_its_time_limit_ends_with_its_whole_tree(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    family = [sys.executable, "-c", _FAMILY.format(seconds=60, exits=False)]
    with pytest.raises(RunTimedOutError) as raised:
        run_to_log(family, tmp_path, dict(os.environ), log, purpose=PURPOSE, time_limit=5)
    assert raised.value.exit_status == KILLED_EXIT_STATUS
    assert ends_within(int(log.read_text(encoding="utf-8")), END_SECONDS)


def run_family(tmp_path: Path, grandchild_seconds: int, inherited: tuple[int, ...]) -> float:
    """Run a family whose parent exits at once and whose grandchild lives `grandchild_seconds`, check
    that the grandchild is gone after the call, and return the seconds of the call."""
    log = tmp_path / "run.log"
    family = [sys.executable, "-c", _FAMILY.format(seconds=grandchild_seconds, exits=True)]
    started = time.monotonic()
    assert run_to_log(family, tmp_path, dict(os.environ), log, purpose=PURPOSE, inherited_descriptors=inherited) == 0
    assert ends_within(int(log.read_text(encoding="utf-8")), END_SECONDS)
    return time.monotonic() - started


@only_on_windows
def test_a_logged_run_without_a_lock_ends_its_last_process_at_its_return(tmp_path: Path) -> None:
    assert run_family(tmp_path, grandchild_seconds=60, inherited=()) < 30


@only_on_windows
def test_a_logged_run_with_a_lock_returns_after_its_last_process(tmp_path: Path) -> None:
    assert run_family(tmp_path, grandchild_seconds=3, inherited=(0,)) >= 3
