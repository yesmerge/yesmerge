"""The Job objects of Windows, through `ctypes`: a Job object groups a child with every process that
the child starts, so that one call ends them all. `yesmerge.origins.windows_children` holds the one
caller. Every function runs only on Windows."""

import ctypes
import sys
from ctypes import wintypes
from functools import cache

import psutil

#: The limit flags of a Job object: the close of the last handle ends every process of the Job
#: object, and, where the Job object allows it, a process that asks to break away, such as a detached
#: run, may leave it.
_JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
#: The classes of information of `SetInformationJobObject` and `QueryInformationJobObject`.
_EXTENDED_LIMIT_INFORMATION = 9
_BASIC_ACCOUNTING_INFORMATION = 1
#: The access rights that the assignment of a process and the resume of its thread need.
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_THREAD_SUSPEND_RESUME = 0x0002
#: The answer of `ResumeThread` on a failure.
_RESUME_FAILED = 0xFFFFFFFF


class _BasicLimits(ctypes.Structure):
    _fields_ = (
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    )


class _IoCounters(ctypes.Structure):
    _fields_ = tuple(
        (name, ctypes.c_uint64)
        for name in ("Reads", "Writes", "OtherOperations", "ReadBytes", "WrittenBytes", "OtherBytes")
    )


class _ExtendedLimits(ctypes.Structure):
    _fields_ = (
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    )


class _BasicAccounting(ctypes.Structure):
    _fields_ = (
        ("TotalUserTime", ctypes.c_int64),
        ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    )


def job_of_suspended(pid: int, *, allow_breakaway: bool) -> int:
    """A new Job object that holds the suspended process `pid`, by its handle, after the resume of the
    process's one thread. The process starts no child before it joins the Job object, so every process
    that it starts joins the Job object too. With `allow_breakaway`, a child that asks to break away
    leaves the Job object. A failed call raises `OSError` with the Windows error."""
    job = _kernel32().CreateJobObjectW(None, None)
    _check(job)
    try:
        limits = _ExtendedLimits()
        breakaway = _JOB_OBJECT_LIMIT_BREAKAWAY_OK if allow_breakaway else 0
        limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | breakaway
        _check(
            _kernel32().SetInformationJobObject(
                job, _EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
            )
        )
        _assign(job, pid)
        _resume(pid)
    except OSError:
        close_job(job)
        raise
    return job


def end_job(job: int, exit_status: int) -> None:
    """End every process of the Job object `job` at once, each with `exit_status`."""
    _check(_kernel32().TerminateJobObject(job, exit_status))


def active_processes(job: int) -> int:
    """The number of processes that the Job object `job` still holds."""
    accounting = _BasicAccounting()
    _check(
        _kernel32().QueryInformationJobObject(
            job, _BASIC_ACCOUNTING_INFORMATION, ctypes.byref(accounting), ctypes.sizeof(accounting), None
        )
    )
    return accounting.ActiveProcesses


def close_job(job: int) -> None:
    """Close the handle `job`. The close of the last handle ends every process that the Job object
    still holds."""
    _check(_kernel32().CloseHandle(job))


def _assign(job: int, pid: int) -> None:
    process = _kernel32().OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
    _check(process)
    try:
        _check(_kernel32().AssignProcessToJobObject(job, process))
    finally:
        _kernel32().CloseHandle(process)


def _resume(pid: int) -> None:
    """Resume the one thread of the suspended process `pid`, whose id `psutil` reads. A failed read of
    the thread raises `OSError`, as a failed Windows call does."""
    try:
        [thread_info] = psutil.Process(pid).threads()
    except (psutil.Error, ValueError) as error:
        raise OSError(f"could not read the one thread of the suspended process {pid}") from error
    thread = _kernel32().OpenThread(_THREAD_SUSPEND_RESUME, False, thread_info.id)
    _check(thread)
    try:
        _check(_kernel32().ResumeThread(thread) != _RESUME_FAILED)
    finally:
        _kernel32().CloseHandle(thread)


def _check(result: int | None) -> None:
    """Raise the last Windows error as `OSError` when `result`, the answer of a call, is 0, False or
    None."""
    assert sys.platform == "win32", "Job objects exist only on Windows"
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())


@cache
def _kernel32() -> ctypes.CDLL:
    """The library `kernel32`, with the types of each function that this module calls, so that a
    handle keeps its 64 bits."""
    assert sys.platform == "win32", "Job objects exist only on Windows"
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, boolean, dword = wintypes.HANDLE, wintypes.BOOL, wintypes.DWORD
    signatures = {
        "CreateJobObjectW": ([ctypes.c_void_p, wintypes.LPCWSTR], handle),
        "SetInformationJobObject": ([handle, ctypes.c_int, ctypes.c_void_p, dword], boolean),
        "QueryInformationJobObject": ([handle, ctypes.c_int, ctypes.c_void_p, dword, ctypes.c_void_p], boolean),
        "AssignProcessToJobObject": ([handle, handle], boolean),
        "TerminateJobObject": ([handle, wintypes.UINT], boolean),
        "OpenProcess": ([dword, boolean, dword], handle),
        "OpenThread": ([dword, boolean, dword], handle),
        "ResumeThread": ([handle], dword),
        "CloseHandle": ([handle], boolean),
    }
    for name, (arguments, answer) in signatures.items():
        function = getattr(kernel32, name)
        function.argtypes, function.restype = arguments, answer
    return kernel32
