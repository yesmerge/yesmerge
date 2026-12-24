"""The launchd origin, the scheduler of macOS: the property list of each job in `LAUNCH_AGENTS`, the
jobs loaded in this user's domain, and the loading, unloading and restart of a job, through
`launchctl`."""

import os
import plistlib
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from yesmerge.config import paths
from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import (
    JobSettings,
    LoadedJob,
    ScheduledJob,
    error_log_path,
    output_log_path,
    remove_existing,
    wait_until,
)
from yesmerge.names import TOOL_NAME
from yesmerge.origins.command import run, unreadable

#: The scheduler's name in a report of the job check.
NAME = "launchd"
#: The start of the label of each job of YesMerge, which the job's name ends.
LABEL_PREFIX = f"com.{TOOL_NAME}."
#: The variable in which launchd names the label of the job of the process that it starts.
SERVICE_NAME_VARIABLE = "XPC_SERVICE_NAME"
_LIST = ("launchctl", "list")
_LIST_HEADER = ["PID", "Status", "Label"]
#: What `launchctl list` prints in place of a pid or a status that it does not know.
_NO_VALUE = "-"
#: `launchctl bootout` returns once it has signalled the job, and launchd keeps the label until the
#: job's process exits. A `bootstrap` of a label launchd still holds fails.
_UNLOAD_WAIT_SECONDS = 10.0
_UNLOAD_POLL_SECONDS = 0.1


def label(job_name: str) -> str:
    """The label of the job of YesMerge named `job_name`, such as `com.yesmerge.runner`."""
    return f"{LABEL_PREFIX}{job_name}"


def definition_folder() -> Path:
    """The one folder from which launchd loads a user's jobs at login."""
    return paths.LAUNCH_AGENTS


def definition_files(job_name: str, folder: Path) -> list[Path]:
    """The property list of the job in `folder`."""
    return [folder / f"{label(job_name)}.plist"]


def write(job: ScheduledJob, settings: JobSettings) -> list[Path]:
    """Write the property list of the job into the folder `definitions` of `settings`."""
    path = definition_files(job.name, settings.definitions)[0]
    property_list = {
        "Label": label(job.name),
        "ProgramArguments": [str(settings.program), *job.arguments],
        "WorkingDirectory": str(settings.working_folder),
        "EnvironmentVariables": settings.job_environment(job),
        **_launch_keys(job),
        "StandardOutPath": str(output_log_path(settings.logs, job.name)),
        "StandardErrorPath": str(error_log_path(settings.logs, job.name)),
    }
    path.write_bytes(plistlib.dumps(property_list))
    return [path]


def _launch_keys(job: ScheduledJob) -> dict[str, object]:
    """The keys of the property list that say when launchd runs the job."""
    if job.always_on:
        return {"RunAtLoad": True, "KeepAlive": True}
    if job.interval_seconds is not None:
        return {"StartInterval": job.interval_seconds, "RunAtLoad": False}
    # launchd reads a key missing from the interval as every value of that key. When the Mac sleeps
    # through one or more of the job's times, launchd runs the job once when the Mac wakes.
    # `StartInterval` skips an interval that passes during sleep.
    return {"StartCalendarInterval": {"Hour": job.hour, "Minute": 0}, "RunAtLoad": False}


def install(job: ScheduledJob, settings: JobSettings, timeout: float) -> list[Path]:
    """Write the property list of the job, and load the job after unloading the job of the same label."""
    written = write(job, settings)
    job_label = label(job.name)
    _unload(job_label, timeout)
    bootstrap(written[0], timeout)
    if job_label not in loaded_labels(timeout):
        raise YesMergeError(f"`launchctl bootstrap` of {written[0]} returned, and launchd has not loaded {job_label}")
    return written


def remove(job_name: str, timeout: float) -> list[Path]:
    """Unload the job, then remove its property list from `definition_folder`. Return the removed files."""
    _unload(label(job_name), timeout)
    return remove_existing(definition_files(job_name, definition_folder()))


@contextmanager
def paused(job: ScheduledJob, wait_seconds: float, timeout: float) -> Generator[None]:
    """Unload the loaded job, after its running process ends, and load it again from its property list
    on exit. An always-on job, such as the dashboard, has a process that never ends, so the unload ends
    it. A process that runs past `wait_seconds` raises, and the job stays loaded."""
    if not job.always_on:
        wait_until(lambda: not _runs(job.name, timeout), wait_seconds, f"the end of the process of {label(job.name)}")
    _unload(label(job.name), timeout)
    try:
        yield
    finally:
        bootstrap(definition_files(job.name, definition_folder())[0], timeout)


def _runs(job_name: str, timeout: float) -> bool:
    """Whether a process of the job runs now."""
    loaded = loaded_jobs(timeout).get(job_name)
    return loaded is not None and loaded.running


def _unload(job_label: str, timeout: float) -> None:
    """Unload the job when it is loaded, then wait until launchd has dropped its label."""
    if job_label not in loaded_labels(timeout):
        return
    bootout(job_label, timeout)
    deadline = time.monotonic() + _UNLOAD_WAIT_SECONDS
    while job_label in loaded_labels(timeout):
        if time.monotonic() >= deadline:
            raise YesMergeError(f"launchd still holds {job_label} {_UNLOAD_WAIT_SECONDS:g} s after `launchctl bootout`")
        time.sleep(_UNLOAD_POLL_SECONDS)


def loaded_labels(timeout: float) -> set[str]:
    """The label of every job loaded in the caller's domain, as `launchctl list` prints them."""
    return set(parse_loaded_jobs(run(_LIST, timeout)))


def loaded_jobs(timeout: float) -> dict[str, LoadedJob]:
    """Every job of YesMerge loaded in the caller's domain, by the job's name. That domain is the GUI
    domain, which `bootstrap` and `bootout` target, only when the caller runs in the desktop login
    session, and not over SSH. `launchctl print` names its domain, and its manual says its output
    may change with any release."""
    return {
        job_label.removeprefix(LABEL_PREFIX): job
        for job_label, job in parse_loaded_jobs(run(_LIST, timeout)).items()
        if job_label.startswith(LABEL_PREFIX)
    }


def bootstrap(property_list: Path, timeout: float) -> None:
    """Load the job of the property list into this user's GUI domain."""
    run(("launchctl", "bootstrap", gui_domain(), str(property_list)), timeout)


def bootout(job_label: str, timeout: float) -> None:
    """Unload the job. launchd keeps its label until the job's process has exited."""
    run(("launchctl", "bootout", f"{gui_domain()}/{job_label}"), timeout)


def parse_loaded_jobs(output: str) -> dict[str, LoadedJob]:
    """The jobs of `launchctl list` by their labels: a header line, then one line per job with its
    pid, its last exit status and its label, separated by tabs."""
    header, *lines = output.splitlines()
    if header.split() != _LIST_HEADER:
        raise unreadable(_LIST, header)
    jobs: dict[str, LoadedJob] = {}
    for line in lines:
        fields = line.split("\t")
        if len(fields) != len(_LIST_HEADER):
            raise unreadable(_LIST, line)
        pid, status, job_label = fields
        try:
            jobs[job_label] = LoadedJob(running=_number(pid) is not None, last_exit_status=_number(status))
        except ValueError as error:
            raise unreadable(_LIST, line) from error
    return jobs


def _number(field: str) -> int | None:
    return None if field == _NO_VALUE else int(field)


def gui_domain() -> str:
    """This user's GUI domain, which `bootstrap` and `bootout` target."""
    return f"gui/{os.getuid()}"


def restart(job_name: str, timeout: float) -> None:
    """End the job's running process, when it has one, then start the job again."""
    run(("launchctl", "kickstart", "-k", f"{gui_domain()}/{label(job_name)}"), timeout)


def job_name_of_this_process() -> str | None:
    """The name of the job of YesMerge that launchd started this process for, or None outside such a
    job."""
    service_name = os.environ.get(SERVICE_NAME_VARIABLE, "")
    return service_name.removeprefix(LABEL_PREFIX) if service_name.startswith(LABEL_PREFIX) else None
