"""The processes that hold a file on Windows, through `ctypes`. The file system keeps a list of the
processes that hold each file open, and of each process that runs the file as its program.
`NtQueryInformationFile` reads that list in milliseconds, with no lookup of a name, so it misses no
holder under load. `yesmerge.origins.psutil_processes` holds the one caller. Every function runs only on
Windows."""

import ctypes
import sys
from ctypes import wintypes
from functools import cache
from pathlib import Path

#: The access right of the handle that the query reads through. A handle with only this right joins
#: no list of holders, so the query never names its own process for its own handle.
_FILE_READ_ATTRIBUTES = 0x0080
#: Every share mode, so that the open succeeds also on a file that a holder opened without sharing.
_FILE_SHARE_READ_WRITE_DELETE = 0x0007
_OPEN_EXISTING = 3
_INVALID_HANDLE = wintypes.HANDLE(-1).value
#: The class of information `FileProcessIdsUsingFileInformation` of `NtQueryInformationFile`.
_PROCESS_IDS_USING_FILE = 47
#: The status of `NtQueryInformationFile` when the list does not fit into the buffer.
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
#: The number of pids that the first buffer holds. The buffer doubles until the list fits.
_FIRST_LIST_LENGTH = 64


class _IoStatusBlock(ctypes.Structure):
    _fields_ = (("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t))


class _ProcessIdsHeader(ctypes.Structure):
    """The start of `FILE_PROCESS_IDS_USING_FILE_INFORMATION`: the number of pids, and the first pid
    of the list, which the rest of the buffer continues."""

    _fields_ = (("NumberOfProcessIdsInList", wintypes.ULONG), ("FirstProcessId", ctypes.c_size_t))


#: Where the list of pids starts in the buffer.
_LIST_OFFSET = _ProcessIdsHeader.FirstProcessId.offset


def pids_using(file: Path) -> set[int]:
    """The pid of each process that holds `file` open or runs it as its program, of every user. A
    file that does not exist has none. A failed call raises `OSError` with the Windows error."""
    handle = _kernel32().CreateFileW(
        str(file), _FILE_READ_ATTRIBUTES, _FILE_SHARE_READ_WRITE_DELETE, None, _OPEN_EXISTING, 0, None
    )
    if handle == _INVALID_HANDLE:
        error = ctypes.WinError(ctypes.get_last_error())
        if isinstance(error, FileNotFoundError):
            return set()
        raise error
    try:
        return _listed_pids(handle)
    finally:
        _kernel32().CloseHandle(handle)


def _listed_pids(handle: int) -> set[int]:
    """The pids of the list of holders of the open file `handle`."""
    length = _FIRST_LIST_LENGTH
    while True:
        buffer = ctypes.create_string_buffer(_LIST_OFFSET + length * ctypes.sizeof(ctypes.c_size_t))
        status = _ntdll().NtQueryInformationFile(
            handle, ctypes.byref(_IoStatusBlock()), buffer, len(buffer), _PROCESS_IDS_USING_FILE
        )
        if status != _STATUS_INFO_LENGTH_MISMATCH:
            break
        length *= 2
    if status:
        raise ctypes.WinError(_ntdll().RtlNtStatusToDosError(status))
    count = _ProcessIdsHeader.from_buffer(buffer).NumberOfProcessIdsInList
    return set((ctypes.c_size_t * count).from_buffer(buffer, _LIST_OFFSET))


@cache
def _kernel32() -> ctypes.CDLL:
    """The library `kernel32`, with the types of each function that this module calls, so that a
    handle keeps its 64 bits."""
    assert sys.platform == "win32", "the list of holders of a file exists only on Windows"
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes, kernel32.CloseHandle.restype = (wintypes.HANDLE,), wintypes.BOOL
    return kernel32


@cache
def _ntdll() -> ctypes.CDLL:
    """The library `ntdll`, with the types of each function that this module calls. A status is
    unsigned, so that it compares with the constants of the Windows documentation."""
    assert sys.platform == "win32", "the list of holders of a file exists only on Windows"
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtQueryInformationFile.argtypes = (
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_int,
    )
    ntdll.NtQueryInformationFile.restype = wintypes.ULONG
    ntdll.RtlNtStatusToDosError.argtypes, ntdll.RtlNtStatusToDosError.restype = (wintypes.ULONG,), wintypes.ULONG
    return ntdll
