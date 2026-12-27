"""The programs that a test starts on macOS, Linux and Windows alike: a fake program that a lookup on
the PATH finds, a command that runs Python source, and a detached process. Each runs with the Python
of the test run, because Windows has no `sh` and starts no shell script by itself."""

import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Generator
from pathlib import Path

import psutil

from yesmerge.platform import project_shell

#: The suffix of the batch file that starts a fake program on Windows. Windows finds a program on the
#: PATH only by a suffix of `PATHEXT`, such as `.exe` or `.cmd`.
WINDOWS_PROGRAM_SUFFIX = ".cmd"
#: The signal that ends a process at once: SIGKILL on POSIX. Windows has no SIGKILL, and `os.kill`
#: with SIGTERM ends the process there at once.
KILL_SIGNAL = getattr(signal, "SIGKILL", signal.SIGTERM)
#: The program file of the Python that runs the tests. On Windows, the `sys.executable` of a virtual
#: environment is a launcher that starts this file as its child, so a process that `sys.executable`
#: starts is two processes there.
PYTHON_PROGRAM = psutil.Process().exe()
#: The Python source of a process that sleeps for ten minutes.
SLEEPER = "import time; time.sleep(600)"
#: The Python source of a process that ignores SIGTERM and sleeps until a kill ends it.
SLEEPER_THAT_IGNORES_SIGTERM = (
    "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nwhile True: time.sleep(1)"
)
#: The Python source that prints the OS priority of its process and then that of a child, as `psutil`
#: reads them: the niceness on POSIX, and the priority class on Windows.
PRIORITIES_OF_A_FAMILY = (
    "import psutil, subprocess, sys\n"
    "print(int(psutil.Process().nice()), flush=True)\n"
    "subprocess.run([sys.executable, '-c', 'import psutil; print(int(psutil.Process().nice()))'], check=True)\n"
)
#: How often `wait_for_text` reads its file.
TEXT_POLL_SECONDS = 0.05
#: The priority classes of Windows that a run takes. YesMerge starts a run at low priority in the
#: below-normal class.
IDLE_PRIORITY_CLASS, BELOW_NORMAL_PRIORITY_CLASS, NORMAL_PRIORITY_CLASS = 0x40, 0x4000, 0x20
#: The Python source that starts the Python program of its first argument on the Python source of its
#: second argument, in a new session with no standard streams, and prints the pid of the new process.
_DETACHED_START = (
    "import subprocess, sys\n"
    "child = subprocess.Popen([sys.argv[1], '-c', sys.argv[2]], start_new_session=True,\n"
    "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
    "print(child.pid)\n"
)


def python_command(source: str, *arguments: str) -> list[str]:
    """The command that runs the Python `source`, with `arguments` as `sys.argv[1:]`."""
    return [sys.executable, "-c", source, *arguments]


def write_program(folder: Path, name: str, source: str) -> Path:
    """Write into `folder` a program `name` that runs the Python `source`, and return the path that
    starts it: an executable file `name` on POSIX, and the batch file `name.cmd` beside `name.py` on
    Windows. A lookup on the PATH finds the program by `name` on each platform."""
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        program = folder / name
        program.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
        program.chmod(0o755)
        return program
    (folder / f"{name}.py").write_text(source, encoding="utf-8")
    program = folder / f"{name}{WINDOWS_PROGRAM_SUFFIX}"
    program.write_text(f'@"{sys.executable}" "%~dp0{name}.py" %*\r\n', encoding="utf-8")
    return program


def detached_process(folder: Path, source: str) -> Generator[int]:
    """Run the Python `source` in `folder` as a process whose parent has exited, as a server that a
    session starts with `nohup` is, yield its pid, and end it at the end if it still runs."""
    started = subprocess.run(
        python_command(_DETACHED_START, PYTHON_PROGRAM, source), cwd=folder, capture_output=True, text=True, check=True
    )
    pid = int(started.stdout)
    yield pid
    # Windows raises a plain `OSError` for a pid that no process holds any more.
    with contextlib.suppress(OSError):
        os.kill(pid, KILL_SIGNAL)


def ends_within(pid: int, seconds: float) -> bool:
    """Whether the process `pid` has ended, or ends within `seconds`. Windows ends the processes of a
    closed Job object a moment after the close."""
    try:
        psutil.Process(pid).wait(timeout=seconds)
    except psutil.NoSuchProcess:
        return True
    except psutil.TimeoutExpired:
        return False
    return True


def wait_for_text(file: Path, seconds: float) -> None:
    """Wait until a program has written text to `file`, and fail the test when `file` holds none after
    `seconds`."""
    deadline = time.monotonic() + seconds
    while not file.is_file() or not file.read_text(encoding="utf-8"):
        assert time.monotonic() < deadline, f"no program wrote to {file} within {seconds} s"
        time.sleep(TEXT_POLL_SECONDS)


def has_run_priority(priority: int, own: int, low_priority: bool) -> bool:
    """Whether a process of `priority`, which a process of `own` started, has the priority of a run
    with or without `low_priority`. On POSIX, a run at low priority has a higher niceness than its
    starter. On Windows, it has the below-normal class, also when its starter has that class, such as
    a test run of `yesmerge evidence run`. Every other run on Windows has the normal class, or its
    starter's class when that class is idle or below normal, as `CreateProcess` gives it."""
    if sys.platform == "win32":
        inherited = own if own in (IDLE_PRIORITY_CLASS, BELOW_NORMAL_PRIORITY_CLASS) else NORMAL_PRIORITY_CLASS
        return priority == (BELOW_NORMAL_PRIORITY_CLASS if low_priority else inherited)
    return (priority > own) == low_priority


def process_runs(pid: int) -> bool:
    """Whether the process `pid` still runs. A process that ended and that its parent has not reaped
    yet counts as ended."""
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


#: The `PATH` of POSIX that holds the shell's own tools, such as `cat`.
POSIX_SHELL_TOOLS_PATH = "/usr/bin:/bin"


def shell_script_command(script: Path, *arguments: str) -> list[str]:
    """The command that runs the shell script `script` with `arguments`, as Claude Code runs a hook
    command: through `sh` on POSIX, and through Git Bash on Windows."""
    if sys.platform != "win32":
        return ["/bin/sh", str(script), *arguments]
    return [project_shell()[0], script.as_posix(), *arguments]


def shell_tools_path() -> str:
    """A `PATH` that holds the shell's own tools, such as `cat`, and no `yesmerge`. On Windows it is the
    `usr/bin` folder of Git for Windows, which Git Bash reads as `/usr/bin`."""
    if sys.platform != "win32":
        return POSIX_SHELL_TOOLS_PATH
    return str(Path(project_shell()[0]).parents[1] / "usr" / "bin")
