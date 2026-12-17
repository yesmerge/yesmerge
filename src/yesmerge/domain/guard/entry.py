"""The guard's entry in a Claude Code user settings file: its command, the read of the entries that
run the guard, and the check that the entry runs the installed guard. `yesmerge standards install`
writes the entry while it keeps the old Claude Code parts. The plugin's guard hook
steps aside while the entry judges every call, so this module imports only what the guard imports
itself."""

from pathlib import Path

from yesmerge.claude_config import session_user_settings
from yesmerge.config.claude_settings import command_line, entry_commands, event_entries, read_settings
from yesmerge.config.paths import USER_SETTINGS
from yesmerge.domain.guard import GUARD_MATCHER
from yesmerge.domain.guard.state import GUARD_ENTRY_MARKER, TOOL_COMMAND
from yesmerge.models import YesMergeError
from yesmerge.platform import current_platform


def guard_entry_hook() -> dict[str, object]:
    """The command of the guard's entry, the installed tool by its absolute path. Claude Code refuses
    the call only on the exit status 2, so a missing or crashing tool lets the call run. On Windows the
    entry takes the exec form, which starts the program with no shell, so that the guard runs also
    where Claude Code would run a shell form through PowerShell."""
    if current_platform() == "windows":
        return {"type": "command", "command": str(TOOL_COMMAND), "args": GUARD_ENTRY_MARKER.split()}
    return {"type": "command", "command": f'"{TOOL_COMMAND}" {GUARD_ENTRY_MARKER}'}


def guard_entry_command() -> str:
    """The command line of the guard's entry, as `entry_commands` reads it from a settings file."""
    return command_line(guard_entry_hook())


def entry_judges() -> bool:
    """Whether the guard's entry in the session's user settings file judges every call: the entry runs
    the installed tool on the matcher that the install writes, and the installed tool exists."""
    return entry_problem(session_user_settings(USER_SETTINGS)) is None and TOOL_COMMAND.is_file()


def entry_problem(settings_path: Path) -> str | None:
    """Why the settings file does not run the installed guard on every tool call it judges, or None
    when its guard entry runs the installed tool on the matcher that the install writes. A file that
    cannot be read has no entry."""
    try:
        entries = read_guard_entries(settings_path)[1]
    except (YesMergeError, OSError) as error:
        return str(error)
    commands = [command for entry in entries for command in guard_commands(entry)]
    if not commands:
        return f"missing from {settings_path}; `yesmerge standards install` adds it"
    if not all(str(TOOL_COMMAND) in command for command in commands):
        return f"{settings_path} runs a guard that is not the installed {TOOL_COMMAND}"
    if any(entry.get("matcher") != GUARD_MATCHER for entry in entries):
        return f"{settings_path} runs the guard on a matcher other than {GUARD_MATCHER}; `yesmerge standards install` sets it"
    return None


def entry_is_gone(settings_path: Path) -> bool:
    """Whether the settings file holds no hook that runs the guard. A file that cannot be read may hold
    the entry, so it counts as one with the entry."""
    try:
        return not read_guard_entries(settings_path)[1]
    except YesMergeError, OSError:
        return False


def read_guard_entries(settings_path: Path) -> tuple[dict[str, object], list[dict[str, object]]]:
    """The settings, empty for a file that does not exist, and each `PreToolUse` entry that holds a
    hook running the guard, as the file holds it. A file that is not a JSON object of settings is
    refused."""
    settings = read_settings(settings_path)
    return settings, [entry for entry in event_entries(settings, "PreToolUse") if guard_commands(entry)]


def guard_commands(entry: dict[str, object]) -> list[str]:
    """The commands of the entry's hooks that run the guard, in an entry that `read_settings` accepted."""
    return [command for command in entry_commands(entry) if runs_guard(command)]


def runs_guard(command: str) -> bool:
    return GUARD_ENTRY_MARKER in command
