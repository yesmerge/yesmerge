"""The rule `scheduled-task` warns on a command that replaces, changes or deletes a scheduled job of
YesMerge. One matcher reads the commands of the Task Scheduler of Windows, a `schtasks` or a
PowerShell program."""

import re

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
_SCHEDULED_TASK = RuleText(
    fact="The command replaces, changes or deletes a scheduled job of YesMerge in the Task Scheduler, the backup, the "
    "dashboard or the runner.",
    consequence="The job then stops or runs another program, with no pull request and no review by the human.",
    route="Run `yesmerge service install` or `yesmerge service uninstall`, which change every job together.",
)


def scheduled_task_change(words: list[str]) -> Verdict | None:
    """A command that replaces, changes or deletes a scheduled job of YesMerge."""
    return warn(SCHEDULED_TASK_RULE, _SCHEDULED_TASK) if _changes_task_scheduler(words) else None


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
