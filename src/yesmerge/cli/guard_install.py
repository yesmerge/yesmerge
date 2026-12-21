"""The guard's entry in the user settings file: its write and its removal, which
`yesmerge standards install` runs, the doctor's line about the entry, and the refusal to start a worker
while the entry does not run the installed guard. The one entry runs the installed guard in every
session of the OS user, so the install writes it only while it keeps the old Claude Code parts."""

from pathlib import Path
from typing import cast

from yesmerge.config.claude_settings import (
    add_entry,
    command_line,
    entry_hooks,
    event_entries,
    remove_hooks,
    write_settings,
)
from yesmerge.config.paths import USER_SETTINGS
from yesmerge.domain.guard import GUARD_MATCHER, HOOK_TIMEOUT_SECONDS
from yesmerge.domain.guard.entry import (
    entry_is_gone,
    entry_problem,
    guard_commands,
    guard_entry_command,
    guard_entry_hook,
    read_guard_entries,
    runs_guard,
)
from yesmerge.domain.guard.state import TOOL_COMMAND
from yesmerge.models import YesMergeError

#: The event of the guard's entry.
_GUARD_EVENT = "PreToolUse"


def write_entry(settings_path: Path) -> None:
    """Add the guard's `PreToolUse` entry to the settings file, or rewrite the matcher and the guard's
    command of the entry the file holds already, keeping every other key, through a temporary file and
    a rename. A settings file whose entry has the matcher and the command already stays as it is."""
    settings, entries = read_guard_entries(settings_path)
    if entries and all(_is_current(entry) for entry in entries):
        print("the guard entry is present")
        return
    if entries:
        _rewrite(settings_path, entries)
        change = f"rewrote the guard entry in {settings_path} to run {guard_entry_command()} on {GUARD_MATCHER}"
    else:
        _add_guard_entry(settings)
        change = f"added the guard entry to {settings_path}"
    write_settings(settings_path, settings)
    print(change)


def remove_entry(settings: dict[str, object]) -> bool:
    """Remove each hook that runs the guard from `settings`, which `read_settings` accepted, and each
    entry that the removal leaves without a hook. Return whether a hook was removed."""
    guard_hooks = [
        hook
        for entry in event_entries(settings, _GUARD_EVENT)
        for hook in entry_hooks(entry)
        if runs_guard(command_line(hook))
    ]
    remove_hooks(settings, _GUARD_EVENT, guard_hooks)
    return bool(guard_hooks)


def _is_current(entry: dict[str, object]) -> bool:
    """Whether the guard entry has the matcher and the command that the install writes."""
    return entry.get("matcher") == GUARD_MATCHER and set(guard_commands(entry)) == {guard_entry_command()}


def _rewrite(settings_path: Path, entries: list[dict[str, object]]) -> None:
    """Set the matcher of each guard entry and the command of each of its guard hooks. An entry with
    another matcher that also holds another hook is refused, because the matcher would change the
    calls that hook runs on."""
    if any(
        entry.get("matcher") != GUARD_MATCHER and len(guard_commands(entry)) < len(cast(list[object], entry["hooks"]))
        for entry in entries
    ):
        raise YesMergeError(
            f"{settings_path} holds the guard hook in an entry with other hooks; "
            "move the guard hook to an entry of its own and run the install again"
        )
    for entry in entries:
        entry["matcher"] = GUARD_MATCHER
        for hook in entry_hooks(entry):
            if runs_guard(command_line(hook)):
                hook.pop("args", None)
                hook.update(guard_entry_hook())


def _add_guard_entry(settings: dict[str, object]) -> None:
    entry = {"matcher": GUARD_MATCHER, "hooks": [guard_entry_hook() | {"timeout": HOOK_TIMEOUT_SECONDS}]}
    add_entry(settings, _GUARD_EVENT, entry)


def entry_line(problem: str | None) -> str:
    """The doctor's line on the `problem` that `entry_problem` found in the user settings file: whether
    the file holds the guard's entry, and whether the entry runs the installed tool on the matcher that
    the install writes."""
    return f"guard entry: {problem or f'{USER_SETTINGS} runs {TOOL_COMMAND}'}"


def user_entry_problem() -> str | None:
    """The problem that `entry_problem` finds in the guard's entry of the user settings file."""
    return entry_problem(USER_SETTINGS)


def refuse_a_wrong_entry(settings_path: Path) -> None:
    """Refuse to start a worker while the worker's user settings file `settings_path` holds a guard
    entry that does not run the installed guard, or cannot be read, because the worker would then run
    unguarded. A file without the entry passes here: the launch then checks the plugin in the worker's
    worktree, as `plugin_check.refuse_without_plugin` says."""
    problem = entry_problem(settings_path)
    if problem is not None and not entry_is_gone(settings_path):
        raise YesMergeError(f"a worker would run without the guard, so none starts: {problem}")
