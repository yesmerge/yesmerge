"""The upgrade state file, `upgrade.json` in the folder of the database. It holds the record of a pin
that has not ended, the newest release of the daily check, the end of a snooze of the offer, the yes
of a Windows upgrade that waits for the next sign-in, and the outcome of the last Windows upgrade, as
`yesmerge.cli.upgrade` and `yesmerge.cli.windows_upgrade` say. A write goes to a new file, which then
replaces the old one, so that a reader never sees half a file. Each change holds the lock file
`upgrade.lock` beside the state file from its read to its write, so that two changes at once keep the
fields of both.

A claim is a file beside the state file that one session start of a day creates, such as
`upgrade-offer-2026-12-24`. The operating system lets only one creation of a file pass, so only one
session start of the day takes the step of the claim, such as the offer. The claim of an outcome holds
the outcome's id in place of a day, so that one session shows each outcome."""

import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from yesmerge.models import FrozenModel
from yesmerge.store.connection import database_path, take_lock
from yesmerge.store.logs import HOOK_LOG, append_log_line

STATE_FILE_NAME = "upgrade.json"
#: The lock file of the state file. The state file cannot hold its own lock, because each write
#: replaces it.
STATE_LOCK_NAME = "upgrade.lock"
#: The steps that a claim lets one session start take: the start of the daily check of the newest
#: release, the offer of that release or the reminder of a Windows upgrade, and the outcome of a
#: Windows upgrade. The claim of `stale-marker` lets one guard run log a stale install marker, and
#: holds the time of the marker's last write in place of a day.
ClaimedStep = Literal["check", "offer", "outcome", "stale-marker"]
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


class WaitingYes(FrozenModel):
    """The yes of a Windows upgrade, which the sign-in task installs: the version, and the day of the
    yes."""

    version: str
    day: date


class SignInOutcome(FrozenModel):
    """The outcome of the last Windows upgrade: its id, which names its claim, and the line for the
    human."""

    id: str
    line: str


class UpgradeState(FrozenModel):
    """The content of the upgrade state file: a pin that has not ended, the newest release that the
    daily check found, such as `0.1227.1`, the last day of a snooze of the offer, the yes of a Windows
    upgrade that waits, and the outcome of the last Windows upgrade. Pydantic ignores a field that a
    later release adds."""

    pin: Pin | None = None
    newest: str | None = None
    snoozed_through: date | None = None
    waiting: WaitingYes | None = None
    outcome: SignInOutcome | None = None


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


def local_day() -> date:
    """Today in the machine's time zone, the day of a claim and of a snooze."""
    return datetime.now(UTC).astimezone().date()


def update_state(**changes: object) -> None:
    """Replace the fields `changes` of the state file, and keep its other fields. The lock of the state
    file makes the read and the write one step, also for a caller that does not hold `MOVE_LOCK`."""
    lock_file = state_file().with_name(STATE_LOCK_NAME)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with lock_file.open("a", encoding="utf-8") as lock:
        take_lock(lock, None)
        write_state(read_state().model_copy(update=changes))


def claimed(step: ClaimedStep, day: date | str) -> bool:
    """Create the claim of `step` for `day`, or for the id of an outcome, and return whether this
    process created it. The first claim of a day also removes the claims of `step` of the other days."""
    path = _claim_file(step, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        return False
    for other in path.parent.glob(f"upgrade-{step}-*"):
        if other != path:
            other.unlink(missing_ok=True)
    return True


def release_claim(step: ClaimedStep, day: date) -> None:
    """Remove the claim of `step` for `day`, so that the next session start takes the step again, such
    as after a check that failed."""
    _claim_file(step, day).unlink(missing_ok=True)


def _claim_file(step: ClaimedStep, day: date | str) -> Path:
    return state_file().with_name(f"upgrade-{step}-{day}")


def write_state(state: UpgradeState) -> None:
    """Replace the state file with `state`. The caller holds the lock of the state file, so one process
    writes at a time."""
    path = state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    written = path.with_name(f"{path.name}.{os.getpid()}.new")
    written.write_text(state.model_dump_json(exclude_none=True), encoding="utf-8")
    written.replace(path)
