"""`yesmerge doctor`: the platform, systemd on WSL2, Git for Windows on Windows, the tool's version,
its database, the prices it lacks, the programs it calls, the version and the sign-in of gh, the
worker environment file with its Claude token, the GitHub App of each registered project, the human's
own GitHub login of the machine config, the agent
CLIs of the reviewers that round 1 can go without, the installed files and the links of the skills
that are missing or differ from the package, the guard's entry in the user settings file, a warning
while that file lacks the auto mode rule for the archive of a finished session, each add-on, and the
setup steps of the machine. With `--project`, the project's `yesmerge.toml`, the read of its default
branch, its effective tier-human list, a warning while its checkout holds no Python file, a warning
while its checkout holds a Python file and its `yesmerge.toml` names no `[review] coding_standards`, a warning
while the Claude Code settings miss its worktrees folder, its instruction files, a warning while its
`[checks]`, its output style or the import of its `CLAUDE.md` is missing, a warning on each
`[checks]` command of none, a warning while the coverage report of its readiness trial left out the
probe file or the trial ran without the probe, whether Claude Code trusts its primary checkout, and
the setup steps of the project instead."""

import json
import os
import shlex
from pathlib import Path
from typing import Literal, NamedTuple, get_args

from yesmerge import config, tool_version
from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE, session_global_config, session_user_settings
from yesmerge.cli import guard_install, plugin_check, project_instructions, standards
from yesmerge.cli.addons import UsableAddons, usable_addons
from yesmerge.cli.github_app import checked_reach
from yesmerge.cli.init import set_up_here_path
from yesmerge.cli.readiness_trial import COVERAGE, TrialResult, current_result, probe_line
from yesmerge.cli.service import jobs_installed
from yesmerge.cli.setup_steps import (
    JOBS_LEFT_OUT_LINE,
    MachineFacts,
    ProjectFacts,
    jobs_left_out,
    machine_steps,
    project_steps,
    step_lines,
)
from yesmerge.cli.worker_start import claude_environment
from yesmerge.cli.worktrees_entry import worktrees_entry_command, worktrees_folder_held
from yesmerge.config import CLAUDE_TOKEN_VARIABLE
from yesmerge.config.claude_settings import auto_mode_allow_rules, trusted_folder
from yesmerge.config.files import dotenv_values
from yesmerge.config.github_apps import GH_TOKEN_VARIABLES, RegisteredApp, app_folder, registered_apps
from yesmerge.config.paths import CLAUDE_GLOBAL_CONFIG, USER_SETTINGS
from yesmerge.domain.human_list import EffectiveItem, EffectiveList, built_in_item, effective_list
from yesmerge.domain.model_prices import MODEL_PRICES
from yesmerge.domain.protected_paths import PROTECTING_KEYS, small_change_covered_paths
from yesmerge.domain.vendors import VENDORS
from yesmerge.models import Project, YesMergeError
from yesmerge.models.github import HumanAccount
from yesmerge.models.notices import NTFY_TOPIC_VARIABLE, SLACK_CHANNEL_VARIABLES
from yesmerge.models.tier_changes import CONTRADICTION_TRIGGER, ChallengeDemotionTrigger
from yesmerge.notices import missing_notice_variables, notice_files
from yesmerge.origins import git, github, systemd
from yesmerge.origins.github_app import AppKey
from yesmerge.platform import REQUIRED_PROGRAMS, current_platform, program_on_path, project_shell
from yesmerge.project import (
    PROJECT_CONFIG_FILE,
    ProjectConfig,
    project_config_path,
    strict_project_config,
)
from yesmerge.project.templates import PYTHON_CONVENTIONS_TEMPLATE, TEMPLATE_TARGETS
from yesmerge.store.connection import (
    DATABASE_PATH_VARIABLE,
    DEFAULT_DATABASE_PATH,
    DatabaseError,
    chosen_database_path,
    open_read_only,
)
from yesmerge.store.migrate import latest_version, schema_version
from yesmerge.store.projects import list_projects
from yesmerge.store.work import usage_models

#: The folder below which WSL2 mounts the drives of Windows. A file lock and the WAL of SQLite do not
#: hold on such a drive.
WSL_WINDOWS_DRIVES = Path("/mnt")
#: The agent CLIs of the vendors whose reviewer runs round 1 skips when the PATH does not find them.
REVIEWER_PROGRAMS = {rules.program: vendor for vendor, rules in VENDORS.items() if not rules.round1_required}
#: The built-in items whose value `auto` lets a PR destroy data or move a secret without the human's yes.
WARNED_AUTO_ITEMS = (built_in_item("destructive_operations").number, built_in_item("secrets").number)
#: The item whose files `[guard] protected_paths` and `[review] coding_standards` set.
_PROCESS_DOCUMENTS_NUMBER = built_in_item("process_documents").number
#: What a yes on an issue does with an item, by the item's coverage. None is the coverage of an own item.
_COVERAGE_WORDS = {
    "by default": "a yes on an issue covers it by default",
    "when named": "a yes on an issue covers it when named",
    "never": "a yes on an issue never covers it",
    None: "a yes on an issue that covers an item covers it",
}
#: The line of the doctor when WSL2 runs without systemd, which runs the scheduled jobs there.
NO_SYSTEMD_LINE = (
    "systemd: not running, so `yesmerge service install` cannot load the jobs; add the line `systemd=true` "
    "under `[boot]` of /etc/wsl.conf, then run `wsl --shutdown` in Windows"
)
#: The warning of a project whose guard must ask `origin` for the default branch, filled with the
#: primary checkout.
NO_DEFAULT_BRANCH_LINE = (
    "warning: yesmerge.toml names no [project] default_branch, and {checkout} has no origin/HEAD. "
    "The guard asks origin for the branch at the first git command whose check needs it, such as a commit. "
    "While origin gives no answer, the guard allows each such command without its check. "
    "Run `git -C {checkout} remote set-head origin --auto`, or set default_branch."
)
#: The line that follows the tier-human list while `[tiers] approve_every_pr` is true.
APPROVE_EVERY_PR_LINE = (
    "approve_every_pr: true; every PR waits for the human's yes on the PR, and a yes on an issue covers no PR"
)
#: The next step while a Slack channel or the ntfy topic has no address.
NOTICES_COMMAND_LINE = (
    "to add an address, run `yesmerge config notices` in a terminal of your own; it sends a test notice to each one"
)
#: The warning of a checkout without a Python file, the only files that ruff and complexipy measure.
UNMEASURED_LINE = (
    "warning: the checkout holds no Python file, and ruff and complexipy measure only Python. So the tier-auto "
    "budget, the size smell and the high-risk rule measure no PR. A PR of any size can stay at tier auto."
)
#: The warning of a checkout with a Python file whose `yesmerge.toml` names no conventions file. The
#: installed coding standard holds no Python rule, so the project's own file holds them.
PYTHON_CONVENTIONS_LINE = (
    "warning: the checkout holds a Python file, and yesmerge.toml names no [review] coding_standards, so no "
    "session and no review follows the Python rules, such as the type hints. Copy the rules of {template} into "
    "a file of the project, such as docs/conventions.md, and name that file in [review] coding_standards."
)
#: The warning of a project whose worktrees folder stands outside the working folders of a session in
#: its primary checkout. An agent does what a command prints, so the line leaves the edit to the human.
MISSING_WORKTREES_ENTRY_LINE = (
    "warning: the Claude Code settings miss the worktrees folder {worktrees}, so a `cd` into a worktree does not "
    "hold in a session that starts in {checkout}. Only the human adds the entry, because the entry lets each "
    "session write into the folder: run `{command}` in a terminal of your own."
)
#: The warning of a project whose passed readiness trial has no coverage probe, because the trial ran
#: before the probe existed.
NO_COVERAGE_PROBE_LINE = (
    "warning: the readiness trial ran without the coverage probe, so nothing tested whether the coverage report "
    "lists a new source file that no test loads; run `yesmerge project trial {checkout}`"
)

#: What the read of the worker environment file found.
WorkerEnvironmentState = Literal["unreadable", "without the token", "with the token"]


class GithubCheck(NamedTuple):
    """What the doctor found of the gh on the PATH."""

    new_enough: bool
    signed_in: bool


class MachineChecks(NamedTuple):
    """The result of `_machine_checks`. `github` is None when the PATH finds no gh or the machine
    config is refused, and `worker_environment` is None when the machine config is refused. A refused
    machine config gives the default `call_timeout_seconds`."""

    config_loaded: bool
    failed: bool
    call_timeout_seconds: float
    github: GithubCheck | None
    worker_environment_file: Path
    worker_environment: WorkerEnvironmentState | None


#: The rule of `autoMode.allow` with which auto mode lets a session of the Claude app archive itself at
#: stage G.
ARCHIVE_RULE = "Archiving the agent's own session after its PR is merged"
#: The warning of a user settings file without `ARCHIVE_RULE`. An agent does what a command prints, so
#: the line leaves the edit to the human.
MISSING_ARCHIVE_RULE_LINE = (
    "warning: autoMode.allow of {settings} lacks the rule {rule}, so auto mode can deny the call with which a "
    "finished session of the Claude app archives itself. Only the human adds the rule, because the rule loosens "
    'the permission checks of each session. Keep the entry "$defaults" in the list, because a list without it '
    "drops the built-in rules."
)


def doctor() -> int:
    """Print what the tool runs on, every line even after a failed one, and warn about each model
    that the stored usage names and the price table leaves out, and about each installed file that
    is missing or differs from the package. The database opens read-only, so that a wrong
    `YESMERGE_DB` creates no file. Exit 1 when WSL2 runs without systemd, Windows lacks Git for
    Windows, the database cannot be read or `YESMERGE_DB` names no file, the machine config is refused, a program is
    missing from the PATH, the database lies on a drive of Windows under WSL2, gh is older than
    `github.OLDEST_GH_VERSION`, prints no version or is not signed in to GitHub, the worker
    environment file cannot be read, the GitHub App of a registered project fails its check, as
    `_github_apps_failed` says, or the agents' comments would carry the login of `human_github_login`,
    as `human_login_failed` says. A missing agent CLI of a reviewer that round 1 can go without, such
    as `agy`, prints its line and fails nothing, and so do a user settings file without
    `ARCHIVE_RULE`, a worker environment file without the Claude token or with a GitHub token, a machine
    config without `human_github_login`, with or without an App, an add-on that failed to load, and a
    fresh install without a database. The last lines are the setup steps of the machine, as
    `setup_steps.machine_steps` gives them."""
    print(f"platform: {current_platform()}")
    print(f"yesmerge {tool_version()}")
    problem = platform_problem()
    if problem is not None:
        print(problem)
    database_failed, models = _database_check()
    failed = problem is not None or database_failed
    if (drive_problem := windows_drive_problem(chosen_database_path())) is not None:
        print(f"database: {drive_problem}")
        failed = True
    machine = _machine_checks()
    failed = machine.failed or failed
    for model in sorted(models - MODEL_PRICES.keys()):
        print(
            f"warning: the stored usage names {model}, which has no price in yesmerge.domain.model_prices.MODEL_PRICES"
        )
    missing_programs = _missing_programs()
    failed = failed or bool(missing_programs)
    reasons = standards.old_parts_reasons()
    standards_warnings = standards.warnings(keep_old_parts=bool(reasons))
    for warning in standards_warnings:
        print(warning)
    guard_problem = guard_install.user_entry_problem() if reasons else None
    if reasons:
        print(guard_install.entry_line(guard_problem))
    for warning in archive_rule_warnings(session_user_settings(USER_SETTINGS)):
        print(warning)
    for line in addon_lines(usable_addons()):
        print(line)
    projects = _registered_projects()
    facts = MachineFacts(
        machine_config_loaded=machine.config_loaded,
        missing_programs=missing_programs,
        gh_new_enough=machine.github is not None and machine.github.new_enough,
        gh_signed_in=machine.github is not None and machine.github.signed_in,
        worker_environment_file=machine.worker_environment_file,
        claude_token_found=machine.worker_environment == "with the token",
        standards_installed=not standards_warnings and guard_problem is None,
        project_checkout=projects[0].primary_checkout if projects else None,
        clones_only=bool(projects)
        and all(_is_clone(project.primary_checkout, machine.call_timeout_seconds) for project in projects),
        jobs_installed=jobs_installed(),
    )
    if jobs_left_out(facts.jobs_installed, clone=facts.clones_only):
        print(JOBS_LEFT_OUT_LINE)
    for line in step_lines("the machine", machine_steps(facts)):
        print(line)
    return 1 if failed else 0


def _missing_programs() -> list[str]:
    """Print where the PATH finds each program of `REQUIRED_PROGRAMS` and of `REVIEWER_PROGRAMS`, and
    return each program of `REQUIRED_PROGRAMS` that the PATH does not find."""
    missing: list[str] = []
    for program in REQUIRED_PROGRAMS:
        location = program_on_path(program)
        if location is None:
            missing.append(program)
        print(f"{program}: {location or 'missing from the PATH'}")
    for program, vendor in REVIEWER_PROGRAMS.items():
        location = (
            program_on_path(program) or f"missing from the PATH, so round 1 runs no reviewer of the vendor {vendor}"
        )
        print(f"{program}: {location}")
    return missing


def _database_check() -> tuple[bool, set[str]]:
    """Print the database's line. Return whether the check failed, and the models that the stored
    usage names. A fresh install without a database fails nothing."""
    if _is_fresh_install():
        print(f"database: none yet at {DEFAULT_DATABASE_PATH}; `yesmerge project add` creates it")
        return False, set()
    try:
        with open_read_only() as connection:
            print(
                f"database {chosen_database_path()}, schema version {schema_version(connection)}, "
                f"newest migration of this YesMerge {latest_version()}"
            )
            return False, usage_models(connection)
    except (YesMergeError, DatabaseError) as error:
        print(f"database: {error}")
        return True, set()


def _is_fresh_install() -> bool:
    """Whether the doctor runs before the first `yesmerge project add`: `YESMERGE_DB` is unset, and
    nothing lies at the default database path yet. A set `YESMERGE_DB` that names no file stays a
    failure, because such a path is a mistake."""
    return not os.environ.get(DATABASE_PATH_VARIABLE) and not DEFAULT_DATABASE_PATH.exists()


def _machine_checks() -> MachineChecks:
    """Load the machine config, then check gh, the worker environment file that the config names and
    the GitHub App of each registered project, and print whether the plugin is in the plugin cache.
    The result fails when the config is refused or a check failed. The plugin line fails nothing,
    because no project needs the plugin before it enables it. A gh that fails its own check skips the
    check of the Apps, and so does a worker environment file that cannot be read."""
    try:
        machine = config.load_machine_config()
    except YesMergeError as error:
        print(f"machine config: {error}")
        defaults = config.MachineConfig()
        return MachineChecks(
            False, True, defaults.call_timeout_seconds, None, defaults.usage.worker_environment_file, None
        )
    github_check = _github_check(machine.call_timeout_seconds)
    failed = github_check is not None and not (github_check.new_enough and github_check.signed_in)
    print(plugin_check.cache_line(machine.call_timeout_seconds))
    path = machine.usage.worker_environment_file
    worker_environment = _worker_environment_state(path)
    timeout = machine.call_timeout_seconds
    if worker_environment == "unreadable":
        return MachineChecks(True, True, timeout, github_check, path, worker_environment)
    if github_check is not None and not failed:
        failed = _github_apps_failed(machine)
    return MachineChecks(True, failed, timeout, github_check, path, worker_environment)


def _github_check(timeout: float) -> GithubCheck | None:
    """Print the version of gh, then whether gh is signed in to GitHub, which every read of a PR or an
    issue needs. A gh older than `github.OLDEST_GH_VERSION` skips the sign-in check, because such a
    gh can refuse the flags of the check. Print nothing, and return None, when the PATH does not find
    gh, which has its own line."""
    if program_on_path("gh") is None:
        return None
    if _gh_version_failed(timeout):
        return GithubCheck(new_enough=False, signed_in=False)
    return GithubCheck(new_enough=True, signed_in=not _github_sign_in_failed(timeout))


def _gh_version_failed(timeout: float) -> bool:
    """Print the version of gh, and return whether gh is older than `github.OLDEST_GH_VERSION` or
    prints no version."""
    try:
        gh_version = github.version(timeout)
    except YesMergeError as error:
        print(f"gh version: {error}")
        return True
    shown = github.shown_version(gh_version)
    if gh_version < github.OLDEST_GH_VERSION:
        print(
            f"gh version: {shown}, older than {github.shown_version(github.OLDEST_GH_VERSION)}, the oldest that "
            f"YesMerge works with; install a newer gh as {github.GH_INSTALL_PAGE} says"
        )
        return True
    print(f"gh version: {shown}")
    return False


def _github_sign_in_failed(timeout: float) -> bool:
    """Print whether gh is signed in to GitHub, and return whether the sign-in failed. A failed
    sign-in prints the lines of gh, which name the command that signs in again."""
    failure = github.sign_in_failure(timeout)
    print(f"gh sign-in: {failure or 'signed in'}")
    return failure is not None


def _worker_environment_state(path: Path) -> WorkerEnvironmentState:
    """Print whether the worker environment file at `path` holds the Claude token, and return what the
    read found. A file that cannot be read refuses each launch of a worker. A file without the token
    prints a warning, because the `[runner] environment_file` of a project can hold it. A GitHub token
    of the file, such as the earlier agents' `GH_TOKEN`, prints a warning that asks for the removal of
    its line."""
    try:
        variables = dotenv_values(path)
    except (OSError, YesMergeError) as error:
        print(f"worker environment file: {path} cannot be read: {error}; the runner launches no worker without it")
        return "unreadable"
    token_found = bool(variables.get(CLAUDE_TOKEN_VARIABLE))
    if token_found:
        print(f"worker environment file: {path}, with {CLAUDE_TOKEN_VARIABLE}")
    else:
        print(
            f"warning: the worker environment file {path} holds no {CLAUDE_TOKEN_VARIABLE}; "
            f"run `yesmerge config worker-token` in a terminal of your own to write it, unless each project's "
            f"[runner] environment_file holds it"
        )
    for name in GH_TOKEN_VARIABLES:
        if name in variables:
            print(
                f"warning: the line {name}= of the worker environment file {path} has no effect any more, "
                "because the agents write to GitHub as a GitHub App; remove the line"
            )
    return "with the token" if token_found else "without the token"


def _github_apps_failed(machine: config.MachineConfig) -> bool:
    """Print the GitHub App of the owner of each registered project, then the line of
    `human_login_failed`. Return whether an App fails its check, as `_app_failed` says, or
    `human_login_failed` fails. A project whose owner has no App prints a warning, and fails only
    through `human_login_failed`."""
    apps = registered_apps()
    without_app: list[str] = []
    failed = False
    for repo in (project.repo for project in _registered_projects()):
        owner = repo.partition("/")[0]
        app = apps.get(owner.lower())
        if app is None:
            without_app.append(repo)
            print(
                f"warning: this machine has no GitHub App of {owner}, so the agents write to {repo} under your "
                "gh sign-in; register one, as the section A GitHub App for the agents of docs/manual.md says"
            )
        else:
            failed = _app_failed(repo, app, machine.call_timeout_seconds) or failed
    return human_login_failed(machine.human_account(), without_app) or failed


def _app_failed(repo: str, app: RegisteredApp, timeout: float) -> bool:
    """Print the bot of the App of the owner of `repo`, and return whether GitHub gives the App no token
    for exactly the permissions of a token, or the App does not reach `repo`."""
    owner = repo.partition("/")[0]
    credentials = AppKey(app_id=app.app_id, key=app_folder(owner).key(app.app_id))
    try:
        reach = checked_reach(credentials, app.installation_id, timeout)
    except YesMergeError as error:
        print(f"GitHub App of {repo}: {app.bot_login}, which got no token: {error}")
        return True
    if repo.lower() not in {name.lower() for name in reach.repositories}:
        print(
            f"GitHub App of {repo}: {app.bot_login}, which does not reach {repo}; choose the repository on the "
            "page of the App's installation"
        )
        return True
    print(f"GitHub App of {repo}: {app.bot_login}")
    return False


def _registered_projects() -> list[Project]:
    """Each registered project, in the order of its repository. A fresh install and a database that
    cannot be read give none, because the line of the database already names the failure."""
    if _is_fresh_install():
        return []
    try:
        with open_read_only() as connection:
            return list_projects(connection)
    except YesMergeError, DatabaseError:
        return []


def human_login_failed(human: HumanAccount | None, without_app: list[str]) -> bool:
    """Print the human's own GitHub login of the machine config, and return whether the agents' comments
    would carry that login and so count as the human's words. They do in each repository of
    `without_app`, whose owner has no App, because the agents write there under gh's own sign-in. A
    config without the login prints a warning and fails nothing, because no comment then counts as the
    human's words."""
    if human is None:
        print(
            "warning: the machine config names no human_github_login, so no GitHub comment counts as your words; "
            'add the line human_github_login = "<your GitHub login>" at the top of the file'
        )
        return False
    if without_app:
        print(
            f"human_github_login: {human.login}{human.since_words()}, but the agents write to {', '.join(without_app)} under your gh "
            "sign-in, so every agent's comment there would count as your words. Register a GitHub App of each "
            "owner, or remove human_github_login."
        )
        return True
    print(f"human_github_login: {human.login}, whose comments{human.since_words()} alone count as your words")
    return False


def platform_problem() -> str | None:
    """Why the cycle cannot run on this platform: WSL2 without systemd, or Windows without Git for
    Windows, whose Git Bash runs the project steps. None when the platform holds what the cycle needs."""
    if current_platform() == "wsl" and not systemd.runs():
        return NO_SYSTEMD_LINE
    if current_platform() == "windows":
        try:
            project_shell()
        except YesMergeError as error:
            return f"project shell: {error}"
    return None


def windows_drive_problem(database_path: Path) -> str | None:
    """Why the database cannot live at `database_path` under WSL2: a path on a drive of Windows. None on
    every other platform, and for every other path."""
    if current_platform() != "wsl" or not database_path.is_relative_to(WSL_WINDOWS_DRIVES):
        return None
    return (
        f"{database_path} lies on a drive of Windows, where a file lock and the WAL of SQLite do not hold; "
        f"move the database below the Linux home folder, outside {WSL_WINDOWS_DRIVES}"
    )


def archive_rule_warnings(settings_path: Path) -> list[str]:
    """One line while `autoMode.allow` of the user settings file lacks `ARCHIVE_RULE`. A file that cannot
    be read gives one line with the reason."""
    try:
        rules = auto_mode_allow_rules(settings_path)
    except (YesMergeError, OSError) as error:
        return [f"warning: the check of the auto mode rules failed: {error}"]
    if ARCHIVE_RULE in rules:
        return []
    return [MISSING_ARCHIVE_RULE_LINE.format(settings=settings_path, rule=json.dumps(ARCHIVE_RULE))]


def addon_lines(usable: UsableAddons) -> list[str]:
    """One line per add-on, in name order: its name and version, or its name and why it failed to load."""
    lines = [(loaded.name, f"add-on {loaded.name} {loaded.version}") for loaded in usable.addons]
    lines += [(failure.name, f"add-on {failure.name} failed to load: {failure.error}") for failure in usable.failures]
    return [line for _name, line in sorted(lines)]


def doctor_project(folder: Path) -> int:
    """Check the project of the primary checkout of the repository that holds `folder`, as
    `_project_checks` says, print the warning of `worktrees_entry_warnings`, read the trust of the
    checkout, as `_checkout_trust` says, then print the setup steps of the project, as
    `setup_steps.project_steps` gives them, with the stored readiness trial of
    `readiness_trial.current_result`, and the lines of `coverage_probe_lines` before them. Exit 1 while
    the checkout holds no `yesmerge.toml`: then print only its line, the warning of `_checkout_trust` and
    the setup steps."""
    machine_config = config.load_machine_config()
    checkout = git.primary_checkout(folder.expanduser().resolve(), machine_config.call_timeout_seconds)
    config_found = (checkout / PROJECT_CONFIG_FILE).is_file()
    if config_found:
        project_config = _project_checks(checkout, machine_config)
    else:
        print(f"{checkout / PROJECT_CONFIG_FILE}: missing")
        project_config = ProjectConfig()
    worktrees = project_config.project.worktrees_folder(checkout).resolve()
    worktrees_warnings = worktrees_entry_warnings(checkout, worktrees)
    trial = current_result(checkout, project_config, machine_config.call_timeout_seconds)
    if config_found:
        for warning in [*worktrees_warnings, *coverage_probe_lines(trial, checkout)]:
            print(warning)
    trusted, worker_claude_config = _checkout_trust(checkout, project_config.runner.environment_file)
    facts = ProjectFacts(
        checkout=checkout,
        init_files_found=all((checkout / target).is_file() for target in TEMPLATE_TARGETS.values()),
        checks_set=project_config.checks is not None,
        trial_passed=trial is not None and trial.passed(),
        building_blocks_named=project_instructions.building_blocks_named(checkout),
        registered=checkout in {project.primary_checkout for project in _registered_projects()},
        worktrees_entry_found=not worktrees_warnings,
        checkout_trusted=trusted,
        worker_claude_config=worker_claude_config,
        clone=_is_clone(checkout, machine_config.call_timeout_seconds),
        jobs_installed=jobs_installed(),
    )
    if jobs_left_out(facts.jobs_installed, clone=facts.clone):
        print(JOBS_LEFT_OUT_LINE)
    for line in step_lines("the project", project_steps(facts)):
        print(line)
    return 0 if config_found else 1


def coverage_probe_lines(trial: TrialResult | None, checkout: Path) -> list[str]:
    """The warning of the coverage probe of the passed `trial` of the primary checkout `checkout`:
    the line of `readiness_trial.probe_line` while the coverage report left out the probe file, `NO_COVERAGE_PROBE_LINE` while the
    trial ran with a coverage command and without the probe, and no line otherwise. Without a passed
    trial, the setup step of the trial asks for one, so the probe gets no line."""
    if trial is None or not trial.passed():
        return []
    probe = trial.coverage_probe
    if probe is None:
        tried_coverage = any(run.kind == "check" and run.name == COVERAGE for run in trial.runs)
        return [NO_COVERAGE_PROBE_LINE.format(checkout=shlex.quote(str(checkout)))] if tried_coverage else []
    return [probe_line(probe, checkout)] if probe.outcome == "left out" else []


def _is_clone(checkout: Path, timeout: float) -> bool:
    """Whether the commit of HEAD of the primary checkout `checkout` holds `yesmerge.toml`, and its git
    folder holds no file `init.SET_UP_HERE_FILE`, which records that `yesmerge init` wrote `yesmerge.toml`
    on this machine. A clone of a project that another machine set up is in this state. A checkout that git
    cannot read prints a warning and is no clone, such as the folder of a registered project that the human
    moved, so its setup steps keep the scheduled jobs."""
    try:
        return (
            git.head_holds_file(checkout, PROJECT_CONFIG_FILE, timeout)
            and not set_up_here_path(checkout, timeout).is_file()
        )
    except YesMergeError as error:
        print(f"warning: the read of yesmerge.toml in the commit of HEAD of {checkout} failed: {error}")
        return False


def _project_checks(checkout: Path, machine_config: config.MachineConfig) -> ProjectConfig:
    """Validate the `yesmerge.toml` of the primary checkout `checkout`, and return it. Print each
    section with the values the tool uses, defaults included, a warning when the guard must ask
    `origin` for the default branch, the effective tier-human list with its warnings, the line of
    `approve_every_pr` while it is true, the lines of `_python_lines`, the
    machine's notices file, which Slack channels have a webhook, whether a notice finds an ntfy topic,
    the warnings of the check of the project's instruction files, and the setup warnings of
    `project_instructions.setup_warnings`. An own item number that both the machine config and `yesmerge.toml` define
    raises `YesMergeError`."""
    project_config = strict_project_config(checkout)
    print(f"{project_config_path(checkout)}: valid")
    for section, values in project_config.model_dump(mode="json").items():
        print(f"[{section}] {'not set' if values is None else json.dumps(values)}")
    if (
        not project_config.project.default_branch
        and git.origin_head(checkout, machine_config.call_timeout_seconds) is None
    ):
        print(NO_DEFAULT_BRANCH_LINE.format(checkout=checkout))
    effective = effective_list(machine_config.tiers.human, project_config.tiers)
    for line in [*tier_human_lines(effective), *process_document_lines(project_config)]:
        print(line)
    if project_config.tiers.approve_every_pr:
        print(APPROVE_EVERY_PR_LINE)
    for line in _python_lines(checkout, project_config, machine_config.call_timeout_seconds):
        print(line)
    files = notice_files(checkout, project_config.attention)
    missing = missing_notice_variables(files)
    print(f"notices file of the machine: {files.machine_file}")
    for channel_variable in sorted(set(SLACK_CHANNEL_VARIABLES.values())):
        found = channel_variable not in missing
        print(f"Slack {channel_variable}: {'found' if found else 'none, so its notices reach no Slack channel'}")
    topic_found = NTFY_TOPIC_VARIABLE not in missing
    print(f"ntfy topic: {'found' if topic_found else 'none, so no notice reaches the ntfy app'}")
    if missing:
        print(NOTICES_COMMAND_LINE)
    for warning in project_instructions.warnings(checkout, standards.release_documents()):
        print(warning)
    for warning in project_instructions.setup_warnings(checkout, project_config):
        print(warning)
    return project_config


def _python_lines(checkout: Path, project_config: ProjectConfig, timeout: float) -> list[str]:
    """`UNMEASURED_LINE` while `checkout` holds no Python file, `PYTHON_CONVENTIONS_LINE` while it holds
    one and `project_config` names no `[review] coding_standards`, and no line otherwise."""
    if not git.python_files(checkout, timeout):
        return [UNMEASURED_LINE]
    if project_config.review.coding_standards is None:
        return [PYTHON_CONVENTIONS_LINE.format(template=PYTHON_CONVENTIONS_TEMPLATE)]
    return []


def worktrees_entry_warnings(checkout: Path, worktrees: Path) -> list[str]:
    """One line while the resolved folder `worktrees` stands outside the working folders of a session that
    starts in the primary checkout `checkout`. Claude Code adds up the additional directories of the user
    settings file and of the two settings files of the checkout. A file that cannot be read gives one line
    with the reason."""
    try:
        held = worktrees_folder_held(checkout, worktrees)
    except (YesMergeError, OSError) as error:
        return [f"warning: the check of the worktrees folder failed: {error}"]
    if held:
        return []
    return [
        MISSING_WORKTREES_ENTRY_LINE.format(
            worktrees=worktrees, checkout=checkout, command=worktrees_entry_command(checkout)
        )
    ]


def _checkout_trust(checkout: Path, environment_file: Path | None) -> tuple[bool, str | None]:
    """Whether the Claude Code of a worker records the trust of the primary checkout `checkout`, from
    which a worker's worktree takes its trust, and the `CLAUDE_CONFIG_DIR` of the worker's environment.
    That environment holds the variables of the project's `[runner] environment_file`. A file that
    cannot be read prints a warning with the reason, and counts as no trust. The config folder stays
    known when only the global config file cannot be read."""
    config_folder = None
    try:
        environment = claude_environment(checkout, environment_file)
        config_folder = environment.get(CLAUDE_CONFIG_VARIABLE)
        return trusted_folder(session_global_config(CLAUDE_GLOBAL_CONFIG, environment), checkout), config_folder
    except (YesMergeError, OSError) as error:
        print(f"warning: the check of the trust of {checkout} failed: {error}")
        return False, config_folder


def tier_human_lines(effective: EffectiveList) -> list[str]:
    """One line per item of the effective list, then the lines of the triggers of item 10, then one
    warning per item of `WARNED_AUTO_ITEMS` at `auto`."""
    lines = ["tier-human list, from the built-in table, your file and yesmerge.toml:"]
    lines += [
        f'item {item.number} "{item.words}": {_item_state(item)}; {_COVERAGE_WORDS[item.issue_coverage]}'
        for item in effective.items
    ]
    lines += demotion_trigger_lines(effective)
    lines += [
        f'warning: item {item.number} "{item.words}" is at auto; no PR waits for the human on it'
        for item in effective.items
        if item.number in WARNED_AUTO_ITEMS and item.value == "auto"
    ]
    return lines


def demotion_trigger_lines(effective: EffectiveList) -> list[str]:
    """The two lines of the triggers of item 10: the trigger `contradiction` with the value of its
    switch, and the triggers of `yesmerge challenge pr`, which have no switch."""
    contradictions = effective.contradictions
    number = contradictions.number
    return [
        f"item {number} trigger {CONTRADICTION_TRIGGER}: {_item_state(contradictions)}; "
        "[tiers.human] contradictions sets it",
        f"item {number} triggers without a switch: {', '.join(get_args(ChallengeDemotionTrigger))}",
    ]


def process_document_lines(project_config: ProjectConfig) -> list[str]:
    """The three lines of item 8 that the cycle standard names: the path prefixes of the process
    documents, the path prefixes whose markdown files a small change may cover, and the protecting keys
    of `yesmerge.toml`, each as the gate reads it."""
    return [
        f"item 8 process documents: {_listed(project_config.process_document_paths)}",
        f"item 8 small change: {_listed(small_change_covered_paths(project_config))}",
        f"item 8 protecting keys: {', '.join('.'.join(keys) for keys in PROTECTING_KEYS)}",
    ]


def _listed(paths: list[str]) -> str:
    return ", ".join(paths) or "none"


def _item_state(item: EffectiveItem) -> str:
    """The value of an item and where it comes from. For an own item, also who stops a PR on it."""
    if item.own:
        return f"{item.value}, own item of {item.source}; {_own_item_check(item)}"
    if not item.switch:
        files = (
            "; [guard] protected_paths and [review] coding_standards set its files"
            if item.number == _PROCESS_DOCUMENTS_NUMBER
            else ""
        )
        return f"{item.value}, no switch{files}"
    return f"{item.value} ({item.source})"


def _own_item_check(item: EffectiveItem) -> str:
    """Who stops a PR on the own item: the agent for words only, the gate for paths only, and the gate
    on a path unless the agent judges that the words do not match, for paths and words."""
    if not item.paths:
        return "the agent judges it; the gate cannot check it"
    under = " or ".join(item.paths)
    if item.has_words:
        return f"the gate stops a PR under {under} only when the agent judges that the words match"
    return f"the gate stops every PR under {under}"
