"""`yesmerge hook session-start`, the SessionStart hook. It gives a Claude session that the human
opens the GitHub App of the owner of the session's repository, as `yesmerge.config.github_apps` says:
it appends the variables of `app_variables` to the file that `CLAUDE_ENV_FILE` names, with an `unset`
of each token variable of gh that the session holds. Claude Code runs that file before each Bash
command of the session, so the session's own `gh` calls and `git push` run as the App. The hook writes
the lines before it asks for a renewal of the token. So after a failed renewal, the session uses the
last token while it lives, then fails with `HTTP 401`, and never writes as the human.

The hook writes nothing when the session's folder holds no repository of an owner with an App, and
when the session already runs with the App, such as a worker. When Claude Code names no such file,
or the hook cannot write it, the hook prints `UNEXPORTED_APP_LINE`. Claude Code adds the standard
output of the hook to the session's context, so the agent reads the line. A failed step appends its
error to the month's hook log, and the hook still exits 0. The run of the plugin's hook steps aside
while the session's user settings file holds the `SessionStart` entry, as
`yesmerge.domain.session_hooks` says."""

import os
import shlex
from collections.abc import Mapping
from pathlib import Path

from yesmerge.config import load_machine_config
from yesmerge.config.github_apps import GH_TOKEN_VARIABLES, app_folder, app_variables
from yesmerge.domain.session_hooks import user_entry_runs
from yesmerge.hooks.session_end import logged_failure
from yesmerge.origins.git import origin_owner
from yesmerge.origins.github_app_token import renewed_gh_folder

#: The variable by which Claude Code names a SessionStart hook's file of exported variables.
ENVIRONMENT_FILE_VARIABLE = "CLAUDE_ENV_FILE"
#: The line for the agent of a session that the hook could not give the App of `{owner}`.
UNEXPORTED_APP_LINE = (
    "The gh and git calls of this session sign in to GitHub as the human, because the session start "
    "could not give the session the GitHub App of {owner}. Post to GitHub only through yesmerge commands, "
    "which write as the App."
)


def session_start(*, plugin: bool) -> int:
    """Give the session the App of the owner of its repository, renew the App's token, and return 0
    whatever happened. The run of the plugin's hook, `plugin`, does nothing while the user settings
    file runs the hook."""
    with logged_failure("session-start"):
        if plugin and user_entry_runs("SessionStart"):
            return 0
        timeout = load_machine_config().call_timeout_seconds
        owner = origin_owner(Path.cwd(), timeout)
        if owner is None or not app_folder(owner).app_file.is_file():
            return 0
        lines = app_exports(os.environ, app_folder(owner).gh)
        if lines and not _exported(lines):
            print(UNEXPORTED_APP_LINE.format(owner=owner))
        renewed_gh_folder(owner, timeout)
    return 0


def app_exports(environment: Mapping[str, str], gh_folder: Path) -> list[str]:
    """The shell lines that export the variables of the App whose `gh` folder is `gh_folder`, and unset
    each variable of `GH_TOKEN_VARIABLES` that `environment` holds. None when `environment` already
    holds every one of the variables and no token variable."""
    exports = app_variables(gh_folder)
    held_tokens = [name for name in GH_TOKEN_VARIABLES if name in environment]
    if not held_tokens and all(environment.get(name) == value for name, value in exports.items()):
        return []
    lines = [f"export {name}={shlex.quote(value)}" for name, value in exports.items()]
    return lines + ([f"unset {' '.join(held_tokens)}"] if held_tokens else [])


def _exported(lines: list[str]) -> bool:
    """Append `lines` to the file that `ENVIRONMENT_FILE_VARIABLE` names, and return whether they are
    there. False when Claude Code names no file, or the file cannot be written, whose error goes to the
    month's hook log."""
    environment_file = os.environ.get(ENVIRONMENT_FILE_VARIABLE)
    if not environment_file:
        return False
    with logged_failure("session-start"):
        with Path(environment_file).open("a", encoding="utf-8", newline="\n") as file:
            file.write("".join(f"{line}\n" for line in lines))
        return True
    return False
