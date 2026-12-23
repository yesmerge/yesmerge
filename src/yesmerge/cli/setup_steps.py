"""The setup steps that `yesmerge doctor` and `yesmerge doctor --project` print after their other lines:
each step of the setup in order, with its state, its owner and its command, and then the one next step.
The doctor asks nothing, so a human and an agent can both run it again after each step."""

import shlex
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, NamedTuple

from yesmerge import config
from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE
from yesmerge.cli.worktrees_entry import worktrees_entry_command
from yesmerge.domain.approvals import listed_text
from yesmerge.names import RELEASE_BRANCH, TOOL_NAME
from yesmerge.origins.github import GH_INSTALL_PAGE, OLDEST_GH_VERSION, shown_version
from yesmerge.platform import REQUIRED_PROGRAMS
from yesmerge.project.templates import BUILDING_BLOCKS_PLACEHOLDER

#: Who takes a step. The tool takes a step with one right result, such as a file write. Claude takes a
#: step that needs a read of the machine or of the project. The human takes each sign-in, each secret
#: and each choice of a preference.
Owner = Literal["the tool", "Claude", "the human"]
#: The words of a step's state.
DONE = "done"
MISSING = "missing"
#: The setup guide of the newest release, by its address, because the doctor runs in a project that holds no
#: copy of the guide.
SETUP_GUIDE_URL = f"https://github.com/yesmerge/yesmerge/blob/{RELEASE_BRANCH}/docs/setup.md"
#: The placeholder of a command whose project the doctor does not know yet.
PROJECT_FOLDER = "<the project folder>"
#: The line that the doctor prints in place of the step of the scheduled jobs on a clone, as
#: `jobs_left_out` says.
JOBS_LEFT_OUT_LINE = (
    "the scheduled jobs: no setup step, because the commit of HEAD of each project here holds yesmerge.toml, "
    f"and this machine holds no record that `{TOOL_NAME} init` wrote it here. A clone of a project that another "
    "machine set up is in this state. Only one machine runs the runner of "
    f"a project. On that machine, run `{TOOL_NAME} service install {PROJECT_FOLDER}` in a terminal of the desktop "
    "session."
)


class SetupStep(NamedTuple):
    """One step of the setup: the part that the step sets up, who takes the step, the exact command or
    action that takes it, and whether the part is in place."""

    part: str
    owner: Owner
    action: str
    done: bool


class MachineFacts(NamedTuple):
    """What `yesmerge doctor` found on the machine. A fact that the doctor could not check is False,
    such as the sign-in of gh while the machine config is refused."""

    machine_config_loaded: bool
    missing_programs: list[str]
    gh_new_enough: bool
    gh_signed_in: bool
    worker_environment_file: Path
    claude_token_found: bool
    standards_installed: bool
    #: The primary checkout of the first registered project, or None while no project is registered.
    project_checkout: Path | None
    #: Whether at least one project is registered, and the primary checkout of each registered project
    #: is a clone, as `ProjectFacts.clone` says.
    clones_only: bool
    jobs_installed: bool


class ProjectFacts(NamedTuple):
    """What `yesmerge doctor --project` found in the project's primary checkout."""

    checkout: Path
    #: Whether each file that `yesmerge init` writes exists in the checkout.
    init_files_found: bool
    #: Whether `yesmerge.toml` sets `[checks]`.
    checks_set: bool
    #: Whether the stored result of the last readiness trial passed, and tried the current commands of
    #: `[setup]` and `[checks]`.
    trial_passed: bool
    #: Whether `AGENTS.md` exists and no line of it holds the placeholder of the building blocks.
    building_blocks_named: bool
    registered: bool
    worktrees_entry_found: bool
    #: Whether the Claude Code of a worker records the trust of the checkout, which a worker cannot answer.
    checkout_trusted: bool
    #: The `CLAUDE_CONFIG_DIR` of a worker's environment, or None without the variable.
    worker_claude_config: str | None
    #: Whether the commit of HEAD holds `yesmerge.toml` that `yesmerge init` did not write on this
    #: machine, as in a clone of a project that another machine set up.
    clone: bool
    jobs_installed: bool


def step_lines(scope: str, steps: Sequence[SetupStep]) -> list[str]:
    """The heading, one line per step in order, and the line of the next step, the first step that is
    not done. `scope` names what the steps set up, such as `the machine`."""
    lines = [f"setup steps of {scope}, in order:"]
    lines += [
        f"{number}. {DONE if step.done else MISSING}: {step.part}; {step.owner}: {step.action}"
        for number, step in enumerate(steps, start=1)
    ]
    missing = [(number, step) for number, step in enumerate(steps, start=1) if not step.done]
    if not missing:
        return [*lines, f"next step: none; every setup step of {scope} is done"]
    number, step = missing[0]
    return [*lines, f"next step: {number}, {step.owner}: {step.action}"]


def machine_steps(facts: MachineFacts) -> list[SetupStep]:
    """The setup steps of the machine: a machine config that the doctor loads, the steps of the section
    *Install* of `docs/manual.md` in their order, then a registered project and the scheduled jobs, which
    a machine of clones only leaves out, as `jobs_left_out` says."""
    programs = facts.missing_programs or list(REQUIRED_PROGRAMS)
    oldest_gh = shown_version(OLDEST_GH_VERSION)
    project = PROJECT_FOLDER if facts.project_checkout is None else shlex.quote(str(facts.project_checkout))
    return [
        SetupStep(
            f"the machine config {config.MACHINE_CONFIG_PATH}",
            "Claude",
            "correct the file as the line `machine config:` above says",
            facts.machine_config_loaded,
        ),
        SetupStep(
            f"the programs {listed_text(REQUIRED_PROGRAMS)} on the PATH",
            "Claude",
            f"install {listed_text(programs)} as the section Install of docs/manual.md says",
            not facts.missing_programs,
        ),
        SetupStep(
            f"gh {oldest_gh} or newer",
            "Claude",
            f"install a newer gh as {GH_INSTALL_PAGE} says",
            facts.gh_new_enough,
        ),
        SetupStep("the sign-in of gh to GitHub", "the human", "run `gh auth login`", facts.gh_signed_in),
        SetupStep(
            "the standards, the skills and the hook below the home folder",
            "the tool",
            f"run `{TOOL_NAME} standards install`",
            facts.standards_installed,
        ),
        SetupStep(
            f"the Claude token in {facts.worker_environment_file}",
            "the human",
            f"run `{TOOL_NAME} config worker-token` in a terminal of your own",
            facts.claude_token_found,
        ),
        SetupStep(
            "a registered project",
            "Claude",
            f"run `{TOOL_NAME} doctor --project {project}`, and take its setup steps",
            facts.project_checkout is not None,
        ),
        *_jobs_steps(project, facts.jobs_installed, clone=facts.clones_only),
    ]


def project_steps(facts: ProjectFacts) -> list[SetupStep]:
    """The setup steps of the project, each after the steps whose result it needs, such as the
    registration after `yesmerge init`, and the readiness trial after `[checks]`. A clone leaves out the
    scheduled jobs, as `jobs_left_out` says."""
    checkout = shlex.quote(str(facts.checkout))
    config_folder = facts.worker_claude_config
    claude = "claude" if config_folder is None else f"{CLAUDE_CONFIG_VARIABLE}={shlex.quote(config_folder)} claude"
    return [
        SetupStep(
            "yesmerge.toml and the instruction files of the project",
            "the tool",
            f"run `{TOOL_NAME} init {checkout}`",
            facts.init_files_found,
        ),
        SetupStep(
            "the commands of [checks] in yesmerge.toml",
            "Claude",
            "find the project's lint, test and coverage commands, check that each one passes on the default "
            "branch, and write them as precommit, tests and coverage in [checks] of yesmerge.toml",
            facts.checks_set,
        ),
        SetupStep(
            "the readiness trial of the [setup] steps and the [checks] commands",
            "the tool",
            f"run `{TOOL_NAME} project trial {checkout}`; it runs the full tests up to three times. On a failure, fix the [setup] "
            "step or the [checks] command that it names, and run it again",
            facts.trial_passed,
        ),
        SetupStep(
            "the project map, and the path of its list of building blocks in AGENTS.md",
            "Claude",
            f"write the project map as steps 4 and 5 of section 3 of {SETUP_GUIDE_URL} say, and write the path of the "
            f"project's list of building blocks in place of {BUILDING_BLOCKS_PLACEHOLDER} in AGENTS.md",
            facts.building_blocks_named,
        ),
        SetupStep(
            "the registration of the project",
            "the tool",
            f"run `{TOOL_NAME} project add {checkout}`",
            facts.registered,
        ),
        SetupStep(
            "the worktrees folder in the Claude Code settings",
            "the human",
            f"run `{worktrees_entry_command(facts.checkout)}` in a terminal of your own",
            facts.worktrees_entry_found,
        ),
        SetupStep(
            "the trust of Claude Code in the primary checkout",
            "the human",
            f"run `cd {checkout} && {claude}` in a terminal, accept the trust prompt, then quit",
            facts.checkout_trusted,
        ),
        *_jobs_steps(checkout, facts.jobs_installed, clone=facts.clone),
    ]


def jobs_left_out(installed: bool, *, clone: bool) -> bool:
    """Whether the setup steps leave out the step of the scheduled jobs: on a clone whose machine has
    not installed the jobs, because only one machine runs the runner of a project. A machine that
    installed the jobs keeps the step, so the step stays done on the machine that runs the runner."""
    return clone and not installed


def _jobs_steps(project: str, installed: bool, *, clone: bool) -> list[SetupStep]:
    """The step that installs the scheduled jobs of the runner, the dashboard and the backup, which run
    in the shell-quoted folder `project`, or no step, as `jobs_left_out` says."""
    if jobs_left_out(installed, clone=clone):
        return []
    return [
        SetupStep(
            "the scheduled jobs of the runner, the dashboard and the backup",
            "the tool",
            f"run `{TOOL_NAME} service install {project}` in a terminal of the desktop session",
            installed,
        )
    ]
