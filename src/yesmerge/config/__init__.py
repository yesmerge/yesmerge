"""The machine config, `~/.config/yesmerge/config.toml`, which the human edits and `yesmerge config set`
changes."""

from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, StringConstraints

from yesmerge.config.files import load_toml_model
from yesmerge.models import Project
from yesmerge.models.github import HumanAccount, same_repository
from yesmerge.models.guard import GuardMode
from yesmerge.models.human_list import HumanTiers
from yesmerge.models.toml_file import ConfigTable, ExpandedPath, Text
from yesmerge.names import TOOL_NAME
from yesmerge.platform import Platform, current_platform

MACHINE_CONFIG_PATH = Path.home() / ".config" / TOOL_NAME / "config.toml"

#: The variable of the long-lived sign-in token of Claude Code, which the file of the machine config's
#: `[usage] worker_environment_file` holds.
CLAUDE_TOKEN_VARIABLE = "CLAUDE_CODE_OAUTH_TOKEN"
#: A positive, finite number. A zero, a negative number or NaN would make a timeout or a
#: memory check pass or fail whatever the machine does.
PositiveNumber = Annotated[float, Field(gt=0, allow_inf_nan=False)]
#: A percentage of a limit of the subscription, from 0 to 100.
Percentage = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]


class UsageSettings(ConfigTable):
    """`[usage]`, the pacing of the runner's launches against the weekly budget."""

    #: The human's share of the remaining week.
    reserve_share: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.20
    #: How many times the even pace of the week the pace check lets the week's usage reach.
    burst_multiple: PositiveNumber = 2.0
    #: No launch and no Codex reviewer run at or above this five-hour percentage, until the five-hour reset.
    five_hour_ceiling: Percentage = 80.0
    #: No launch of a Fable model at or above this Fable percentage.
    scoped_ceiling: Percentage = 90.0
    #: The pacing rule limits no launch when the newest sample is older, or when no sample exists.
    stale_sample_minutes: PositiveNumber = 60.0
    #: The model of the one turn of `claude -p` whose `rate_limit_event` line gives the Claude limits.
    limits_turn_model: Text = "claude-haiku-5-5"
    #: The file of `KEY=value` lines that the runner adds to the environment of every project's
    #: workers and headless runs, such as a reviewer run, and of the sampler's turn. The variables of
    #: the project's `[runner] environment_file` override the variables of this file. The file holds
    #: the long-lived sign-in token, `CLAUDE_CODE_OAUTH_TOKEN`. Among the agent CLIs, only the Claude
    #: CLI gets the token: a run of another vendor's CLI, such as a Codex reviewer run, does not. The
    #: `[setup]` steps of a worker and the command of `[runner] worker_model` still get the token. A
    #: `GH_TOKEN` of the file has no effect: the agents write to GitHub as the App of
    #: `yesmerge.config.github_apps`. A missing file refuses each launch, and fails the sampler.
    worker_environment_file: ExpandedPath = Field(default_factory=lambda: MACHINE_CONFIG_PATH.parent / "worker.env")
    #: The current week and the previous weeks that the usage tables keep and the picker offers.
    weeks_kept: Annotated[int, Field(gt=0)] = 5


class SupervisorSettings(ConfigTable):
    """`[supervisor]`, the settings of the supervisor step."""

    #: YesMerge's own repository, as `<owner>/<name>`, whose project gets the watchdog's notice and
    #: the notice that gh is signed out. On a machine that never registered this repository, the
    #: project registered first gets the two notices.
    home_repository: Text = "yesmerge/yesmerge"


class NoticeSettings(ConfigTable):
    """`[notices]`, where the notices of every project find their Slack webhooks and their ntfy
    topic."""

    #: The file of `KEY=value` lines that holds the webhook of each Slack channel and the URL of the
    #: ntfy topic, in the variables that `yesmerge.models.notices` names. A project's
    #: `[attention] webhook_env_file` overrides this file.
    environment_file: ExpandedPath = Field(default_factory=lambda: MACHINE_CONFIG_PATH.parent / "notices.env")


#: The VS Code command line tool inside the app bundle, which hands the folder to a running VS Code.
VSCODE_CLI = "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"
#: The VS Code command of each platform. On Windows, `code` is the batch file `code.cmd`, which a
#: program starts only by its full name.
_VSCODE_COMMANDS: dict[Platform, str] = {"macos": VSCODE_CLI, "linux": "code", "wsl": "code", "windows": "code.cmd"}


def default_editor_command() -> tuple[str, ...]:
    """The VS Code command of this platform."""
    return (_VSCODE_COMMANDS[current_platform()],)


class EditorSettings(ConfigTable):
    """`[editor]`, the editor that the board's "Open worktree in" action opens a worktree in."""

    #: The editor's name in the menu.
    name: Text = "VS Code"
    #: The command, to which the action appends the worktree's path.
    command: Annotated[tuple[Text, ...], Field(min_length=1)] = Field(default_factory=default_editor_command)


#: A GitHub repository as `<owner>/<name>`.
RepositoryName = Annotated[str, StringConstraints(pattern=r"^[\w.-]+/[\w.-]+$")]


class MachineHealthSettings(ConfigTable):
    """`[health]` of the machine config, where the health step, the vendor step and the weekly-report
    step of a project file their issues."""

    #: The issue repository of each project, by the project's repository, such as
    #: `"yesmerge/yesmerge" = "acme/private-reports"`. A project that the table leaves out files in its
    #: own repository. The table lives in the machine config, because a public project commits its
    #: `yesmerge.toml`, and the name of a private repository can be private.
    issue_repos: dict[RepositoryName, RepositoryName] = {}


class MachineTiers(ConfigTable):
    """`[tiers]` of the machine config, which holds only `[tiers.human]`. A project's
    `[tiers.human]` overrides each switch of it."""

    human: HumanTiers = HumanTiers()


class MachineConfig(ConfigTable):
    """The machine's settings. A missing file gives every default."""

    #: `blocking` stops a warned call until the session confirms the warning. `advisory` logs the
    #: warning and allows the call. A refusal stops the call in both modes. The default is `blocking`,
    #: so a fresh install shows each warning's route to the session.
    guard_mode: GuardMode = "blocking"
    #: `advisory` logs a turn that ends without a turn-end line. `blocking` refuses it. `off` does neither.
    stop_hook_mode: Literal["advisory", "blocking", "off"] = "advisory"
    #: The most workers the runner starts at once. None leaves the memory check as the only bound.
    worker_cap: Annotated[int, Field(gt=0)] | None = None
    #: The free memory a launch leaves beside every running worker's unreached peak.
    memory_floor_gb: PositiveNumber = 3.0
    #: The physical footprint one worker grows to, with its reviewers. The worker footprint log
    #: holds the footprint of each worker at each runner pass.
    worker_peak_gb: PositiveNumber = 1.5
    call_timeout_seconds: PositiveNumber = 30.0
    #: The oldest cached GitHub copy the board accepts.
    board_max_age_minutes: PositiveNumber = 2.0
    history_days: Annotated[int, Field(gt=0)] = 30
    #: How long a runner's lease may wait for its session id before the sweep ends it.
    lease_bind_timeout_minutes: PositiveNumber = 10.0
    #: How long a headless run that YesMerge starts, a reviewer run, a challenger or a session of a
    #: rule test, may run before YesMerge kills it. The longest recorded reviewer run took 27.8 minutes.
    headless_run_timeout_minutes: PositiveNumber = 60.0
    #: How long an inventor or the judge of `yesmerge challenge designs` may run before YesMerge kills
    #: it. Up to 2026-11-29, the Gemini inventors of production took 5.1 to 11.5 minutes. YesMerge
    #: killed one at the old limit of 12 minutes while it wrote its report. The longest judge
    #: took 7.2 minutes. An inventor killed at this limit and a judge of 8 minutes take 28 minutes,
    #: within the 30 minutes that the `direction-check` skill gives the command.
    design_run_timeout_minutes: PositiveNumber = 20.0
    #: The human's own GitHub login, such as `alice`. Only the comments of this login count as the
    #: human's words, because the bot of each GitHub App of the agents is trusted too. None counts no comment.
    human_github_login: Text | None = None
    #: The time from which only the human writes under `human_github_login`, such as
    #: `2026-12-19T10:00:00Z`. An older comment of the login counts as no words of the human, because
    #: the agents wrote under the same login before they had a GitHub App. None counts each comment.
    human_github_login_since: AwareDatetime | None = None
    usage: UsageSettings = Field(default_factory=UsageSettings)
    supervisor: SupervisorSettings = SupervisorSettings()
    editor: EditorSettings = EditorSettings()
    notices: NoticeSettings = Field(default_factory=NoticeSettings)
    tiers: MachineTiers = MachineTiers()
    health: MachineHealthSettings = MachineHealthSettings()

    def human_account(self) -> HumanAccount | None:
        """The human's own GitHub account, or None when the config names no `human_github_login`."""
        if self.human_github_login is None:
            return None
        return HumanAccount(login=self.human_github_login, since=self.human_github_login_since)

    def lease_bind_timeout(self) -> timedelta:
        return timedelta(minutes=self.lease_bind_timeout_minutes)

    def headless_run_timeout_seconds(self) -> float:
        return self.headless_run_timeout_minutes * 60

    def design_run_timeout_seconds(self) -> float:
        return self.design_run_timeout_minutes * 60


def load_machine_config(path: Path | None = None) -> MachineConfig:
    """The config at `path`, by default the machine's own file, read when the call runs."""
    path = path or MACHINE_CONFIG_PATH
    if not path.exists():
        return MachineConfig()
    return load_toml_model(path, MachineConfig)


def issue_repository(project: Project) -> str:
    """The repository in which the health step, the vendor step and the weekly-report step of the
    project file their issues: the one that `[health] issue_repos` of the machine config names for the
    project, or the project's own repository."""
    return repository_for_issues(project.repo)


def repository_for_issues(repo: str) -> str:
    """The issue repository of the project whose repository is `repo`, for a caller that knows only the
    repository, such as a `command` source that reads it from the current folder."""
    mapped = load_machine_config().health.issue_repos.items()
    return next((target for source, target in mapped if same_repository(source, repo)), repo)
