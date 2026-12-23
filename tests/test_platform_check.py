import json
import os
import sys
import threading
from argparse import Namespace
from collections.abc import Callable, Generator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from subprocess import CompletedProcess

import platform_check
import pytest
from platform_check import Case, HookEntry, HookRun, Sample

from yesmerge.cli import dashboard, service, watchdog
from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import LoadedJob
from yesmerge.origins.claude import PluginRow
from yesmerge.platform import Platform

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
STALE_AFTER = timedelta(minutes=20)
#: A hook program that prints its input's `delta` and exits with the status of its first argument.
HOOK_PROGRAM = "import json, sys\nprint(json.load(sys.stdin).get('delta', ''))\nsys.exit(int(sys.argv[1]))\n"


@pytest.fixture
def hook_program(tmp_path: Path) -> Path:
    program = tmp_path / "hook.py"
    program.write_text(HOOK_PROGRAM, encoding="utf-8")
    return program


def exec_hook(event: str, program: Path, status: int) -> HookEntry:
    """A hook in the exec form that runs `program` with the exit status `status`."""
    return HookEntry(event, "", {"command": sys.executable, "args": [str(program), str(status)]}, None)


def no_parts(home: Path) -> list[str]:
    return []


def known(answer: bool) -> Callable[[float], bool]:
    """A read of the marketplace that gives `answer`."""

    def has_marketplace(timeout: float) -> bool:
        return answer

    return has_marketplace


def loaded(jobs: dict[str, LoadedJob]) -> Callable[[float], dict[str, LoadedJob]]:
    """A read of the loaded jobs that gives `jobs`."""

    def loaded_jobs(timeout: float) -> dict[str, LoadedJob]:
        return jobs

    return loaded_jobs


def plugin_read(row: PluginRow | None) -> Callable[[Path, Mapping[str, str] | None, float], PluginRow | None]:
    """A read of the plugin's row that gives `row`."""

    def plugin_row(folder: Path, environment: Mapping[str, str] | None, timeout: float) -> PluginRow | None:
        return row

    return plugin_row


def answered(passed: bool, commands: list[Sequence[str]]) -> Callable[[str, Sequence[str], Path | None], Case]:
    """A run of a command that records the command in `commands`, and gives a case that passed or failed."""

    def command_case(name: str, command: Sequence[str], folder: Path | None) -> Case:
        commands.append(command)
        return Case(name, passed, "exit 0" if passed else "exit 1")

    return command_case


#: The hooks of the human's own, which name no YesMerge.
OWN_HOOKS = {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}


def recorded_phase(phase: str, calls: list[tuple[object, ...]]) -> Callable[..., list[Case]]:
    """A phase that records its arguments in `calls`, and gives one case that passed."""

    def run(*arguments: object) -> list[Case]:
        calls.append((phase, *arguments))
        return [Case(phase, True, "ok")]

    return run


@pytest.fixture
def clean_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A machine without YesMerge: no written path, no skill link, no loaded job and no marketplace. The
    user settings file and the snapshot stand in `tmp_path`."""
    monkeypatch.setattr(platform_check, "written_paths", lambda: [tmp_path / "share" / "yesmerge"])
    monkeypatch.setattr(platform_check.standards, "old_parts", no_parts)
    monkeypatch.setattr(platform_check.standards, "reviewer_skill_links", no_parts)
    monkeypatch.setattr(platform_check.claude, "has_marketplace", known(False))
    monkeypatch.setattr(service.scheduler(), "loaded_jobs", loaded({}))
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(platform_check, "user_settings_file", lambda: settings)
    monkeypatch.setattr(platform_check, "SNAPSHOT", tmp_path / "snapshot.json")
    return settings


def test_a_case_line_names_its_result_its_case_and_its_reason() -> None:
    assert Case("dashboard", True, "answered 200").line() == "pass dashboard: answered 200"
    assert Case("dashboard", False, "refused").line() == "fail dashboard: refused"


def test_before_passes_on_a_clean_machine_and_writes_the_snapshot_of_the_user_settings(clean_machine: Path) -> None:
    settings = {"hooks": OWN_HOOKS, "model": "opus", "outputStyle": "mine"}
    clean_machine.write_text(json.dumps(settings), encoding="utf-8")

    cases = platform_check.before(1.0)

    assert all(case.passed for case in cases), cases
    snapshot = json.loads(platform_check.SNAPSHOT.read_text(encoding="utf-8"))
    assert snapshot == {"hooks": OWN_HOOKS, "outputStyle": "mine"}


def test_before_names_each_place_job_marketplace_and_settings_key_of_yesmerge_that_exists(
    clean_machine: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "share" / "yesmerge").mkdir(parents=True)

    def guard_entry(home: Path) -> list[str]:
        return ["the guard entry of settings.json"]

    monkeypatch.setattr(platform_check.standards, "old_parts", guard_entry)
    stopped = LoadedJob(running=False, last_exit_status=None)
    monkeypatch.setattr(service.scheduler(), "loaded_jobs", loaded({"runner": stopped}))
    monkeypatch.setattr(platform_check.claude, "has_marketplace", known(True))
    clean_machine.write_text(json.dumps({"enabledPlugins": {"yesmerge@yesmerge": True}}), encoding="utf-8")

    failed = {case.name: case.reason for case in platform_check.before(1.0) if not case.passed}

    assert failed == {
        "places": f"found {tmp_path / 'share' / 'yesmerge'}; the guard entry of settings.json",
        "loaded jobs": "found runner",
        "marketplace": "found the marketplace yesmerge of Claude Code",
        "user settings": "found the key enabledPlugins names yesmerge",
    }


def test_a_marketplace_read_that_fails_fails_its_case(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing_claude(timeout: float) -> bool:
        raise YesMergeError("claude is not on the PATH")

    monkeypatch.setattr(platform_check.claude, "has_marketplace", missing_claude)

    assert platform_check.marketplace_case(1.0) == Case("marketplace", False, "claude is not on the PATH")


def test_the_written_paths_name_the_folders_of_the_tool_and_the_jobs_of_the_scheduler() -> None:
    written = platform_check.written_paths()

    assert platform_check.STATE_FOLDER in written
    assert platform_check.TOOL_COMMAND in written
    assert platform_check.TOOL_COMMAND.with_name(f"yesmerge-job{platform_check.TOOL_COMMAND.suffix}") in written
    jobs = service.scheduler()
    assert jobs.definition_files(service.RUNNER_JOB_NAME, jobs.definition_folder())[0] in written


def test_the_snapshot_case_names_each_key_that_differs_from_the_snapshot(clean_machine: Path) -> None:
    platform_check.SNAPSHOT.write_text(json.dumps({"hooks": OWN_HOOKS, "outputStyle": "mine"}), encoding="utf-8")
    clean_machine.write_text(json.dumps({"hooks": OWN_HOOKS, "enabledPlugins": {"other@market": True}}), "utf-8")

    assert platform_check.snapshot_case() == Case(
        "snapshot", False, f"the keys enabledPlugins, outputStyle differ from {platform_check.SNAPSHOT}"
    )


def test_the_snapshot_case_passes_on_a_key_that_claude_code_left_empty(clean_machine: Path) -> None:
    platform_check.SNAPSHOT.write_text(json.dumps({}), encoding="utf-8")
    clean_machine.write_text(json.dumps({"extraKnownMarketplaces": {}}), encoding="utf-8")

    assert platform_check.snapshot_case().passed


def test_the_snapshot_case_passes_on_equal_keys_and_fails_without_a_snapshot(clean_machine: Path) -> None:
    clean_machine.write_text(json.dumps({"hooks": OWN_HOOKS, "model": "opus"}), encoding="utf-8")
    assert not platform_check.snapshot_case().passed

    platform_check.SNAPSHOT.write_text(json.dumps({"hooks": OWN_HOOKS}), encoding="utf-8")

    assert platform_check.snapshot_case().passed


def test_the_uninstall_phase_removes_the_tool_and_the_package_then_checks_a_clean_machine(
    clean_machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[Sequence[str]] = []
    monkeypatch.setattr(platform_check, "command_case", answered(True, commands))
    platform_check.SNAPSHOT.write_text("{}", encoding="utf-8")

    cases = platform_check.uninstall(1.0)

    assert commands == [
        [str(platform_check.TOOL_COMMAND), "uninstall", "--yes", "--purge"],
        ["uv", "tool", "uninstall", "yesmerge"],
    ]
    assert [case.name for case in cases if case.passed] == [
        "uninstall",
        "package removal",
        "places",
        "loaded jobs",
        "marketplace",
        "user settings",
        "snapshot",
    ]


@pytest.mark.parametrize(
    ("program", "expected"),
    [
        ("import sys", Case("step", True, "exit 0")),
        (
            "import sys; print('one'); print('two', file=sys.stderr); sys.exit(3)",
            Case("step", False, "exit 3: two | one"),
        ),
    ],
)
def test_a_command_case_passes_on_exit_0_and_quotes_the_output_of_a_failure(
    program: str, expected: Case, tmp_path: Path
) -> None:
    assert platform_check.command_case("step", [sys.executable, "-c", program], tmp_path) == expected


def test_a_command_that_cannot_start_fails_its_case(tmp_path: Path) -> None:
    case = platform_check.command_case("step", [str(tmp_path / "missing")], tmp_path)

    assert not case.passed
    assert case.reason.startswith(f"{tmp_path / 'missing'}: ")


@pytest.mark.parametrize(
    ("output", "quoted"),
    [("", "no output"), ("a\n\nb\n", "a | b"), ("1\n2\n3\n4\n", "2 | 3 | 4")],
)
def test_the_last_lines_quote_up_to_three_lines_with_a_text(output: str, quoted: str) -> None:
    assert platform_check.last_lines(output) == quoted


def test_install_builds_and_installs_the_wheel_writes_the_home_repository_adds_the_checkout_then_sets_up_the_project(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[tuple[str, Sequence[str]]] = []

    def recorded(name: str, command: Sequence[str], folder: Path | None) -> Case:
        commands.append((name, command))
        if name == "build":
            Path(command[-1], "yesmerge-1.0-py3-none-any.whl").touch()
        return Case(name, True, "exit 0")

    monkeypatch.setattr(platform_check, "command_case", recorded)
    monkeypatch.setattr(platform_check, "MACHINE_CONFIG_PATH", tmp_path / "config" / "config.toml")
    project = tmp_path / "project"

    cases = platform_check.install(project, "owner/name", False)

    tool = str(platform_check.TOOL_COMMAND)
    # Without `--wheel`, uv builds the wheel from the source archive, as in a release.
    assert commands[0][1][:-1] == ["uv", "build", "--out-dir"]
    assert [name for name, _ in commands] == [
        "build",
        "tool install",
        "marketplace add",
        "project add",
        "doctor",
        "standards install",
        "service install",
    ]
    assert commands[1][1][-1].endswith("yesmerge-1.0-py3-none-any.whl")
    assert commands[2][1] == ["claude", "plugin", "marketplace", "add", str(platform_check.REPOSITORY)]
    assert commands[3][1] == [tool, "project", "add", str(project)]
    assert commands[6][1] == [tool, "service", "install", str(project)]
    assert Case("machine config", True, "wrote [supervisor] home_repository = owner/name") in cases
    assert (tmp_path / "config" / "config.toml").read_text(encoding="utf-8") == (
        '[supervisor]\nhome_repository = "owner/name"\n'
    )


def test_install_ends_at_a_failed_build(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(platform_check, "command_case", answered(False, []))

    assert platform_check.install(tmp_path, None, False) == [Case("build", False, "exit 1")]


def test_install_in_ci_leaves_out_the_scheduled_jobs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def built(name: str, command: Sequence[str], folder: Path | None) -> Case:
        if name == "build":
            Path(command[-1], "yesmerge-1.0-py3-none-any.whl").touch()
        return Case(name, True, "exit 0")

    monkeypatch.setattr(platform_check, "command_case", built)

    cases = platform_check.install(tmp_path, None, True)

    assert [case.name for case in cases] == [
        "build",
        "tool install",
        "marketplace add",
        "project add",
        "doctor",
        "standards install",
    ]


def test_an_existing_machine_config_fails_its_case(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    monkeypatch.setattr(platform_check, "MACHINE_CONFIG_PATH", config)

    assert platform_check.machine_config_case("owner/name") == Case("machine config", False, f"{config} exists already")


@pytest.mark.parametrize("platform", ["linux", "wsl"])
def test_the_hook_entries_of_the_plugin_and_of_the_settings_files_reach_the_hooks_phase(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: Platform
) -> None:
    """In WSL2 the phase runs each sample a second time against the settings files alone, as a session
    of the Desktop app runs them."""
    plugin = tmp_path / "plugin"
    (plugin / "hooks").mkdir(parents=True)
    plugin_hook = {"type": "command", "command": '"${CLAUDE_PLUGIN_ROOT}/hooks/yesmerge-hook" stop'}
    (plugin / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [plugin_hook]}]}}), "utf-8")
    row = PluginRow.model_validate(
        {"id": "yesmerge@yesmerge", "enabled": True, "scope": "project", "installPath": str(plugin)}
    )
    monkeypatch.setattr(platform_check.claude, "plugin_row", plugin_read(row))
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    own_hook = {"command": "echo mine"}
    guard_hook = {"command": "/home/me/.local/bin/yesmerge", "args": ["hook", "guard"]}
    groups = [{"matcher": "Bash", "hooks": [own_hook, guard_hook]}]
    (project / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": groups}}), "utf-8")
    monkeypatch.setattr(platform_check, "user_settings_file", lambda: tmp_path / "missing.json")
    monkeypatch.setattr(platform_check, "sample_case", lambda sample, entries, _project: (sample.name, entries))  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType, reportUnknownMemberType]

    monkeypatch.setattr(platform_check, "current_platform", lambda: platform)

    runs = platform_check.hooks(project, 1.0)

    plugin_entry, guard_entry = (
        HookEntry("Stop", "", plugin_hook, plugin),
        HookEntry("PreToolUse", "Bash", guard_hook, None),
    )
    names = [sample.name for sample in platform_check.samples(project)]
    expected = [(name, [plugin_entry, guard_entry]) for name in names]
    if platform == "wsl":
        expected += [(f"{name} without the plugin", [guard_entry]) for name in names]
    assert runs == expected


@pytest.mark.parametrize(
    "row",
    [
        None,
        PluginRow.model_validate(
            {"id": "yesmerge@yesmerge", "enabled": False, "scope": "project", "installPath": "/c"}
        ),
    ],
)
def test_a_plugin_that_a_session_of_the_project_does_not_load_gives_no_hook(
    row: PluginRow | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(platform_check.claude, "plugin_row", plugin_read(row))

    assert platform_check.plugin_entries(tmp_path, 1.0) == []


def test_the_samples_carry_the_fields_of_a_hook_input_of_the_project(tmp_path: Path) -> None:
    samples = {sample.name: sample for sample in platform_check.samples(tmp_path)}

    assert samples["guard allows ls"].fields == {
        "session_id": "platform-check",
        "cwd": str(tmp_path),
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
    }
    assert samples["time stamp"].fields["index"] == 0
    has_powershell = "guard refuses a PowerShell call" in samples
    assert has_powershell == (sys.platform == "win32")


@pytest.mark.parametrize(
    ("matcher", "tool_name", "reached"),
    [
        ("", "Bash", True),
        ("*", "Bash", True),
        ("Bash|PowerShell", "PowerShell", True),
        ("Edit|Write", "Bash", False),
        ("Notebook.*", "NotebookEdit", True),
        ("Bash", "BashOutput", False),
    ],
)
def test_a_matcher_reaches_the_tools_that_it_names(matcher: str, tool_name: str, reached: bool) -> None:
    sample = Sample("call", "PreToolUse", tool_name, {}, "allow")

    assert platform_check.reaches(HookEntry("PreToolUse", matcher, {}, None), sample) is reached


def test_a_hook_of_another_event_reaches_no_sample() -> None:
    sample = Sample("stop", "Stop", None, {}, "allow")

    assert not platform_check.reaches(HookEntry("SessionEnd", "", {}, None), sample)


@pytest.mark.parametrize(
    ("expect", "statuses", "output", "passed"),
    [
        ("block", [0, 2], None, True),
        ("block", [0, 0], None, False),
        ("allow", [0, 0], None, True),
        ("allow", [0, 1], None, False),
        ("allow", [0], "stamped", True),
        ("allow", [0], "missing", False),
    ],
)
def test_a_sample_passes_when_the_hooks_answer_as_claude_code_reads_them(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    expect: str, statuses: list[int], output: str | None, passed: bool, hook_program: Path, tmp_path: Path
) -> None:
    sample = Sample(
        "call", "MessageDisplay", None, {"delta": "stamped"}, "block" if expect == "block" else "allow", output
    )
    entries = [exec_hook("MessageDisplay", hook_program, status) for status in statuses]

    case = platform_check.sample_case(sample, entries, tmp_path)

    assert case == Case("hook call", passed, "; ".join(f"exit {status}" for status in statuses))


def test_a_sample_that_no_hook_reaches_fails(tmp_path: Path) -> None:
    sample = Sample("stop", "Stop", None, {}, "allow")

    assert platform_check.sample_case(sample, [], tmp_path) == Case(
        "hook stop", False, "no hook entry of yesmerge runs at Stop"
    )


def test_a_hook_in_the_shell_form_runs_with_the_plugin_root_and_without_the_entry_point(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")
    monkeypatch.setattr(platform_check, "hook_shell", lambda: [sys.executable, "-c"])
    program = "import os; print(os.environ['CLAUDE_PLUGIN_ROOT'], 'CLAUDE_CODE_ENTRYPOINT' in os.environ, end='')"
    entry = HookEntry("Stop", "", {"command": program, "timeout": 5}, tmp_path / "plugin")

    run = platform_check.run_hook(entry, b"{}", tmp_path)

    assert run == HookRun(0, f"{tmp_path / 'plugin'} False", "")


def test_a_hook_that_cannot_start_has_no_exit_status(tmp_path: Path) -> None:
    entry = HookEntry("Stop", "", {"command": str(tmp_path / "missing"), "args": []}, None)

    run = platform_check.run_hook(entry, b"{}", tmp_path)

    assert run.status is None
    assert platform_check.run_text(run).startswith("no exit: ")


def test_the_hook_shell_is_the_program_of_the_project_shell_with_its_command_option() -> None:
    assert platform_check.hook_shell() == [platform_check.project_shell()[0], "-c"]


def test_an_unknown_phase_fails_loud() -> None:
    with pytest.raises(YesMergeError, match="no phase check"):
        platform_check.phase_cases(Namespace(phase="check"))


@pytest.mark.parametrize(
    ("heartbeat", "written_after", "passed"),
    [
        (None, None, False),
        (NOW - STALE_AFTER, None, False),
        (NOW - timedelta(minutes=5), None, True),
        (NOW - timedelta(minutes=5), NOW - timedelta(minutes=4), False),
        (NOW - timedelta(minutes=5), NOW - timedelta(minutes=6), True),
    ],
)
def test_the_heartbeat_passes_when_it_is_fresh_and_newer_than_the_restart(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    heartbeat: datetime | None, written_after: datetime | None, passed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watchdog, "stale_after", lambda: STALE_AFTER)

    assert platform_check.heartbeat_case(heartbeat, NOW, written_after).passed is passed


class _Answer(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 -- the name that `BaseHTTPRequestHandler` calls
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *arguments: object) -> None:  # noqa: A002 -- the parameter name of the base class
        """Write no line to standard error."""


@pytest.fixture
def dashboard_port(monkeypatch: pytest.MonkeyPatch) -> Generator[int]:
    server = HTTPServer((dashboard.HOST, 0), _Answer)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(dashboard, "DEFAULT_PORT", server.server_address[1])
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def test_the_dashboard_case_passes_when_the_dashboard_answers(dashboard_port: int) -> None:
    url = f"http://{dashboard.HOST}:{dashboard_port}/"

    assert platform_check.dashboard_case() == Case("dashboard", True, f"{url} answered 200")


def test_the_dashboard_case_fails_when_no_dashboard_listens(
    dashboard_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dashboard, "DEFAULT_PORT", 1)

    assert not platform_check.dashboard_case().passed


def test_the_jobs_phase_reports_each_job_that_does_not_run_and_reads_the_heartbeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = service.scheduler()
    running = LoadedJob(running=True, last_exit_status=None)
    monkeypatch.setattr(jobs, "loaded_jobs", loaded({"dashboard": running, "runner": running}))
    monkeypatch.setattr(watchdog, "read_heartbeat", lambda: None)
    monkeypatch.setattr(watchdog, "stale_after", lambda: STALE_AFTER)
    monkeypatch.setattr(platform_check, "dashboard_case", lambda: Case("dashboard", True, ""))

    cases = platform_check.jobs(1.0, None)

    assert [case.name for case in cases] == ["scheduled jobs", "runner heartbeat", "dashboard"]
    assert cases[0] == Case("scheduled jobs", False, f"{jobs.NAME} has not loaded the job {jobs.label('backup')}")


def test_the_restart_time_off_windows_is_the_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_check, "current_platform", lambda: "linux")
    monkeypatch.setattr(platform_check.psutil, "boot_time", lambda: NOW.timestamp())

    assert platform_check.restart_time() == NOW


class _Session:
    def __init__(self, name: str, started: float) -> None:
        self.name = name
        self.started = started


def test_the_restart_time_on_windows_is_the_later_sign_in_of_this_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_check, "current_platform", lambda: "windows")
    monkeypatch.setattr(platform_check.psutil, "boot_time", lambda: NOW.timestamp())
    monkeypatch.setattr(platform_check.getpass, "getuser", lambda: "Alice")
    sign_in = NOW + timedelta(minutes=3)
    sessions = [_Session("HOST\\alice", sign_in.timestamp()), _Session("bob", (NOW + timedelta(hours=1)).timestamp())]
    monkeypatch.setattr(platform_check.psutil, "users", lambda: sessions)

    assert platform_check.restart_time() == sign_in

    monkeypatch.setattr(platform_check.psutil, "users", lambda: sessions[1:])
    with pytest.raises(YesMergeError, match="the user alice has no signed-in session"):
        platform_check.restart_time()


@pytest.mark.parametrize(
    ("argv", "called"),
    [
        (["before"], ("before", 1.0)),
        (["install", "--project", "p", "--home-repository", "o/n"], ("install", Path("p").resolve(), "o/n", False)),
        (["install", "--project", "p", "--ci"], ("install", Path("p").resolve(), None, True)),
        (["hooks", "--project", "p"], ("hooks", Path("p").resolve(), 1.0)),
        (["jobs"], ("jobs", 1.0, None)),
        (["after-restart"], ("jobs", 1.0, NOW)),
        (["uninstall"], ("uninstall", 1.0)),
    ],
)
def test_main_runs_the_named_phase_and_prints_one_line_per_case(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    argv: list[str], called: tuple[object, ...], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        platform_check, "load_machine_config", lambda: type("Config", (), {"call_timeout_seconds": 1.0})
    )
    monkeypatch.setattr(platform_check, "restart_time", lambda: NOW)
    for phase in ("before", "install", "hooks", "jobs", "uninstall"):
        monkeypatch.setattr(platform_check, phase, recorded_phase(phase, calls))

    assert platform_check.main(argv) == 0
    assert calls == [called]
    assert capsys.readouterr().out == f"pass {called[0]}: ok\n"


def test_main_exits_1_on_a_failed_case_and_on_an_error_of_the_phase(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failed_read() -> datetime:
        raise YesMergeError("no signed-in session")

    monkeypatch.setattr(platform_check, "restart_time", failed_read)

    assert platform_check.main(["after-restart"]) == 1
    assert capsys.readouterr().out == "fail phase: no signed-in session\n"


def test_a_database_phase_of_an_editable_install_runs_again_under_the_installed_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs: list[Sequence[str]] = []

    def installed_run(command: Sequence[str], check: bool) -> CompletedProcess[bytes]:
        runs.append(command)
        return CompletedProcess(command, 3)

    monkeypatch.setattr(platform_check, "editable_without_database", lambda: True)
    monkeypatch.setattr(platform_check.subprocess, "run", installed_run)

    assert platform_check.main(["after-restart"]) == 3
    assert runs == [
        [str(platform_check.installed_python()), str(Path(platform_check.__file__).resolve()), "after-restart"]
    ]


def test_a_database_phase_fails_when_the_installed_tool_cannot_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(platform_check, "editable_without_database", lambda: True)
    monkeypatch.setattr(platform_check, "installed_python", lambda: tmp_path / "missing")

    assert platform_check.main(["jobs"]) == 1
    assert capsys.readouterr().out.startswith("fail phase: the installed tool runs the phase: ")


@pytest.mark.parametrize(
    ("database", "editable"),
    [(None, True), ("own.db", False)],
)
def test_an_editable_install_may_open_only_a_database_of_its_own(
    database: str | None, editable: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(platform_check, "database_path", fake_database_path(database))

    assert platform_check.editable_without_database() is editable


def fake_database_path(database: str | None) -> Callable[[], Path]:
    """`database_path` of an editable install, which refuses the real database."""

    def database_path() -> Path:
        if database is None:
            raise YesMergeError("this yesmerge runs from an editable install")
        return Path(database)

    return database_path


@pytest.mark.parametrize(("platform", "program"), [("windows", "Scripts/python.exe"), ("linux", "bin/python")])
def test_the_installed_python_is_in_the_environment_of_the_tool(
    platform: str, program: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(platform_check, "current_platform", lambda: platform)

    assert platform_check.installed_python().as_posix().endswith(f"yesmerge/{program}")


def test_a_hook_runs_without_the_virtual_environment_of_uv_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    programs = Path(sys.prefix) / ("Scripts" if sys.platform == "win32" else "bin")
    monkeypatch.setenv("PATH", os.pathsep.join([str(programs), str(tmp_path)]))
    monkeypatch.setenv("VIRTUAL_ENV", sys.prefix)

    environment = platform_check.hook_environment(tmp_path, None)

    assert environment["PATH"] == str(tmp_path)
    assert "VIRTUAL_ENV" not in environment
    assert environment["CLAUDE_PROJECT_DIR"] == str(tmp_path)
    assert platform_check.PLUGIN_ROOT_VARIABLE not in environment
