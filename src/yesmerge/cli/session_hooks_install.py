"""The `SessionStart`, `Stop` and `SessionEnd` entries in the user settings file: their write, which
`yesmerge standards install` runs, their removal with the old Claude Code parts, and the doctor's
warning about a missing entry. `yesmerge.domain.session_hooks` says which platform needs which entry."""

from collections.abc import Iterable
from pathlib import Path

from yesmerge.config.claude_settings import add_entry, read_settings, remove_hooks, write_settings
from yesmerge.domain.session_hooks import SESSION_HOOKS, SessionHookEvent, entry_hook, hooks_of_entry
from yesmerge.models import YesMergeError
from yesmerge.platform import current_platform

_INSTALL_COMMAND = "`yesmerge standards install`"


def needed_events() -> list[SessionHookEvent]:
    """The events whose entries this platform's sessions need: every event on the platform `wsl`, and
    `SessionStart` and `Stop` elsewhere."""
    return list(SESSION_HOOKS) if current_platform() == "wsl" else ["SessionStart", "Stop"]


def write_entries(settings_path: Path) -> None:
    """Add the entry of each needed event that the settings file lacks, keeping every other key, and
    print one line per event. The file is read right before the write, so a change that Claude Code saved
    during the install stays."""
    settings = read_settings(settings_path)
    events = needed_events()
    missing: list[SessionHookEvent] = [event for event in events if not hooks_of_entry(settings, event)]
    for event in missing:
        add_entry(settings, event, {"hooks": [entry_hook(event)]})
    if missing:
        write_settings(settings_path, settings)
    for event in events:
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
    """One line for each needed event whose entry the settings file lacks, or one line when the file
    cannot be read."""
    try:
        settings = read_settings(settings_path)
    except YesMergeError as error:
        return [f"warning: {error}"]
    return [
        f"warning: {settings_path} lacks the {event} entry of YesMerge; {_INSTALL_COMMAND} adds it"
        for event in needed_events()
        if not hooks_of_entry(settings, event)
    ]
