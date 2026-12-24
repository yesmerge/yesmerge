"""The check of the platform cases of #2726 on one machine, as section 3.9 of
`docs/specs/2026-12-14-linux-and-windows-design.md` gives it. A test day runs it on a clean machine,
from a checkout of YesMerge's repository, one phase per call:

    uv run python scripts/platform_check.py before
    uv run python scripts/platform_check.py install --project <the checkout of the sample project>
    uv run python scripts/platform_check.py hooks --project <the checkout of the sample project>
    uv run python scripts/platform_check.py jobs
    uv run python scripts/platform_check.py after-restart
    uv run python scripts/platform_check.py upgrade --project <the checkout of the sample project>
    uv run python scripts/platform_check.py uninstall

Each phase prints one line per case, `pass <the case>: <the reason>` or `fail <the case>: <the
reason>`, and exits 1 when a case fails. `uv run` installs this checkout as an editable install, which
may not open the real database. So the phases `jobs` and `after-restart` run again under the Python of
the installed tool, unless `YESMERGE_DB` names another database. The script needs no signed-in Claude
account. The phase
`install` needs `gh` signed in to an account that can edit the labels of the sample project and
merge its PRs, because `yesmerge project add` sets up the project on GitHub. The phase `install`
adds the marketplace from this checkout before `yesmerge project add`, so that the phases check the
plugin of this checkout. `--home-repository <owner>/<name>` writes `[supervisor] home_repository`
into the new machine config. The job `platform-check` of `.github/workflows/tests.yml` passes `--ci` to `install`, which leaves out the
scheduled jobs, because a hosted runner of GitHub ends with its job.

The phase `upgrade` replaces the installed tool with two releases that it builds from this checkout,
and points `[supervisor] home_repository` of the machine config at a local server of their tags. So
it runs last before `uninstall`. Like `install`, it needs `gh` signed in for `yesmerge project add`.
It runs the pin and the upgrade as section 3.9 of
`docs/specs/2026-12-23-plugin-program-versions-in-step-design.md` gives them."""

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from functools import partial
from http import HTTPStatus
from pathlib import Path
from typing import Literal, NamedTuple, cast

import git_http
import psutil
from release import CLAUDE_PLUGIN, GIT_SOURCE

from yesmerge.claude_config import session_user_settings
from yesmerge.cli import dashboard, job_check, service, standards, watchdog
from yesmerge.cli.plugin_check import LOCAL_SETTINGS, PROJECT_SETTINGS
from yesmerge.cli.uninstall import PLUGIN_FOLDERS, claude_config_folder
from yesmerge.cli.upgrade import INDEX_SOURCE
from yesmerge.config import MACHINE_CONFIG_PATH, load_machine_config
from yesmerge.config.claude_settings import command_line, entry_hooks, event_entries, read_settings
from yesmerge.config.machine_edit import text_with_value, toml_value
from yesmerge.config.paths import SYSTEMD_USER_TIMER_STAMPS, USER_SETTINGS
from yesmerge.domain.guard.state import MACHINE_CONFIG_FOLDER, TOOL_COMMAND
from yesmerge.domain.plugin_source import pinned_source
from yesmerge.entry import install_marker, installing
from yesmerge.hooks.upgrade_steps import PROGRAM_VERSION_FILE, read_program_version
from yesmerge.models import YesMergeError
from yesmerge.names import MARKETPLACE, PLUGIN_ID, TOOL_NAME
from yesmerge.origins import claude, task_scheduler, uv_tool
from yesmerge.origins.command import run
from yesmerge.origins.uv_tool import TOOL_INSTALL
from yesmerge.platform import current_platform, project_shell, uv_tool_folder
from yesmerge.store.connection import STATE_FOLDER, database_path
from yesmerge.store.upgrade_state import STATE_FILE_NAME, UpgradeState

#: The checkout of YesMerge's repository that holds this script, from which `install` builds the wheel.
REPOSITORY = Path(__file__).resolve().parents[1]
#: Adds a marketplace to Claude Code from the source that follows, such as the folder of a checkout.
MARKETPLACE_ADD = (*CLAUDE_PLUGIN, "marketplace", "add")
#: The file into which `before` writes the snapshot of the user settings, outside every place of
#: YesMerge, so that `uninstall` can compare the settings after the removal.
SNAPSHOT = Path.home() / "platform-check-settings.json"
#: The keys of the user settings file in which YesMerge or its plugin writes an entry.
SETTINGS_KEYS = ("hooks", "enabledPlugins", "extraKnownMarketplaces", "outputStyle")
#: How long one step of `install` or `uninstall` may run, such as the build of the wheel.
STEP_TIMEOUT_SECONDS = 600
#: How long a hook runs when its entry names no timeout, as Claude Code's default.
DEFAULT_HOOK_TIMEOUT_SECONDS = 60
#: The exit status with which a hook blocks the call or the turn end.
BLOCK_STATUS = 2
#: How long the dashboard may take to answer.
DASHBOARD_TIMEOUT_SECONDS = 10
#: How many of the last lines of a failed command's output a case quotes.
QUOTED_LINES = 3
#: The session id of each sample hook input, which names no real session.
SAMPLE_SESSION = "platform-check"
#: The variable of a Claude Code session that names its entry point. The time-stamp hook prints nothing
#: in a headless run, such as the session of a test day, so the hook runs without the variable.
ENTRYPOINT_VARIABLE = "CLAUDE_CODE_ENTRYPOINT"
#: The variable with which `uv run` names the checkout's virtual environment.
VIRTUAL_ENVIRONMENT_VARIABLE = "VIRTUAL_ENV"
#: The variable that Claude Code sets to the folder of the plugin for a hook of the plugin.
PLUGIN_ROOT_VARIABLE = "CLAUDE_PLUGIN_ROOT"
#: The hook file of a plugin, below its folder.
PLUGIN_HOOKS = Path("hooks") / "hooks.json"
#: The matchers of a hook entry that match every tool.
EVERY_TOOL = ("", "*")
#: The phases that read the real database, such as the runner's heartbeat beside it.
DATABASE_PHASES = ("jobs", "after-restart")
#: The two releases that the phase `upgrade` builds from this checkout. It installs the first, and
#: upgrades to the second. The package index holds neither version.
RELEASES = ("0.0.1", "0.0.2")
#: The variable by which hatch-vcs takes the version of a build, in place of the version of the tags.
PRETEND_VERSION_VARIABLE = "SETUPTOOLS_SCM_PRETEND_VERSION"
#: The variable that names a folder of packages for each uv call, beside the package index.
FIND_LINKS_VARIABLE = "UV_FIND_LINKS"
#: The folder of the built releases, in the temporary folder of the phase `upgrade`.
PACKAGES_FOLDER = "packages"
#: The bare repository of the release tags, in the temporary folder of the phase `upgrade`, which
#: `git_http` serves.
TAGS_REPOSITORY = "market.git"
#: The options of each git call that commits or tags in the repository of the release tags: an author,
#: and no signature, which would ask for a key.
GIT_IDENTITY = (
    "-c",
    "user.name=platform-check",
    "-c",
    "user.email=platform-check@localhost",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "tag.gpgsign=false",
)
#: The key of the machine config that names the repository of the release tags.
HOME_REPOSITORY_KEY = ("supervisor", "home_repository")
#: How long the phase `upgrade` waits for the pin that the session start starts, as section 3.9 says.
PIN_WAIT_SECONDS = 300
#: How long the phase `upgrade` waits for the end of the upgrade, as section 3.9 says.
UPGRADE_WAIT_SECONDS = 900
#: The pause between two reads of a wait.
POLL_SECONDS = 1.0
#: The pause between two reads of the install marker, which stands only during the install.
MARKER_POLL_SECONDS = 0.2
#: The words of `yesmerge upgrade` when it refuses the yes of a process that UAC elevated.
ELEVATED_REFUSAL = "runs as an elevated administrator"
#: The line of the plugin's launcher on a guard call while the install marker stands.
UPDATING_LINE = "YesMerge is updating; retry in a minute"


class Case(NamedTuple):
    """The result of one case: its name, whether it passed, and the reason."""

    name: str
    passed: bool
    reason: str

    def line(self) -> str:
        return f"{'pass' if self.passed else 'fail'} {self.name}: {self.reason}"


class HookEntry(NamedTuple):
    """One hook of a settings file or of the plugin's `hooks.json`, as Claude Code runs it."""

    event: str
    #: The matcher of the hook's entry, such as `Bash|Edit`, empty when the entry has none.
    matcher: str
    #: The hook's settings, such as `command`, `args` and `timeout`.
    hook: Mapping[str, object]
    #: The folder of the plugin, for a hook of the plugin, and None for a hook of a settings file.
    plugin_root: Path | None


class HookRun(NamedTuple):
    """The exit status and the output of one run of a hook. A hook that could not start or that timed
    out has the status None and the error in `stderr`."""

    status: int | None
    stdout: str
    stderr: str


class Sample(NamedTuple):
    """A sample hook input, and the answer that the hooks of its event must give."""

    name: str
    event: str
    #: The tool of a `PreToolUse` input, which the matcher of an entry must match. None for any other
    #: event.
    tool_name: str | None
    fields: Mapping[str, object]
    #: `block` when one hook must exit with `BLOCK_STATUS`, `allow` when every hook must exit 0.
    expect: Literal["block", "allow"]
    #: A text that the output of one hook must hold, such as the delta of a stamped message.
    output: str | None = None


# The phase `before` and the checks of a clean machine.


def before(timeout: float) -> list[Case]:
    """Check a clean start, and write the snapshot of the user settings into `SNAPSHOT`."""
    snapshot = settings_snapshot(read_settings(user_settings_file()))
    SNAPSHOT.write_text(json.dumps(snapshot, indent=2, sort_keys=True), encoding="utf-8")
    return [*clean_cases(timeout), Case("snapshot", True, f"wrote {', '.join(snapshot) or 'no key'} to {SNAPSHOT}")]


def clean_cases(timeout: float) -> list[Case]:
    """The cases of a machine that holds nothing of YesMerge: no place that YesMerge writes, no loaded
    job, no marketplace of the plugin and no entry of YesMerge in the user settings file."""
    entries = yesmerge_keys(settings_snapshot(read_settings(user_settings_file())))
    return [
        absent_case("places", existing_places()),
        absent_case("loaded jobs", sorted(service.scheduler().loaded_jobs(timeout))),
        marketplace_case(timeout),
        absent_case("user settings", [f"the key {key} names {TOOL_NAME}" for key in entries]),
    ]


def written_paths() -> list[Path]:
    """Each path that YesMerge, its plugin or its jobs write on this machine."""
    jobs = service.scheduler()
    config_folder = claude_config_folder(standards.HOME)
    return [
        standards.installed_folder(standards.HOME),
        STATE_FOLDER,
        MACHINE_CONFIG_FOLDER,
        service.MOVE_LOCK,
        TOOL_COMMAND,
        # The program `yesmerge-job` of `pyproject.toml`, which uv installs beside the tool's command.
        TOOL_COMMAND.with_name(f"{TOOL_NAME}-job{TOOL_COMMAND.suffix}"),
        uv_tool_folder(current_platform()),
        *(config_folder / folder for folder in PLUGIN_FOLDERS),
        *(path for job in service.JOBS for path in jobs.definition_files(job.name, jobs.definition_folder())),
        *SYSTEMD_USER_TIMER_STAMPS.glob(f"stamp-{TOOL_NAME}-*.timer"),
    ]


def existing_places() -> list[str]:
    """Each path of `written_paths` that exists, each skill link and output style of YesMerge, and the
    old entries of the user settings file."""
    # A link counts also when its target is gone, such as a skill link into a removed folder.
    paths = [str(path) for path in written_paths() if os.path.lexists(path)]
    links = [str(link) for link in standards.reviewer_skill_links(standards.HOME)]
    return [*paths, *standards.old_parts(standards.HOME), *links]


def absent_case(name: str, found: Sequence[str]) -> Case:
    """The case that passes when `found` is empty."""
    if found:
        return Case(name, False, f"found {'; '.join(found)}")
    return Case(name, True, "none found")


def marketplace_case(timeout: float) -> Case:
    """The case that passes when Claude Code knows no marketplace of YesMerge."""
    try:
        known = claude.has_marketplace(timeout)
    except YesMergeError as error:
        return Case("marketplace", False, str(error))
    return absent_case("marketplace", [f"the marketplace {TOOL_NAME} of Claude Code"] if known else [])


def user_settings_file() -> Path:
    """The user settings file of Claude Code, in the folder that `CLAUDE_CONFIG_DIR` names when set."""
    return session_user_settings(USER_SETTINGS)


def settings_snapshot(settings: Mapping[str, object]) -> dict[str, object]:
    """The value of each key of `SETTINGS_KEYS` that `settings` holds with a value that is not empty.
    Claude Code leaves `extraKnownMarketplaces` as an empty object when it removes the last
    marketplace, and such a key holds nothing of YesMerge."""
    return {key: settings[key] for key in SETTINGS_KEYS if settings.get(key)}


def yesmerge_keys(snapshot: Mapping[str, object]) -> list[str]:
    """Each key of `snapshot` whose value names YesMerge, such as `enabledPlugins` with
    `yesmerge@yesmerge`."""
    return [key for key, value in snapshot.items() if TOOL_NAME in json.dumps(value).lower()]


# The phase `install`.


def install(project: Path, home_repository: str | None, ci: bool) -> list[Case]:
    """Build the source archive of this checkout and the wheel from that archive, as the release
    workflow does. Install the wheel, write the home repository into the machine config when the call
    names one, and add the marketplace from this checkout, which `yesmerge project add` then keeps.
    Then run the setup commands of YesMerge on `project`. With `ci`, leave out `service install`."""
    with tempfile.TemporaryDirectory() as folder:
        build = command_case("build", ["uv", "build", "--out-dir", folder], REPOSITORY)
        wheels = sorted(Path(folder).glob("*.whl"))
        if not build.passed or not wheels:
            return [build]
        cases = [build, command_case("tool install", [*TOOL_INSTALL, *GIT_SOURCE.options, str(wheels[-1])], REPOSITORY)]
    if home_repository is not None:
        cases.append(machine_config_case(home_repository))
    tool = str(TOOL_COMMAND)
    steps = {
        "marketplace add": [*MARKETPLACE_ADD, str(REPOSITORY)],
        "project add": [tool, "project", "add", str(project)],
        "doctor": [tool, "doctor"],
        "standards install": [tool, "standards", "install"],
    }
    if not ci:
        steps["service install"] = [tool, "service", "install", str(project)]
    return [*cases, *(command_case(name, command, project) for name, command in steps.items())]


def machine_config_case(home_repository: str) -> Case:
    """Write the machine config with `[supervisor] home_repository`. A clean machine holds no machine
    config, so an existing one fails."""
    if MACHINE_CONFIG_PATH.exists():
        return Case("machine config", False, f"{MACHINE_CONFIG_PATH} exists already")
    MACHINE_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    # A JSON string of plain characters, such as `owner/name`, is a TOML string too.
    MACHINE_CONFIG_PATH.write_text(f"[supervisor]\nhome_repository = {json.dumps(home_repository)}\n", "utf-8")
    return Case("machine config", True, f"wrote [supervisor] home_repository = {home_repository}")


def command_case(name: str, command: Sequence[str], folder: Path | None) -> Case:
    """Run `command` in `folder`, and pass when it exits 0. A failure quotes the last lines of its
    output."""
    try:
        result = subprocess.run(
            command, cwd=folder, capture_output=True, text=True, timeout=STEP_TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return Case(name, False, f"{' '.join(command)}: {error}")
    if result.returncode == 0:
        return Case(name, True, "exit 0")
    return Case(name, False, f"exit {result.returncode}: {last_lines(result.stderr + result.stdout)}")


def last_lines(output: str) -> str:
    """The last `QUOTED_LINES` lines of `output` that hold a text, joined by ` | `."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return " | ".join(lines[-QUOTED_LINES:]) or "no output"


# The phase `hooks`.


def hooks(project: Path, timeout: float) -> list[Case]:
    """Run each hook entry of YesMerge that a session in `project` runs, with each sample input, and
    judge the answers. In WSL2, run each sample a second time against the entries of the settings
    files alone, because no check has shown that a session of the Desktop app runs the plugin's hooks.
    The plugin alone would make each sample of the first run pass."""
    settings = settings_entries(project)
    entries = [*plugin_entries(project, timeout), *settings]
    cases = [sample_case(sample, entries, project) for sample in samples(project)]
    if current_platform() != "wsl":
        return cases
    alone = [sample._replace(name=f"{sample.name} without the plugin") for sample in samples(project)]
    return [*cases, *(sample_case(sample, settings, project) for sample in alone)]


def plugin_entries(project: Path, timeout: float) -> list[HookEntry]:
    """The hooks of the plugin of YesMerge, when a session in `project` loads the plugin."""
    row = claude.plugin_row(project, None, timeout)
    if row is None or not row.enabled or row.install_path is None:
        return []
    return hook_entries(read_settings(row.install_path / PLUGIN_HOOKS), row.install_path)


def settings_entries(project: Path) -> list[HookEntry]:
    """The hooks of the user settings file and of the settings files of `project` that run YesMerge."""
    files = (user_settings_file(), project / PROJECT_SETTINGS, project / LOCAL_SETTINGS)
    entries = [entry for path in files for entry in hook_entries(read_settings(path), None)]
    return [entry for entry in entries if TOOL_NAME in command_line(entry.hook)]


def hook_entries(settings: dict[str, object], plugin_root: Path | None) -> list[HookEntry]:
    """Each hook of the key `hooks` of `settings`, with the matcher of its entry."""
    events = cast(dict[str, object], settings.get("hooks", {}))
    return [
        HookEntry(event, str(entry.get("matcher", "")), hook, plugin_root)
        for event in events
        for entry in event_entries(settings, event)
        for hook in entry_hooks(entry)
    ]


def samples(project: Path) -> list[Sample]:
    """The sample inputs of each hook. The forced push names a branch other than the checkout's, so the
    guard refuses it on every branch, and on the detached HEAD of a pull request's run in CI. On native
    Windows, the guard also refuses a PowerShell call."""
    forced_push = bash_call("git push --force origin other-branch")
    cases = [
        Sample("guard refuses a forced push", "PreToolUse", "Bash", forced_push, "block"),
        Sample("guard allows ls", "PreToolUse", "Bash", bash_call("ls"), "allow"),
        Sample("stop", "Stop", None, {"last_assistant_message": "GATE: done", "stop_hook_active": False}, "allow"),
        Sample("session end", "SessionEnd", None, {"reason": "other"}, "allow"),
        Sample("time stamp", "MessageDisplay", None, {"index": 0, "delta": SAMPLE_SESSION}, "allow", SAMPLE_SESSION),
    ]
    if current_platform() == "windows":
        powershell = {"tool_input": {"command": "Get-ChildItem"}}
        cases.append(Sample("guard refuses a PowerShell call", "PreToolUse", "PowerShell", powershell, "block"))
    return [sample._replace(fields={**common_fields(sample, project), **sample.fields}) for sample in cases]


def bash_call(command: str) -> dict[str, object]:
    return {"tool_input": {"command": command}}


def common_fields(sample: Sample, project: Path) -> dict[str, object]:
    """The fields of every hook input of Claude Code, and the tool's name of a `PreToolUse` input."""
    fields: dict[str, object] = {"session_id": SAMPLE_SESSION, "cwd": str(project), "hook_event_name": sample.event}
    if sample.tool_name is not None:
        fields["tool_name"] = sample.tool_name
    return fields


def sample_case(sample: Sample, entries: Sequence[HookEntry], project: Path) -> Case:
    """Run each hook of `entries` that `sample` reaches, and judge the answers as Claude Code reads
    them: one hook that exits with `BLOCK_STATUS` blocks."""
    name = f"hook {sample.name}"
    reached = [entry for entry in entries if reaches(entry, sample)]
    if not reached:
        return Case(name, False, f"no hook entry of {TOOL_NAME} runs at {sample.event}")
    hook_input = json.dumps(sample.fields).encode()
    runs = [run_hook(entry, hook_input, project) for entry in reached]
    statuses = [run.status for run in runs]
    if sample.expect == "block":
        passed = BLOCK_STATUS in statuses
    else:
        holds_output = sample.output is None or any(sample.output in run.stdout for run in runs)
        passed = all(status == 0 for status in statuses) and holds_output
    return Case(name, passed, "; ".join(run_text(run) for run in runs))


def reaches(entry: HookEntry, sample: Sample) -> bool:
    """Whether Claude Code runs the hook of `entry` for `sample`: the same event, and a matcher that
    matches the tool's name. Claude Code reads a matcher as a regular expression, such as `Bash|Edit`
    or `Notebook.*`."""
    if entry.event != sample.event:
        return False
    return (
        sample.tool_name is None or entry.matcher in EVERY_TOOL or bool(re.fullmatch(entry.matcher, sample.tool_name))
    )


def run_hook(entry: HookEntry, hook_input: bytes, project: Path) -> HookRun:
    """Run the hook as Claude Code runs it: a command in the exec form without a shell, and every other
    command through the shell of the hooks, with the variables of a hook."""
    environment = hook_environment(project, entry.plugin_root)
    command = str(entry.hook.get("command", ""))
    arguments = entry.hook.get("args")
    program = [command, *cast(list[str], arguments)] if isinstance(arguments, list) else [*hook_shell(), command]
    timeout = float(cast(float, entry.hook.get("timeout", DEFAULT_HOOK_TIMEOUT_SECONDS)))
    try:
        result = subprocess.run(
            program, input=hook_input, capture_output=True, cwd=project, env=environment, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return HookRun(None, "", str(error))
    return HookRun(result.returncode, result.stdout.decode(errors="replace"), result.stderr.decode(errors="replace"))


def hook_environment(project: Path, plugin_root: Path | None) -> dict[str, str]:
    """The environment of a hook in a session of `project`: this process's environment without the
    virtual environment of `uv run`, whose `yesmerge` is the checkout's editable install, and with the
    variables that Claude Code gives a hook."""
    programs = Path(sys.prefix) / ("Scripts" if current_platform() == "windows" else "bin")
    dropped = {ENTRYPOINT_VARIABLE, VIRTUAL_ENVIRONMENT_VARIABLE}
    environment = {key: value for key, value in os.environ.items() if key not in dropped}
    folders = environment.get("PATH", "").split(os.pathsep)
    environment["PATH"] = os.pathsep.join(folder for folder in folders if Path(folder) != programs)
    environment["CLAUDE_PROJECT_DIR"] = str(project)
    if plugin_root is not None:
        environment[PLUGIN_ROOT_VARIABLE] = str(plugin_root)
    return environment


def hook_shell() -> list[str]:
    """The shell that runs the shell form of a hook: bash, and on Windows the bash of Git for Windows."""
    return [project_shell()[0], "-c"]


def run_text(run: HookRun) -> str:
    """The exit status of the run, and the last lines of its standard error when it wrote one."""
    status = "no exit" if run.status is None else f"exit {run.status}"
    return f"{status}: {last_lines(run.stderr)}" if run.stderr.strip() else status


# The phases `jobs` and `after-restart`.


def jobs(timeout: float, written_after: datetime | None) -> list[Case]:
    """The job check of each scheduled job, the runner's heartbeat when `service.JOBS` holds the runner,
    and the dashboard's answer. With `written_after`, the heartbeat must be newer."""
    scheduler = service.scheduler()
    now = datetime.now(UTC)
    reports = [report for _level, report in job_check.current_reports(now, timeout)]
    cases = [Case("scheduled jobs", not reports, "; ".join(reports) or f"{scheduler.NAME} runs each job")]
    if any(job.name == service.RUNNER_JOB_NAME for job in service.JOBS):
        cases.append(heartbeat_case(watchdog.read_heartbeat(), now, written_after))
    return [*cases, dashboard_case()]


def heartbeat_case(heartbeat: datetime | None, now: datetime, written_after: datetime | None) -> Case:
    """The case that passes when a runner pass wrote the heartbeat within `watchdog.stale_after`, and
    after `written_after` when the call names that time."""
    name = "runner heartbeat"
    limit = watchdog.stale_after()
    if heartbeat is None:
        return Case(name, False, f"no runner pass wrote it yet; run the phase again {limit} after the install")
    if now - heartbeat >= limit:
        return Case(name, False, f"written at {heartbeat.isoformat()}, {limit} or more ago")
    if written_after is not None and heartbeat <= written_after:
        return Case(name, False, f"written at {heartbeat.isoformat()}, before {written_after.isoformat()}")
    return Case(name, True, f"written at {heartbeat.isoformat()}")


def dashboard_case() -> Case:
    """The case that passes when the dashboard job answers on its port."""
    url = f"http://{dashboard.HOST}:{dashboard.DEFAULT_PORT}/"
    try:
        with urllib.request.urlopen(url, timeout=DASHBOARD_TIMEOUT_SECONDS) as response:
            status = cast(int, response.status)
    except OSError as error:
        return Case("dashboard", False, f"{url}: {error}")
    return Case("dashboard", status == HTTPStatus.OK, f"{url} answered {status}")


def restart_time() -> datetime:
    """The boot of the machine, and on Windows the later sign-in of this user, because a Windows job
    runs only in a signed-in session. Raises when this user has no signed-in session on Windows."""
    boot = datetime.fromtimestamp(psutil.boot_time(), UTC)
    if current_platform() != "windows":
        return boot
    user = getpass.getuser().lower()
    sign_ins = [session.started for session in psutil.users() if session.name.split("\\")[-1].lower() == user]
    if not sign_ins:
        raise YesMergeError(f"the user {user} has no signed-in session")
    return max(boot, datetime.fromtimestamp(max(sign_ins), UTC))


# The phase `upgrade`.


class UpgradeContext(NamedTuple):
    """What each step of the phase `upgrade` reads: the sample project, the address of the repository of
    the release tags, and the time limit of a read of Claude Code."""

    project: Path
    home_repository: str
    timeout: float


def upgrade(project: Path, timeout: float) -> list[Case]:
    """Build the two releases of `RELEASES` from this checkout, and serve the tag of each in a local
    repository. Then install the first release, let the session start pin a plugin that a hand moved,
    and upgrade to the second release. Stop at the first case that fails."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        folder = Path(name)
        packages = folder / PACKAGES_FOLDER
        cases = [build_case(version, packages) for version in RELEASES]
        cases.append(release_tags_case(folder))
        if not all(case.passed for case in cases):
            return cases
        os.environ[FIND_LINKS_VARIABLE] = str(packages)
        try:
            with git_http.served(folder) as address:
                context = UpgradeContext(project, f"{address}/{TAGS_REPOSITORY}", timeout)
                cases.extend(until_failure(pin_steps(context)))
                if cases[-1].passed:
                    cases.extend(upgrade_cases(context))
        finally:
            del os.environ[FIND_LINKS_VARIABLE]
    return cases


def until_failure(steps: Sequence[Callable[[], Case]]) -> list[Case]:
    """The case of each step, in order, up to the first that fails."""
    cases = list[Case]()
    for step in steps:
        cases.append(step())
        if not cases[-1].passed:
            break
    return cases


def build_case(version: str, packages: Path) -> Case:
    """Build the source archive of this checkout as the release `version` into `packages`, and the wheel
    from that archive, as `install` does."""
    os.environ[PRETEND_VERSION_VARIABLE] = version
    try:
        return command_case(f"build {version}", ["uv", "build", "--out-dir", str(packages)], REPOSITORY)
    finally:
        del os.environ[PRETEND_VERSION_VARIABLE]


def release_tags_case(folder: Path) -> Case:
    """Clone the HEAD of this checkout, commit the version of each release of `RELEASES` into the
    plugin's `PROGRAM_VERSION_FILE` and tag the commit, as a release PR does. Then clone the result bare
    into `TAGS_REPOSITORY` of `folder`."""
    name = "release tags"
    work = folder / "work"
    try:
        run(("git", "clone", "--quiet", str(REPOSITORY), str(work)), STEP_TIMEOUT_SECONDS)
        for version in RELEASES:
            # The bytes keep the line end LF on Windows, as the file of a release holds it.
            (work / "plugin" / PROGRAM_VERSION_FILE).write_bytes(f"{version}\n".encode())
            commit = ("commit", "--quiet", "--all", "--allow-empty", "--message", f"Release {version}")
            run(("git", *GIT_IDENTITY, "-C", str(work), *commit), STEP_TIMEOUT_SECONDS)
            run(("git", *GIT_IDENTITY, "-C", str(work), "tag", f"v{version}"), STEP_TIMEOUT_SECONDS)
        run(("git", "clone", "--quiet", "--bare", str(work), str(folder / TAGS_REPOSITORY)), STEP_TIMEOUT_SECONDS)
    except YesMergeError as error:
        return Case(name, False, str(error))
    return Case(name, True, f"tagged {', '.join(f'v{version}' for version in RELEASES)} of this checkout's HEAD")


def pin_steps(context: UpgradeContext) -> list[Callable[[], Case]]:
    """The steps up to the pin: install the first release from the package folder as the setup guide
    does, add the project, move the marketplace by hand to the second release, run the session start,
    and wait for the pin."""
    old, new = RELEASES
    tool = str(TOOL_COMMAND)
    session_start = Sample("session start", "SessionStart", None, {"source": "startup"}, "allow")
    return [
        partial(home_repository_case, context.home_repository),
        partial(earlier_marketplace_case, context.timeout),
        partial(
            command_case, f"tool install {old}", [*TOOL_INSTALL, *INDEX_SOURCE.options, f"{TOOL_NAME}=={old}"], None
        ),
        index_receipt_case,
        partial(command_case, "project add", [tool, "project", "add", str(context.project)], context.project),
        partial(pinned_case, "plugin of project add", context, old),
        partial(hand_move_case, context),
        partial(pinned_case, "plugin moved by hand", context, new),
        partial(plugin_sample_case, session_start, context),
        partial(waited_case, partial(pinned_case, "pin", context, old), PIN_WAIT_SECONDS),
    ]


def home_repository_case(home_repository: str) -> Case:
    """Write `home_repository` into `[supervisor] home_repository` of the machine config, which may not
    exist yet."""
    text = MACHINE_CONFIG_PATH.read_text(encoding="utf-8") if MACHINE_CONFIG_PATH.exists() else ""
    MACHINE_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    changed = text_with_value(text, HOME_REPOSITORY_KEY, toml_value(home_repository))
    MACHINE_CONFIG_PATH.write_text(changed, encoding="utf-8")
    return Case("home repository", True, f"wrote [supervisor] home_repository = {home_repository}")


def earlier_marketplace_case(timeout: float) -> Case:
    """Remove the marketplace that the phase `install` added from this checkout, because `yesmerge
    project add` keeps a marketplace that Claude Code knows."""
    name = "earlier marketplace"
    try:
        if not claude.has_marketplace(timeout):
            return Case(name, True, f"Claude Code knows no marketplace {MARKETPLACE}")
        claude.remove_marketplace(Path.home())
    except YesMergeError as error:
        return Case(name, False, str(error))
    return Case(name, True, f"removed the marketplace {MARKETPLACE}")


def index_receipt_case() -> Case:
    """The case that passes when uv's receipt names no source for the tool, as after an install from a
    package index."""
    name = "index receipt"
    try:
        passed = uv_tool.from_package_index()
    except YesMergeError as error:
        return Case(name, False, str(error))
    return Case(name, passed, f"{uv_tool.RECEIPT} names {'no' if passed else 'a'} source for {TOOL_NAME}")


def pinned_case(name: str, context: UpgradeContext, version: str) -> Case:
    """The case that passes when the marketplace's source is the tag of the release `version`, and the
    plugin of the project names `version` in its `PROGRAM_VERSION_FILE`."""
    try:
        row = claude.marketplace(context.timeout)
        named = project_plugin_version(context)
    except YesMergeError as error:
        return Case(name, False, str(error))
    source = None if row is None else row.source()
    passed = source == pinned_source(context.home_repository, version) and named == version
    return Case(name, passed, f"the marketplace source is {source}, and the plugin of the project names {named}")


def project_plugin_version(context: UpgradeContext) -> str | None:
    """The version that the plugin of the project's install names, or None when the project has no
    install. `claude plugin list` prints the installs of every project."""
    rows = claude.plugin_rows(context.project, None, context.timeout)
    plugin = next((row.install_path for row in rows if row.project_path == context.project), None)
    return None if plugin is None else read_program_version(plugin)


def hand_move_case(context: UpgradeContext) -> Case:
    """Move the marketplace to the tag of the second release, as a human can by hand, and install the
    plugin in the project again, because the removal of a marketplace uninstalls its plugin."""
    name = "move by hand"
    source = pinned_source(context.home_repository, RELEASES[1])
    try:
        claude.remove_marketplace(Path.home())
        claude.add_marketplace(source, Path.home())
        claude.install_plugin_at("project", context.project)
    except YesMergeError as error:
        return Case(name, False, str(error))
    return Case(name, True, f"moved the marketplace {MARKETPLACE} to {source}, and installed {PLUGIN_ID} again")


def plugin_sample_case(sample: Sample, context: UpgradeContext) -> Case:
    """Run each hook of the plugin of the project that `sample` reaches, as `sample_case` judges it."""
    sample = sample._replace(fields={**common_fields(sample, context.project), **sample.fields})
    return sample_case(sample, plugin_entries(context.project, context.timeout), context.project)


def waited_case(check: Callable[[], Case], seconds: float) -> Case:
    """The case of `check`, run again after each `POLL_SECONDS` until it passes or `seconds` passed."""
    cases = list[Case]()

    def passed() -> bool:
        cases.append(check())
        return cases[-1].passed

    polled(passed, seconds, POLL_SECONDS)
    return cases[-1]


def upgrade_cases(context: UpgradeContext) -> list[Case]:
    """Run `yesmerge upgrade` to the second release, and on native Windows run its sign-in task at once.
    While the install marker stands, check the plugin's guard. Then check the installed version, the
    marketplace and the project's plugin. A Windows process that UAC elevated, such as the job of
    GitHub's Windows runner, checks only that the yes is refused: a test day on win-test runs the
    rest as a user that is not elevated."""
    new = RELEASES[1]
    entries = plugin_entries(context.project, context.timeout)
    windows = current_platform() == "windows"
    command = [str(TOOL_COMMAND), "upgrade", new, *(["--now"] if windows else [])]
    process = subprocess.Popen(
        command, cwd=context.project, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    if windows and task_scheduler.elevated():
        return [refused_case(process)]
    cases = (sign_in_cases if windows else foreground_cases)(process, entries, context.project)
    if not all(case.passed for case in cases):
        return cases
    return [*cases, version_case(new, context.timeout), pinned_case("plugin after the upgrade", context, new)]


def foreground_cases(process: subprocess.Popen[str], entries: Sequence[HookEntry], project: Path) -> list[Case]:
    """The guard's case while the upgrade of `process` installs, and the upgrade's exit. The exit's case
    runs also after a failed guard case, so that the phase ends after the upgrade."""
    updating = updating_case(entries, project, lambda: process.poll() is not None)
    return [updating, ended_case("upgrade", process, UPGRADE_WAIT_SECONDS)]


def sign_in_cases(process: subprocess.Popen[str], entries: Sequence[HookEntry], project: Path) -> list[Case]:
    """The exit of the yes of `process`, which also runs the sign-in task, then the guard's case while
    the task installs, and the task's outcome."""
    return until_failure(
        [
            partial(ended_case, "upgrade yes", process, STEP_TIMEOUT_SECONDS),
            partial(updating_case, entries, project, lambda: sign_in_outcome() is not None),
            partial(waited_case, outcome_case, UPGRADE_WAIT_SECONDS),
        ]
    )


def ended_case(name: str, process: subprocess.Popen[str], seconds: float) -> Case:
    """The case that passes when `process` exits 0 within `seconds`. A process that runs longer is
    killed."""
    try:
        output, _ = process.communicate(timeout=seconds)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate()
        return Case(name, False, f"still ran after {seconds} seconds: {last_lines(output)}")
    return Case(name, process.returncode == 0, f"exit {process.returncode}: {last_lines(output)}")


def updating_case(entries: Sequence[HookEntry], project: Path, ended: Callable[[], bool]) -> Case:
    """Wait until the install marker stands or `ended` says that the upgrade ended. While the marker
    stands, the plugin's guard must refuse an allowed call with `UPDATING_LINE`."""
    name = "guard while updating"
    polled(lambda: installing(datetime.now(UTC)) or ended(), UPGRADE_WAIT_SECONDS, MARKER_POLL_SECONDS)
    if not installing(datetime.now(UTC)):
        return Case(name, False, f"the install marker {install_marker()} did not stand during the upgrade")
    sample = Sample(name, "PreToolUse", "Bash", bash_call("ls"), "block")
    hook_input = json.dumps({**common_fields(sample, project), **sample.fields}).encode()
    runs = [run_hook(entry, hook_input, project) for entry in entries if reaches(entry, sample)]
    # A marker that the install removed during the run lets the guard allow the call.
    if not installing(datetime.now(UTC)):
        return Case(name, False, f"the install marker {install_marker()} went away during the guard's run")
    passed = any(run.status == BLOCK_STATUS and UPDATING_LINE in run.stderr for run in runs)
    return Case(name, passed, "; ".join(run_text(run) for run in runs) or f"no hook entry of {TOOL_NAME} runs")


def polled(condition: Callable[[], bool], seconds: float, pause: float) -> None:
    """Read `condition` again after each `pause` until it holds or `seconds` passed."""
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(pause)


def sign_in_outcome() -> str | None:
    """The outcome of the Windows upgrade in the upgrade state file, or None while the file holds none.
    The file lies beside the install marker. `state_file` of the package refuses the real database's
    folder to the editable install of `uv run`."""
    path = install_marker().with_name(STATE_FILE_NAME)
    if not path.exists():
        return None
    outcome = UpgradeState.model_validate_json(path.read_bytes()).outcome
    return None if outcome is None else outcome.line


def outcome_case() -> Case:
    """The case that passes when the sign-in task wrote its outcome and deleted itself."""
    name = "sign-in outcome"
    outcome = sign_in_outcome()
    if outcome is None:
        return Case(name, False, "the upgrade state file holds no outcome")
    state = task_scheduler.upgrade_task_state(load_machine_config().call_timeout_seconds)
    return Case(name, state is None, f"{outcome}; {task_text(state)}")


def refused_case(process: subprocess.Popen[str]) -> Case:
    """The case that passes when the yes of an elevated process, `process`, exits with
    `ELEVATED_REFUSAL` and registers no upgrade task."""
    ended = ended_case("elevated yes refused", process, STEP_TIMEOUT_SECONDS)
    state = task_scheduler.upgrade_task_state(load_machine_config().call_timeout_seconds)
    refused = not ended.passed and ELEVATED_REFUSAL in ended.reason
    return ended._replace(passed=refused and state is None, reason=f"{ended.reason}; {task_text(state)}")


def task_text(state: str | None) -> str:
    """The words of the upgrade task's state, such as `Ready`, or of its absence."""
    return "no upgrade task exists" if state is None else f"the upgrade task is {state}"


def version_case(version: str, timeout: float) -> Case:
    """The case that passes when the installed tool prints `version`."""
    try:
        printed = run((str(TOOL_COMMAND), "version"), timeout)
    except YesMergeError as error:
        return Case("version", False, str(error))
    return Case("version", printed == version, f"{TOOL_NAME} version printed {printed}")


# The phase `uninstall`.


def uninstall(timeout: float) -> list[Case]:
    """Remove YesMerge with its uninstall command and the removal of the package, then check that the
    machine is as clean as at `before`, and that the user settings equal the snapshot."""
    cases = [
        command_case("uninstall", [str(TOOL_COMMAND), "uninstall", "--yes", "--purge"], None),
        command_case("package removal", ["uv", "tool", "uninstall", TOOL_NAME], None),
    ]
    return [*cases, *clean_cases(timeout), snapshot_case()]


def snapshot_case() -> Case:
    """The case that passes when the keys of `SETTINGS_KEYS` of the user settings equal the snapshot of
    `before`."""
    if not SNAPSHOT.exists():
        return Case("snapshot", False, f"{SNAPSHOT} is missing; the phase before writes it")
    kept = cast(dict[str, object], json.loads(SNAPSHOT.read_text(encoding="utf-8")))
    now = settings_snapshot(read_settings(user_settings_file()))
    changed = sorted(key for key in {*kept, *now} if kept.get(key) != now.get(key))
    if changed:
        return Case("snapshot", False, f"the keys {', '.join(changed)} differ from {SNAPSHOT}")
    return Case("snapshot", True, f"the user settings equal {SNAPSHOT}")


# The command line.


def phase_cases(arguments: argparse.Namespace) -> list[Case]:
    """The cases of the phase that `arguments` names."""
    timeout = load_machine_config().call_timeout_seconds
    match arguments.phase:
        case "before":
            return before(timeout)
        case "install":
            return install(arguments.project.resolve(), arguments.home_repository, arguments.ci)
        case "hooks":
            return hooks(arguments.project.resolve(), timeout)
        case "jobs":
            return jobs(timeout, None)
        case "after-restart":
            return jobs(timeout, restart_time())
        case "upgrade":
            return upgrade(arguments.project.resolve(), timeout)
        case "uninstall":
            return uninstall(timeout)
        case unknown:
            raise YesMergeError(f"no phase {unknown}")


def parser() -> argparse.ArgumentParser:
    command_line_parser = argparse.ArgumentParser(description="Check one phase of the platform cases on this machine.")
    phases = command_line_parser.add_subparsers(dest="phase", required=True)
    phases.add_parser("before")
    install_phase = phases.add_parser("install")
    install_phase.add_argument("--project", type=Path, required=True, help="the checkout of the sample project")
    install_phase.add_argument(
        "--home-repository",
        help="the repository to write into [supervisor] home_repository of the machine config, as <owner>/<name>",
    )
    install_phase.add_argument(
        "--ci", action="store_true", help="leave out the scheduled jobs, which a hosted runner of GitHub cannot keep"
    )
    phases.add_parser("hooks").add_argument("--project", type=Path, required=True)
    phases.add_parser("jobs")
    phases.add_parser("after-restart")
    phases.add_parser("upgrade").add_argument("--project", type=Path, required=True)
    phases.add_parser("uninstall")
    return command_line_parser


def editable_without_database() -> bool:
    """Whether this process runs from an editable install, such as `uv run` in this checkout, that may
    not open the real database of the installed tool."""
    try:
        database_path()
    except YesMergeError:
        return True
    return False


def installed_python() -> Path:
    """The Python of the installed tool's environment, which reads the real database."""
    program = Path("Scripts", "python.exe") if current_platform() == "windows" else Path("bin", "python")
    return uv_tool_folder(current_platform()) / program


def main(argv: Sequence[str]) -> int:
    """Run the phase, print one line per case, and return 1 when a case failed. A phase that reads the
    real database runs again under the installed tool's Python when this process may not open it."""
    arguments = parser().parse_args(argv)
    if arguments.phase in DATABASE_PHASES and editable_without_database():
        command = [str(installed_python()), str(Path(__file__).resolve()), *argv]
        try:
            return subprocess.run(command, check=False).returncode
        except OSError as error:
            print(Case("phase", False, f"the installed tool runs the phase: {error}").line())
            return 1
    try:
        cases = phase_cases(arguments)
    except YesMergeError as error:
        cases = [Case("phase", False, str(error))]
    for case in cases:
        print(case.line())
    return 0 if all(case.passed for case in cases) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
