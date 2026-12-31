import json
import re
import shlex
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Generator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import APP_TOKEN, GH_VERSION_CALL, LATEST_VERSION, FakePlugin, RegisteredCheckout, git, path_without
from pydantic import SecretStr
from test_service import write_definition_files

from yesmerge.cli import doctor, guard_install, main, service, standards
from yesmerge.cli.doctor import (
    ARCHIVE_RULE,
    MISSING_ARCHIVE_RULE_LINE,
    NO_COVERAGE_PROBE_LINE,
    REVIEWER_PROGRAMS,
    coverage_probe_lines,
    platform_problem,
    windows_drive_problem,
)
from yesmerge.cli.github_app import AppReach
from yesmerge.cli.readiness_trial import LEFT_OUT_LINE, CoverageProbe, TrialResult, TrialRun
from yesmerge.cli.setup_steps import JOBS_LEFT_OUT_LINE
from yesmerge.models import YesMergeError
from yesmerge.models.github import HumanAccount
from yesmerge.names import PLUGIN_ID
from yesmerge.origins import agent_clis, github, systemd
from yesmerge.origins.github_app import AppKey
from yesmerge.platform import REQUIRED_PROGRAMS, Platform, current_platform
from yesmerge.store import connection as database_connection
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project

#: The error of `project_shell` on Windows without Git for Windows.
NO_GIT_BASH = "the project steps run in Git Bash; install Git for Windows"

#: What gh prints on its standard error when it holds no sign-in.
SIGNED_OUT = "You are not logged into any GitHub hosts. To log in, run: gh auth login"


@pytest.fixture(autouse=True)
def doctor_signed_in(gh_signed_in: list[Sequence[str]]) -> None:
    """Every doctor of this module finds gh signed in."""


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_reports_the_database_and_exits_zero(temporary_state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor"]) == 0
    line = f"database {temporary_state}, schema version {LATEST_VERSION}, newest migration of this YesMerge {LATEST_VERSION}"
    output = capsys.readouterr().out
    assert line in output
    assert output.splitlines()[0] == f"platform: {current_platform()}"


def test_doctor_reports_every_problem_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing" / "yesmerge.db"
    monkeypatch.setenv("YESMERGE_DB", str(missing))
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert f"database: no database at {missing}" in output
    assert not missing.parent.exists()
    assert output.count("missing from the PATH") == len(REQUIRED_PROGRAMS) + len(REVIEWER_PROGRAMS)
    assert "jq" not in output


@pytest.mark.usefixtures("programs_found")
def test_doctor_passes_a_fresh_install_without_a_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "state" / "yesmerge.db"
    monkeypatch.delenv("YESMERGE_DB", raising=False)
    monkeypatch.setattr(database_connection, "DEFAULT_DATABASE_PATH", missing)
    monkeypatch.setattr(doctor, "DEFAULT_DATABASE_PATH", missing)
    assert main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert f"database: none yet at {missing}; `yesmerge project add` creates it" in output
    assert not missing.parent.exists()


@pytest.mark.usefixtures("programs_found")
def test_doctor_prints_the_setup_steps_of_a_new_machine_with_the_next_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "state" / "yesmerge.db"
    monkeypatch.delenv("YESMERGE_DB", raising=False)
    monkeypatch.setattr(database_connection, "DEFAULT_DATABASE_PATH", missing)
    monkeypatch.setattr(doctor, "DEFAULT_DATABASE_PATH", missing)
    assert main(["doctor"]) == 0
    lines = capsys.readouterr().out.splitlines()
    worker_file = tmp_path / "worker.env"
    assert lines[lines.index("setup steps of the machine, in order:") :] == [
        "setup steps of the machine, in order:",
        f"1. done: the machine config {tmp_path / 'config.toml'}; Claude: correct the file as the line "
        "`machine config:` above says",
        "2. done: the programs git, gh, claude and uv on the PATH; Claude: install git, gh, claude and uv as the "
        "section Install of docs/manual.md says",
        f"3. done: gh 2.94.0 or newer; Claude: install a newer gh as {github.GH_INSTALL_PAGE} says",
        "4. done: the sign-in of gh to GitHub; the human: run `gh auth login`",
        "5. missing: the standards, the skills and the hook below the home folder; the tool: run "
        "`yesmerge standards install`",
        f"6. missing: the Claude token in {worker_file}; the human: run `yesmerge config worker-token` in a "
        "terminal of your own",
        "7. missing: a registered project; Claude: run `yesmerge doctor --project <the project folder>`, and take "
        "its setup steps",
        "8. missing: the scheduled jobs of the runner, the dashboard and the backup; the tool: run "
        "`yesmerge service install <the project folder>` in a terminal of the desktop session",
        "next step: 5, the tool: run `yesmerge standards install`",
    ]


@pytest.mark.usefixtures("programs_found", "registered_checkout")
def test_doctor_names_no_next_step_once_every_setup_step_of_the_machine_is_done(
    tmp_path: Path, user_settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["standards", "install"]) == 0
    # The guard reads the user settings file of the fixture, beside the home folder of the install.
    guard_install.write_entry(user_settings)
    (tmp_path / "worker.env").write_text("CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-x\n")
    write_definition_files([job.name for job in service.JOBS])
    capsys.readouterr()
    main(["doctor"])
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1] == "next step: none; every setup step of the machine is done"
    assert (
        f"7. done: a registered project; Claude: run `yesmerge doctor --project {shlex.quote(str(tmp_path / 'widget'))}`, "
        "and take its setup steps" in lines
    )


@pytest.mark.usefixtures("programs_found")
@pytest.mark.parametrize(
    "case",
    [(False, True, True), (False, False, False), (True, True, False)],
    ids=["clone", "first machine before the commit", "first machine after the commit"],
)
def test_doctor_leaves_out_the_jobs_step_while_every_registered_project_is_a_clone(
    registered_checkout: RegisteredCheckout, capsys: pytest.CaptureFixture[str], case: tuple[bool, bool, bool]
) -> None:
    """A clone's commit of HEAD holds yesmerge.toml that this machine's `yesmerge init` did not write, and
    another machine runs the project's runner. `case` is whether `yesmerge init` writes yesmerge.toml,
    whether a commit adds it, and whether the doctor counts the project as a clone."""
    by_init, committed, clone = case
    folder = registered_checkout.folder
    if by_init:
        assert main(["init", str(folder)]) == 0
    else:
        (folder / "yesmerge.toml").write_text("")
    if committed:
        git(folder, "add", "yesmerge.toml")
        git(folder, "commit", "--quiet", "--message", "Set up YesMerge")
    capsys.readouterr()
    main(["doctor"])
    lines = capsys.readouterr().out.splitlines()
    steps = lines[lines.index("setup steps of the machine, in order:") + 1 : -1]
    assert any("scheduled jobs" in step for step in steps) != clone
    assert (JOBS_LEFT_OUT_LINE in lines) == clone


@pytest.mark.usefixtures("programs_found")
def test_doctor_keeps_the_jobs_step_and_warns_beside_a_registered_folder_that_git_cannot_read(
    registered_checkout: RegisteredCheckout, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One clone and one registered project whose folder the human moved: not every project is a clone."""
    folder = registered_checkout.folder
    (folder / "yesmerge.toml").write_text("")
    git(folder, "add", "yesmerge.toml")
    git(folder, "commit", "--quiet", "--message", "Set up YesMerge")
    add_project(registered_checkout.connection, "acme/gone", tmp_path / "gone")
    main(["doctor"])
    lines = capsys.readouterr().out.splitlines()
    warning = f"warning: the read of yesmerge.toml in the commit of HEAD of {tmp_path / 'gone'} failed: "
    assert [line for line in lines if line.startswith("warning: the read of yesmerge.toml")] == [
        line for line in lines if line.startswith(warning)
    ]
    assert any(line.startswith(warning) for line in lines)
    assert any("scheduled jobs" in step for step in lines[lines.index("setup steps of the machine, in order:") :])
    assert JOBS_LEFT_OUT_LINE not in lines


@pytest.mark.parametrize(
    ("platform", "database", "refused"),
    [
        ("wsl", "/mnt/c/Users/me/yesmerge.db", True),
        ("wsl", "/home/me/.local/state/yesmerge/yesmerge.db", False),
        ("linux", "/mnt/data/yesmerge.db", False),
    ],
    ids=["wsl on a drive of Windows", "wsl in the Linux home folder", "linux under /mnt"],
)
def test_the_database_on_a_drive_of_windows_fails_only_under_wsl(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    monkeypatch: pytest.MonkeyPatch, platform: Platform, database: str, refused: bool
) -> None:
    monkeypatch.setattr(doctor, "current_platform", lambda: platform)
    assert (windows_drive_problem(Path(database)) is not None) == refused


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_fails_under_wsl_on_a_database_on_a_drive_of_windows(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(doctor, "current_platform", lambda: "wsl")
    database = Path("/mnt/c/yesmerge.db")
    monkeypatch.setattr(doctor, "chosen_database_path", lambda: database)
    assert main(["doctor"]) == 1
    assert f"database: {database} lies on a drive of Windows" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("platform", "systemd_runs", "git_bash_found", "problem"),
    [
        ("wsl", False, True, doctor.NO_SYSTEMD_LINE),
        ("wsl", True, False, None),
        ("windows", False, False, f"project shell: {NO_GIT_BASH}"),
        ("windows", False, True, None),
        ("macos", False, False, None),
    ],
    ids=["wsl without systemd", "wsl with systemd", "windows without git bash", "windows with git bash", "macos"],
)
def test_the_platform_problem_names_what_the_platform_lacks(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    monkeypatch: pytest.MonkeyPatch, platform: Platform, systemd_runs: bool, git_bash_found: bool, problem: str | None
) -> None:
    def project_shell() -> list[str]:
        if not git_bash_found:
            raise YesMergeError(NO_GIT_BASH)
        return ["bash.exe", "-lc"]

    monkeypatch.setattr(doctor, "current_platform", lambda: platform)
    monkeypatch.setattr(systemd, "runs", lambda: systemd_runs)
    monkeypatch.setattr(doctor, "project_shell", project_shell)
    assert platform_problem() == problem


@pytest.fixture
def on_windows(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """The process runs on native Windows, for the doctor and for `project_shell`."""
    monkeypatch.setattr(sys, "platform", "win32")
    current_platform.cache_clear()
    yield
    current_platform.cache_clear()


@pytest.mark.usefixtures("connection", "on_windows")
def test_doctor_on_windows_without_git_for_windows_names_it_and_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def found(program: str) -> str:
        return f"/usr/bin/{program}"

    monkeypatch.setattr(doctor, "program_on_path", found)
    monkeypatch.setattr("yesmerge.platform.program_on_path", found)
    assert main(["doctor"]) == 1
    assert f"project shell: {NO_GIT_BASH}" in capsys.readouterr().out


@pytest.mark.usefixtures("connection", "on_windows")
def test_doctor_on_windows_with_git_for_windows_exits_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bash = tmp_path / "Git" / "bin" / "bash.exe"
    bash.parent.mkdir(parents=True)
    bash.touch()

    def found(program: str) -> str:
        return str(tmp_path / "Git" / "cmd" / f"{program}.exe")

    monkeypatch.setattr(doctor, "program_on_path", found)
    monkeypatch.setattr("yesmerge.platform.program_on_path", found)
    assert main(["doctor"]) == 0
    assert "Git for Windows" not in capsys.readouterr().out


def test_the_tests_of_the_doctor_on_windows_pass_in_a_process_of_their_own() -> None:
    """In the process of the whole suite, an earlier test can load a module that these tests need."""
    tests = [
        test_doctor_on_windows_without_git_for_windows_names_it_and_exits_one,
        test_doctor_on_windows_with_git_for_windows_exits_zero,
    ]
    command = [sys.executable, "-m", "pytest", "-q", *(f"{__file__}::{test.__name__}" for test in tests)]
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.usefixtures("connection")
def test_doctor_names_each_missing_reviewer_cli_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Round 1 goes without the reviewers of Codex and Gemini, so their missing CLIs fail nothing."""

    def found_but_reviewers(program: str) -> str | None:
        return None if program in REVIEWER_PROGRAMS else f"/usr/bin/{program}"

    monkeypatch.setattr(doctor, "program_on_path", found_but_reviewers)
    assert main(["doctor"]) == 0
    output = capsys.readouterr().out.splitlines()
    assert "codex: missing from the PATH, so round 1 runs no reviewer of the vendor codex" in output
    assert "agy: missing from the PATH, so round 1 runs no reviewer of the vendor gemini" in output


@pytest.mark.usefixtures("programs_found")
def test_doctor_warns_about_each_model_of_the_stored_usage_that_has_no_price(
    connection: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    usage = '{"claude-opus-5-5": {"input": 1}, "claude-new": {"input": 2}}'
    connection.execute("UPDATE work_items SET closed_at = started_at, outcome = 'completed', usage = ?", (usage,))
    assert main(["doctor"]) == 0
    warnings = [line for line in capsys.readouterr().out.splitlines() if line.startswith("warning: the stored usage")]
    assert warnings == [
        "warning: the stored usage names claude-new, which has no price in yesmerge.domain.model_prices.MODEL_PRICES"
    ]


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_reports_a_refused_machine_config_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "config.toml").write_text("history_days = 0\n", encoding="utf-8")
    assert main(["doctor"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith("machine config: ") for line in lines)
    assert lines[-1] == "next step: 1, Claude: correct the file as the line `machine config:` above says"


def test_doctor_with_a_registered_project_and_a_refused_machine_config_prints_every_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The refused config keeps the old Claude Code parts, so the doctor checks them and goes on."""
    with open_database() as connection:
        add_project(connection, "acme/widget", tmp_path / "widget")
    (tmp_path / "config.toml").write_text("history_days = 0\n", encoding="utf-8")
    assert main(["doctor"]) == 1
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith("guard entry:")]


def installed_file_warnings(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("warning: the installed file")]


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_warns_about_each_installed_file_that_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["doctor"]) == 0
    installed = tmp_path / "home" / ".local" / "share" / "yesmerge"
    install = "`yesmerge standards install` writes it"
    assert {path.name for path in standards.skill_files(tmp_path / "home")} >= {"SKILL.md", "RUBRIC.md"}
    assert installed_file_warnings(capsys.readouterr().out) == [
        f"warning: the installed file {installed / 'coding-standards.md'} is missing; {install}",
        f"warning: the installed file {installed / 'cycle-standards.md'} is missing; {install}",
        f"warning: the installed file {installed / 'writing-standards.md'} is missing; {install}",
        *(
            f"warning: the installed file {path} is missing; {install}"
            for path in standards.skill_files(tmp_path / "home")
        ),
        f"warning: the installed file {installed / 'hooks' / 'message_display_hook.sh'} is missing; {install}",
        *(
            f"warning: the installed file {tmp_path / 'home' / '.claude/output-styles' / style} is missing; {install}"
            for style in (
                "plain-writing.md",
                "yesmerge-standards.md",
                "yesmerge-reader.md",
            )
        ),
    ]


@pytest.mark.usefixtures("programs_found", "connection")
@pytest.mark.parametrize("entry_written", [False, True], ids=["no guard entry", "guard entry"])
def test_the_standards_step_needs_the_guard_entry_while_the_install_keeps_the_old_parts(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    user_settings: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], entry_written: bool
) -> None:
    monkeypatch.setattr(standards, "old_parts_reasons", lambda: ["the platform keeps the old parts"])
    assert main(["standards", "install"]) == 0
    if entry_written:
        guard_install.write_entry(user_settings)
    capsys.readouterr()
    main(["doctor"])
    state = "done" if entry_written else "missing"
    assert f"5. {state}: the standards, the skills and the hook below the home folder; the tool: run " in (
        capsys.readouterr().out
    )


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_checks_no_old_part_once_every_registered_project_loads_the_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(standards, "old_parts_reasons", list)
    assert main(["doctor"]) == 0
    printed = capsys.readouterr().out
    assert not [line for line in printed.splitlines() if line.startswith("guard entry:")]
    assert {path.name for path in map(Path, re.findall(r"installed file (\S+) is missing", printed))} == {
        "coding-standards.md",
        "cycle-standards.md",
        "writing-standards.md",
        *(path.name for path in standards.skill_files(tmp_path / "home")),
    }
    settings_path = tmp_path / "home" / ".claude" / "settings.json"
    assert settings_warnings(printed) == [
        f"warning: {settings_path} lacks the {event} entry of YesMerge; `yesmerge standards install` adds it"
        for event in ("SessionStart", "Stop", "SessionEnd")
    ]


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_prints_no_warning_about_an_installed_file_after_the_install(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["standards", "install"]) == 0
    capsys.readouterr()
    assert main(["doctor"]) == 0
    assert installed_file_warnings(capsys.readouterr().out) == []


_LACKS_THE_ENTRY = "lacks the MessageDisplay entry of YesMerge; `yesmerge standards install` adds it"
_LACKS_THE_SESSION_START_ENTRY = "lacks the SessionStart entry of YesMerge; `yesmerge standards install` adds it"
_LACKS_THE_STOP_ENTRY = "lacks the Stop entry of YesMerge; `yesmerge standards install` adds it"
_LACKS_THE_SESSION_END_ENTRY = "lacks the SessionEnd entry of YesMerge; `yesmerge standards install` adds it"


def settings_warnings(output: str) -> list[str]:
    """The warnings about the user settings file, without the one of `archive_rule_lines`."""
    return [
        line
        for line in output.splitlines()
        if "settings.json" in line and line.startswith("warning: ") and line not in archive_rule_lines(output)
    ]


def archive_rule_lines(output: str) -> list[str]:
    """The warnings about the auto mode rule for the archive of a finished session."""
    return [line for line in output.splitlines() if "autoMode.allow" in line or "auto mode rules" in line]


@pytest.mark.usefixtures("programs_found", "connection")
@pytest.mark.parametrize(
    ("settings", "warned"),
    [
        (None, True),
        ({"model": "opus"}, True),
        ({"autoMode": {"environment": ["$defaults"]}}, True),
        ({"autoMode": {"allow": ["$defaults", "Another rule"]}}, True),
        ({"autoMode": {"allow": ["$defaults", ARCHIVE_RULE]}}, False),
    ],
)
def test_doctor_warns_while_auto_mode_lacks_the_rule_for_the_archive_of_a_session(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    user_settings: Path, settings: dict[str, object] | None, warned: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    if settings is not None:
        user_settings.parent.mkdir(parents=True, exist_ok=True)
        user_settings.write_text(json.dumps(settings), encoding="utf-8")
    assert main(["doctor"]) == 0
    line = MISSING_ARCHIVE_RULE_LINE.format(settings=user_settings, rule=json.dumps(ARCHIVE_RULE))
    assert archive_rule_lines(capsys.readouterr().out) == ([line] if warned else [])


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_names_auto_mode_rules_that_it_cannot_read(
    user_settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_settings.parent.mkdir(parents=True, exist_ok=True)
    user_settings.write_text(json.dumps({"autoMode": {"allow": ARCHIVE_RULE}}), encoding="utf-8")
    assert main(["doctor"]) == 0
    (line,) = archive_rule_lines(capsys.readouterr().out)
    assert line.startswith(
        f"warning: the check of the auto mode rules failed: {user_settings} is not a settings file: "
    )


def test_the_manual_gives_the_auto_mode_rule_that_the_doctor_checks() -> None:
    manual = (Path(__file__).parents[1] / "docs" / "manual.md").read_text(encoding="utf-8")
    assert json.dumps(ARCHIVE_RULE) in manual


@pytest.mark.usefixtures("programs_found", "connection")
@pytest.mark.parametrize(
    ("settings_bytes", "warning"),
    [
        (None, _LACKS_THE_ENTRY),
        (b'{"hooks": {"Stop": []}}', _LACKS_THE_ENTRY),
        (
            b'{"hooks": {"MessageDisplay": [{"hooks": [{"type": "command", "command": "echo message_display_hook.sh"}]}]}}',
            _LACKS_THE_ENTRY,
        ),
        (
            json.dumps(
                {"hooks": {"MessageDisplay": [{"hooks": [{"command": standards.MESSAGE_DISPLAY_COMMAND}]}]}}
            ).encode(),
            _LACKS_THE_ENTRY,
        ),
        (b'{"hooks": ', "is not a settings file"),
        (b'{"model": "\xff"}', "is not a settings file"),
    ],
)
def test_doctor_warns_about_a_user_settings_file_that_lacks_the_entry(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    tmp_path: Path,
    settings_bytes: bytes | None,
    warning: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The doctor warns about the MessageDisplay, the SessionStart, the Stop and the SessionEnd entry, or once
    # about a file that it cannot read.
    settings_path = tmp_path / "home" / ".claude" / "settings.json"
    if settings_bytes is not None:
        settings_path.parent.mkdir(parents=True)
        settings_path.write_bytes(settings_bytes)
    assert main(["doctor"]) == 0
    lines = settings_warnings(capsys.readouterr().out)
    assert warning in lines[0]
    assert all(line.startswith(f"warning: {settings_path}") for line in lines)
    entries = [_LACKS_THE_SESSION_START_ENTRY, _LACKS_THE_STOP_ENTRY, _LACKS_THE_SESSION_END_ENTRY]
    others = entries if warning == _LACKS_THE_ENTRY else []
    assert [line.removeprefix(f"warning: {settings_path} ") for line in lines[1:]] == others


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_prints_no_settings_warning_after_the_install(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["standards", "install"]) == 0
    capsys.readouterr()
    assert main(["doctor"]) == 0
    assert settings_warnings(capsys.readouterr().out) == []


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_warns_about_an_installed_file_that_differs_from_the_package(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["standards", "install"]) == 0
    changed = tmp_path / "home" / ".local" / "share" / "yesmerge" / "cycle-standards.md"
    changed.write_text("changed by hand\n", encoding="utf-8")
    capsys.readouterr()
    assert main(["doctor"]) == 0
    assert installed_file_warnings(capsys.readouterr().out) == [
        f"warning: the installed file {changed} differs from the file of this release; "
        "`yesmerge standards install` replaces it"
    ]


@pytest.mark.usefixtures("programs_found")
def test_doctor_reports_a_file_that_is_no_database_and_exits_one(
    temporary_state: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    temporary_state.parent.mkdir(parents=True, exist_ok=True)
    temporary_state.write_bytes(b"not a database" * 512)
    assert main(["doctor"]) == 1
    assert "database: file is not a database" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("in_the_cache", "error", "line"),
    [
        (True, None, f"plugin {PLUGIN_ID}: in the plugin cache"),
        (False, None, f"plugin {PLUGIN_ID}: not in the plugin cache; `yesmerge project add` installs it"),
        (
            True,
            "`claude plugin list --json` exited 1: boom",
            f"plugin {PLUGIN_ID}: `claude plugin list --json` exited 1: boom",
        ),
    ],
    ids=["in-the-cache", "not-in-the-cache", "read-fails"],
)
@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_prints_whether_the_plugin_is_in_the_plugin_cache(  # noqa: PLR0913 -- the fixtures and the case
    fake_plugin: FakePlugin, capsys: pytest.CaptureFixture[str], in_the_cache: bool, error: str | None, line: str
) -> None:
    if not in_the_cache:
        fake_plugin.row = None
    fake_plugin.error = error
    assert main(["doctor"]) == 0
    assert line in capsys.readouterr().out.splitlines()


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_checks_the_gh_version_and_sign_in(
    gh_signed_in: list[Sequence[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["doctor"]) == 0
    assert gh_signed_in == [GH_VERSION_CALL, ["gh", "auth", "status", "--hostname", "github.com", "--active"]]
    output = capsys.readouterr().out.splitlines()
    assert "gh version: 2.96.0" in output
    assert "gh sign-in: signed in" in output


@pytest.mark.parametrize(
    ("version_output", "line"),
    [
        (
            "gh version 2.45.0 (2024-03-04)\nhttps://github.com/cli/cli/releases/tag/v2.45.0",
            "gh version: 2.45.0, older than 2.94.0, the oldest that YesMerge works with; "
            "install a newer gh as https://github.com/cli/cli#installation says",
        ),
        ("gh version DEV", "gh version: `gh --version` printed no version: 'gh version DEV'"),
    ],
    ids=["older-than-the-oldest", "no-version"],
)
@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_fails_on_an_old_gh_without_its_sign_in_check(  # noqa: PLR0913 -- the fixtures and the case
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], version_output: str, line: str
) -> None:
    calls: list[Sequence[str]] = []

    def old_gh(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        calls.append(command)
        return version_output

    monkeypatch.setattr(github, "run", old_gh)
    assert main(["doctor"]) == 1
    assert calls == [GH_VERSION_CALL]
    output = capsys.readouterr().out.splitlines()
    assert line in output
    assert not [printed for printed in output if printed.startswith("gh sign-in")]


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_reports_a_gh_without_a_sign_in_and_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def signed_out(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        if list(command) == GH_VERSION_CALL:
            return "gh version 2.94.0 (2026-06-10)"
        raise YesMergeError(f"`gh auth status` exited 1: {SIGNED_OUT}")

    monkeypatch.setattr(github, "run", signed_out)
    assert main(["doctor"]) == 1
    line = f"gh sign-in: `gh auth status` exited 1: {SIGNED_OUT}"
    assert line in capsys.readouterr().out.splitlines()


@pytest.mark.usefixtures("connection")
def test_doctor_runs_no_sign_in_check_without_gh(
    gh_signed_in: list[Sequence[str]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def found_but_gh(program: str) -> str | None:
        return None if program == "gh" else f"/usr/bin/{program}"

    monkeypatch.setattr(doctor, "program_on_path", found_but_gh)
    assert main(["doctor"]) == 1
    assert gh_signed_in == []
    output = capsys.readouterr().out.splitlines()
    assert "gh: missing from the PATH" in output
    assert not [line for line in output if line.startswith(("gh sign-in", "gh version"))]


@pytest.mark.usefixtures("programs_found", "connection")
@pytest.mark.parametrize(
    ("content", "exit_status", "line"),
    [
        (None, 1, "worker environment file: {path} cannot be read: "),
        ("OTHER=1\n", 0, "warning: the worker environment file {path} holds no CLAUDE_CODE_OAUTH_TOKEN; "),
        (
            "CLAUDE_CODE_OAUTH_TOKEN=\n",
            0,
            "warning: the worker environment file {path} holds no CLAUDE_CODE_OAUTH_TOKEN; ",
        ),
        (
            "CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-x\n",
            0,
            "worker environment file: {path}, with CLAUDE_CODE_OAUTH_TOKEN",
        ),
        (
            "CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-x\r\n".encode("utf-16"),
            0,
            "worker environment file: {path}, with CLAUDE_CODE_OAUTH_TOKEN",
        ),
        (
            "# é\nCLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-x\n".encode("cp1252"),
            1,
            "worker environment file: {path} cannot be read: {path} is neither UTF-8 nor UTF-16 ",
        ),
    ],
)
def test_doctor_checks_the_claude_token_of_the_worker_environment_file(  # noqa: PLR0913 -- pytest passes each fixture and each parametrized value as a parameter of its own
    tmp_path: Path, content: str | bytes | None, exit_status: int, line: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only a file that cannot be read fails, because each project's `[runner] environment_file` can
    hold the token."""
    path = tmp_path / "worker.env"
    (tmp_path / "config.toml").write_text(f"[usage]\nworker_environment_file = '{path}'\n", encoding="utf-8")
    if content is None:
        path.unlink()
    else:
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
    assert main(["doctor"]) == exit_status
    output = capsys.readouterr().out
    assert line.format(path=path) in output
    assert "sk-ant-oat01-x" not in output


@pytest.mark.usefixtures("programs_found", "connection")
@pytest.mark.parametrize(
    ("reach", "exit_status", "line"),
    [
        (["acme/widget", "acme/other"], 0, "GitHub App of acme/widget: acme-yesmerge[bot]"),
        (
            ["acme/other"],
            1,
            "GitHub App of acme/widget: acme-yesmerge[bot], which does not reach acme/widget; choose the repository "
            "on the page of the App's installation",
        ),
        (
            YesMergeError("GitHub refused POST /app/installations/7/access_tokens with 422: no workflows"),
            1,
            "GitHub App of acme/widget: acme-yesmerge[bot], which got no token: GitHub refused POST "
            "/app/installations/7/access_tokens with 422: no workflows",
        ),
        (
            None,
            0,
            "warning: this machine has no GitHub App of acme, so the agents write to acme/widget under your gh "
            "sign-in; register one, as the section A GitHub App for the agents of docs/manual.md says",
        ),
    ],
    ids=["reached", "not-reached", "refused", "no-app"],
)
def test_doctor_checks_the_github_app_of_each_registered_project(  # noqa: PLR0913 -- pytest passes each fixture and each parametrized value as a parameter of its own
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    register_app: Callable[[str], Path],
    reach: list[str] | YesMergeError | None,
    exit_status: int,
    line: str,
) -> None:
    """The check of `yesmerge github-app add` runs against a fake of GitHub in its own tests, so this
    test fakes its answer. Without `human_github_login`, a missing App fails nothing."""
    if reach is not None:
        register_app("Acme")

    def checked_reach(credentials: AppKey, installation_id: int, timeout: float) -> AppReach:
        assert (credentials.key.name, installation_id) == ("1.pem", 7)
        if isinstance(reach, YesMergeError):
            raise reach
        return AppReach(token=SecretStr(APP_TOKEN), repositories=reach or [])

    monkeypatch.setattr(doctor, "checked_reach", checked_reach)
    assert main(["doctor"]) == exit_status
    output = capsys.readouterr().out
    assert line in output.splitlines()
    assert APP_TOKEN not in output


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_asks_for_the_removal_of_a_gh_token_of_the_worker_environment_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The token no longer reaches any process, so its line warns and fails nothing."""
    path = tmp_path / "worker.env"
    path.write_text("CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-x\nGH_TOKEN=ghp_agents\n", encoding="utf-8")
    assert main(["doctor"]) == 0
    output = capsys.readouterr().out
    line = (
        f"warning: the line GH_TOKEN= of the worker environment file {path} has no effect any more, because the "
        "agents write to GitHub as a GitHub App; remove the line"
    )
    assert line in output.splitlines()
    assert "ghp_agents" not in output


@pytest.mark.parametrize(
    ("human", "without_app", "failed", "line"),
    [
        (
            None,
            ["acme/widget"],
            False,
            "warning: the machine config names no human_github_login, so no GitHub comment counts as your words; "
            'add the line human_github_login = "<your GitHub login>" at the top of the file',
        ),
        (HumanAccount(login="acme"), [], False, "human_github_login: acme, whose comments alone count as your words"),
        (
            HumanAccount(login="acme", since=datetime(2026, 12, 19, 10, 0, tzinfo=UTC)),
            [],
            False,
            "human_github_login: acme, whose comments since 2026-12-19 10:00:00 UTC alone count as your words",
        ),
        (
            HumanAccount(login="acme", since=datetime(2026, 12, 19, 10, 0, tzinfo=UTC)),
            ["acme/widget", "other/tool"],
            True,
            "human_github_login: acme since 2026-12-19 10:00:00 UTC, but the agents write to acme/widget, other/tool "
            "under your gh sign-in, so every "
            "agent's comment there would count as your words. Register a GitHub App of each owner, or remove "
            "human_github_login.",
        ),
    ],
    ids=["no-login", "own-login", "own-login-since-a-time", "own-login-with-projects-without-an-app"],
)
def test_the_doctor_fails_a_human_login_only_beside_a_project_without_an_app(  # noqa: PLR0913 -- pytest passes each fixture and each parametrized value as a parameter of its own
    human: HumanAccount | None, without_app: list[str], failed: bool, line: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert doctor.human_login_failed(human, without_app) is failed
    assert capsys.readouterr().out == f"{line}\n"


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_exits_1_when_the_human_login_is_set_and_a_project_has_no_app(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "config.toml").write_text('human_github_login = "acme"\n', encoding="utf-8")
    assert main(["doctor"]) == 1
    assert (
        "human_github_login: acme, but the agents write to acme/widget under your gh sign-in" in capsys.readouterr().out
    )


def link_warnings(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("warning: the skill link")]


@pytest.mark.usefixtures("programs_found", "connection")
def test_doctor_warns_about_each_missing_link_of_a_cli_on_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A link of a CLI that the PATH does not find gets no warning, because the install skips it."""
    monkeypatch.setattr(agent_clis, "on_the_path", path_without("agy"))
    assert main(["standards", "install"]) == 0
    home = tmp_path / "home"
    removed = home / ".codex" / "skills" / "escape-line"
    removed.unlink()
    capsys.readouterr()
    assert main(["doctor"]) == 0
    target = home / ".local" / "share" / "yesmerge" / "skills" / "escape-line"
    assert link_warnings(capsys.readouterr().out) == [
        f"warning: the skill link {removed} does not point at {target}; `yesmerge standards install` links it"
    ]


#: The tried commands of a trial with a coverage command, and of a trial without one.
WITH_COVERAGE = ["check tests: make test", "check coverage: diff-cover coverage.xml"]
WITHOUT_COVERAGE = ["check tests: make test"]
#: The probe file of the trials of `test_the_doctor_warns_on_the_coverage_probe_of_a_passed_trial`.
PROBE_FILE = "src/yesmerge_coverage_probe.py"
#: The primary checkout of those trials, and the text by which a warning names it on this platform.
PROBE_CHECKOUT = Path("/project")
QUOTED_PROBE_CHECKOUT = shlex.quote(str(PROBE_CHECKOUT))


def trial_result(commands: list[str], passed: bool, probe: CoverageProbe | None) -> TrialResult:
    """A stored trial result of `commands`, with one run of each command of `commands`, the run of the
    check `tests` passed or failed, and the coverage probe `probe`."""
    runs = [
        TrialRun(
            round=1,
            kind="setup step" if command.startswith("setup step ") else "check",
            name=command.removeprefix("setup step ").removeprefix("check ").partition(":")[0],
            passed=passed or not command.startswith("check tests:"),
            seconds=1.0,
        )
        for command in commands
    ]
    return TrialResult(
        at=datetime(2026, 12, 23, tzinfo=UTC),
        head="0" * 40,
        commands=commands,
        worktree_seconds=1.0,
        setup_seconds=0.0,
        worktree_bytes=0,
        runs=runs,
        coverage_probe=probe,
    )


@pytest.mark.parametrize(
    ("trial", "warning"),
    [
        (None, None),
        (trial_result(WITH_COVERAGE, False, None), None),
        (trial_result(WITH_COVERAGE, True, None), NO_COVERAGE_PROBE_LINE.format(checkout=QUOTED_PROBE_CHECKOUT)),
        (trial_result(WITHOUT_COVERAGE, True, None), None),
        (trial_result(["setup step coverage: make cov", *WITHOUT_COVERAGE], True, None), None),
        (trial_result(WITH_COVERAGE, True, CoverageProbe(file=PROBE_FILE, outcome="listed")), None),
        (
            trial_result(WITH_COVERAGE, True, CoverageProbe(file=PROBE_FILE, outcome="left out")),
            LEFT_OUT_LINE.format(file=PROBE_FILE, checkout=QUOTED_PROBE_CHECKOUT),
        ),
        (
            trial_result(WITH_COVERAGE, True, CoverageProbe(file=None, outcome="not run", detail="no source file")),
            None,
        ),
    ],
    ids=[
        "no trial",
        "failed trial",
        "trial before the probe",
        "trial before the probe, without coverage",
        "trial before the probe, with a setup step named coverage",
        "listed",
        "left out",
        "not run",
    ],
)
def test_the_doctor_warns_on_the_coverage_probe_of_a_passed_trial(
    trial: TrialResult | None, warning: str | None
) -> None:
    assert coverage_probe_lines(trial, PROBE_CHECKOUT) == ([] if warning is None else [warning])
