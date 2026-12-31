"""The task of Windows that keeps a WSL2 distribution running, so that systemd runs the scheduled jobs
while no terminal is open. The code runs inside the distribution, and registers the task through
`yesmerge.origins.task_scheduler` and the programs of Windows."""

import os
import subprocess
from pathlib import Path

from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import ScheduledJob, remove_existing
from yesmerge.names import TOOL_NAME
from yesmerge.origins import task_scheduler
from yesmerge.origins.command import run

#: The variable by which WSL2 names the distribution of a process, such as `Ubuntu-24.04`.
_DISTRIBUTION_VARIABLE = "WSL_DISTRO_NAME"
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


def distribution_name() -> str:
    """The name of this WSL2 distribution."""
    distribution = os.environ.get(_DISTRIBUTION_VARIABLE)
    if not distribution:
        raise YesMergeError(f"the variable {_DISTRIBUTION_VARIABLE} does not name this WSL2 distribution")
    return distribution


def keeper_name(distribution: str) -> str:
    """The name of the task that keeps the WSL2 distribution `distribution` running, such as
    `wsl-Ubuntu`."""
    return f"{task_scheduler.KEEPER_PREFIX}{distribution}"


def keep_running(distribution: str, timeout: float) -> list[Path]:
    """Inside the WSL2 distribution `distribution`, write and register the task that keeps the
    distribution running, and start it at once. Return the written task XML. The task runs a hidden
    `wsl.exe` that holds the distribution, at each logon of this Windows user and again within 300
    seconds of any exit, such as after `wsl --shutdown`."""
    job = ScheduledJob(name=keeper_name(distribution), arguments=(), always_on=True)
    program = task_scheduler.TaskProgram(
        description=f"{TOOL_NAME} keeps the WSL2 distribution {distribution} running for its scheduled jobs",
        command=task_scheduler.HIDDEN_CONSOLE,
        arguments=(task_scheduler.HEADLESS, *_keeper_command(distribution)),
    )
    task_file = task_scheduler.definition_files(job.name, task_scheduler.definition_folder())[0]
    task_file.parent.mkdir(parents=True, exist_ok=True)
    user_id = run((*task_scheduler.POWERSHELL, _READ_WINDOWS_USER), timeout)
    task_scheduler.write_task(task_file, task_scheduler.task_xml(job, user_id, program))
    _end_keeper(distribution, timeout)
    task_scheduler.register(job, run((*_WSLPATH, str(task_file)), timeout), timeout)
    return [task_file]


def stop_keeping_running(distribution: str, timeout: float) -> list[Path]:
    """Inside the WSL2 distribution `distribution`, delete the task that keeps the distribution running,
    end its `wsl.exe`, and then remove the task XML, so that a failed end leaves the file for a second
    removal. Return the removed task XML."""
    task_scheduler.unregister(keeper_name(distribution), timeout)
    _end_keeper(distribution, timeout)
    return remove_existing(
        task_scheduler.definition_files(keeper_name(distribution), task_scheduler.definition_folder())
    )


def _keeper_command(distribution: str) -> tuple[str, ...]:
    """The command of Windows that the keeper task of `distribution` runs without a window."""
    return ("wsl.exe", "--distribution", distribution, "--exec", *_HOLD_DISTRIBUTION)


def _end_keeper(distribution: str, timeout: float) -> None:
    """End each `wsl.exe` of the keeper task of `distribution`, found by its command line.
    `schtasks /End` ends only the console host of the task, and its `wsl.exe` would hold the
    distribution on."""
    command_line = subprocess.list2cmdline(_keeper_command(distribution)).replace("'", "''")
    run((*task_scheduler.POWERSHELL, _END_PROCESSES.format(command_line=command_line)), timeout)
