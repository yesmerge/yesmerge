"""`yesmerge service install` and `yesmerge service uninstall`: the scheduled jobs, `yesmerge backup`
every day at 03:00 local time, the dashboard server always and a runner's pass every 300 seconds,
under launchd on macOS, under systemd on Linux and WSL2, and under the Task Scheduler on Windows. In
WSL2 the Task Scheduler of Windows also keeps the distribution running, so that systemd runs the jobs
while no terminal is open."""

import os
import time
from collections.abc import Generator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from pathlib import Path
from typing import Protocol

from yesmerge.config import load_machine_config
from yesmerge.domain.guard.state import TOOL_COMMAND
from yesmerge.domain.runner import PASS_INTERVAL
from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import JobSettings, LoadedJob, ScheduledJob, remove_existing
from yesmerge.names import TOOL_NAME
from yesmerge.origins import git, launchd, systemd, task_scheduler
from yesmerge.platform import REQUIRED_PROGRAMS, Platform, current_platform, program_on_path
from yesmerge.store.connection import (
    DATABASE_PATH_VARIABLE,
    DatabaseOperationalError,
    database_path,
    open_database,
    take_lock,
)
from yesmerge.store.logs import log_folder
from yesmerge.store.projects import registered_project

#: The lock that `install` and `uninstall` hold from their first unload to their last load, and that
#: the install of a release holds, by the deploy of `scripts/release.py` or by `yesmerge upgrade`.
MOVE_LOCK = Path.home() / ".local/state" / f".{TOOL_NAME}-move.lock"
RUNNER_JOB_NAME = "runner"
#: The launchd label of the scheduled runner job, which the release script restarts.
RUNNER_LABEL = launchd.label(RUNNER_JOB_NAME)
BACKUP_JOB_NAME = "backup"
DASHBOARD_JOB_NAME = "dashboard"
#: How long an install of a release waits for `MOVE_LOCK`, and, in all, for the running processes of
#: the jobs to end.
PAUSE_WAIT_SECONDS = 300.0
#: The launchd label of the dashboard job, the one dashboard whose runner watchdog runs.
DASHBOARD_LABEL = launchd.label(DASHBOARD_JOB_NAME)
#: The system's own program folders on POSIX, which hold none of the programs the tool calls. A job's
#: PATH ends with them.
_SYSTEM_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
#: The system's own program folders on Windows, below the Windows folder, such as `C:\Windows`. They
#: hold `cmd.exe`, `powershell.exe` and `schtasks.exe`.
_WINDOWS_SYSTEM_PATH = ("System32", ".", "System32/Wbem", "System32/WindowsPowerShell/v1.0")
#: The Windows folder when the variable `SYSTEMROOT` does not name it.
_DEFAULT_WINDOWS_FOLDER = "C:/Windows"
#: The variable by which WSL2 names the distribution of a process, such as `Ubuntu-24.04`.
_DISTRIBUTION_VARIABLE = "WSL_DISTRO_NAME"

#: The jobs that `install` writes. `docs/architecture.md` names each job, and a test checks that.
JOBS = (
    ScheduledJob(name=BACKUP_JOB_NAME, arguments=("backup",), hour=3),
    ScheduledJob(name=DASHBOARD_JOB_NAME, arguments=("dashboard", "serve"), always_on=True),
    ScheduledJob(
        name=RUNNER_JOB_NAME,
        arguments=("runner", "pass"),
        interval_seconds=int(PASS_INTERVAL.total_seconds()),
        shell_path=True,
    ),
)


class Scheduler(Protocol):
    """What `install`, the job check and the watchdog need of a platform's scheduler, such as the
    module `yesmerge.origins.systemd`."""

    @property
    def NAME(self) -> str:  # noqa: N802 -- the module constant `NAME` of each scheduler fills it
        """The scheduler's name in a report of the job check, such as `launchd`."""
        ...

    def label(self, job_name: str) -> str: ...

    def definition_folder(self) -> Path: ...

    def definition_files(self, job_name: str, folder: Path) -> list[Path]: ...

    def write(self, job: ScheduledJob, settings: JobSettings) -> list[Path]: ...

    def install(self, job: ScheduledJob, settings: JobSettings, timeout: float) -> list[Path]: ...

    def remove(self, job_name: str, timeout: float) -> list[Path]: ...

    def loaded_jobs(self, timeout: float) -> dict[str, LoadedJob]: ...

    def restart(self, job_name: str, timeout: float) -> None: ...

    def paused(self, job: ScheduledJob, wait_seconds: float, timeout: float) -> AbstractContextManager[None]: ...

    def job_name_of_this_process(self) -> str | None: ...


#: The scheduler of each platform.
_SCHEDULERS: dict[Platform, Scheduler] = {
    "macos": launchd,
    "linux": systemd,
    "wsl": systemd,
    "windows": task_scheduler,
}


def scheduler() -> Scheduler:
    """The scheduler of this platform: launchd on macOS, systemd on Linux and WSL2, and the Task
    Scheduler on Windows."""
    return _SCHEDULERS[current_platform()]


def job_name_of_this_process() -> str | None:
    """The name of the scheduled job that this process runs, such as `runner`, or None outside such a
    job."""
    return scheduler().job_name_of_this_process()


def install(folder_in_project: Path, definition_folder: Path | None) -> int:
    """Write each job's definition into the scheduler's folder, and load the job into this user's
    scheduler. Each job runs in the primary checkout of the registered project that holds
    `folder_in_project`. With `definition_folder`, write the definitions there and load nothing,
    because the scheduler loads a job only from its own folder. On Linux and WSL2, first let the jobs
    run before any login, or print the command that lets them. In WSL2, also register the task of
    Windows that keeps the distribution running."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = git.primary_checkout(folder_in_project.expanduser().resolve(), timeout)
    with open_database() as connection:
        registered_project(connection, checkout)
    jobs = scheduler()
    settings = _job_settings(checkout, definition_folder or jobs.definition_folder())
    settings.logs.mkdir(parents=True, exist_ok=True)
    settings.definitions.mkdir(parents=True, exist_ok=True)
    if definition_folder is not None:
        for job in JOBS:
            _print_written(job, jobs.write(job, settings))
        return 0
    # Read first, so that a missing name stops the install before it loads a job.
    distribution = _distribution() if current_platform() == "wsl" else None
    if jobs is systemd and (command := systemd.enable_lingering(timeout)) is not None:
        print(f"systemd runs the jobs only while you are logged in; run `{command}` to run them after a restart")
    with move_locked(MOVE_LOCK, timeout):
        for job in JOBS:
            _print_written(job, jobs.install(job, settings, timeout))
            print(f"loaded {jobs.label(job.name)}")
        if distribution is not None:
            _keep_distribution_running(distribution, timeout)
    return 0


def _keep_distribution_running(distribution: str, timeout: float) -> None:
    """Register the task that keeps the WSL2 distribution `distribution` running, and print what the
    step wrote."""
    for path in task_scheduler.keep_running(distribution, timeout):
        print(f"wrote {path}: wsl.exe keeps {distribution} running while you are signed in to Windows")
    print(f"loaded {task_scheduler.label(task_scheduler.keeper_name(distribution))}")


def _distribution() -> str:
    """The name of this WSL2 distribution."""
    distribution = os.environ.get(_DISTRIBUTION_VARIABLE)
    if not distribution:
        raise YesMergeError(f"the variable {_DISTRIBUTION_VARIABLE} does not name this WSL2 distribution")
    return distribution


def _print_written(job: ScheduledJob, written: list[Path]) -> None:
    for path in written:
        print(f"wrote {path}: {TOOL_NAME} {' '.join(job.arguments)}, {job.schedule}")


def uninstall(definition_folder: Path | None) -> int:
    """Unload each job, then remove its definition from the scheduler's folder. In WSL2, also remove
    the task that keeps the distribution running. With `definition_folder`, remove the definitions
    from there and unload nothing."""
    jobs = scheduler()
    if definition_folder is not None:
        for job in JOBS:
            _print_removed(remove_existing(jobs.definition_files(job.name, definition_folder)))
        return 0
    timeout = load_machine_config().call_timeout_seconds
    # Read first, so that a missing name stops the removal before it unloads a job.
    distribution = _distribution() if current_platform() == "wsl" else None
    with move_locked(MOVE_LOCK, timeout):
        for job in JOBS:
            _print_removed(jobs.remove(job.name, timeout))
        if distribution is not None:
            _print_removed(task_scheduler.stop_keeping_running(distribution, timeout))
    return 0


@contextmanager
def jobs_paused() -> Generator[None]:
    """Pause each job of `JOBS` that the scheduler has loaded, with `paused` of the scheduler, and
    resume each paused job on exit. The waits for the running processes to end take at most
    `PAUSE_WAIT_SECONDS` in all."""
    jobs = scheduler()
    timeout = load_machine_config().call_timeout_seconds
    loaded = jobs.loaded_jobs(timeout)
    deadline = time.monotonic() + PAUSE_WAIT_SECONDS
    with ExitStack() as stack:
        for job in (job for job in JOBS if job.name in loaded):
            stack.enter_context(jobs.paused(job, max(0.0, deadline - time.monotonic()), timeout))
        yield


def installed_files() -> list[Path]:
    """Each definition file of a scheduled job that exists in the scheduler's folder. In WSL2, also the
    task XML of the task that keeps the distribution running, when it exists."""
    jobs = scheduler()
    folder = jobs.definition_folder()
    files = [path for job in JOBS for path in jobs.definition_files(job.name, folder)]
    if current_platform() == "wsl":
        keeper = task_scheduler.keeper_name(_distribution())
        files += task_scheduler.definition_files(keeper, task_scheduler.definition_folder())
    return [path for path in files if path.exists()]


def jobs_installed() -> bool:
    """Whether the first definition file of each job of `JOBS` stands in the scheduler's folder. Each
    scheduler writes that file for every job, while a later file can be missing, such as the timer of
    an always-on job under systemd."""
    jobs = scheduler()
    folder = jobs.definition_folder()
    return all(jobs.definition_files(job.name, folder)[0].exists() for job in JOBS)


def _print_removed(removed: list[Path]) -> None:
    for path in removed:
        print(f"removed {path}")


class MoveLockHeldError(YesMergeError):
    """Another run holds `MOVE_LOCK` past the wait of `move_locked`."""


@contextmanager
def move_locked(lock: Path, timeout: float) -> Generator[None]:
    """Hold the lock `MOVE_LOCK` until the block ends, so that no
    second install or uninstall and no install of a release runs meanwhile. A lock not taken
    within `timeout` seconds raises `MoveLockHeldError`, and a `timeout` of 0 tries once."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a", encoding="utf-8") as handle:
        try:
            take_lock(handle, timeout)
        except DatabaseOperationalError as error:
            raise MoveLockHeldError(
                f"another run holds {lock} after {timeout:g} s; run the command again when it ends"
            ) from error
        yield


def _job_settings(checkout: Path, definitions: Path) -> JobSettings:
    """The settings every job shares. The jobs run `TOOL_COMMAND`, with a PATH that finds it and each
    program of the tool that this command's PATH finds. They use this command's database, and their
    output lands in that database's `logs` folder."""
    found: dict[str, Path] = {}
    missing: list[str] = []
    for program in (str(TOOL_COMMAND), *REQUIRED_PROGRAMS):
        location = program_on_path(program)
        if location is None:
            missing.append(program)
        else:
            found[program] = Path(location)
    if missing:
        raise YesMergeError(f"the jobs run {', '.join(missing)}, which the PATH does not find")
    folders = [str(location.parent) for location in found.values()]
    environment = {"PATH": os.pathsep.join(dict.fromkeys([*folders, *_system_path()]))}
    if os.environ.get(DATABASE_PATH_VARIABLE):
        environment[DATABASE_PATH_VARIABLE] = str(database_path().absolute())
    return JobSettings(
        program=TOOL_COMMAND,
        working_folder=checkout,
        environment=environment,
        logs=log_folder().absolute(),
        definitions=definitions,
    )


def _system_path() -> list[str]:
    """The system's own program folders, which end a job's PATH."""
    if current_platform() != "windows":
        return list(_SYSTEM_PATH)
    windows = Path(os.environ.get("SYSTEMROOT", _DEFAULT_WINDOWS_FOLDER))
    return [str(windows / folder) for folder in _WINDOWS_SYSTEM_PATH]
