"""How a launch starts its worker: the environment of stage A and of the dispatch, the environment of
the `claude --bg` call, the variables that the worker's settings carry, and the model of
`[runner] worker_model`. A launch reads it once, and a pass reads it once for each project. A reviewer
run starts in the environment of `worker_environment` too, without the Claude token for a CLI of
another vendor, as `yesmerge.origins.command` says. The environment of a project whose owner on
GitHub has an App of `yesmerge.config.github_apps` names the App's `gh` folder, and holds the git
settings that push with its token. No environment holds a token variable of gh, so that gh signs in
only by its settings folder: the App's, or the human's own."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE, session_user_settings
from yesmerge.cli import guard_install
from yesmerge.cli.lease import SESSION_MARKER_VARIABLE
from yesmerge.config import load_machine_config
from yesmerge.config.files import dotenv_values
from yesmerge.config.github_apps import GH_TOKEN_VARIABLES, without_app
from yesmerge.config.paths import USER_SETTINGS
from yesmerge.domain.leases import CALLER_SESSION_VARIABLE
from yesmerge.domain.model_roles import MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import JOB_NAME_VARIABLE
from yesmerge.origins.git import origin_owner
from yesmerge.origins.github_app_token import owner_variables
from yesmerge.origins.launchd import SERVICE_NAME_VARIABLE
from yesmerge.platform import current_platform
from yesmerge.project import RunnerSection, Step
from yesmerge.project.commands import run_step


@dataclass(frozen=True)
class WorkerStart:
    """How a launch starts its worker: the environment of `machine_worker_environment`, which the
    `claude --bg` call gets, the variables of `worker_variables`, which the worker's settings carry
    under `env`, and the model. The call's environment holds no variable of the project's
    `[runner] environment_file`, so that a background host that the call starts gives no other
    project's worker the project's variables."""

    host_environment: dict[str, str]
    variables: dict[str, str]
    model: str

    @property
    def environment(self) -> dict[str, str]:
        """The environment of stage A and of the dispatch, and the environment in which the worker's
        session runs. So its `CLAUDE_CONFIG_DIR` names the worker's user settings file. The session
        takes the `CLAUDE_CONFIG_DIR` of its settings' `env` when the `env` names one, and else the one
        of the background host. A `claude --bg` call reaches the host of the call's own
        `CLAUDE_CONFIG_DIR`. Both were seen with Claude Code 2.1.348 and 2.1.350, in #2950."""
        return self.host_environment | self.variables

    @property
    def plugin_check_environment(self) -> dict[str, str]:
        """The environment of the launch's plugin check: the environment of the `claude --bg` call, with
        the worker's `CLAUDE_CONFIG_DIR` over it."""
        return plugin_list_environment(self.host_environment, self.environment)


def plugin_list_environment(host_environment: dict[str, str], session_environment: Mapping[str, str]) -> dict[str, str]:
    """The environment of a `claude plugin list` for a session that runs in `session_environment`:
    `host_environment` with the session's `CLAUDE_CONFIG_DIR` over it. So the list reads the session's
    user settings file and plugin cache. No other variable of the project's `[runner] environment_file`
    reaches the list, because such a variable can be a secret."""
    config_folder = session_environment.get(CLAUDE_CONFIG_VARIABLE)
    return host_environment | ({} if config_folder is None else {CLAUDE_CONFIG_VARIABLE: config_folder})


#: The variables by which the Claude CLI tells a command which session runs the command.
SESSION_VARIABLES = (SESSION_MARKER_VARIABLE, CALLER_SESSION_VARIABLE, "CLAUDE_CODE_ENTRYPOINT")


def worker_start(checkout: Path, runner: RunnerSection, timeout: float) -> WorkerStart:
    """How a launch starts its worker. Refuses while the worker's user settings file holds a guard entry
    that does not run the installed guard."""
    machine = _machine_variables()
    host_environment = _process_environment() | machine
    variables = machine | _project_variables(checkout, runner.environment_file) | _app_variables(checkout, timeout)
    environment = host_environment | variables
    guard_install.refuse_a_wrong_entry(session_user_settings(USER_SETTINGS, environment))
    return WorkerStart(host_environment, variables, worker_model(checkout, runner, environment, timeout))


def worker_environment(checkout: Path, environment_file: Path | None) -> dict[str, str]:
    """The environment of stage A and of the dispatch: the environment of `machine_worker_environment`,
    with the variables of the project's `[runner] environment_file` over it, and the variables of
    `_app_variables`. A file that cannot be read refuses."""
    timeout = load_machine_config().call_timeout_seconds
    project = _project_variables(checkout, environment_file)
    return machine_worker_environment() | project | _app_variables(checkout, timeout)


def claude_environment(checkout: Path, environment_file: Path | None) -> dict[str, str]:
    """The environment of `worker_environment` without the variables of `_app_variables`, which only gh
    and git read. So its `CLAUDE_CONFIG_DIR` names the config folder of a worker's Claude Code, and the
    read asks GitHub nothing. A file that cannot be read refuses."""
    return machine_worker_environment() | _project_variables(checkout, environment_file)


def _app_variables(checkout: Path, timeout: float) -> dict[str, str]:
    """The variables that give a worker of the project of `checkout` the App of the project's owner on
    GitHub, after a renewal of its token, or none when the owner has no App of this machine. A failed
    renewal refuses, so that no worker of an owner with an App signs in as the human."""
    owner = origin_owner(checkout, timeout)
    return {} if owner is None else owner_variables(owner, timeout)


def machine_worker_environment() -> dict[str, str]:
    """The environment of a worker before the project's `[runner] environment_file`: this process's,
    with the variables of the machine config's `[usage] worker_environment_file` over it. That file
    holds the workers' sign-in token. The environment drops `VIRTUAL_ENV`, and `GH_TOKEN_VARIABLES` of
    both and of the project's `[runner] environment_file`, so that a `GH_TOKEN` of a file has no effect. It drops the variables of an App, as
    `without_app` says, so that a launch from a session gives no worker the App of that session. It drops
    `SERVICE_NAME_VARIABLE` and `JOB_NAME_VARIABLE`, so that no pass of a worker writes the scheduled
    job's heartbeat. It drops
    `SESSION_VARIABLES`, so that a pass inside a session's command gives no worker that session's
    identity. A file that cannot be read refuses."""
    return _process_environment() | _machine_variables()


def _process_environment() -> dict[str, str]:
    """This process's environment, without the variables that `machine_worker_environment` drops."""
    dropped = {"VIRTUAL_ENV", SERVICE_NAME_VARIABLE, JOB_NAME_VARIABLE, *SESSION_VARIABLES, *GH_TOKEN_VARIABLES}
    return {name: value for name, value in without_app(os.environ).items() if name not in dropped}


def _machine_variables() -> dict[str, str]:
    """The variables of the machine config's `[usage] worker_environment_file`."""
    path = load_machine_config().usage.worker_environment_file
    return _environment_file_variables("[usage] worker_environment_file", path)


def _project_variables(checkout: Path, environment_file: Path | None) -> dict[str, str]:
    """The variables of the project's `[runner] environment_file`, or none without the setting."""
    if environment_file is None:
        return {}
    return _environment_file_variables("[runner] environment_file", checkout / environment_file)


def _environment_file_variables(setting: str, path: Path) -> dict[str, str]:
    """The variables of the dotenv file at `path`, which `setting` names, without `GH_TOKEN_VARIABLES`
    in any case of their letters, which gh would read before the App's folder. Native Windows matches
    the name of a variable without regard to case, so there each spelling of `CLAUDE_CONFIG_VARIABLE`
    becomes the standard one, which the readers of the environment look up. The last line of the file
    that sets the variable wins. A file that cannot be read refuses."""
    try:
        variables = dotenv_values(path)
    except OSError as error:
        raise YesMergeError(f"{setting} {path} cannot be read: {error}") from error
    return {
        _standard_spelling(name): value for name, value in variables.items() if name.upper() not in GH_TOKEN_VARIABLES
    }


def _standard_spelling(name: str) -> str:
    """`CLAUDE_CONFIG_VARIABLE` for each spelling of its name on native Windows, and else `name`. Every
    other name keeps its spelling, because the bash of Git for Windows tells two spellings apart."""
    is_config_variable = current_platform() == "windows" and name.upper() == CLAUDE_CONFIG_VARIABLE
    return CLAUDE_CONFIG_VARIABLE if is_config_variable else name


def worker_model(checkout: Path, runner: RunnerSection, environment: Mapping[str, str], timeout: float) -> str:  # noqa: PLR0913
    """The model id that the command of `[runner] worker_model` prints in the primary checkout,
    decision Q5, or without the command the model of the role `WORKER_ROLE`. A failed command and an
    output that is not one word refuse."""
    if runner.worker_model is None:
        return MODEL_OF_ROLE[WORKER_ROLE]
    step = Step(name="[runner] worker_model", run=runner.worker_model, timeout=timedelta(seconds=timeout))
    printed = run_step(step, checkout, environment=environment)
    words = printed.split()
    if len(words) != 1:
        raise YesMergeError(f"[runner] worker_model printed {printed!r}; it prints one model id")
    return words[0]
