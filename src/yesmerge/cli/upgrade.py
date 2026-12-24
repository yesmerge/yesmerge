"""`yesmerge upgrade --pin`, the pin. It moves the marketplace `yesmerge` of Claude Code to the release
tag of the running program, `<home_repository>#v<version>`, and installs the plugin of that tag again
at each scope where the plugin was installed. The pin needs no yes of the human, because the program
does not change.

Claude Code has no command that changes the source of a marketplace, and the removal of a marketplace
uninstalls its plugin from every scope. So the pin writes its record into the upgrade state file
before the removal, and moves the record from step to step: `remove`, `add`, then `install`. A pin
that a kill or a failure stopped resumes at the step of its record, at the next session start. The
pin runs its `claude` commands in the home folder, outside every project, so that the removal leaves
the settings file of each project as it is."""

from pathlib import Path

from yesmerge import tool_version
from yesmerge.cli import service
from yesmerge.config import load_machine_config
from yesmerge.domain.plugin_source import pinned_source
from yesmerge.hooks.session_end import log_failure
from yesmerge.hooks.upgrade_steps import differing_plugin
from yesmerge.models import YesMergeError
from yesmerge.names import MARKETPLACE, PLUGIN_ID
from yesmerge.origins import claude
from yesmerge.store.upgrade_state import Pin, PluginInstall, UpgradeState, read_state, write_state

#: The name of the pin in the hook log.
PIN_LOG_NAME = "upgrade-pin"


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
    the home folder for the scope `user`. The list leaves out a project or a local install whose folder
    is gone: Claude Code keeps the row of a removed folder, and its install would fail at each session
    start."""
    rows = claude.plugin_rows(Path.home(), None, load_machine_config().call_timeout_seconds)
    installs = (PluginInstall(scope=row.scope, folder=row.project_path or Path.home()) for row in rows)
    return tuple(dict.fromkeys(install for install in installs if install.folder.is_dir()))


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
    write_state(UpgradeState())
    print(f"moved the marketplace {MARKETPLACE} to {source}, from {pin.named}")


def _install_each(pin: Pin) -> None:
    """Install the plugin for each install of `pin`, and drop each install that passed from the record.
    A failed install keeps its place in the record, and raises after the other installs. An install
    whose folder is gone, such as a project removed after the record was written, leaves the record
    without a run, because it would fail at each later pin."""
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
    write_state(UpgradeState(pin=pin))
    return pin
