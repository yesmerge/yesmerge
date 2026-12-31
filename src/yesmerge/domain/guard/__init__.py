"""The guard's rules: pure functions from one tool call and its context to a verdict. The general
rules live in the tool, and the project's rules come from `[guard]` of `yesmerge.toml`. The hook
reads the facts, the mode and the lease.

The guard protects against a command that an agent writes by mistake. The bullet **Hidden
spelling** of gate 2 in `~/.local/share/yesmerge/skills/independent-review/SKILL.md` triages a
review finding that says a spelling hides a command from the guard."""

from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from yesmerge.config.paths import USER_SETTINGS
from yesmerge.domain.guard.git_and_github import git_write, git_write_folder, github, public_text
from yesmerge.domain.guard.paths import git_entry_verdict, path_write_verdict, resolve
from yesmerge.domain.guard.production import (
    PRODUCTION_RULES,
    docker_destructive,
    owner_role,
    production_drop,
    production_migration,
    production_psql,
    production_read,
)
from yesmerge.domain.guard.scheduled_jobs import scheduled_task_change
from yesmerge.domain.guard.shell import SimpleCommand, simple_commands
from yesmerge.domain.guard.state import (
    dashboard_approve,
    guard_state,
    live_database,
    machine_config_folder,
    plugin_removal,
    plugin_settings_edit,
    settings_edit,
    settings_shell_write,
    tool_install,
    tool_uninstall,
)
from yesmerge.domain.guard.stdin import stdin_read
from yesmerge.domain.guard.targets import destroy_targets, write_targets
from yesmerge.domain.guard.verdicts import (
    ALLOW,
    LEASE_HELD_RULE,
    GuardContext,
    RuleText,
    Verdict,
    refuse,
    strongest,
    warn,
)
from yesmerge.models.work import BranchLease
from yesmerge.platform import Platform, current_platform

#: The tools that run a shell command.
COMMAND_TOOLS = ("Bash", "Monitor")
#: The tools that write a file. The guard entry's matcher lists both tuples in their order.
FILE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
#: The tool of Claude Code that runs a PowerShell command, which only Windows offers.
POWERSHELL_TOOL = "PowerShell"


def guard_matcher(platform: Platform) -> str:
    """Every tool call that the guard judges on the platform. The matcher names the PowerShell tool only
    on Windows, so the entries that macOS and Linux hold today stay current."""
    return "|".join((*COMMAND_TOOLS, *FILE_TOOLS, *((POWERSHELL_TOOL,) if platform == "windows" else ())))


#: The matcher of the guard's entry in a settings file. The plugin's `hooks.json` holds the matcher of
#: Windows on every platform.
GUARD_MATCHER = guard_matcher(current_platform())
POWERSHELL_RULE = "powershell"
_POWERSHELL = refuse(
    POWERSHELL_RULE,
    RuleText(
        fact="The call runs a command in the PowerShell tool.",
        consequence="YesMerge reads only bash, so no rule of the guard would judge the command.",
        route="Run the command in the Bash tool.",
    ),
)
#: How long Claude Code waits for the guard before it runs the call.
HOOK_TIMEOUT_SECONDS = 15
GUARD_UNREAD_RULE = "guard-unread"
#: The verdict on a command that the reader cannot split, which the guard allows and logs.
UNREAD = Verdict(decision="allow", rule=GUARD_UNREAD_RULE, reason="the guard cannot split the command into words")
#: The word that makes a program print its usage and exit, so a simple command that holds it gets
#: no warning.
HELP_WORD = "--help"
#: The substitution that names the user in a target of `launchctl`, such as
#: `gui/$(id -u)/com.yesmerge.runner`, and the variable of the shell with the same value. The reader ends
#: a simple command at a substitution, so the guard reads the variable in its place.
_USER_ID_COMMAND = "$(id -u)"
_USER_ID_VARIABLE = "$UID"


def judge_call(tool_name: str, tool_input: Mapping[str, object], context: GuardContext) -> Verdict:
    """The verdict on one Bash, Monitor or file-write call, and the refusal of a PowerShell call. Any
    other tool is allowed."""
    if tool_name == POWERSHELL_TOOL:
        return _POWERSHELL
    if tool_name in COMMAND_TOOLS:
        return judge_command(str(tool_input.get("command", "")), context)
    if tool_name in FILE_TOOLS:
        path = _file_path(tool_input)
        resolved = resolve(path, context)
        entry = settings_edit(resolved, tool_name, tool_input) if resolved == USER_SETTINGS.resolve() else None
        plugin = plugin_settings_edit(resolved, tool_name, tool_input)
        state = [guard_state([path], [], context), machine_config_folder([path], [], context)]
        return strongest([*state, entry, plugin, path_write_verdict(path, context)]) or ALLOW
    return ALLOW


def _file_path(tool_input: Mapping[str, object]) -> Path:
    return Path(str(tool_input.get("file_path") or tool_input.get("notebook_path") or ""))


def judge_command(command: str, context: GuardContext) -> Verdict:
    """The strongest verdict over the simple commands of `command`, each judged in the folder where
    it runs, and of the rule `public-text`, which also reads the heredocs of `command`. A command that
    the reader cannot split is allowed and logged."""
    commands = simple_commands(command.replace(_USER_ID_COMMAND, _USER_ID_VARIABLE), context)
    if commands is None:
        return UNREAD
    return strongest([*(_judge_simple(simple) for simple in commands), public_text(command, commands)]) or ALLOW


def _judge_simple(command: SimpleCommand) -> Verdict:
    """The strongest verdict of every rule on one simple command. A command that holds `--help` gets no
    warning, a production read gets no warning of a production rule, and the refuse rules still judge
    both."""
    words, context = command.words, command.context
    written = [Path(target) for target in write_targets(command)]
    destroyed = [Path(target) for target in destroy_targets(command)]
    verdicts = [
        owner_role(command.assignments, context),
        guard_state(written, destroyed, context),
        machine_config_folder(written, destroyed, context),
        *(settings_shell_write(target, context) or path_write_verdict(target, context) for target in written),
        *(git_entry_verdict(target, context) for target in destroyed),
    ]
    if words:
        verdicts += [
            tool_install(words, context),
            tool_uninstall(words),
            plugin_removal(words),
            live_database(words, context),
            dashboard_approve(words),
            scheduled_task_change(words),
            git_write(words, context),
            github(words, context),
            production_migration(words, context),
            production_psql(words, command.assignments, context),
            production_drop(words, context),
            docker_destructive(words),
            stdin_read(command),
        ]
    if HELP_WORD in words:
        verdicts = [verdict for verdict in verdicts if verdict is None or verdict.decision != "warn"]
    elif production_read(words, context):
        verdicts = [verdict for verdict in verdicts if not _production_warning(verdict)]
    return strongest(verdicts) or ALLOW


def _production_warning(verdict: Verdict | None) -> bool:
    return verdict is not None and verdict.decision == "warn" and verdict.rule in PRODUCTION_RULES


def written_paths(tool_name: str, tool_input: Mapping[str, object], context: GuardContext) -> list[Path]:
    """The paths that a call writes, and the folders where its git writes run. The hook reads the
    lease of each one that lies in a project folder."""
    if tool_name in FILE_TOOLS:
        return [resolve(_file_path(tool_input), context)]
    if tool_name not in COMMAND_TOOLS:
        return []
    paths: list[Path] = []
    for command in simple_commands(str(tool_input.get("command", "")), context) or []:
        paths += [resolve(Path(target), command.context) for target in write_targets(command)]
        if command.words and (folder := git_write_folder(command.words, command.context)) is not None:
            paths.append(folder)
    return list(dict.fromkeys(paths))


#: What the guard knows of the holder of another session's lease, as the clause that ends the
#: sentence `the holder was ...` reads it.
HolderState = Literal["at rest", "gone", "in a turn", "unknown"]
#: The states of a holder whose lease a write may take without a warning.
FREE_HOLDER_STATES: frozenset[HolderState] = frozenset({"at rest", "gone"})
#: The fact of the warning `lease-held`, by the state of the holder that it warns on.
_HOLDER_FACTS: dict[HolderState, str] = {
    "in a turn": "is in the middle of a turn or runs a job",
    "unknown": "may be in the middle of a turn, because the session list could not be read",
}


def held_by_another(lease: BranchLease | None, session_id: str) -> BranchLease | None:
    """The open lease of a written branch when another session holds it. A claim that no session has
    taken yet holds against no one."""
    if lease is None or lease.session_id is None or lease.session_id == session_id:
        return None
    return lease


def lease_held(lease: BranchLease, state: HolderState) -> Verdict | None:
    """A write into a branch whose holder is in a turn, or whose holder the session list cannot tell,
    is warned. A holder at rest or gone lets the write run."""
    if state in FREE_HOLDER_STATES:
        return None
    return warn(
        LEASE_HELD_RULE,
        RuleText(
            fact=f"{lease.branch} is held by {lease.held_by}, which {_HOLDER_FACTS[state]}",
            consequence="Two sessions that write one worktree overwrite each other's files.",
            route="Wait until that turn ends, or work in another branch.",
        ),
    )
