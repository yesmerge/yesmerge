"""The holders of a file on Windows: the calls of `yesmerge.origins.file_holders` against a fake
`kernel32` and a fake `ntdll` on every platform, and the file system's list of holders on Windows
itself, which the run of the suite on Windows runs."""

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace

import pytest
from programs import PYTHON_PROGRAM, SLEEPER

from yesmerge.origins import file_holders

only_on_windows = pytest.mark.skipif(sys.platform != "win32", reason="the list of holders exists only on Windows")
#: The handle that the fake `kernel32` gives the file, and the answer of `CreateFileW` on a failure.
FILE_HANDLE = 41
INVALID_HANDLE = ctypes.c_void_p(-1).value
#: The Windows errors of a missing file and of a refused open.
FILE_NOT_FOUND, ACCESS_DENIED = 2, 5
#: The status of `NtQueryInformationFile` on a list that does not fit, and on a file system that
#: keeps no list.
INFO_LENGTH_MISMATCH, INVALID_DEVICE_REQUEST = 0xC0000004, 0xC0000010
#: The size of one pid in the list, and where the list starts after its count.
PID_SIZE = ctypes.sizeof(ctypes.c_size_t)


class FakeWindows:
    """The functions of `kernel32` and `ntdll` that `file_holders` calls. The file system lists
    `holders`. `open_error` fails the open with that Windows error, and `failure` fails the query
    with that status."""

    def __init__(self, holders: list[int], open_error: int = 0, failure: int = 0) -> None:
        self.holders = holders
        self.open_error = open_error
        self.failure = failure
        self.buffer_sizes: list[int] = []
        self.closed: list[int] = []

    def CreateFileW(self, *_arguments: object) -> int | None:  # noqa: N802 -- the name of the Windows API
        return INVALID_HANDLE if self.open_error else FILE_HANDLE

    def NtQueryInformationFile(  # noqa: N802, PLR0913 -- the name and the parameters of the Windows API
        self, handle: int, _status: object, buffer: ctypes.Array[ctypes.c_char], size: int, _kind: int
    ) -> int:
        assert handle == FILE_HANDLE
        self.buffer_sizes.append(size)
        if self.failure:
            return self.failure
        if size < PID_SIZE * (1 + len(self.holders)):
            return INFO_LENGTH_MISMATCH
        ctypes.c_ulong.from_buffer(buffer).value = len(self.holders)
        (ctypes.c_size_t * len(self.holders)).from_buffer(buffer, PID_SIZE)[:] = self.holders
        return 0

    def RtlNtStatusToDosError(self, status: int) -> int:  # noqa: N802
        return {INVALID_DEVICE_REQUEST: 1}[status]

    def CloseHandle(self, handle: int) -> int:  # noqa: N802
        self.closed.append(handle)
        return 1


def windows_error(code: int) -> OSError:
    """The error of `ctypes.WinError`, with the subclass that Windows gives a missing file."""
    return FileNotFoundError(code, "not found") if code == FILE_NOT_FOUND else OSError(code, "refused")


def fake_windows(monkeypatch: pytest.MonkeyPatch, windows: FakeWindows) -> FakeWindows:
    monkeypatch.setattr(file_holders, "_kernel32", lambda: windows)
    monkeypatch.setattr(file_holders, "_ntdll", lambda: windows)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: windows.open_error, raising=False)
    monkeypatch.setattr(ctypes, "WinError", windows_error, raising=False)
    return windows


@pytest.mark.parametrize("count", [0, 2, 200], ids=["none", "two", "longer-than-the-first-buffer"])
def test_the_holders_are_the_pids_of_the_file_systems_list(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    windows = fake_windows(monkeypatch, FakeWindows(list(range(100, 100 + count))))
    assert file_holders.pids_using(Path("job.log")) == set(range(100, 100 + count))
    assert windows.closed == [FILE_HANDLE]


def test_a_list_longer_than_the_buffer_doubles_the_buffer(monkeypatch: pytest.MonkeyPatch) -> None:
    windows = fake_windows(monkeypatch, FakeWindows(list(range(200))))
    file_holders.pids_using(Path("job.log"))
    assert [size // PID_SIZE - 1 for size in windows.buffer_sizes] == [64, 128, 256]


def test_a_missing_file_has_no_holders(monkeypatch: pytest.MonkeyPatch) -> None:
    windows = fake_windows(monkeypatch, FakeWindows([7], open_error=FILE_NOT_FOUND))
    assert file_holders.pids_using(Path("missing.log")) == set()
    assert windows.buffer_sizes == []


def test_a_refused_open_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_windows(monkeypatch, FakeWindows([7], open_error=ACCESS_DENIED))
    with pytest.raises(OSError, match="refused"):
        file_holders.pids_using(Path("job.log"))


def test_a_failed_query_raises_and_closes_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    windows = fake_windows(monkeypatch, FakeWindows([7], failure=INVALID_DEVICE_REQUEST))
    with pytest.raises(OSError, match="refused"):
        file_holders.pids_using(Path("job.log"))
    assert windows.closed == [FILE_HANDLE]


class FakeLibrary:
    """A library of `ctypes.WinDLL` whose functions take any types, and remember them."""

    def __init__(self, _name: str, **_options: object) -> None:
        self.functions: dict[str, SimpleNamespace] = {}

    def __getattr__(self, name: str) -> SimpleNamespace:
        return self.functions.setdefault(name, SimpleNamespace())


def test_a_handle_keeps_its_64_bits_and_a_status_is_unsigned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", FakeLibrary, raising=False)
    kernel32 = file_holders._kernel32.__wrapped__()  # noqa: SLF001  # pyright: ignore[reportPrivateUsage] - the setup of the library
    ntdll = file_holders._ntdll.__wrapped__()  # noqa: SLF001  # pyright: ignore[reportPrivateUsage] - the setup of the library
    assert (kernel32.CreateFileW.restype, kernel32.CreateFileW.argtypes[0]) == (wintypes.HANDLE, wintypes.LPCWSTR)
    assert (ntdll.NtQueryInformationFile.restype, ntdll.NtQueryInformationFile.argtypes[0]) == (
        wintypes.ULONG,
        wintypes.HANDLE,
    )


@only_on_windows
@pytest.mark.contract
def test_on_windows_the_list_names_the_holder_of_a_file_and_the_runner_of_a_program(tmp_path: Path) -> None:
    """The query's own handle joins no list, so a file that only the query opens has no holder."""
    log = tmp_path / "job.log"
    with log.open("w") as output:
        sleeper = subprocess.Popen([PYTHON_PROGRAM, "-c", SLEEPER], stdout=output)
    with sleeper:
        assert sleeper.pid in file_holders.pids_using(log)
        assert os.getpid() in file_holders.pids_using(Path(PYTHON_PROGRAM))
        sleeper.kill()
    assert file_holders.pids_using(log) == set()
