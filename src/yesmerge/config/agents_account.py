"""The agents' own GitHub account: the token of `AGENTS_TOKEN_VARIABLE` in the machine config's
`[usage] worker_environment_file`. Each worker and each headless run, such as a reviewer run, gets the
token with the other variables of the file, and the git settings of `with_agents_git`. Each write of
the GitHub origin and the push of the git origin run with `agents_environment`, also in the human's
own Claude session and in the runner's pass. A Claude session that the human opens gets the token and
the git settings from the plugin's SessionStart hook, `yesmerge.hooks.session_start`, so its own `gh`
and `git push` calls run as the agents too. Without the token, every agent posts under gh's own
sign-in and pushes with git's own credentials."""

import os
from collections.abc import Mapping

from yesmerge.config import load_machine_config
from yesmerge.config.files import first_dotenv_value

#: The variable of the agents' token. gh reads it before its own sign-in, and gh's git credential
#: helper answers with it.
AGENTS_TOKEN_VARIABLE = "GH_TOKEN"
#: The git settings, by the variables `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>` and
#: `GIT_CONFIG_VALUE_<n>`, that push to github.com over HTTPS with `AGENTS_TOKEN_VARIABLE`. The SSH
#: addresses of github.com become HTTPS addresses, because an SSH push signs in with the human's own
#: key. The empty helper clears every credential helper of the human's own git config, such as the
#: keychain's, and gh's helper then answers alone.
_AGENTS_GIT_SETTINGS = (
    ("url.https://github.com/.insteadOf", "git@github.com:"),
    ("url.https://github.com/.insteadOf", "ssh://git@github.com/"),
    ("credential.https://github.com.helper", ""),
    ("credential.https://github.com.helper", "!gh auth git-credential"),
)


def agents_token() -> str | None:
    """The agents' token of the machine config's `[usage] worker_environment_file`, or None when the
    file is missing or holds no token."""
    path = load_machine_config().usage.worker_environment_file
    return first_dotenv_value(path, [AGENTS_TOKEN_VARIABLE])


def agents_environment() -> dict[str, str] | None:
    """The environment of a gh or git call that writes to GitHub under the agents' account: this
    process's environment with the agents' token and the git settings of `with_agents_git`. None
    without the token, so that the call runs in this process's environment."""
    token = agents_token()
    if token is None:
        return None
    return with_agents_git({**os.environ, AGENTS_TOKEN_VARIABLE: token})


def with_agents_git(environment: Mapping[str, str]) -> dict[str, str]:
    """`environment` with the git settings that push with its `AGENTS_TOKEN_VARIABLE`, or
    `environment` unchanged when it holds no token. The settings take the numbers from 0, and replace
    the `GIT_CONFIG_COUNT` of `environment` and its settings of the same numbers."""
    if not environment.get(AGENTS_TOKEN_VARIABLE):
        return dict(environment)
    settings = {"GIT_CONFIG_COUNT": str(len(_AGENTS_GIT_SETTINGS))}
    for index, (key, value) in enumerate(_AGENTS_GIT_SETTINGS):
        settings |= {f"GIT_CONFIG_KEY_{index}": key, f"GIT_CONFIG_VALUE_{index}": value}
    return {**environment, **settings}
