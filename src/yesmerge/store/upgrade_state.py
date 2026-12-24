"""The upgrade state file, `upgrade.json` in the folder of the database. It holds the record of a pin
that has not ended, as `yesmerge.cli.upgrade` says. A write goes to a new file, which then replaces
the old one, so that a reader never sees half a file."""

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from yesmerge.models import FrozenModel
from yesmerge.store.connection import database_path
from yesmerge.store.logs import HOOK_LOG, append_log_line

STATE_FILE_NAME = "upgrade.json"
#: The step at which a pin resumes: the removal of the marketplace, its add at the program's tag, or
#: the install of the plugin at each recorded scope.
PinStep = Literal["remove", "add", "install"]


class PluginInstall(FrozenModel):
    """One install of the plugin that the pin restores: its scope, such as `project`, and the folder in
    which the install runs, the project folder or the home folder for the scope `user`."""

    scope: str
    folder: Path


class Pin(FrozenModel):
    """A pin that has not ended: the version of the program, where the plugin came from before the
    pin, such as `the marketplace source yesmerge/yesmerge#release`, the step at which the pin resumes,
    and each install that it still restores."""

    version: str
    named: str
    step: PinStep
    installs: tuple[PluginInstall, ...]


class UpgradeState(FrozenModel):
    """The content of the upgrade state file. Pydantic ignores a field that a later release adds."""

    pin: Pin | None = None


class _UnreadableState(BaseModel):
    """The log line of a state file that `read_state` cannot read, in the fields of a hook's failure."""

    hook: str = "upgrade-state"
    path: str
    error: str


def state_file() -> Path:
    """The upgrade state file, beside the database file of `database_path`, which refuses the live
    database to an editable install."""
    return database_path().parent / STATE_FILE_NAME


def read_state() -> UpgradeState:
    """The content of the state file. A missing file holds no record. A file that is no upgrade state
    counts as empty, and logs a WARNING to the hook log, because the next write replaces it."""
    path = state_file()
    try:
        return UpgradeState.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return UpgradeState()
    except ValidationError as error:
        line = _UnreadableState(path=str(path), error=str(error))
        append_log_line(HOOK_LOG, datetime.now(UTC), "WARNING", line)
        return UpgradeState()


def write_state(state: UpgradeState) -> None:
    """Replace the state file with `state`. The caller holds `MOVE_LOCK`, so one process writes at a
    time."""
    path = state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    written = path.with_name(f"{path.name}.{os.getpid()}.new")
    written.write_text(state.model_dump_json(exclude_none=True), encoding="utf-8")
    written.replace(path)
