"""The systemd origin, the scheduler of Linux and WSL2: the user units of each job in
`SYSTEMD_USER_UNITS`, the state of each loaded job, the loading, unloading and restart of a job, and
the lingering of this user, through `systemctl --user` and `loginctl`. A timed job is a service and a
timer that starts it. The dashboard is a service that systemd keeps running."""

import getpass
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from yesmerge.config import paths
from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import (
    JOB_NAME_VARIABLE,
    JobSettings,
    LoadedJob,
    ScheduledJob,
    error_log_path,
    output_log_path,
    remove_existing,
    wait_until,
)
from yesmerge.models.scheduled_jobs import job_name_of_this_process as job_name_of_this_process
from yesmerge.names import TOOL_NAME
from yesmerge.origins.command import run, unreadable

#: The scheduler's name in a report of the job check.
NAME = "systemd"
_SYSTEMCTL = ("systemctl", "--user")
#: The properties of a unit that `loaded_jobs` reads. `systemctl show` prints the properties of the
#: main process only for a service.
_UNIT_PROPERTIES = ("Id", "UnitFileState", "ActiveState")
_PROCESS_PROPERTIES = ("ExecMainCode", "ExecMainStatus")
#: The `ExecMainCode` of a process that exited by itself, as `waitid` names it. Any other code of a
#: finished process is a signal, and 0 marks a service whose process has not ended yet.
_EXITED = 1
_NOT_ENDED = 0
#: The states of a unit that is stopped or failed. Any other state, such as `activating` while systemd
#: waits to start the dashboard again, keeps the unit's schedule.
_STOPPED_STATES = ("inactive", "failed")
#: launchd waits 10 seconds before it starts a job that exited again. systemd gives up on a service
#: that starts 5 times in 10 seconds, so a pause of 10 seconds keeps the dashboard from that limit.
_RESTART_PAUSE_SECONDS = 10


#: The folder that exists only while systemd runs as the first process of the machine.
_BOOTED_FOLDER = Path("/run/systemd/system")
#: The words of logind's refusal of `loginctl show-user` for a user without a login session and
#: without lingering, such as "Failed to get user: User ID 1001 is not logged in or lingering".
_NO_USER_REFUSAL = "is not logged in or lingering"


def runs() -> bool:
    """Whether systemd runs as the first process of the machine, as `sd_booted` of systemd checks."""
    return _BOOTED_FOLDER.is_dir()


def label(job_name: str) -> str:
    """The name by which `systemctl` finds the service of the job of YesMerge named `job_name`, such
    as `yesmerge-runner`."""
    return f"{TOOL_NAME}-{job_name}"


def _unit(job_name: str, kind: str) -> str:
    return f"{label(job_name)}.{kind}"


def definition_folder() -> Path:
    """The folder from which systemd loads the units of this user."""
    return paths.SYSTEMD_USER_UNITS


def definition_files(job_name: str, folder: Path) -> list[Path]:
    """The service of the job in `folder`, and its timer."""
    return [folder / _unit(job_name, "service"), folder / _unit(job_name, "timer")]


def write(job: ScheduledJob, settings: JobSettings) -> list[Path]:
    """Write the service of the job, and the timer of a timed job, into the folder `definitions` of
    `settings`."""
    service_file, timer_file = definition_files(job.name, settings.definitions)
    service_file.write_text(_service_text(job, settings), encoding="utf-8")
    if job.always_on:
        return [service_file]
    timer_file.write_text(_timer_text(job), encoding="utf-8")
    return [service_file, timer_file]


def _service_text(job: ScheduledJob, settings: JobSettings) -> str:
    environment = settings.job_environment(job) | {JOB_NAME_VARIABLE: job.name}
    lines = [
        "[Unit]",
        f"Description={TOOL_NAME} {' '.join(job.arguments)}",
        "",
        "[Service]",
        # The prefix `:` keeps systemd from reading a `$` of the command as the start of a variable.
        f"ExecStart=:{' '.join(_quoted(word) for word in (str(settings.program), *job.arguments))}",
        f"WorkingDirectory={_escaped(str(settings.working_folder))}",
        *(f"Environment={_quoted(f'{name}={value}')}" for name, value in environment.items()),
        f"StandardOutput=append:{_escaped(str(output_log_path(settings.logs, job.name)))}",
        f"StandardError=append:{_escaped(str(error_log_path(settings.logs, job.name)))}",
        # systemd ends only the job's own process, so that a worker that the runner pass starts in a
        # session of its own outlives the pass, as it does under launchd.
        "KillMode=process",
    ]
    if job.always_on:
        lines += ["Restart=always", f"RestartSec={_RESTART_PAUSE_SECONDS}", "", "[Install]", "WantedBy=default.target"]
    return "\n".join([*lines, ""])


def _timer_text(job: ScheduledJob) -> str:
    if job.interval_seconds is not None:
        # The first pass runs one interval after the load, as `StartInterval` of launchd does.
        schedule = [f"OnActiveSec={job.interval_seconds}", f"OnUnitActiveSec={job.interval_seconds}"]
    else:
        # A start missed while the machine was off runs at the next boot, as launchd runs it at a wake.
        schedule = [f"OnCalendar=*-*-* {job.hour:02}:00:00", "Persistent=true"]
    lines = ["[Unit]", f"Description={TOOL_NAME} {job.schedule}", "", "[Timer]", *schedule]
    return "\n".join([*lines, "", "[Install]", "WantedBy=timers.target", ""])


def _escaped(text: str) -> str:
    """The text with each `%` doubled, because systemd reads `%` as the start of a specifier."""
    return text.replace("%", "%%")


def _quoted(word: str) -> str:
    """The word as one quoted word of a unit file."""
    inner = _escaped(word).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{inner}"'


def install(job: ScheduledJob, settings: JobSettings, timeout: float) -> list[Path]:
    """Write the units of the job, enable its timer, or the service of an always-on job, and start it
    again, so that a changed unit takes effect."""
    written = write(job, settings)
    run((*_SYSTEMCTL, "daemon-reload"), timeout)
    started = written[-1].name
    run((*_SYSTEMCTL, "enable", started), timeout)
    run((*_SYSTEMCTL, "restart", started), timeout)
    if job.name not in loaded_jobs(timeout):
        raise YesMergeError(f"`systemctl --user restart {started}` returned, and systemd has not loaded the job")
    return written


def remove(job_name: str, timeout: float) -> list[Path]:
    """Stop and disable the units of the job, remove them from `definition_folder` with the stamp
    that systemd keeps of a timer with `Persistent=true`, and let systemd read the folder again.
    Return the removed files."""
    existing = [path for path in definition_files(job_name, definition_folder()) if path.exists()]
    if not existing:
        return []
    run((*_SYSTEMCTL, "disable", "--now", *(path.name for path in existing)), timeout)
    for timer in (path.name for path in existing if path.suffix == ".timer"):
        (paths.SYSTEMD_USER_TIMER_STAMPS / f"stamp-{timer}").unlink(missing_ok=True)
    removed = remove_existing(existing)
    run((*_SYSTEMCTL, "daemon-reload"), timeout)
    return removed


def loaded_jobs(timeout: float) -> dict[str, LoadedJob]:
    """Each job of YesMerge whose schedule can start it again, by the job's name, as `_loaded_job`
    reads it. Reads only the jobs whose service file stands in `definition_folder`."""
    prefix = f"{TOOL_NAME}-"
    names = sorted(
        path.name.removeprefix(prefix).removesuffix(".service")
        for path in definition_folder().glob(_unit("*", "service"))
    )
    if not names:
        return {}
    units = [unit for name in names for unit in (_unit(name, "service"), _unit(name, "timer"))]
    command = (*_SYSTEMCTL, "show", f"--property={','.join((*_UNIT_PROPERTIES, *_PROCESS_PROPERTIES))}", *units)
    states = parse_unit_states(run(command, timeout), command)
    jobs = {name: _loaded_job(states[_unit(name, "service")], states[_unit(name, "timer")]) for name in names}
    return {name: job for name, job in jobs.items() if job is not None}


def _loaded_job(service: dict[str, str], timer: dict[str, str]) -> LoadedJob | None:
    """The job of the service and the timer, None when its schedule cannot start it again. The
    schedule is the timer of a timed job and the service of the dashboard, whose timer systemd does
    not find. The schedule counts when it is enabled, and neither stopped nor failed. Both states
    count, because a unit that a person started by hand is active and not enabled, and is gone after
    a restart."""
    schedule = timer if timer["UnitFileState"] else service
    if schedule["UnitFileState"] != "enabled" or schedule["ActiveState"] in _STOPPED_STATES:
        return None
    return LoadedJob(running=service["ActiveState"] == "active", last_exit_status=_exit_status(service))


def parse_unit_states(output: str, command: tuple[str, ...]) -> dict[str, dict[str, str]]:
    """The properties of each unit of `systemctl show`, by the unit's `Id`: one block of `name=value`
    lines per unit in any order, the blocks separated by a blank line. A unit that does not exist
    has a block too, with an empty `UnitFileState`."""
    states: dict[str, dict[str, str]] = {}
    for block in output.strip().split("\n\n"):
        properties = {name: value for name, _, value in (line.partition("=") for line in block.splitlines())}
        service = properties.get("Id", "").endswith(".service")
        if not {*_UNIT_PROPERTIES, *(_PROCESS_PROPERTIES if service else ())} <= set(properties):
            raise unreadable(command, block)
        states[properties["Id"]] = properties
    return states


def _exit_status(service: dict[str, str]) -> int | None:
    """The exit status of the service's last process, negative for the signal that ended it, and
    None while no process has ended."""
    code = int(service["ExecMainCode"])
    status = int(service["ExecMainStatus"])
    if code == _NOT_ENDED:
        return None
    return status if code == _EXITED else -status


@contextmanager
def paused(job: ScheduledJob, wait_seconds: float, timeout: float) -> Generator[None]:
    """Stop the timer of a timed job and wait until its service is inactive, or stop the service of an
    always-on job, such as the dashboard. Start the same unit again on exit. A service that runs past
    `wait_seconds` raises."""
    service = _unit(job.name, "service")
    schedule = service if job.always_on else _unit(job.name, "timer")
    run((*_SYSTEMCTL, "stop", schedule), timeout)
    try:
        wait_until(lambda: _stopped(service, timeout), wait_seconds, f"the end of {service}")
        yield
    finally:
        run((*_SYSTEMCTL, "start", schedule), timeout)


def _stopped(service: str, timeout: float) -> bool:
    """Whether the service is stopped or failed."""
    state = run((*_SYSTEMCTL, "show", "--property=ActiveState", "--value", service), timeout)
    return state.strip() in _STOPPED_STATES


def restart(job_name: str, timeout: float) -> None:
    """End the service's running process, when it has one, then start the service again."""
    run((*_SYSTEMCTL, "restart", _unit(job_name, "service")), timeout)


def enable_lingering(timeout: float) -> str | None:
    """Let systemd run this user's jobs after a restart, before any login. Return the command that the
    human runs when this user may not enable it, and None when lingering is on. `enable-linger` needs
    a login session even when lingering is on. When logind refuses `show-user` for a user without a
    login session and without lingering, systemd runs no user manager, so `systemctl --user` cannot
    reach one: raise an error that names the command. Raise every other failure of `show-user` as it
    is, such as the error of a machine where systemd does not run."""
    user = getpass.getuser()
    command = f"sudo loginctl enable-linger {user}"
    try:
        lingering = run(("loginctl", "show-user", user, "--property=Linger", "--value"), timeout)
    except YesMergeError as error:
        if _NO_USER_REFUSAL not in str(error):
            raise
        raise YesMergeError(
            f"systemd runs no user manager for {user}, because {user} has no login session and lingering is "
            f"off; run `{command}`, then run this command again"
        ) from error
    if lingering == "yes":
        return None
    try:
        run(("loginctl", "enable-linger"), timeout)
    except YesMergeError:
        return command
    return None
