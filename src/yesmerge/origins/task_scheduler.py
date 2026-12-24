"""The Task Scheduler origin, the scheduler of native Windows: the task of each job in the folder
`TASK_FOLDER` of the Task Scheduler, the state of each registered task, and the registration,
removal and restart of a task, through `schtasks` and the PowerShell module `ScheduledTasks`. Inside
WSL2 it registers the task that keeps the distribution running, through the same programs of Windows.

Each task runs only while its user is signed in, with the logon type `InteractiveToken`, so the
tool stores no password. A task of a job runs the program `JOB_PROGRAM`, which opens no console
window, and that program reads the job's environment and log folder from the job's launch file.

The upgrade task `UPGRADE_TASK` runs a Windows upgrade once, at the next logon of the user who said
yes, as `yesmerge.cli.upgrade` says."""

import ctypes
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from collections.abc import Generator
from contextlib import contextmanager
from ctypes import wintypes
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import JobSettings, LoadedJob, ScheduledJob, remove_existing
from yesmerge.models.scheduled_jobs import job_name_of_this_process as job_name_of_this_process
from yesmerge.names import TOOL_NAME
from yesmerge.origins.command import run, unreadable
from yesmerge.store.connection import STATE_FOLDER

#: The scheduler's name in a report of the job check.
NAME = "Task Scheduler"
#: The folder of the Task Scheduler that holds the task of each job of YesMerge.
TASK_FOLDER = "\\YesMerge\\"
#: The program of each task: the GUI entry point `yesmerge-job` of `pyproject.toml`, which uv installs
#: beside the tool's command.
JOB_PROGRAM = f"{TOOL_NAME}-job.exe"
#: The folder of the task XML and the launch file of each job. A registered task is no file, so the
#: folder keeps the files for the job check and for `JOB_PROGRAM`. The guard refuses a write below the
#: state folder.
TASKS_FOLDER = STATE_FOLDER / "scheduled-tasks"
#: The program of the Task Scheduler. WSL2 runs a program of Windows only by its file name.
_SCHTASKS = "schtasks.exe"
_POWERSHELL = ("powershell.exe", "-NoProfile", "-NonInteractive", "-Command")
#: The name, the state and the last result of each task of `TASK_FOLDER`, as one JSON array. The reads
#: take PowerShell, because `schtasks /Query` names its columns in the language of Windows. The read
#: lists every task and keeps those of the folder, because `Get-ScheduledTask -TaskPath` fails on a
#: folder that does not exist. Any error stops the read, so that PowerShell exits with status 1.
_READ_TASKS = (
    "$ErrorActionPreference = 'Stop'; ConvertTo-Json -Compress -InputObject @(Get-ScheduledTask | "
    f"Where-Object {{ $_.TaskPath -eq '{TASK_FOLDER}' }} | ForEach-Object {{ [pscustomobject]@{{ "
    "Name = $_.TaskName; State = [string]$_.State; "
    "LastTaskResult = [int64]($_ | Get-ScheduledTaskInfo).LastTaskResult } })"
)
#: The state of a task that no trigger starts.
_DISABLED = "Disabled"
#: The state of a task whose action runs.
RUNNING = "Running"
#: The last results by which the Task Scheduler says that the task has no ended run: it has not yet
#: run, or it runs now.
_NO_ENDED_RUN = (0x41303, 0x41301)
_TASK_NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"
#: The time format of a trigger's start, in local time without a zone.
_START_FORMAT = "%Y-%m-%dT%H:%M:%S"
#: The Task Scheduler restarts a task only when the task fails to start, not when its program exits.
#: So a time trigger starts the always-on job again within this interval of any exit. It equals the
#: pass interval of the runner, whose watchdog the dashboard runs.
_ALWAYS_ON_RESTART_SECONDS = 300
#: No time limit for a run of a task.
_NO_TIME_LIMIT = "PT0S"
_SECONDS_PER_MINUTE = 60
#: The name format `NameSamCompatible` of `GetUserNameExW`: the domain or the machine, then the user.
_NAME_SAM_COMPATIBLE = 2
#: The start of the name of the task that keeps a WSL2 distribution running, such as `wsl-Ubuntu`.
_KEEPER_PREFIX = "wsl-"
#: The name of the one-time task of a Windows upgrade. Its process deletes the task.
UPGRADE_TASK = "upgrade"
#: The registry key of the machine's UAC settings, and its value that turns UAC on or off.
_UAC_POLICIES = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
_UAC_SWITCH = "EnableLUA"
#: The program of the keeper task: the console host without a window. A task in the user's desktop
#: session opens a window for a console program, such as `wsl.exe`, unless this host runs it.
_HIDDEN_CONSOLE = "%SystemRoot%\\System32\\conhost.exe"
_HEADLESS = "--headless"
#: The command of the keeper task in the distribution. WSL2 stops a distribution seconds after the last
#: call of `wsl.exe` into it ends, and the jobs of systemd do not count as such a call.
_HOLD_DISTRIBUTION = ("sleep", "infinity")
#: This user as the Task Scheduler names a user, read inside WSL2. PowerShell writes UTF-8, so that a
#: name outside ASCII reads right.
_READ_WINDOWS_USER = (
    "[Console]::OutputEncoding = [Text.Encoding]::UTF8; [Security.Principal.WindowsIdentity]::GetCurrent().Name"
)
#: The program of WSL2 that turns a Linux path into the path by which Windows reads the file.
_WSLPATH = ("wslpath", "-w")
#: Ends each process of Windows whose command line is `{command_line}`, and fails when one still runs.
#: A process that ends on its own meanwhile, such as the second `wsl.exe` of a keeper, is no failure.
_END_PROCESSES = (
    "$ErrorActionPreference = 'Stop'; "
    "$found = {{ Get-CimInstance Win32_Process | Where-Object {{ $_.CommandLine -eq '{command_line}' }} }}; "
    "& $found | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}; "
    "if (& $found) {{ throw 'a process of the keeper task still runs' }}"
)


class TaskLaunch(BaseModel):
    """The launch file of a job: the environment in which `JOB_PROGRAM` runs the job, and the folder of
    the job's two log files. The Task Scheduler starts a task with the user's stored environment, not
    with the environment of `yesmerge service install`."""

    model_config = ConfigDict(frozen=True)

    environment: dict[str, str]
    logs: Path


class _TaskState(BaseModel):
    """One task of `TASK_FOLDER`, as `_READ_TASKS` prints it."""

    name: str = Field(alias="Name")
    state: str = Field(alias="State")
    last_task_result: int = Field(alias="LastTaskResult")


_TASK_LIST = TypeAdapter(list[_TaskState])


class _TaskProgram(BaseModel):
    """What a task runs: its program, the program's arguments and working folder, and the task's
    description. A task of a job has no description of its own: its description names the tool's
    arguments and the job's schedule."""

    model_config = ConfigDict(frozen=True)

    command: str
    arguments: tuple[str, ...]
    working_folder: Path | None = None
    description: str | None = None


def label(job_name: str) -> str:
    """The path of the task of the job of YesMerge named `job_name`, such as `\\YesMerge\\runner`."""
    return f"{TASK_FOLDER}{job_name}"


def definition_folder() -> Path:
    """The folder of the task XML and the launch file of each job."""
    return TASKS_FOLDER


def definition_files(job_name: str, folder: Path) -> list[Path]:
    """The task XML of the job in `folder`, and its launch file."""
    return [folder / f"{job_name}.xml", folder / f"{job_name}.launch.json"]


def write(job: ScheduledJob, settings: JobSettings) -> list[Path]:
    """Write the task XML and the launch file of the job into the folder `definitions` of `settings`."""
    task_file, launch_file = definition_files(job.name, settings.definitions)
    program = _TaskProgram(
        command=str(settings.program.with_name(JOB_PROGRAM)),
        arguments=(job.name, *job.arguments),
        working_folder=settings.working_folder,
    )
    _write_task(task_file, _task(job, _user_id(), program))
    launch = TaskLaunch(environment=settings.job_environment(job), logs=settings.logs)
    launch_file.write_text(launch.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return [task_file, launch_file]


def jobs_registered() -> bool:
    """Whether `yesmerge service install` left the task XML of a job in `definition_folder`, which
    `yesmerge service uninstall` removes. The check reads a folder, because a read of the Task Scheduler
    takes PowerShell, which starts too slowly for the guard."""
    return any(definition_folder().glob("*.xml"))


def read_launch(job_name: str) -> TaskLaunch:
    """The launch file of the job in `definition_folder`. The file is UTF-8 whatever the code page of
    the process that writes it or reads it."""
    path = definition_files(job_name, definition_folder())[1]
    unreadable_launch = f"cannot read the launch file {path} of the job {job_name}"
    try:
        return TaskLaunch.model_validate_json(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise YesMergeError(f"{unreadable_launch}: {error.strerror}") from error
    except ValueError as error:  # a ValidationError or a UnicodeDecodeError
        # The message names only the error's type, because the text of such an error quotes the file.
        raise YesMergeError(f"{unreadable_launch}: {type(error).__name__}") from error


def _write_task(path: Path, task: ElementTree.Element) -> None:
    """Write the task XML into `path` in UTF-16 with its byte order mark, which `schtasks /Create /XML`
    reads."""
    ElementTree.ElementTree(task).write(path, encoding="utf-16", xml_declaration=True)


def _task(job: ScheduledJob, user_id: str, program: _TaskProgram) -> ElementTree.Element:
    """The task of the job, which runs `program` as the user `user_id`."""
    triggers = _triggers(job, user_id)  # first, so that a job without a schedule raises its own error
    task = ElementTree.Element("Task", version="1.2", xmlns=_TASK_NAMESPACE)
    information = ElementTree.SubElement(task, "RegistrationInfo")
    _text(information, "Description", program.description or f"{TOOL_NAME} {' '.join(job.arguments)}, {job.schedule}")
    _text(information, "URI", label(job.name))
    task.append(triggers)
    principal = ElementTree.SubElement(ElementTree.SubElement(task, "Principals"), "Principal", id="Author")
    _text(principal, "UserId", user_id)
    _text(principal, "LogonType", "InteractiveToken")
    _text(principal, "RunLevel", "LeastPrivilege")
    task_settings = ElementTree.SubElement(task, "Settings")
    for name, value in (
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("StartWhenAvailable", "true"),
        ("ExecutionTimeLimit", _NO_TIME_LIMIT),
        ("Enabled", "true"),
    ):
        _text(task_settings, name, value)
    action = ElementTree.SubElement(ElementTree.SubElement(task, "Actions", Context="Author"), "Exec")
    _text(action, "Command", program.command)
    _text(action, "Arguments", subprocess.list2cmdline(program.arguments))
    if program.working_folder is not None:
        _text(action, "WorkingDirectory", str(program.working_folder))
    return task


def _triggers(job: ScheduledJob, user_id: str) -> ElementTree.Element:
    """The triggers of the job. A repeated job runs first one interval after the registration, as
    `StartInterval` of launchd does. A daily job that missed its start runs as soon as it can, by the
    setting `StartWhenAvailable`. The always-on job starts at each logon, and its time trigger starts
    it again after an exit, as the setting `IgnoreNew` lets no second process start."""
    triggers = ElementTree.Element("Triggers")
    now = datetime.now().replace(microsecond=0)  # noqa: DTZ005 -- a trigger's start is local time
    if job.name == UPGRADE_TASK:
        _logon(triggers, user_id)
    elif job.always_on:
        _logon(triggers, user_id)
        _repeated(triggers, now, _ALWAYS_ON_RESTART_SECONDS)
    elif job.interval_seconds is not None:
        _repeated(triggers, now + timedelta(seconds=job.interval_seconds), job.interval_seconds)
    elif job.hour is not None:
        daily = ElementTree.SubElement(triggers, "CalendarTrigger")
        _text(daily, "StartBoundary", now.replace(hour=job.hour, minute=0, second=0).strftime(_START_FORMAT))
        _text(ElementTree.SubElement(daily, "ScheduleByDay"), "DaysInterval", "1")
    else:
        raise YesMergeError(f"the job {job.name} has no schedule")
    return triggers


def _logon(triggers: ElementTree.Element, user_id: str) -> None:
    """A trigger at each logon of the user `user_id`."""
    ElementTree.SubElement(ElementTree.SubElement(triggers, "LogonTrigger"), "UserId").text = user_id


def _repeated(triggers: ElementTree.Element, start: datetime, interval_seconds: int) -> None:
    """A time trigger from `start` on, repeated every `interval_seconds` without an end."""
    if interval_seconds % _SECONDS_PER_MINUTE:
        raise YesMergeError(f"the Task Scheduler repeats a task in whole minutes, not every {interval_seconds} s")
    trigger = ElementTree.SubElement(triggers, "TimeTrigger")
    _text(ElementTree.SubElement(trigger, "Repetition"), "Interval", f"PT{interval_seconds // _SECONDS_PER_MINUTE}M")
    _text(trigger, "StartBoundary", start.strftime(_START_FORMAT))


def _text(parent: ElementTree.Element, tag: str, text: str) -> None:
    ElementTree.SubElement(parent, tag).text = text


@cache
def _user_id() -> str:
    """This user as the Task Scheduler names a user, such as `DESKTOP-1\\me`, from `GetUserNameExW`. The
    variable `USERDOMAIN` can name another domain, such as `WORKGROUP` in a session of SSH."""
    assert sys.platform == "win32", "the Task Scheduler exists only on Windows"
    secur32 = ctypes.WinDLL("secur32", use_last_error=True)
    size = wintypes.ULONG(0)
    secur32.GetUserNameExW(_NAME_SAM_COMPATIBLE, None, ctypes.byref(size))
    name = ctypes.create_unicode_buffer(size.value)
    if not secur32.GetUserNameExW(_NAME_SAM_COMPATIBLE, name, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    return name.value


def install(job: ScheduledJob, settings: JobSettings, timeout: float) -> list[Path]:
    """Write the files of the job, end the running process of the job's old task, register the task
    over the old one, and start an always-on job at once."""
    program = settings.program.with_name(JOB_PROGRAM)
    if not program.is_file():
        raise YesMergeError(f"the tasks run {program}, which does not exist; install the tool again with uv")
    written = write(job, settings)
    _register(job, str(written[0]), timeout)
    return written


def _register(job: ScheduledJob, task_file: str, timeout: float) -> None:
    """End the running process of the job's old task, register the task of `task_file` over the old
    one, and start an always-on job at once. `task_file` is the path by which Windows reads the file."""
    _end_running(job.name, _task_states(timeout), timeout)
    run((_SCHTASKS, "/Create", "/XML", task_file, "/TN", label(job.name), "/F"), timeout)
    if job.always_on:
        run((_SCHTASKS, "/Run", "/TN", label(job.name)), timeout)
    if job.name not in _loaded_tasks(timeout):
        raise YesMergeError(
            f"`schtasks /Create` of {task_file} returned, and the Task Scheduler has not loaded the job"
        )


def install_upgrade_task(command: tuple[str, ...], timeout: float) -> None:
    """Register the upgrade task, which runs `command` without a window at the next logon of this user.
    The task XML goes to a temporary folder, because `jobs_registered` counts each task XML of
    `definition_folder` as a job."""
    job = ScheduledJob(name=UPGRADE_TASK, arguments=())
    program = _TaskProgram(
        description=f"{TOOL_NAME} installs a new release at the next sign-in",
        command=_HIDDEN_CONSOLE,
        arguments=(_HEADLESS, *command),
    )
    with tempfile.TemporaryDirectory() as folder:
        task_file = Path(folder) / f"{UPGRADE_TASK}.xml"
        _write_task(task_file, _task(job, _user_id(), program))
        _register(job, str(task_file), timeout)


def elevated() -> bool:
    """Whether this process runs with the token of an administrator that UAC elevated. A task that such a
    process registers belongs to the group Administrators, so the task's own run, with the user's
    limited token, cannot delete it. With UAC off, as on a hosted runner of GitHub, an administrator
    has no limited token, so the task's run holds the token that registered the task."""
    assert sys.platform == "win32", "UAC exists only on Windows"
    return bool(ctypes.windll.shell32.IsUserAnAdmin()) and uac_on()


def uac_on() -> bool:
    """Whether UAC runs: the value `_UAC_SWITCH` of the key `_UAC_POLICIES` is not 0. Windows runs UAC
    when the value is missing."""
    assert sys.platform == "win32", "UAC exists only on Windows"
    import winreg  # noqa: PLC0415 -- the module exists only on Windows

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _UAC_POLICIES) as key:
            switch = winreg.QueryValueEx(key, _UAC_SWITCH)[0]
    except FileNotFoundError:
        return True
    return switch != 0


def upgrade_task_state(timeout: float) -> str | None:
    """The state of the upgrade task, such as `Ready` or `Running`, or None when no such task exists."""
    state = _task_states(timeout).get(UPGRADE_TASK)
    return None if state is None else state.state


def start_upgrade_task(timeout: float) -> None:
    """Run the upgrade task at once."""
    run((_SCHTASKS, "/Run", "/TN", label(UPGRADE_TASK)), timeout)


def delete_upgrade_task(timeout: float) -> None:
    """Delete the upgrade task. The deletion leaves the task's running action as it is, so the process
    of the upgrade can delete its own task."""
    run((_SCHTASKS, "/Delete", "/TN", label(UPGRADE_TASK), "/F"), timeout)


def keeper_name(distribution: str) -> str:
    """The name of the task that keeps the WSL2 distribution `distribution` running, such as
    `wsl-Ubuntu`."""
    return f"{_KEEPER_PREFIX}{distribution}"


def keep_running(distribution: str, timeout: float) -> list[Path]:
    """Inside the WSL2 distribution `distribution`, write and register the task that keeps the
    distribution running, and start it at once. Return the written task XML. The task runs a hidden
    `wsl.exe` that holds the distribution, at each logon of this Windows user and again within 300
    seconds of any exit, such as after `wsl --shutdown`."""
    job = ScheduledJob(name=keeper_name(distribution), arguments=(), always_on=True)
    program = _TaskProgram(
        description=f"{TOOL_NAME} keeps the WSL2 distribution {distribution} running for its scheduled jobs",
        command=_HIDDEN_CONSOLE,
        arguments=(_HEADLESS, *_keeper_command(distribution)),
    )
    task_file = definition_files(job.name, definition_folder())[0]
    task_file.parent.mkdir(parents=True, exist_ok=True)
    _write_task(task_file, _task(job, run((*_POWERSHELL, _READ_WINDOWS_USER), timeout), program))
    _end_keeper(distribution, timeout)
    _register(job, run((*_WSLPATH, str(task_file)), timeout), timeout)
    return [task_file]


def stop_keeping_running(distribution: str, timeout: float) -> list[Path]:
    """Inside the WSL2 distribution `distribution`, delete the task that keeps the distribution running,
    end its `wsl.exe`, and then remove the task XML, so that a failed end leaves the file for a second
    removal. Return the removed task XML."""
    _unregister(keeper_name(distribution), timeout)
    _end_keeper(distribution, timeout)
    return remove_existing(definition_files(keeper_name(distribution), definition_folder()))


def _keeper_command(distribution: str) -> tuple[str, ...]:
    """The command of Windows that the keeper task of `distribution` runs without a window."""
    return ("wsl.exe", "--distribution", distribution, "--exec", *_HOLD_DISTRIBUTION)


def _end_keeper(distribution: str, timeout: float) -> None:
    """End each `wsl.exe` of the keeper task of `distribution`, found by its command line.
    `schtasks /End` ends only the console host of the task, and its `wsl.exe` would hold the
    distribution on."""
    command_line = subprocess.list2cmdline(_keeper_command(distribution)).replace("'", "''")
    run((*_POWERSHELL, _END_PROCESSES.format(command_line=command_line)), timeout)


def remove(job_name: str, timeout: float) -> list[Path]:
    """End the job's running process, delete its task, and remove its files from `definition_folder`.
    Return the removed files."""
    _unregister(job_name, timeout)
    return remove_existing(definition_files(job_name, definition_folder()))


def _unregister(job_name: str, timeout: float) -> None:
    """End the running process of the job's task, and delete the task, when the task exists."""
    states = _task_states(timeout)
    if job_name in states:
        _end_running(job_name, states, timeout)
        run((_SCHTASKS, "/Delete", "/TN", label(job_name), "/F"), timeout)


def _end_running(job_name: str, states: dict[str, _TaskState], timeout: float) -> None:
    """End the running process of the job's task, when the task has one."""
    state = states.get(job_name)
    if state is not None and state.state == RUNNING:
        run((_SCHTASKS, "/End", "/TN", label(job_name)), timeout)


def loaded_jobs(timeout: float) -> dict[str, LoadedJob]:
    """Each job of YesMerge whose task a trigger can start, by the job's name: a registered task that is
    not disabled. The keeper task of a WSL2 distribution is no such job, because the install inside
    WSL2 registers it in the same folder, and the native install leaves it. The upgrade task is no job
    either."""
    return {
        name: LoadedJob(running=state.state == RUNNING, last_exit_status=_exit_status(state))
        for name, state in _loaded_tasks(timeout).items()
        if not name.startswith(_KEEPER_PREFIX) and name != UPGRADE_TASK
    }


def _loaded_tasks(timeout: float) -> dict[str, _TaskState]:
    """Each task of `TASK_FOLDER` that a trigger can start, by its name: a registered task that is not
    disabled."""
    return {name: state for name, state in _task_states(timeout).items() if state.state != _DISABLED}


def _task_states(timeout: float) -> dict[str, _TaskState]:
    """Each registered task of `TASK_FOLDER` by its name."""
    command = (*_POWERSHELL, _READ_TASKS)
    return {state.name: state for state in parse_task_states(run(command, timeout), command)}


def parse_task_states(output: str, command: tuple[str, ...]) -> list[_TaskState]:
    """The tasks of the JSON array that `_READ_TASKS` prints."""
    try:
        return _TASK_LIST.validate_json(output)
    except ValidationError as error:
        raise unreadable(command, output) from error


def _exit_status(state: _TaskState) -> int | None:
    """The exit status of the task's last run, and None while no run has ended."""
    return None if state.last_task_result in _NO_ENDED_RUN else state.last_task_result


@contextmanager
def paused(job: ScheduledJob, wait_seconds: float, timeout: float) -> Generator[None]:
    """Disable the job's task and end its running process, and enable the task again on exit. The
    states come before the disable, because a disabled task shows the state `Disabled` also while its
    process runs. The end of the process takes no wait, so `wait_seconds` goes unused; the parameter
    keeps the form of `paused` of the other schedulers."""
    del wait_seconds
    states = _task_states(timeout)
    run((_SCHTASKS, "/Change", "/TN", label(job.name), "/DISABLE"), timeout)
    try:
        _end_running(job.name, states, timeout)
        yield
    finally:
        run((_SCHTASKS, "/Change", "/TN", label(job.name), "/ENABLE"), timeout)


def restart(job_name: str, timeout: float) -> None:
    """End the task's running process, when it has one, then run the task again."""
    _end_running(job_name, _task_states(timeout), timeout)
    run((_SCHTASKS, "/Run", "/TN", label(job_name)), timeout)
