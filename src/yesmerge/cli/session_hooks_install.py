"""The `SessionStart`, `Stop` and `SessionEnd` entries in the user settings file: their write, which
`yesmerge standards install` runs, their removal with the old Claude Code parts, and the doctor's
warning about a missing entry. `yesmerge.domain.session_hooks` says why each platform needs the entries."""

from collections.abc import Iterable
from pathlib import Path

from yesmerge.config.claude_settings import add_entry, read_settings, remove_hooks, write_settings
from yesmerge.domain.session_hooks import SESSION_HOOKS, SessionHookEvent, entry_hook, hooks_of_entry
from yesmerge.models import YesMergeError

_INSTALL_COMMAND = "`yesmerge standards install`"


def write_entries(settings_path: Path) -> None:
    """Add the entry of each event of `SESSION_HOOKS` that the settings file lacks, keeping every
    other key, and print one line per event. The file is read right before the write, so a change that
    Claude Code saved during the install stays."""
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


def remove_entries(settings: dict[str, object], kept: Iterable[SessionHookEvent]) -> list[SessionHookEvent]:
    """Remove each hook of an event's entry from `settings`, which `read_settings` accepted, except the
    entries of the events `kept`, and return each event whose entry was removed."""
    removed: list[SessionHookEvent] = [event for event in present_events(settings) if event not in kept]
    for event in removed:
        remove_hooks(settings, event, hooks_of_entry(settings, event))
    return removed


def warnings(settings_path: Path) -> list[str]:
    """One line for each event of `SESSION_HOOKS` whose entry the settings file lacks, or one line
    when the file cannot be read."""
    try:
        settings = read_settings(settings_path)
    except YesMergeError as error:
        return [f"warning: {error}"]
    return [
        f"warning: {settings_path} lacks the {event} entry of YesMerge; {_INSTALL_COMMAND} adds it"
        for event in SESSION_HOOKS
        if not hooks_of_entry(settings, event)
    ]
