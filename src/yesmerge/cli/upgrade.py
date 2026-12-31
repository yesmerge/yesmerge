"""`yesmerge upgrade`: the daily check of the newest release, the snooze of its offer, the install of a
release that the human approved, and the pin of the plugin to the program.

`yesmerge upgrade --check` writes the newest release of the home repository into the upgrade state
file, for the offer of the session start of `yesmerge.hooks.upgrade_steps`. A check that fails gives
back the claim of the day, so that the next session start starts the check again.

`yesmerge upgrade --later [<days>]` stops the offer for 7 days, or for `<days>` days.

`yesmerge upgrade <version>` installs the release `<version>` from the package index on macOS and
Linux, as `install_checked` of `yesmerge.origins.uv_tool` says, and then pins the plugin to it. It
installs no release that is not newer than the installed one. The process imports each module that it
needs before uv runs, because uv rewrites the files of the running tool.

On native Windows, `yesmerge upgrade <version>` installs at the next sign-in, as
`yesmerge.cli.windows_upgrade` says.

`yesmerge upgrade --pin`, the pin, moves the marketplace `yesmerge` of Claude Code to the release
tag of the running program, `<home_repository>#v<version>`, and installs the plugin of that tag again
at each scope where the plugin was installed. The pin needs no yes of the human, because the program
does not change.

Claude Code has no command that changes the source of a marketplace, and the removal of a marketplace
uninstalls its plugin from every scope. So the pin writes its record into the upgrade state file
before the removal, and moves the record from step to step: `remove`, `add`, then `install`. A pin
that a kill or a failure stopped resumes at the step of its record, at the next session start. The
pin runs its `claude` commands in the home folder, outside every project, so that the removal leaves
the settings file of each project as it is."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel

from yesmerge import tool_version
from yesmerge.cli import service
from yesmerge.config import load_machine_config
from yesmerge.domain.plugin_source import pinned_source, release_key
from yesmerge.hooks.session_end import log_failure
from yesmerge.hooks.upgrade_steps import RELEASE_NOTES, differing_plugin
from yesmerge.models import YesMergeError
from yesmerge.names import MARKETPLACE, PLUGIN_ID, TOOL_NAME
from yesmerge.origins import claude, github, uv_tool
from yesmerge.store.logs import HOOK_LOG, LogLevel, append_log_line
from yesmerge.store.upgrade_state import (
    Pin,
    PluginInstall,
    local_day,
    read_state,
    release_claim,
    update_state,
)

#: The name of the pin in the hook log.
PIN_LOG_NAME = "upgrade-pin"
#: The name of the daily check in the hook log.
CHECK_LOG_NAME = "upgrade-check"


def index_requirement(tag: str) -> str:
    """The release of the tag `tag` from the package index, such as `yesmerge==0.1227.1`."""
    return f"{TOOL_NAME}=={tag.removeprefix('v')}"


#: The release of the package index that `upgrade <version>` installs. The install runs the Python of
#: the setup guide.
INDEX_SOURCE = uv_tool.ToolSource(options=("--python", "3.14"), requirement=index_requirement)


class UpgradeOutcome(BaseModel):
    """The line of `upgrade <version>` in the hook log: the installed version before, the version asked
    for, the outcome, such as `installed`, and the detail of the install's result."""

    hook: str = "upgrade"
    before: str
    version: str
    outcome: str
    detail: str = ""


def check() -> int:
    """Write the newest release of the home repository into the state file. A failure gives back the
    day's claim of the check, logs a WARNING, because the next session start checks again, and exits
    1."""
    machine = load_machine_config()
    try:
        tag = github.newest_release(machine.supervisor.home_repository, machine.call_timeout_seconds)
        newest = tag.removeprefix("v")
        release_key(newest)
        with service.move_locked(service.MOVE_LOCK, machine.call_timeout_seconds):
            update_state(newest=newest)
    except YesMergeError as error:
        release_claim("check", local_day())
        log_failure(CHECK_LOG_NAME, error, "WARNING")
        return 1
    print(f"the newest release is {newest}")
    return 0


def later(days: int) -> int:
    """Stop the offer of a new release for `days` days from today."""
    through = local_day() + timedelta(days=days)
    with service.move_locked(service.MOVE_LOCK, load_machine_config().call_timeout_seconds):
        update_state(snoozed_through=through)
    print(f"YesMerge offers no new release through {through}")
    return 0


def check_installable(version: str) -> None:
    """Raise unless `version` is a release version and uv installed the tool from the package index."""
    release_key(version)
    if not uv_tool.from_package_index():
        raise YesMergeError(
            f"uv did not install {TOOL_NAME} from the package index, such as from a git checkout, so "
            f"yesmerge upgrade leaves it as it is"
        )


def install(version: str) -> int:
    """Install the release `version` from the package index, and pin the plugin to it, under
    `MOVE_LOCK`. Print the outcome with the link of the release notes, and append it to the hook log.
    Exit 1 when the install failed. On native Windows, the caller runs `approve` of
    `yesmerge.cli.windows_upgrade` instead."""
    check_installable(version)
    line = UpgradeOutcome(before=tool_version(), version=version, outcome="failed")
    try:
        with service.move_locked(service.MOVE_LOCK, service.PAUSE_WAIT_SECONDS):
            install_newer(line)
    except YesMergeError as error:
        log_upgrade_failure(line, error)
        raise
    notes = RELEASE_NOTES.format(repository=load_machine_config().supervisor.home_repository, version=version)
    level, exit_code, printed = OUTCOMES[line.outcome]
    log_outcome(line, level)
    print(printed.format(tool=TOOL_NAME, before=line.before, version=version, notes=notes))
    return exit_code


#: The line that `upgrade <version>` prints after an install whose result is not `INSTALLED`.
_FAILED_LINE = "the upgrade of {tool} from {before} to {version} failed, as the lines above say"
#: The outcome of `install_newer`: its level in the hook log, the exit code of `upgrade <version>`,
#: and the line that it prints. The outcomes at WARNING come from a wait or a failed uv call, which a
#: later upgrade can pass. The outcomes at ERROR come from a release that failed its checks, or from a
#: uv call that passed its time limit.
OUTCOMES: dict[str, tuple[LogLevel, int, str]] = {
    uv_tool.InstallOutcome.INSTALLED: ("INFO", 0, "upgraded {tool} from {before} to {version}; what's new: {notes}"),
    "current": ("INFO", 0, "{tool} {before} is not older than {version}; installed nothing"),
    uv_tool.InstallOutcome.WAITED: ("WARNING", 1, _FAILED_LINE),
    uv_tool.InstallOutcome.UNCHANGED: ("WARNING", 1, _FAILED_LINE),
    uv_tool.InstallOutcome.REPAIRED: ("WARNING", 1, _FAILED_LINE),
    uv_tool.InstallOutcome.ROLLED_BACK: ("ERROR", 1, _FAILED_LINE),
    uv_tool.InstallOutcome.KEPT: ("ERROR", 1, _FAILED_LINE),
}


def install_newer(line: UpgradeOutcome, quiet: Callable[[], None] = uv_tool.no_wait) -> None:
    """Install the release `version` of `line` and pin the plugin to it. Write into `line` the installed
    release before, and the outcome: `current` without an install when the installed release is
    `version` or newer, and otherwise the outcome and the detail of the install's result. `quiet` waits
    before the install's uv call and before the repair of a partial tool. The caller holds `MOVE_LOCK`,
    so the installed release cannot change after its read."""
    installed = uv_tool.installed_tag(uv_tool.run_command).removeprefix("v")
    line.before = installed or line.before
    if installed and release_key(installed) >= release_key(line.version):
        line.outcome = "current"
        return
    request = uv_tool.InstallRequest(f"v{line.version}", INDEX_SOURCE, service.jobs_paused, quiet)
    result = uv_tool.install_checked(uv_tool.run_command, Path.cwd(), request)
    line.outcome, line.detail = result.outcome.value, result.detail
    if result.outcome is uv_tool.InstallOutcome.INSTALLED:
        pin_steps(line.version)


#: The failure that a later upgrade repairs: a lock that another run held.
_REPAIRED_LATER = (service.MoveLockHeldError,)


def log_upgrade_failure(line: UpgradeOutcome, error: YesMergeError) -> None:
    """Append the failure that ended the upgrade to the hook log: at WARNING a failure of
    `_REPAIRED_LATER`, and at ERROR every other failure, such as of the roll back. A failure after the
    install, such as of the pin, leaves the new release installed."""
    if line.outcome == "installed":
        outcome, level = f"installed, and then failed: {error}", "ERROR"
    else:
        outcome, level = f"failed: {error}", "WARNING" if isinstance(error, _REPAIRED_LATER) else "ERROR"
    log_outcome(line.model_copy(update={"outcome": outcome}), level)


def log_outcome(line: UpgradeOutcome, level: LogLevel) -> None:
    """Append the outcome of `upgrade <version>` to the hook log at `level`."""
    append_log_line(HOOK_LOG, datetime.now(UTC), level, line)


def pin() -> int:
    """Run the pin for the running program under `MOVE_LOCK`, which it tries once. A lock that another
    run holds is a normal outcome: that run is a pin or an install, and the pin logs it at INFO and
    exits 0. A failed step logs the error at ERROR, keeps the record, and raises."""
    try:
        with service.move_locked(service.MOVE_LOCK, 0):
            pin_steps(tool_version())
    except service.MoveLockHeldError as error:
        log_failure(PIN_LOG_NAME, error, "INFO")
    except Exception as error:
        log_failure(PIN_LOG_NAME, error, "ERROR")
        raise
    return 0


def pin_steps(version: str) -> None:
    """Pin the plugin to the program's `version`: resume the pin of the state file, or start one when
    the plugin differs from the program. A pin of another version, which an upgrade of the program
    stopped, starts again with its installs and the listed ones. The caller holds `MOVE_LOCK`."""
    pin = read_state().pin
    if pin is None:
        named = differing_plugin(version)
        if named is None:
            print(f"the plugin {PLUGIN_ID} matches the program {version}")
            return
        pin = Pin(version=version, named=named, step="remove", installs=_installs())
    elif pin.version != version:
        installs = tuple(dict.fromkeys((*pin.installs, *_installs())))
        pin = pin.model_copy(update={"version": version, "step": "remove", "installs": installs})
    _resume(_recorded(pin))


def _installs() -> tuple[PluginInstall, ...]:
    """Each install of the plugin that `plugin_rows` lists, at its scope, in its project folder, or in
    the home folder for the scope `user`."""
    rows = claude.plugin_rows(Path.home(), None, load_machine_config().call_timeout_seconds)
    return tuple(dict.fromkeys(PluginInstall(scope=row.scope, folder=row.project_path or Path.home()) for row in rows))


def _resume(pin: Pin) -> None:
    """Take the steps of `pin` from the step of its record, and remove the record once every install
    passed."""
    machine = load_machine_config()
    if pin.step == "remove":
        # A pin killed after its removal passed finds no marketplace.
        if claude.has_marketplace(machine.call_timeout_seconds):
            claude.remove_marketplace(Path.home())
        pin = _recorded(pin.model_copy(update={"step": "add"}))
    source = pinned_source(machine.supervisor.home_repository, pin.version)
    if pin.step == "add":
        claude.add_marketplace(source, Path.home())
        pin = _recorded(pin.model_copy(update={"step": "install"}))
    _install_each(pin)
    update_state(pin=None)
    print(f"moved the marketplace {MARKETPLACE} to {source}, from {pin.named}")


def _install_each(pin: Pin) -> None:
    """Install the plugin for each install of `pin`, and drop each install that passed from the record.
    A failed install keeps its place in the record, and raises after the other installs. An install
    whose folder is gone leaves the record without a run: Claude Code keeps the row of a removed
    folder, and its install would fail at each later pin."""
    failures = list[str]()
    for install in pin.installs:
        try:
            if install.folder.is_dir():
                claude.install_plugin_at(install.scope, install.folder)
        except YesMergeError as error:
            failures.append(f"the install at {install.scope} scope in {install.folder} failed: {error}")
            continue
        pin = _recorded(pin.model_copy(update={"installs": tuple(kept for kept in pin.installs if kept != install)}))
    if failures:
        raise YesMergeError("; ".join(failures))


def _recorded(pin: Pin) -> Pin:
    """Write `pin` into the state file, and return it."""
    update_state(pin=pin)
    return pin
