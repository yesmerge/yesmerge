"""The Claude Code plugin `yesmerge@yesmerge` in a project: its install by `yesmerge project add`, the
doctor's line about the plugin cache, the warning for a project whose committed settings enable the
plugin while its primary checkout does not load it, the reasons that keep the old Claude Code parts
in `~/.claude/`, the plugin's key in the local settings of a worktree whose branch predates the
project's enabling commit, the folder of the plugin that a session of a checkout loads, and the
refusal to start a worker in a worktree whose session would not load the plugin once the guard's
entry is gone from the user settings file."""

from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, Field, ValidationError

from yesmerge import tool_version
from yesmerge.claude_config import session_user_settings
from yesmerge.cli import guard_install, service
from yesmerge.config import load_machine_config
from yesmerge.config.claude_settings import read_settings, write_settings
from yesmerge.config.paths import USER_SETTINGS
from yesmerge.domain.guard.entry import entry_is_gone
from yesmerge.domain.plugin_source import pinned_source
from yesmerge.models import Project, YesMergeError, validation_problems
from yesmerge.names import PLUGIN_ID
from yesmerge.origins import claude, git

#: The settings file of a project, below its checkout, that enables the plugin.
PROJECT_SETTINGS = PurePosixPath(".claude/settings.json")
#: The settings file of one checkout, which Claude Code reads beside `PROJECT_SETTINGS` and git
#: ignores.
LOCAL_SETTINGS = PurePosixPath(".claude/settings.local.json")
#: The key of a settings file that enables plugins.
ENABLED_PLUGINS = "enabledPlugins"
#: How long `install` waits for `MOVE_LOCK`, which a pin holds while its `claude plugin` commands run,
#: each for at most the 300 s of `claude.install_plugin`.
PIN_WAIT_SECONDS = 300.0


class _EnabledPlugins(BaseModel):
    """The key of a project's settings file that enables plugins. Pydantic ignores the other keys."""

    enabled_plugins: dict[str, object] = Field(default={}, validation_alias=ENABLED_PLUGINS)


def install(checkout: Path) -> None:
    """Pass the release tag of the running program in the home repository, `[supervisor]
    home_repository` of the machine config, to `claude.install_plugin`, as `pinned_source` says. That
    function adds the marketplace only when Claude Code knows no marketplace `yesmerge` yet, and
    installs the plugin at project scope in the primary checkout `checkout`. Both hold `MOVE_LOCK`, so
    that no pin removes the marketplace between them. Says when the committed settings file does not
    enable the plugin yet, because a worker's worktree holds only committed files."""
    machine = load_machine_config()
    with service.move_locked(service.MOVE_LOCK, PIN_WAIT_SECONDS):
        claude.install_plugin(pinned_source(machine.supervisor.home_repository, tool_version()), checkout)
    print(f"installed the plugin {PLUGIN_ID} in {checkout}")
    if not committed_settings_enable(checkout, machine.call_timeout_seconds):
        print(f"commit {PROJECT_SETTINGS}, so that each worktree of the project enables the plugin")


def cache_line(timeout: float) -> str:
    """The doctor's line: whether the plugin is in the plugin cache, or why the read failed."""
    try:
        row = claude.plugin_row(Path.home(), None, timeout)
    except YesMergeError as error:
        return f"plugin {PLUGIN_ID}: {error}"
    if row is None:
        return f"plugin {PLUGIN_ID}: not in the plugin cache; `yesmerge project add` installs it"
    return f"plugin {PLUGIN_ID}: in the plugin cache"


def warnings(checkout: Path, timeout: float) -> list[str]:
    """One line when the committed settings file of the primary checkout `checkout` enables the plugin,
    and a session of the checkout would not load it. A read that fails gives one line with the
    reason."""
    try:
        _, problem = _primary_checkout_check(checkout, timeout)
    except YesMergeError as error:
        return [f"warning: the plugin check of {checkout} failed: {error}"]
    if problem is None:
        return []
    return [f"warning: {checkout}/{PROJECT_SETTINGS} enables {PLUGIN_ID}, and {problem}"]


def old_parts_reasons(projects: Iterable[Project], timeout: float) -> list[str]:
    """One reason for each of `projects` that keeps the old Claude Code parts in `~/.claude/`: its
    committed settings file does not enable the plugin, a session of its primary checkout would not
    load the plugin, or the read failed. An empty list means that the old parts can go."""
    reasons = list[str]()
    for project in projects:
        try:
            enabled, problem = _primary_checkout_check(project.primary_checkout, timeout)
        except YesMergeError as error:
            reasons.append(f"the plugin check of {project.repo} failed: {error}")
            continue
        if not enabled:
            reasons.append(f"{project.repo} does not enable {PLUGIN_ID}")
        elif problem is not None:
            reasons.append(f"{project.repo} enables {PLUGIN_ID}, and {problem}")
    return reasons


def _primary_checkout_check(checkout: Path, timeout: float) -> tuple[bool, str | None]:
    """Whether the committed settings file of the primary checkout `checkout` enables the plugin, and
    why a session of the checkout would not load it, None when it would load it or the file does not
    enable it."""
    enabled = committed_settings_enable(checkout, timeout)
    return enabled, load_problem(checkout, None, timeout) if enabled else None


def committed_settings_enable(checkout: Path, timeout: float) -> bool:
    """Whether the settings file that `HEAD` of `checkout` holds enables the plugin, as
    `_settings_at_commit_enable` says."""
    return _settings_at_commit_enable(checkout, "HEAD", timeout)


def _settings_at_commit_enable(checkout: Path, commit: str, timeout: float) -> bool:
    """Whether the settings file that `commit` holds, read in `checkout`, enables the plugin. A commit
    without the file enables nothing. A file that is no JSON object of settings is refused."""
    text = git.file_at_commit(checkout, commit, str(PROJECT_SETTINGS), timeout)
    if text is None:
        return False
    try:
        settings = _EnabledPlugins.model_validate_json(text)
    except ValidationError as error:
        raise YesMergeError(
            f"{commit}:{PROJECT_SETTINGS} of {checkout} is no settings file: {validation_problems(error)}"
        ) from error
    return settings.enabled_plugins.get(PLUGIN_ID) is True


def enable_on_an_old_branch(worktree: Path, default_branch: str, timeout: float) -> None:
    """Enable the plugin in the local settings file of `worktree` when the committed settings file of
    `origin/<default_branch>` enables it and the one of the worktree's branch does not. Such a branch
    was made before the project enabled the plugin, and only its worker can merge the default branch
    into it. Refuses when git would not ignore the local settings file, because a commit could then
    take the file."""
    if committed_settings_enable(worktree, timeout):
        return
    git.fetch(worktree, default_branch, timeout)
    if not _settings_at_commit_enable(worktree, f"origin/{default_branch}", timeout):
        return
    if not git.is_ignored(worktree, str(LOCAL_SETTINGS), timeout):
        raise YesMergeError(
            f"the branch of {worktree} predates the commit of origin/{default_branch} that enables {PLUGIN_ID}, "
            f"and git does not ignore {LOCAL_SETTINGS}, where the launch would enable it; "
            f"merge origin/{default_branch} into the branch"
        )
    settings_path = worktree / LOCAL_SETTINGS
    settings, enabled = _enabled_plugins(settings_path)
    if enabled.get(PLUGIN_ID) is True:
        return
    write_settings(settings_path, settings | {ENABLED_PLUGINS: enabled | {PLUGIN_ID: True}})
    print(f"enabled {PLUGIN_ID} in {settings_path}, because the branch predates origin/{default_branch}")


def drop_key(settings_path: Path) -> None:
    """Drop the plugin's key from `enabledPlugins` of the settings file. A missing file and a file
    without the key stay as they are."""
    settings, enabled = _enabled_plugins(settings_path)
    if PLUGIN_ID not in enabled:
        return
    kept = {plugin: value for plugin, value in enabled.items() if plugin != PLUGIN_ID}
    write_settings(settings_path, settings | {ENABLED_PLUGINS: kept})


def _enabled_plugins(settings_path: Path) -> tuple[dict[str, object], dict[str, object]]:
    """The settings of the file, and its `enabledPlugins`. A file whose `enabledPlugins` is no object
    raises `YesMergeError`."""
    settings = read_settings(settings_path)
    try:
        return settings, _EnabledPlugins.model_validate(settings).enabled_plugins
    except ValidationError as error:
        raise YesMergeError(f"{settings_path} is no settings file: {validation_problems(error)}") from error


def load_problem(folder: Path, environment: Mapping[str, str] | None, timeout: float) -> str | None:
    """Why a session in `folder`, started with `environment`, would not load the plugin, or None when it
    would load it."""
    row = claude.plugin_row(folder, environment, timeout)
    if row is None:
        return "the plugin is not in the plugin cache; `yesmerge project add` installs it"
    if not row.enabled:
        return f"the settings of {folder} do not enable it; `claude plugin install {PLUGIN_ID} --scope project` does"
    return None


def loaded_folder(checkout: Path, environment: Mapping[str, str], timeout: float) -> Path:
    """The folder in the plugin cache of the plugin that a session in `checkout`, started with
    `environment`, loads: the folder of the install in `checkout`, or else of the install at user scope.
    The plugin list also holds the installs of other projects, each at its own version. Raises when no
    enabled install covers `checkout`."""
    rows = [row for row in claude.plugin_rows(checkout, environment, timeout) if row.enabled]
    of_checkout = [row for row in rows if row.project_path == checkout]
    at_user_scope = [row for row in rows if row.project_path is None]
    folder = next((row.install_path for row in of_checkout + at_user_scope), None)
    if folder is None:
        raise YesMergeError(
            f"no enabled install of {PLUGIN_ID} covers {checkout}; `yesmerge project add {checkout}` installs it"
        )
    return folder


def refuse_without_plugin(worktree: Path, environment: Mapping[str, str], timeout: float) -> None:
    """Refuse to start a worker in `worktree` whose session would not load the plugin, once the user
    settings file that `environment` gives the worker holds no guard entry, because no guard would then
    judge the worker's calls. While the file holds the entry, or cannot be read,
    `guard_install.refuse_a_wrong_entry` has judged the start."""
    settings_path = session_user_settings(USER_SETTINGS, environment)
    guard_install.refuse_a_wrong_entry(settings_path)
    if not entry_is_gone(settings_path):
        return
    problem = load_problem(worktree, environment, timeout)
    if problem is not None:
        raise YesMergeError(f"a worker would run without the guard, so none starts: {problem}")
