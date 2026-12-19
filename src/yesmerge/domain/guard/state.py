"""The rules on the tool's own state: `guard-state` on a write of a tool state path or a deletion
of a state folder, `machine-config-folder` on a write or a deletion of any other file of the machine
config folder, `tool-install` on an install of the tool that is no release of the source the
installed tool came from, on any such command while another process holds the tool's files, and
on `yesmerge uninstall --yes`, `live-database` on a
`sqlite3` that may write the live database, `dashboard-approve` on a command that names the
dashboard's approve route, `scheduled-task` on a `schtasks` or a PowerShell program that replaces,
changes or deletes a scheduled job on Windows, and `guard-entry` on an edit that removes the guard's
entry from the user settings file, on an edit that drops the plugin from the `enabledPlugins` of a
`.claude/settings.json`, and on a `claude plugin` command that disables, uninstalls or removes the
plugin or its marketplace.

A rule refuses a command when a wrong run cannot be undone, or weakens the guard or the approval of
the human. Every other rule warns."""

import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from yesmerge.config.paths import GITHUB_APPS_FOLDER_NAME, TRANSCRIPTS, USER_SETTINGS
from yesmerge.domain.guard.paths import literal_prefix, program_name, resolve
from yesmerge.domain.guard.verdicts import GUARD_STATE_RULE, GuardContext, RuleText, Verdict, refuse, warn
from yesmerge.names import PLUGIN_ID, TOOL_NAME
from yesmerge.platform import Platform, current_platform
from yesmerge.store.connection import DEFAULT_DATABASE_PATH, STATE_FOLDER

HOME = Path.home()
#: The folder of the machine config, of the workers' environment and of the notices file. The tests
#: move `yesmerge.config.MACHINE_CONFIG_PATH` while they run, so the guard names the folder itself.
MACHINE_CONFIG_FOLDER = HOME / ".config" / TOOL_NAME
_MACHINE_CONFIG = MACHINE_CONFIG_FOLDER / "config.toml"
#: The folder of the GitHub Apps' keys and tokens, each path of which is a tool state path.
_GITHUB_APPS_FOLDER = MACHINE_CONFIG_FOLDER / GITHUB_APPS_FOLDER_NAME


def uv_tool_folder(platform: Platform) -> Path:
    """The folder where uv installs the tool: below `~/.local/share` on POSIX, and below the folder that
    `APPDATA` names on Windows, where `uv tool dir` prints `%APPDATA%\\uv\\tools`."""
    if platform == "windows":
        return Path(os.environ.get("APPDATA") or HOME / "AppData" / "Roaming") / "uv/tools" / TOOL_NAME
    return HOME / ".local/share/uv/tools" / TOOL_NAME


def tool_command(platform: Platform) -> Path:
    """The installed tool's command, in `~/.local/bin` on every platform, as the program `yesmerge.exe`
    on Windows."""
    return HOME / ".local/bin" / (f"{TOOL_NAME}.exe" if platform == "windows" else TOOL_NAME)


#: The database folder and the tool's install, each path of which is a tool state path.
_TOOL_FOLDERS = (STATE_FOLDER, uv_tool_folder(current_platform()))
#: The folders of the tool's own state, whose deletion `guard-state` refuses.
_STATE_FOLDERS = (*_TOOL_FOLDERS, MACHINE_CONFIG_FOLDER)
MACHINE_CONFIG_FOLDER_RULE = "machine-config-folder"
#: The installed tool's command, which the guard's entry in the user settings file, the hooks of a
#: project, the scheduled jobs and `scripts/release.py` run.
TOOL_COMMAND = tool_command(current_platform())
#: The tool's command and the same path without `.exe`. On Windows, Git Bash runs a file `yesmerge` of
#: `~/.local/bin` in place of `yesmerge.exe`, so a write of either file replaces the tool.
_TOOL_COMMANDS = (TOOL_COMMAND, TOOL_COMMAND.with_suffix(""))
#: The text of the guard's entry in the user settings file that no edit may remove.
GUARD_ENTRY_MARKER = "hook guard"
#: The arguments of the guard's entry in the exec form, as a settings file writes them without blanks.
_GUARD_ENTRY_ARGUMENTS = '"hook","guard"'
GUARD_ENTRY_RULE = "guard-entry"
TOOL_INSTALL_RULE = "tool-install"
LIVE_DATABASE_RULE = "live-database"
DASHBOARD_APPROVE_RULE = "dashboard-approve"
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
#: The dashboard's route that records the human's yes on an issue, which the dashboard serves.
DASHBOARD_APPROVE_ROUTE = "/api/approve"
#: A word that names the approve route after a host, as a request to the route names it: after the
#: authority of a URL, after a loopback host without a scheme, or after a shell expansion that may hold
#: the address. A word that names the route alone, such as the pattern of a search, sends no request.
_DASHBOARD_APPROVE_ADDRESS = re.compile(
    r"(?://[^/\s'\"]+|\b(?:127\.0\.0\.1|localhost)(?::\d+)?|\$\{?\w+\}?)" + re.escape(DASHBOARD_APPROVE_ROUTE)
)
_DASHBOARD_APPROVE = RuleText(
    fact=f"The command names the dashboard's route {DASHBOARD_APPROVE_ROUTE}, which records the human's yes on an "
    "issue.",
    consequence="A yes on an issue covers each PR under the issue, so those PRs would merge without the human's yes.",
    route="Ask the human to approve the issue on the dashboard, or record the human's own words with "
    '`yesmerge approve --issue <ref> --quote "<words>"`',
)
#: The `sqlite3` options that take values, each in its one-dash spelling, with the count of its
#: values, so that no value reads as the file operand.
_SQLITE_VALUE_COUNTS = {
    **dict.fromkeys(("-cmd", "-init", "-separator", "-newline", "-nullvalue", "-nonce", "-escape"), 1),
    **dict.fromkeys(("-mmap", "-vfs", "-maxsize", "-heap", "-sorterref"), 1),
    **dict.fromkeys(("-lookaside", "-pagecache"), 2),
}
_SQLITE_READ_ONLY_OPTION = "-readonly"
_LIVE_DATABASE = RuleText(
    fact=f"`sqlite3` opens {DEFAULT_DATABASE_PATH} without `-readonly`, so a statement can create "
    "the file or change any table.",
    consequence="A changed row of `guard_confirmations` forges a confirmation, and any other changed row "
    "misleads every session that reads it.",
    route="`sqlite3 -readonly` or `yesmerge sql --readonly <query>` for a read, "
    "`sqlite3 -readonly <database> \"VACUUM INTO '<copy>'\"` for a copy, since `-readonly` refuses `.backup`, "
    "and the `yesmerge` command of the record for a write",
)
_TOOL_VERBS = frozenset({"install", "upgrade", "uninstall"})
_RELEASE_TAG = re.compile(r"v\d+(\.\d+)*")
_REPOSITORY_URL = re.compile(r"(?:[a-z+]+://)?(?:[^@/]+@)?(?P<host>[^/:]+)[/:](?P<path>.+?)(?:\.git)?/?")
#: A requirement that names the tool without a URL, such as `yesmerge`, `yesmerge==0.2.0` or
#: `yesmerge@latest`, which uv resolves to a release of the package index.
_INDEX_REQUIREMENT = re.compile(
    rf"{TOOL_NAME}(?:\[[\w,-]*\])?(?:@[\w.*+!]+|(?:[=<>!~]{{1,3}}[\w.*+!]+,?)+)?", re.IGNORECASE
)
#: The options of `uv tool` that name a source other than the package index: another index, a folder
#: of archives, an editable folder, or a file of requirements or of settings that may name a URL.
_OTHER_SOURCE_OPTIONS = frozenset(
    {
        *("--index", "--default-index", "--index-url", "-i", "--extra-index-url", "--find-links", "-f", "--no-index"),
        *("--editable", "-e", "--with-editable", "--with-requirements", "--constraints", "-c", "--overrides"),
        "--config-file",
    }
)
_TOOL_INSTALL = RuleText(
    fact="The command replaces the installed YesMerge with a build that is not a release tag of the repository "
    "that the installed YesMerge came from.",
    consequence="The guard and the hooks of every session then run code that no delivery checked.",
    route="yesmerge deliver <pr>, which installs the release",
)
_TOOL_INSTALL_FROM_INDEX = RuleText(
    fact="The installed YesMerge came from a package index, such as PyPI, and the command removes it or installs "
    "a build from another source.",
    consequence="The guard and the hooks of every session then run without YesMerge, or run code that no release "
    "checked.",
    route="uv tool upgrade yesmerge, which installs the newest release of the index",
)
_TOOL_INSTALL_WHILE_HELD = RuleText(
    fact="A scheduled job or another process of YesMerge, such as a review round, runs the programs of the "
    "installed tool, and Windows lets no process delete the file of a running program.",
    consequence="uv then removes part of the installed tool and stops, so `yesmerge` and the guard of every session "
    "fail until `uv tool uninstall yesmerge` and a new install.",
    route="Run `yesmerge service uninstall` first when the scheduled jobs are installed, and wait until no other "
    "process of YesMerge runs. After an install or an upgrade, run "
    "`yesmerge service install <a folder of the project>` only when the first step removed jobs",
)
#: The option of `uv tool upgrade` that upgrades every tool, the tool among them.
_EVERY_TOOL = "--all"
#: The words that run a program of a Python package, before the program's name, such as `uv run yesmerge`.
_PACKAGE_RUNNERS = (("uv", "run"), ("uv", "tool", "run"), ("uvx",))
#: The subcommand of the tool that removes the tool from the machine.
_UNINSTALL_ACTION = "uninstall"
#: The flag of `yesmerge uninstall` that runs the removals, in place of the list.
_CONFIRMATION = "--yes"
_TOOL_UNINSTALL = RuleText(
    fact="The command removes what YesMerge wrote on the machine: its scheduled jobs, its Claude Code plugin, "
    "its skills and its standards.",
    consequence="Every session and every project of the machine would then run without the guard, the skills and the "
    "runner.",
    route="Run `yesmerge uninstall` to show the human the list, and ask the human to run `yesmerge uninstall --yes`.",
)
_GUARD_ENTRY_CONSEQUENCE = "Every session would then run without the guard."
_GUARD_ENTRY_ROUTE = "Edit the file with the Edit tool and keep the entry."
#: The key and the value of `enabledPlugins` that enable the plugin, in the text of a settings file.
_PLUGIN_ENABLED = re.compile(rf'"{re.escape(PLUGIN_ID)}"\s*:\s*true')
#: The last two parts of the path of a project's settings file, which enables the plugin.
_PROJECT_SETTINGS_PARTS = (".claude", "settings.json")
#: The words after `claude` of a command that disables, uninstalls or removes a plugin, and of one
#: that removes a marketplace, with each alias that `claude plugin --help` lists.
_PLUGIN_REMOVALS = frozenset(
    (group, *action)
    for group in ("plugin", "plugins")
    for action in (("disable",), ("uninstall",), ("remove",), ("marketplace", "remove"), ("marketplace", "rm"))
)
_PLUGIN_RULE_TEXT = RuleText(
    fact=f"The call disables or removes the Claude Code plugin {PLUGIN_ID}.",
    consequence="Sessions of the project would then run without the guard and the skills of YesMerge.",
    route=f'Keep the plugin installed, and keep "{PLUGIN_ID}": true in enabledPlugins.',
)


def _is_tool_state_path(target: Path, context: GuardContext) -> bool:
    """Whether the path is the tool's command, the machine config, the workers' environment file, the
    folder of either file, through which a copy may land on the file, or a path of a tool folder or of
    the folder of the GitHub Apps."""
    files = (_MACHINE_CONFIG, context.worker_environment_file.expanduser())
    named = (*_TOOL_COMMANDS, *files, *(file.parent for file in files))
    return target in {path.resolve() for path in named} or any(
        target.is_relative_to(folder.resolve()) for folder in (*_TOOL_FOLDERS, _GITHUB_APPS_FOLDER)
    )


def _holds_state_folder(target: Path, context: GuardContext) -> bool:
    """Whether the path is a state folder, the workers' environment file, or a folder above either."""
    paths = (*_STATE_FOLDERS, TRANSCRIPTS, context.worker_environment_file.expanduser(), *context.rules.state.paths)
    return any(path.resolve().is_relative_to(target) for path in paths)


def _targets(written: list[Path], destroyed: list[Path], context: GuardContext) -> dict[Path, Path]:
    """Each written and each destroyed path, with the absolute path that it names. A glob reads as the
    folder before it."""
    return {path: resolve(literal_prefix(path), context) for path in (*written, *destroyed)}


def guard_state(written: list[Path], destroyed: list[Path], context: GuardContext) -> Verdict | None:
    """A write or a deletion of a tool state path, and a deletion of a state folder or of a folder
    that holds one, `rm -rf ~/.claude` among them."""
    hit = next(
        (
            path
            for path, target in _targets(written, destroyed, context).items()
            if _is_tool_state_path(target, context) or (path in destroyed and _holds_state_folder(target, context))
        ),
        None,
    )
    if hit is None:
        return None
    return refuse(
        GUARD_STATE_RULE,
        RuleText(
            fact=f"{hit} holds YesMerge's records, the tool itself, the machine config, the workers' environment "
            "or the key of a GitHub App, and the call would change, delete, move or empty the path.",
            consequence="Every session then reads damaged records, runs a damaged tool or runs under a weaker guard.",
            route="Read the path, or copy it to a scratch folder. Change a key of the machine config with "
            "`yesmerge config set <key> <value>`.",
        ),
    )


def machine_config_folder(written: list[Path], destroyed: list[Path], context: GuardContext) -> Verdict | None:
    """A write or a deletion of a path of the machine config folder, such as `notices.env`. The
    refusal of `guard-state` beats this warning on the folder's tool state paths."""
    folder = MACHINE_CONFIG_FOLDER.resolve()
    hit = next(
        (path for path, target in _targets(written, destroyed, context).items() if target.is_relative_to(folder)),
        None,
    )
    if hit is None:
        return None
    return warn(
        MACHINE_CONFIG_FOLDER_RULE,
        RuleText(
            fact=f"{hit} lies in {MACHINE_CONFIG_FOLDER}, whose files every project reads, and the call would "
            "change, delete, move or empty the path.",
            consequence="A wrong file there misleads every project until a session repairs the file, such as a "
            "`notices.env` that silences or misdirects the notices.",
            route="Write the file only on the human's request, then check it with `yesmerge doctor --project .`.",
        ),
    )


def _names_tool(argument: str, context: GuardContext) -> bool:
    """Whether a source of `uv tool` is the tool. A source is the tool when it holds the tool's name,
    or when it names the repository that the installed tool came from. A local path is the tool when
    its `pyproject.toml` names the distribution `yesmerge`, or when its last part holds the name,
    such as `dist/yesmerge-0.2.0.tar.gz`. A local path starts with `.`, `/` or `~`, or is an
    absolute path of the platform, such as `C:/src/tool` on Windows. The folders above the last part
    do not count, so a folder below the home folder `C:/Users/yesmerge-test` is no tool."""
    if argument.startswith((".", "/", "~")) or Path(argument).is_absolute():
        local_path = resolve(Path(argument), context)
        return _distribution_name(local_path) == TOOL_NAME or TOOL_NAME in local_path.name
    return TOOL_NAME in argument or _is_tool_repository(argument, context)


def _distribution_name(folder: Path) -> str | None:
    """The distribution that the `pyproject.toml` of `folder` names, or None for a folder without the
    file."""
    pyproject = folder / "pyproject.toml"
    if not pyproject.is_file():
        return None
    return tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {}).get("name")


def _is_tool_repository(source: str, context: GuardContext) -> bool:
    """Whether `source`, with or without a revision after `@`, names the repository that the installed
    tool came from."""
    tool_repository = context.tool_repository()
    if not tool_repository:
        return False
    url = source.removeprefix("git+")
    return _repository(tool_repository) in {_repository(url), _repository(url.rpartition("@")[0])}


def _repository(url: str) -> str:
    """The host and the path that a repository URL names, whatever its scheme or user."""
    match = _REPOSITORY_URL.fullmatch(url.removeprefix("git+"))
    return f"{match['host']}/{match['path']}" if match else url


def _names_other_source(word: str) -> bool:
    """Whether a word of `uv tool` is an option that names a source other than the package index, in
    any spelling: `--index-url URL`, `--index-url=URL`, `-i URL` or `-iURL`."""
    option = word.partition("=")[0]
    return option in _OTHER_SOURCE_OPTIONS or option[:2] in _OTHER_SOURCE_OPTIONS


def _is_index_release(tokens: list[str], sources: list[str], context: GuardContext) -> bool:
    """Whether an install or an upgrade of the tool that came from a package index takes a release of
    that index: each source is a requirement without a URL, and no option names another source."""
    return (
        tokens[2] != "uninstall"
        and context.tool_from_index()
        and all(_INDEX_REQUIREMENT.fullmatch(source) for source in sources)
        and not any(map(_names_other_source, tokens[3:]))
    )


def tool_install(tokens: list[str], context: GuardContext) -> Verdict | None:
    """A `uv tool install`, `upgrade` or `uninstall` of the tool is warned unless it installs a
    release from the source that the installed tool came from: a release tag of its repository, under
    any spelling of the URL, or a release of the package index. Each such command of the tool is
    warned in every case while another process of YesMerge holds the tool's files."""
    if tokens[:2] != ["uv", "tool"] or len(tokens) < 3 or tokens[2] not in _TOOL_VERBS:  # noqa: PLR2004
        return None

    def is_release(source: str) -> bool:
        repository, _, tag = source.rpartition("@")
        tool_repository = context.tool_repository()
        return (
            bool(tool_repository)
            and source.startswith("git+")
            and _RELEASE_TAG.fullmatch(tag) is not None
            and _repository(repository) == _repository(tool_repository)
        )

    arguments = tokens[3:]
    if "--from" in arguments[:-1]:
        arguments = [arguments[arguments.index("--from") + 1]]
    sources = [argument for argument in arguments if _names_tool(argument, context)]
    if _removes_tool_files(tokens, sources) and context.tool_files_held():
        return warn(TOOL_INSTALL_RULE, _TOOL_INSTALL_WHILE_HELD)
    if not sources or (tokens[2] == "install" and all(map(is_release, sources))):
        return None
    if _is_index_release(tokens, sources, context):
        return None
    return warn(TOOL_INSTALL_RULE, _TOOL_INSTALL_FROM_INDEX if context.tool_from_index() else _TOOL_INSTALL)


def _removes_tool_files(tokens: list[str], sources: list[str]) -> bool:
    """Whether a `uv tool` command removes the installed tool's files: an install, an upgrade or an
    uninstall that names the tool, or an upgrade of every tool."""
    return bool(sources) or (tokens[2] == "upgrade" and _EVERY_TOOL in tokens[3:])


def tool_uninstall(words: list[str]) -> Verdict | None:
    """`yesmerge uninstall --yes` is refused, also through `uv run`, `uv tool run` or `uvx`, because
    only the human removes the tool. The list without `--yes` only reads, and is allowed. After such a
    runner, any word that names the tool and is followed by `uninstall` counts, since an option's
    value, such as that of `--from`, can name the tool too."""
    prefix = next((len(runner) for runner in _PACKAGE_RUNNERS if tuple(words[: len(runner)]) == runner), 0)
    places = range(prefix, len(words)) if prefix else range(1)
    if not any(
        program_name(words[index]) == TOOL_NAME
        and words[index + 1 : index + 2] == [_UNINSTALL_ACTION]
        and _CONFIRMATION in words[index + 2 :]
        for index in places
    ):
        return None
    return refuse(TOOL_INSTALL_RULE, _TOOL_UNINSTALL)


def live_database(tokens: list[str], context: GuardContext) -> Verdict | None:
    """`sqlite3` without `-readonly` whose file operand, its first word that is no option and no
    option's value, is the live database. `sqlite3` reads an option in one dash or two, at any place."""
    if tokens[0] != "sqlite3":
        return None
    options: list[str] = []
    operands: list[str] = []
    words = iter(tokens[1:])
    for word in words:
        if not word.startswith("-"):
            operands.append(word)
            continue
        options.append(option := "-" + word.lstrip("-"))
        for _value in range(_SQLITE_VALUE_COUNTS.get(option, 0)):
            next(words, None)
    if _SQLITE_READ_ONLY_OPTION in options or not operands:
        return None
    if resolve(Path(operands[0]), context) != DEFAULT_DATABASE_PATH.resolve():
        return None
    return warn(LIVE_DATABASE_RULE, _LIVE_DATABASE)


def dashboard_approve(words: list[str]) -> Verdict | None:
    """A command that names the dashboard's approve route on the dashboard's host is refused."""
    if not any(_DASHBOARD_APPROVE_ADDRESS.search(word) for word in words):
        return None
    return refuse(DASHBOARD_APPROVE_RULE, _DASHBOARD_APPROVE)


def scheduled_task_change(words: list[str]) -> Verdict | None:
    """A `schtasks` or a PowerShell program that replaces, changes or deletes a task in the folder of
    YesMerge, or every task. Windows reads a program's name in any case."""
    program = words[0].lower()
    if program in _SCHTASKS_PROGRAMS:
        changes = _schtasks_change(words)
    elif program in _POWERSHELL_PROGRAMS:
        changes = _powershell_task_change(" ".join(words[1:]))
    else:
        return None
    return warn(SCHEDULED_TASK_RULE, _SCHEDULED_TASK) if changes else None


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


def settings_shell_write(target: Path, context: GuardContext) -> Verdict | None:
    """A shell write of the user settings file while the file holds the guard's entry."""
    resolved = resolve(target, context)
    if resolved != USER_SETTINGS.resolve() or not _file_holds_guard_entry(resolved):
        return None
    return _guard_entry(f"The shell write to {USER_SETTINGS} may remove the guard's entry.")


def _replacements(tool_name: str, tool_input: Mapping[str, object]) -> list[tuple[str, str]]:
    """The old and the new text of each replacement of an Edit or a MultiEdit call."""
    edits: object = tool_input.get("edits") if tool_name == "MultiEdit" else [tool_input]
    if not isinstance(edits, list):
        return []
    replacements: list[tuple[str, str]] = []
    for edit in cast(list[object], edits):
        if isinstance(edit, dict):
            fields = cast(dict[str, object], edit)
            replacements.append((str(fields.get("old_string", "")), str(fields.get("new_string", ""))))
    return replacements


def settings_edit(path: Path, tool_name: str, tool_input: Mapping[str, object]) -> Verdict | None:
    """An Edit, MultiEdit or Write of the user settings file at `path` that would remove the guard's
    entry. A Write removes the entry only when the file holds the entry and the new content does not."""
    if tool_name == "Write":
        removes = _file_holds_guard_entry(path) and not _holds_guard_entry(str(tool_input.get("content", "")))
    else:
        removes = any(
            _holds_guard_entry(old) and not _holds_guard_entry(new) for old, new in _replacements(tool_name, tool_input)
        )
    if not removes:
        return None
    return _guard_entry(f"The edit removes the guard's entry from {USER_SETTINGS}.")


def _holds_guard_entry(text: str) -> bool:
    """Whether the text of a settings file holds the guard's entry, in the shell form or in the exec
    form."""
    return GUARD_ENTRY_MARKER in text or _GUARD_ENTRY_ARGUMENTS in "".join(text.split())


def _file_holds_guard_entry(path: Path) -> bool:
    """Whether the settings file holds the guard's entry. A file that does not exist holds no entry. A
    file that cannot be read may hold the entry, so it counts as one with the entry."""
    try:
        return _holds_guard_entry(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except OSError, UnicodeDecodeError:
        return True


def _guard_entry(fact: str) -> Verdict:
    return warn(GUARD_ENTRY_RULE, RuleText(fact=fact, consequence=_GUARD_ENTRY_CONSEQUENCE, route=_GUARD_ENTRY_ROUTE))


def plugin_settings_edit(path: Path, tool_name: str, tool_input: Mapping[str, object]) -> Verdict | None:
    """An Edit, MultiEdit or Write of a `.claude/settings.json` that drops the plugin from its
    `enabledPlugins`: the file at `path` enables the plugin, and its text after the call does not. A
    file that cannot be read enables nothing."""
    if path.parts[-len(_PROJECT_SETTINGS_PARTS) :] != _PROJECT_SETTINGS_PARTS:
        return None
    try:
        before = path.read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return None
    after = str(tool_input.get("content", "")) if tool_name == "Write" else before
    for old, new in _replacements(tool_name, tool_input):
        # Claude Code refuses an `old_string` that is empty or not unique without `replace_all`, so
        # replacing every match gives the text after the call. A Write has no `old_string`.
        if old:
            after = after.replace(old, new)
    drops = _enables_plugin(before) and not _enables_plugin(after)
    return warn(GUARD_ENTRY_RULE, _PLUGIN_RULE_TEXT) if drops else None


def _enables_plugin(text: str) -> bool:
    return _PLUGIN_ENABLED.search(text) is not None


def plugin_removal(words: list[str]) -> Verdict | None:
    """A `claude plugin` command that disables, uninstalls or removes a plugin or a marketplace, and
    that names the plugin or its marketplace, such as `claude plugin disable yesmerge@yesmerge`."""
    if not words or Path(words[0]).name != "claude":
        return None
    operands = [word for word in words[1:] if not word.startswith("-")]
    removes = any(tuple(operands[: len(action)]) == action for action in _PLUGIN_REMOVALS)
    names_plugin = any(TOOL_NAME in word.split("@") for word in operands[1:])
    return warn(GUARD_ENTRY_RULE, _PLUGIN_RULE_TEXT) if removes and names_plugin else None
