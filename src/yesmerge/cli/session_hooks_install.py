"""The `SessionStart`, `Stop` and `SessionEnd` entries in the user settings file: their write, which
`yesmerge standards install` runs on the platform `wsl`, their removal with the old Claude Code parts,
and the doctor's warning about a missing entry. `yesmerge.domain.session_hooks` says why WSL2 needs
them."""

from pathlib import Path

from yesmerge.config.claude_settings import add_entry, read_settings, remove_hooks, write_settings
from yesmerge.domain.session_hooks import SESSION_HOOKS, SessionHookEvent, entry_hook, hooks_of_entry
from yesmerge.models import YesMergeError
from yesmerge.platform import current_platform

_INSTALL_COMMAND = "`yesmerge standards install`"


def needed() -> bool:
    """Whether this platform's sessions need the entries: a WSL2 session of the Desktop app loads no
    plugin. A session on any other platform runs the plugin's hooks, or the hooks of its project's
    own settings file."""
    return current_platform() == "wsl"


def write_entries(settings_path: Path) -> None:
    """Add each event's entry that the settings file lacks, keeping every other key, and print one
    line per event. The file is read right before the write, so a change that Claude Code saved during
    the install stays."""
    settings = read_settings(settings_path)
    missing: list[SessionHookEvent] = [event for event in SESSION_HOOKS if not hooks_of_entry(settings, event)]
    for event in missing:
        add_entry(settings, event, {"hooks": [entry_hook(event)]})
    if missing:
        write_settings(settings_path, settings)
    for event in SESSION_HOOKS:
        print(
            f"added the {event} entry to {settings_path}"
            if event in missing
            else f"the {event} entry is present in {settings_path}"
        )


def present_events(settings: dict[str, object]) -> list[SessionHookEvent]:
    """Each event whose entry `settings`, which `read_settings` accepted, holds."""
    return [event for event in SESSION_HOOKS if hooks_of_entry(settings, event)]


def remove_entries(settings: dict[str, object]) -> list[SessionHookEvent]:
    """Remove each hook of an event's entry from `settings`, which `read_settings` accepted, and
    return each event whose entry was removed."""
    removed = present_events(settings)
    for event in SESSION_HOOKS:
        remove_hooks(settings, event, hooks_of_entry(settings, event))
    return removed


def warnings(settings_path: Path) -> list[str]:
    """One line for each event whose entry the settings file lacks, or one line when the file cannot
    be read."""
    try:
        settings = read_settings(settings_path)
    except YesMergeError as error:
        return [f"warning: {error}"]
    return [
        f"warning: {settings_path} lacks the {event} entry of YesMerge; {_INSTALL_COMMAND} adds it"
        for event in SESSION_HOOKS
        if not hooks_of_entry(settings, event)
    ]
