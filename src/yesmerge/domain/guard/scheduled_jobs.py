"""The rule `scheduled-task` warns on a command that stops, replaces, changes or deletes a scheduled job
of YesMerge. One matcher reads the commands of each scheduler: a `schtasks` or a PowerShell program for
the Task Scheduler of Windows, `launchctl` for launchd and `systemctl --user` for systemd."""

import re

from yesmerge.domain.guard.shell import SimpleCommand
from yesmerge.domain.guard.verdicts import RuleText, Verdict, warn
from yesmerge.names import TOOL_NAME

SCHEDULED_TASK_RULE = "scheduled-task"
#: The names of the program `schtasks`. WSL2 runs a program of Windows by its file name, and Windows
#: reads a program's name in any case.
_SCHTASKS_PROGRAMS = frozenset({"schtasks", "schtasks.exe"})
#: The options of `schtasks` that replace, change or delete a registered task, in lower case without
#: their `/` or `-`.
_SCHTASKS_CHANGES = frozenset({"create", "delete", "change"})
#: The option of `schtasks` that names the task.
_SCHTASKS_TASK_NAME = "tn"
#: The task name of `schtasks` that names every task.
_EVERY_TASK = "*"
#: The names of Windows PowerShell and of PowerShell 7.
_POWERSHELL_PROGRAMS = frozenset({"powershell", "powershell.exe", "pwsh", "pwsh.exe"})
#: The cmdlets of the module `ScheduledTasks` that register, change, enable, disable or delete a task.
_TASK_CHANGE_CMDLETS = r"(?:register|unregister|set|enable|disable)-scheduledtask\b"
#: Such a cmdlet, or a `schtasks` that changes a task, in the arguments of a PowerShell program.
#: PowerShell reads a name in any case.
_POWERSHELL_TASK_CHANGE = re.compile(
    rf"\b{_TASK_CHANGE_CMDLETS}|\bschtasks(?:\.exe)?\s+[/-]+(?:create|delete|change)\b", re.IGNORECASE
)
#: What names the tasks of YesMerge or every task in the arguments of a PowerShell program:
#: - any folder named `yesmerge`, such as the task path `\YesMerge\`, since the guard cannot tell a task
#:   path from a file path in the text
#: - a `Get-ScheduledTask` without a filter that passes every task straight to such a cmdlet
#: - the task name `*` of `schtasks /TN` or of `-TaskName`
_POWERSHELL_TOOL_TASKS = re.compile(
    rf"(?<![\w.-]){TOOL_NAME}[\\/]"
    rf"|\bget-scheduledtask\s*\|\s*{_TASK_CHANGE_CMDLETS}"
    r"|(?:[/-]+tn|-taskname)\s+['\"]?\*['\"]?(?![\w\\])",
    re.IGNORECASE,
)
_LAUNCHCTL = "launchctl"
#: The subcommands of `launchctl` that unload a job or keep launchd from loading it. `kickstart`, `stop`
#: and `kill` are not among them, because launchd starts the job again after each of the three.
_LAUNCHCTL_STOPS = frozenset({"bootout", "disable", "unload", "remove"})
#: The label of a job of YesMerge, alone, after its domain or as the name of its property list, such as
#: `gui/501/com.yesmerge.runner`.
_LAUNCHD_TOOL_JOB = re.compile(rf"(?:^|/)com\.{TOOL_NAME}\.")
#: What names every job of the user as the last argument of `launchctl`: the GUI domain, such as
#: `gui/501`, and the folder `LaunchAgents` or each file in it.
_LAUNCHD_EVERY_JOB = re.compile(r"gui/[^/]+/?|(?:.*/)?LaunchAgents(?:/|/\*(?:\.plist)?)?")
_SYSTEMCTL = "systemctl"
#: The option of `systemctl` that names the units of the user, among which the jobs of YesMerge are.
_SYSTEMCTL_USER = "--user"
#: The subcommands of `systemctl` that stop a unit or keep systemd from starting it.
_SYSTEMCTL_STOPS = frozenset({"stop", "disable", "mask"})
#: A unit of YesMerge, such as `yesmerge-runner.timer`, or a pattern that matches every unit, such as
#: `*.timer`.
_SYSTEMD_TOOL_UNIT = re.compile(rf"{TOOL_NAME}[-*].*|\*(?:\.timer|\.service)?")
_SCHEDULED_TASK = RuleText(
    fact="The command stops, replaces, changes or deletes a scheduled job of YesMerge, the backup, the dashboard or "
    "the runner.",
    consequence="The job then stops or runs another program, with no pull request and no review by the human.",
    route="Run `yesmerge service install` or `yesmerge service uninstall`, which change every job together.",
)


def words_past_substitution(commands: list[SimpleCommand], index: int) -> list[str]:
    """The words of the simple command at `index`. When a substitution cut the command, the words after
    the substitution follow, as `com.yesmerge.runner` of `launchctl bootout gui/$(id -u)/com.yesmerge.runner`.
    The reader gives the one command inside the substitution, then the rest, whose first word it reads as
    a program's name, without its folder. When nothing follows the substitution, the words of the next
    command follow instead."""
    command = commands[index]
    rest = commands[index + 2 : index + 3] if command.cut_by_substitution else []
    return [*command.words, *(word for later in rest for word in later.words)]


def scheduled_task_change(words: list[str]) -> Verdict | None:
    """A command that stops, replaces, changes or deletes a scheduled job of YesMerge."""
    changes = _changes_task_scheduler(words) or _stops_launchd_job(words) or _stops_systemd_job(words)
    return warn(SCHEDULED_TASK_RULE, _SCHEDULED_TASK) if changes else None


def _stops_launchd_job(words: list[str]) -> bool:
    """A `launchctl` that unloads or disables a job of YesMerge, or every job of the user."""
    if words[0] != _LAUNCHCTL or not _LAUNCHCTL_STOPS.intersection(words[1:2]):
        return False
    return any(map(_LAUNCHD_TOOL_JOB.search, words[2:])) or bool(_LAUNCHD_EVERY_JOB.fullmatch(words[-1]))


def _stops_systemd_job(words: list[str]) -> bool:
    """A `systemctl --user` that stops, disables or masks a unit of YesMerge, or every unit."""
    if words[0] != _SYSTEMCTL or _SYSTEMCTL_USER not in words:
        return False
    subcommand, *units = [word for word in words[1:] if not word.startswith("-")] or [""]
    return subcommand in _SYSTEMCTL_STOPS and any(map(_SYSTEMD_TOOL_UNIT.fullmatch, units))


def _changes_task_scheduler(words: list[str]) -> bool:
    """A `schtasks` or a PowerShell program that replaces, changes or deletes a task in the folder of
    YesMerge, or every task. Windows reads a program's name in any case."""
    program = words[0].lower()
    if program in _SCHTASKS_PROGRAMS:
        return _schtasks_change(words)
    return program in _POWERSHELL_PROGRAMS and _powershell_task_change(" ".join(words[1:]))


def _schtasks_change(words: list[str]) -> bool:
    """`schtasks /Create`, `/Delete` or `/Change` of a task in the folder of YesMerge, or of every task.
    The subcommand is the first argument of `schtasks`. `schtasks` reads an option after `/` or `-`, in
    any case. Git Bash leaves a word that starts with `//` as it is, so such a command writes
    `//Delete`."""
    options = [word.lstrip("/-").lower() for word in words[1:]]
    if next(iter(options), "") not in _SCHTASKS_CHANGES:
        return False
    # The value of an option is the word after it, so the value of `options[index]` is `words[index + 2]`.
    names = [words[index + 2] for index, option in enumerate(options[:-1]) if option == _SCHTASKS_TASK_NAME]
    return any(map(_names_tool_task, names))


def _powershell_task_change(text: str) -> bool:
    """Whether the arguments of a PowerShell program, such as the text of `-Command`, change a task. The
    arguments must also name the tasks of YesMerge or every task. The guard cannot read a script file or
    an encoded command."""
    return bool(_POWERSHELL_TASK_CHANGE.search(text) and _POWERSHELL_TOOL_TASKS.search(text))


def _names_tool_task(name: str) -> bool:
    """Whether a task name of `schtasks` names every task, or a task in the folder of YesMerge, such as
    `\\YesMerge\\runner`. The Task Scheduler reads a name in any case."""
    folder, _, task = name.replace("/", "\\").lstrip("\\").partition("\\")
    return name == _EVERY_TASK or (folder.lower() == TOOL_NAME and bool(task))
