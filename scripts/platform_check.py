"""The check of the platform cases of #2726 on one machine, as section 3.9 of
`docs/specs/2026-12-14-linux-and-windows-design.md` gives it. A test day runs it on a clean machine,
from a checkout of YesMerge's repository, one phase per call:

    uv run python scripts/platform_check.py before
    uv run python scripts/platform_check.py install --project <the checkout of the sample project>
    uv run python scripts/platform_check.py hooks --project <the checkout of the sample project>
    uv run python scripts/platform_check.py jobs
    uv run python scripts/platform_check.py after-restart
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
scheduled jobs, because a hosted runner of GitHub ends with its job."""

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Literal, NamedTuple, cast

import psutil
from release import CLAUDE_PLUGIN, GIT_SOURCE

from yesmerge.claude_config import session_user_settings
from yesmerge.cli import dashboard, job_check, service, standards, watchdog
from yesmerge.cli.plugin_check import LOCAL_SETTINGS, PROJECT_SETTINGS
from yesmerge.cli.uninstall import PLUGIN_FOLDERS, claude_config_folder
from yesmerge.config import MACHINE_CONFIG_PATH, load_machine_config
from yesmerge.config.claude_settings import command_line, entry_hooks, event_entries, read_settings
from yesmerge.config.paths import SYSTEMD_USER_TIMER_STAMPS, USER_SETTINGS
from yesmerge.domain.guard.state import MACHINE_CONFIG_FOLDER, TOOL_COMMAND
from yesmerge.models import YesMergeError
from yesmerge.names import TOOL_NAME
from yesmerge.origins import claude
from yesmerge.origins.uv_tool import TOOL_INSTALL
from yesmerge.platform import current_platform, project_shell, uv_tool_folder
from yesmerge.store.connection import STATE_FOLDER, database_path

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
