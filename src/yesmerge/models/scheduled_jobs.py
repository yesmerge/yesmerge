"""The scheduled jobs of `yesmerge service install` as every scheduler sees them: a job, the settings
that the jobs share, and the state of a loaded job."""

import os
import time
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from yesmerge.models import YesMergeError

#: The variable that names the job of a process that systemd or the Task Scheduler starts, such as
#: `runner`. launchd names the job through its own variable instead.
JOB_NAME_VARIABLE = "YESMERGE_JOB"
#: How often `wait_until` tests its condition.
_POLL_SECONDS = 1.0


class ScheduledJob(BaseModel):
    """One job: its name, the `yesmerge` arguments it runs, and when the scheduler runs it. A daily
    job runs at minute 0 of its local hour. A repeated job runs every `interval_seconds`. An always-on
    job runs from its load on, and the scheduler starts it again whenever it exits."""

    model_config = ConfigDict(frozen=True)

    name: str
    arguments: tuple[str, ...]
    hour: int | None = None
    always_on: bool = False
    interval_seconds: int | None = None
    #: The job runs with the installing shell's PATH, which the workers it starts inherit.
    shell_path: bool = False

    @property
    def schedule(self) -> str:
        if self.always_on:
            return "always"
        if self.interval_seconds is not None:
            return f"every {self.interval_seconds} seconds"
        return f"every day at {self.hour:02}:00"


class JobSettings(BaseModel):
    """What every job shares: the tool's command that it runs, its working folder, its environment,
    the folder of its output, and the folder into which the scheduler writes its definition."""

    model_config = ConfigDict(frozen=True)

    program: Path
    working_folder: Path
    environment: dict[str, str]
    logs: Path
    definitions: Path

    def job_environment(self, job: ScheduledJob) -> dict[str, str]:
        """The environment of the job: the shared one, with the installing shell's PATH for a job that
        runs with it."""
        return self.environment | ({"PATH": self._shell_path()} if job.shell_path else {})

    def _shell_path(self) -> str:
        """The installing shell's PATH, with the folder of the tool's command first, so that the
        workers of the runner find the installed tool by its name."""
        return os.pathsep.join(dict.fromkeys([str(self.program.parent), *os.environ["PATH"].split(os.pathsep)]))


class LoadedJob(BaseModel):
    """One job that the scheduler has loaded, so that its schedule can start it again: whether a
    process of the job runs now, and the exit status of its last process. A negative status is the
    signal that ended the process, such as -9, and None stands for a status that the scheduler does
    not know."""

    model_config = ConfigDict(frozen=True)

    running: bool
    last_exit_status: int | None


def output_log_path(logs: Path, job_name: str) -> Path:
    """The file in the folder `logs` into which the scheduler writes the standard output of the job."""
    return logs / f"{job_name}.out.log"


def error_log_path(logs: Path, job_name: str) -> Path:
    """The file in the folder `logs` into which the scheduler writes the standard error of the job."""
    return logs / f"{job_name}.err.log"


def remove_existing(files: list[Path]) -> list[Path]:
    """Remove each file of `files` that exists, and return the removed files."""
    removed = [path for path in files if path.exists()]
    for path in removed:
        path.unlink()
    return removed


def job_name_of_this_process() -> str | None:
    """The name of the job of YesMerge that systemd or the Task Scheduler started this process for, or
    None outside such a job."""
    return os.environ.get(JOB_NAME_VARIABLE)


class WaitPassedError(YesMergeError):
    """A wait of `wait_until` passed its limit, such as for a runner pass that still runs."""


def wait_until(settled: Callable[[], bool], wait_seconds: float, waited_for: str) -> None:
    """Return once `settled` holds, tested every second for at most `wait_seconds`. Raise
    `WaitPassedError` that names `waited_for`, such as "the end of the runner's process", when the wait
    passes."""
    deadline = time.monotonic() + wait_seconds
    while not settled():
        if time.monotonic() >= deadline:
            raise WaitPassedError(f"{waited_for} did not come within {wait_seconds:g} seconds")
        time.sleep(_POLL_SECONDS)
