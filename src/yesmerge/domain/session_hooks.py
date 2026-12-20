"""The `SessionStart`, `Stop` and `SessionEnd` entries of the user settings file, which `yesmerge
standards install` writes.

Every platform gets the three entries. A session that starts outside the repository, such as in the
parent folder of the checkout, loads no settings of the project, which enable the plugin. Claude Code
2.1.353 does not load them when the session enters the repository later either. So only the user settings
file can give such a session the GitHub App, the check of its turn ends and the end of its lease.
Claude Code runs the `Stop` entry in every session of the machine, so `yesmerge hook stop` judges only a
session of a registered project, and a session that holds or held a lease.

The `SessionEnd` entry also gives the hook the time that it needs. Claude Code gives all `SessionEnd`
hooks together 1.5 seconds, then cancels them. The timeout of a hook in a settings file raises that limit,
and the timeout of a plugin's hook does not. On native Windows, the plugin's hook took about 1.5 seconds on
an idle machine, so the lease of the ended session stayed open.

A session can load the plugin too, so the plugin's hook of each of these events steps aside while the
session's user settings file holds the entry of its event. Claude Code runs the hooks of one event at the
same time, so two runs of `session-end` would race to end one lease."""

from typing import Literal

from yesmerge.claude_config import session_user_settings
from yesmerge.config.claude_settings import command_line, entry_hooks, event_entries, read_settings
from yesmerge.config.paths import USER_SETTINGS
from yesmerge.domain.guard.state import TOOL_COMMAND
from yesmerge.models import YesMergeError

SessionHookEvent = Literal["SessionStart", "Stop", "SessionEnd"]
#: The action of `yesmerge hook` that each entry runs, and the entry's timeout in seconds, as the
#: plugin's `hooks.json` gives them.
SESSION_HOOKS: dict[SessionHookEvent, tuple[str, int]] = {
    "SessionStart": ("session-start", 10),
    "Stop": ("stop", 12),
    "SessionEnd": ("session-end", 10),
}


def entry_command(event: SessionHookEvent) -> str:
    """The command of the event's entry: the installed tool by its absolute path, in the shell form."""
    return f'"{TOOL_COMMAND}" hook {SESSION_HOOKS[event][0]}'


def entry_hook(event: SessionHookEvent) -> dict[str, object]:
    """The hook of the event's entry, as the install writes it."""
    return {"type": "command", "command": entry_command(event), "timeout": SESSION_HOOKS[event][1]}


def hooks_of_entry(settings: dict[str, object], event: SessionHookEvent) -> list[dict[str, object]]:
    """Each hook of the event, in settings that `read_settings` accepted, that runs exactly the
    command of the event's entry."""
    return [
        hook
        for entry in event_entries(settings, event)
        for hook in entry_hooks(entry)
        if command_line(hook) == entry_command(event)
    ]


def user_entry_runs(event: SessionHookEvent) -> bool:
    """Whether the session's user settings file holds the event's entry, and the installed tool that
    the entry runs exists. A file that cannot be read holds no entry."""
    try:
        settings = read_settings(session_user_settings(USER_SETTINGS))
    except YesMergeError, OSError:
        return False
    return bool(hooks_of_entry(settings, event)) and TOOL_COMMAND.is_file()
