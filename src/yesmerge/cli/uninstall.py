"""`yesmerge uninstall`: the removal of what YesMerge wrote on the machine. The command builds one list of
removals by reads only, and prints it. With `--yes`, it holds the runner's lock and runs the removals in
order: the scheduled jobs, the marketplace with the plugin, the plugin's folders of the Claude config
folder, the old Claude Code parts, the skill links of Codex and of the Antigravity CLI, the installed
folder, and the worker settings file of each worktree of each registered project, which holds the
Claude token. With `--purge`, the machine config folder and the file of the move lock go last, and the
state folder after the lock is released. Then it prints each file of each registered project that
still names YesMerge, and the command that removes the package."""

import os
import shutil
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

from yesmerge.claude_config import session_user_settings
from yesmerge.cli import plugin_check, service, standards
from yesmerge.cli.plugin_check import LOCAL_SETTINGS, PROJECT_SETTINGS
from yesmerge.cli.runner import WORKER_SETTINGS_NAME
from yesmerge.cli.runner_lock import runner_lock
from yesmerge.config import load_machine_config, paths
from yesmerge.config.paths import USER_SETTINGS_BELOW_HOME
from yesmerge.domain.guard.state import MACHINE_CONFIG_FOLDER
from yesmerge.domain.vendors import VENDORS
from yesmerge.models import YesMergeError
from yesmerge.names import MARKETPLACE, PLUGIN_ID, TOOL_NAME
from yesmerge.origins import agent_clis, claude
from yesmerge.project.templates import TEMPLATE_TARGETS
from yesmerge.store.connection import STATE_FOLDER, DatabaseError

#: The program of Claude Code, which removes the marketplace.
_CLAUDE_PROGRAM = VENDORS["claude"].program
#: The last line of the list, which names the command that runs the listed removals.
_HINT = f"run `{TOOL_NAME} uninstall --yes` to remove them, and add `--purge` to remove the records too"
_HINT_WITH_PURGE = f"run `{TOOL_NAME} uninstall --yes --purge` to remove them"
#: The settings file below a project folder of each scope of a plugin install that has a project.
_PROJECT_SETTINGS_BY_SCOPE = {
    "project": Path(PROJECT_SETTINGS),
    "local": Path(LOCAL_SETTINGS),
}
#: The folders of the plugin below the Claude config folder that the removal of the marketplace can leave:
#: the plugin cache of the marketplace, and the data folder of the plugin.
PLUGIN_FOLDERS = (Path("plugins") / "cache" / MARKETPLACE, Path("plugins") / "data" / PLUGIN_ID.replace("@", "-"))
#: The command that removes the package, which a program cannot do while it runs from the package.
_PACKAGE_REMOVAL = f"uv tool uninstall {TOOL_NAME}"


class _Removal(NamedTuple):
    """One step of the uninstall: a line for each thing that it removes, and the call that removes them
    and prints one line per removed thing."""

    lines: Sequence[str]
    remove: Callable[[], object]


def _printed(lines: Sequence[str], remove: Callable[[], object]) -> _Removal:
    """The removal by `remove`, a call that prints nothing, which then prints each of `lines`."""

    def remove_and_print() -> None:
        remove()
        for line in lines:
            print(f"removed: {line}")

    return _Removal(lines, remove_and_print)


def uninstall(confirmed: bool, purge: bool) -> int:
    """Print each removal. With `confirmed`, run each removal under the runner's lock, then print each
    file of each registered project that still names YesMerge, and the command that removes the package.
    Without `confirmed`, write nothing. A failed removal raises with its error, and names each removal
    that did not run."""
    checkouts = _registered_checkouts()
    if not confirmed:
        for line in _lines(_removals(purge, checkouts)):
            print(f"would remove: {line}")
        print(_HINT_WITH_PURGE if purge else _HINT)
        return 0
    # The lock creates its file in the state folder, so the list is built after the lock is taken. The
    # open lock file blocks the removal of its folder on Windows, so the state folder goes after the
    # lock is released.
    with runner_lock(wait=True):
        removals = _removals(purge, checkouts)
        after_the_lock = [removal for removal in removals[-1:] if removal.lines == [str(STATE_FOLDER)]]
        _run(removals[: len(removals) - len(after_the_lock)], after_the_lock)
    _run(after_the_lock, [])
    for path in _files_that_name_the_tool(checkouts):
        print(
            f"names {TOOL_NAME}: {path}; remove its parts of YesMerge by a commit of the project, and the file when YesMerge wrote all of it"
        )
    print(f"run: {_PACKAGE_REMOVAL}")
    return 0


def _run(removals: Sequence[_Removal], later: Sequence[_Removal]) -> None:
    """Run each removal in order. A failed removal raises with its error, and names each removal from
    it on and each of `later`."""
    for index, removal in enumerate(removals):
        try:
            removal.remove()
        except (OSError, YesMergeError) as error:
            left = "; ".join(_lines([*removals[index:], *later]))
            raise YesMergeError(f"{error}; these removals did not run: {left}") from error


def _lines(removals: Iterable[_Removal]) -> list[str]:
    return [line for removal in removals for line in removal.lines]


def _removals(purge: bool, checkouts: Sequence[Path]) -> list[_Removal]:
    """The removals of what exists now, in their order, by reads only, with the worker settings files
    of the worktrees of `checkouts`. A removal whose things are all gone is left out, so a second run
    starts again and skips what the first run removed."""
    home = standards.HOME
    config_folder = claude_config_folder(home)
    job_files = [str(path) for path in service.installed_files()]
    removals = [
        _Removal(job_files, lambda: service.uninstall(None)),
        _timer_stamps_removal(),
        _marketplace_removal(),
        *_path_removals(config_folder / folder for folder in PLUGIN_FOLDERS),
        _Removal(standards.old_parts(home), lambda: standards.remove_old_parts(home)),
        _reviewer_links_removal(home),
        *_path_removals([standards.installed_folder(home)]),
        *_path_removals(_worker_settings_files(checkouts)),
    ]
    if purge:
        # The removal of the jobs takes the move lock, which creates its file.
        move_lock = [str(service.MOVE_LOCK)] if job_files or service.MOVE_LOCK.exists() else []
        removals += [
            *_path_removals([MACHINE_CONFIG_FOLDER]),
            _printed(move_lock, lambda: service.MOVE_LOCK.unlink(missing_ok=True)),
            *_path_removals([STATE_FOLDER]),
        ]
    return [removal for removal in removals if removal.lines]


def _timer_stamps_removal() -> _Removal:
    """The removal of each stamp that systemd keeps of a timer of YesMerge. The removal of the jobs
    removes the stamp of each timer whose unit file exists, and an older `yesmerge service uninstall`
    left the stamp behind, so this removal takes the stamps that are still there."""
    stamps = sorted(paths.SYSTEMD_USER_TIMER_STAMPS.glob(f"stamp-{TOOL_NAME}-*.timer"))

    def remove_stamps() -> None:
        for stamp in stamps:
            stamp.unlink(missing_ok=True)

    return _printed([str(stamp) for stamp in stamps], remove_stamps)


def _marketplace_removal() -> _Removal:
    """The removal of the plugin's key in the settings file of each install, and then of the
    marketplace, which uninstalls the plugin. A machine whose PATH does not find Claude Code has no
    marketplace to remove."""
    if not agent_clis.on_the_path(_CLAUDE_PROGRAM, os.environ):
        return _Removal([], lambda: None)
    timeout = load_machine_config().call_timeout_seconds
    if not claude.has_marketplace(timeout):
        return _Removal([], lambda: None)
    home = standards.HOME
    settings_files = list(
        dict.fromkeys(plugin_settings_file(row, home) for row in claude.plugin_rows(home, None, timeout))
    )
    lines = [
        f"the marketplace {MARKETPLACE} of Claude Code, with the plugin {PLUGIN_ID}",
        *(f"the key {PLUGIN_ID} of enabledPlugins in {path}" for path in settings_files),
    ]

    def remove_keys_and_marketplace() -> None:
        # The removal of the marketplace drops the key only from the settings files of the folder in
        # which it runs, as Claude Code 2.1.351 showed on the test of #3013. The keys go first, so
        # that a failed drop keeps the marketplace, and a second run lists the same installs again.
        for path in settings_files:
            plugin_check.drop_key(path)
        claude.remove_marketplace()

    return _printed(lines, remove_keys_and_marketplace)


def plugin_settings_file(row: claude.PluginRow, home: Path) -> Path:
    """The settings file whose `enabledPlugins` holds the plugin's key for the install of `row`."""
    below_project = _PROJECT_SETTINGS_BY_SCOPE.get(row.scope)
    if row.project_path is None or below_project is None:
        return session_user_settings(home / USER_SETTINGS_BELOW_HOME)
    return row.project_path / below_project


def claude_config_folder(home: Path) -> Path:
    """The folder that `CLAUDE_CONFIG_DIR` names, or `.claude` of `home` without the variable."""
    return session_user_settings(home / USER_SETTINGS_BELOW_HOME).parent


def _reviewer_links_removal(home: Path) -> _Removal:
    links = standards.reviewer_skill_links(home)

    def unlink_each() -> None:
        for link in links:
            link.unlink()

    return _printed([str(link) for link in links], unlink_each)


def _path_removals(paths: Iterable[Path]) -> list[_Removal]:
    """One removal per path of `paths` that exists: a folder with all it holds, or a file."""
    return [_printed([str(path)], lambda path=path: _remove_path(path)) for path in paths if path.exists()]


def _remove_path(path: Path) -> None:
    """Remove `path`. A path that an earlier removal took is no failure: the removal of the marketplace
    by Claude Code 2.1.352 deletes the plugin's data folder too."""
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _worker_settings_files(checkouts: Iterable[Path]) -> list[Path]:
    """The worker settings file that the runner writes into the git folder of each worktree, of each
    checkout of `checkouts`. Git removes the file with its worktree, so the files listed here belong to
    worktrees that stayed, such as one whose removal Windows refused."""
    return sorted(
        path for checkout in checkouts for path in (checkout / ".git" / "worktrees").glob(f"*/{WORKER_SETTINGS_NAME}")
    )


def _registered_checkouts() -> list[Path]:
    """The primary checkout of each registered project, read before any removal, because `--purge`
    removes the database. A database that cannot be read gives no checkout, and one line says so."""
    try:
        return [project.primary_checkout for project in standards.registered_projects()]
    except DatabaseError as error:
        print(f"warning: the registered projects were not read, so their files are not listed: {error}")
        return []


def _files_that_name_the_tool(checkouts: Iterable[Path]) -> list[Path]:
    """Each file of each checkout that `yesmerge init` writes, such as `AGENTS.md`, that exists and
    names YesMerge in its name or its text."""
    return [
        path
        for checkout in checkouts
        for path in (checkout / target for target in TEMPLATE_TARGETS.values())
        if path.is_file() and TOOL_NAME in f"{path.name}\n{path.read_text(errors='replace')}".lower()
    ]
