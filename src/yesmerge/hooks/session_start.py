"""`yesmerge hook session-start`, the SessionStart hook. It gives a Claude session that the human
opens the agents' own GitHub account: it appends `GH_TOKEN` of the worker environment file and the git
settings of `with_agents_git` to the file that `CLAUDE_ENV_FILE` names. Claude Code runs that file
before each Bash command of the session, so the session's own `gh` calls and `git push` run as the
agents.

The hook writes nothing when the machine holds no agents' token, when Claude Code names no such file,
and when the session already runs with the agents' token and its git settings, such as a worker. It prints nothing to
standard output, because Claude Code adds that output to the session's context. A failed step appends
its error to the month's hook log, and the hook still exits 0, so the session starts under the human's
own sign-in. The run of the plugin's hook steps aside while the session's user settings file holds
the `SessionStart` entry, as `yesmerge.domain.session_hooks` says."""

import os
import shlex
from collections.abc import Mapping
from pathlib import Path

from yesmerge.config.agents_account import AGENTS_TOKEN_VARIABLE, agents_token, with_agents_git
from yesmerge.domain.session_hooks import user_entry_runs
from yesmerge.hooks.session_end import logged_failure

#: The variable by which Claude Code names a SessionStart hook's file of exported variables.
ENVIRONMENT_FILE_VARIABLE = "CLAUDE_ENV_FILE"


def session_start(*, plugin: bool) -> int:
    """Append the agents' account to the session's file of exported variables, and return 0 whatever
    happened. The run of the plugin's hook, `plugin`, does nothing while the user settings file runs
    the hook."""
    with logged_failure("session-start"):
        if plugin and user_entry_runs("SessionStart"):
            return 0
        environment_file = os.environ.get(ENVIRONMENT_FILE_VARIABLE)
        lines = agents_account_exports(os.environ)
        if environment_file and lines:
            with Path(environment_file).open("a", encoding="utf-8", newline="\n") as file:
                file.write("".join(f"{line}\n" for line in lines))
    return 0


def agents_account_exports(environment: Mapping[str, str]) -> list[str]:
    """The shell lines that export the agents' token and its git settings, or none when the machine
    holds no agents' token or `environment` already holds the token and every one of the settings."""
    token = agents_token()
    if token is None:
        return []
    exports = with_agents_git({AGENTS_TOKEN_VARIABLE: token})
    if all(environment.get(name) == value for name, value in exports.items()):
        return []
    return [f"export {name}={shlex.quote(value)}" for name, value in exports.items()]
