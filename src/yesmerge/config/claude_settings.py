"""Read and write a Claude Code settings file, keeping every key that YesMerge does not change. Read the
trust of a folder from the global config file of Claude Code."""

import json
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from yesmerge.models import YesMergeError, validation_problems

#: The key of a settings file that names the output style of a session.
OUTPUT_STYLE_KEY = "outputStyle"


class _Hook(BaseModel):
    model_config = ConfigDict(extra="allow")
    command: str = ""
    #: The arguments of a hook in Claude Code's exec form, which starts `command` with no shell.
    args: list[str] = []


class _MatcherGroup(BaseModel):
    model_config = ConfigDict(extra="allow")
    hooks: list[_Hook] = []


class _Settings(BaseModel):
    """The part of a Claude Code settings file that holds its hooks. Every other key stays as it is."""

    model_config = ConfigDict(extra="allow")
    hooks: dict[str, list[_MatcherGroup]] = {}


class _Permissions(BaseModel):
    additional_directories: list[str] = Field(default=[], validation_alias="additionalDirectories")


class _PermissionSettings(BaseModel):
    """The part of a Claude Code settings file that holds its permissions. Pydantic ignores the other
    keys."""

    permissions: _Permissions = _Permissions()


class _AutoMode(BaseModel):
    allow: list[str] = []


class _AutoModeSettings(BaseModel):
    """The part of a Claude Code settings file that holds its auto mode rules. Pydantic ignores the other
    keys."""

    auto_mode: _AutoMode = Field(default=_AutoMode(), validation_alias="autoMode")


class _FolderState(BaseModel):
    #: None while Claude Code has not asked about the folder.
    has_trust_dialog_accepted: bool | None = Field(default=None, validation_alias="hasTrustDialogAccepted")


class _GlobalConfig(BaseModel):
    """The part of the global config file of Claude Code that holds the state of each folder, by its
    path. Pydantic ignores the other keys."""

    projects: dict[str, _FolderState] = {}


def trusted_folder(global_config: Path, folder: Path) -> bool:
    """Whether the global config file `global_config` records the trust of the resolved `folder` or of a
    folder above it. Claude Code 2.1.353 asks no trust question in a folder below a trusted folder. A file
    that does not exist records no trust. A file whose `projects` have another shape is refused."""
    if not global_config.exists():
        return False
    try:
        state = _GlobalConfig.model_validate_json(global_config.read_bytes())
    except ValidationError as error:
        raise YesMergeError(
            f"{global_config} is not a config file of Claude Code: {validation_problems(error)}"
        ) from error
    trusted = {Path(path) for path, folder_state in state.projects.items() if folder_state.has_trust_dialog_accepted}
    return any(candidate in trusted for candidate in (folder, *folder.parents))


def read_settings(settings_path: Path) -> dict[str, object]:
    """The settings, empty for a file that does not exist. A file that is not a JSON object of settings
    is refused."""
    if not settings_path.exists():
        return {}
    try:
        settings = cast(dict[str, object], json.loads(settings_path.read_text(encoding="utf-8")))
        _Settings.model_validate(settings)
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as error:
        raise YesMergeError(f"{settings_path} is not a settings file: {error}") from error
    return settings


def additional_directories(settings_path: Path) -> list[str]:
    """Each entry of `permissions.additionalDirectories`, as the file writes it. A file that does not exist
    has none. A file whose `permissions` have another shape is refused."""
    try:
        return _PermissionSettings.model_validate(read_settings(settings_path)).permissions.additional_directories
    except ValidationError as error:
        raise YesMergeError(f"{settings_path} is not a settings file: {validation_problems(error)}") from error


def auto_mode_allow_rules(settings_path: Path) -> list[str]:
    """Each rule of `autoMode.allow`, as the file writes it. A file that does not exist has none. A file
    whose `autoMode` has another shape is refused."""
    try:
        return _AutoModeSettings.model_validate(read_settings(settings_path)).auto_mode.allow
    except ValidationError as error:
        raise YesMergeError(f"{settings_path} is not a settings file: {validation_problems(error)}") from error


def event_entries(settings: dict[str, object], event: str) -> list[dict[str, object]]:
    """Each entry of the event's hooks, in settings that `read_settings` accepted."""
    hooks = cast(dict[str, list[dict[str, object]]], settings.get("hooks", {}))
    return hooks.get(event, [])


def entry_hooks(entry: dict[str, object]) -> list[dict[str, object]]:
    """Each hook of the entry, in settings that `read_settings` accepted."""
    return cast(list[dict[str, object]], entry.get("hooks", []))


def entry_commands(entry: dict[str, object]) -> list[str]:
    """The command line of each hook of the entry, in settings that `read_settings` accepted."""
    return [command_line(hook) for hook in entry_hooks(entry)]


def command_line(hook: Mapping[str, object]) -> str:
    """The command of the hook, followed by the arguments of a hook in the exec form, each after one
    blank."""
    return " ".join((str(hook.get("command", "")), *cast(list[str], hook.get("args", []))))


def add_entry(settings: dict[str, object], event: str, entry: Mapping[str, object]) -> None:
    """Append the entry to the event's hooks."""
    hooks = cast(dict[str, list[object]], settings.setdefault("hooks", {}))
    hooks.setdefault(event, []).append(entry)


def remove_hooks(settings: dict[str, object], event: str, removed: list[dict[str, object]]) -> None:
    """Remove each hook of `removed` from its entry of the event, each entry that the removal leaves
    without a hook, the event when the removal leaves it without an entry, and the key `hooks` when
    the removal leaves it without an event."""
    removed_ids = {id(hook) for hook in removed}
    entries = event_entries(settings, event)
    for entry in list(entries):
        kept = [hook for hook in entry_hooks(entry) if id(hook) not in removed_ids]
        if len(kept) == len(entry_hooks(entry)):
            continue
        if kept:
            entry["hooks"] = kept
        else:
            entries.remove(entry)
    if not removed or entries:
        return
    hooks = cast(dict[str, object], settings["hooks"])
    hooks.pop(event)
    if not hooks:
        settings.pop("hooks")


def write_settings(settings_path: Path, settings: dict[str, object]) -> None:
    """Write the settings through a temporary file and a rename. A settings path that is a link keeps
    the link, and the file the link points at gets the settings. On Windows the rename fails while
    another process holds the file open, and the write then raises, so that the human runs the
    command again."""
    settings_path = settings_path.resolve()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=settings_path.parent, suffix=".tmp", delete=False
    ) as written:
        json.dump(settings, written, indent=2, ensure_ascii=False)
        written.write("\n")
    try:
        Path(written.name).replace(settings_path)
    except PermissionError as error:
        Path(written.name).unlink()
        raise YesMergeError(f"{settings_path} could not be replaced, {error}; run the command again") from error
