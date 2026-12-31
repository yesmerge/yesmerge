"""`yesmerge hook guard`, fed the `PreToolUse` hook input of
`hook_samples`, which carries the fields of Claude Code 2.1.282's recorded Stop input and the
fields of a tool call, in a registered project with the full sample `[guard]` table of `guard_rules.toml`."""

import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import NamedTuple, NoReturn

import pytest
from conftest import OWN_PROJECT_CONFIG, FakeClaude, MakeRepository, RegisteredCheckout, exited_pid, git
from programs import SLEEPER, write_program
from runner_error_lines import runner_errors

from yesmerge import entry
from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE
from yesmerge.cli import main
from yesmerge.domain import guard as guard_rules
from yesmerge.domain.guard import GUARD_MATCHER
from yesmerge.domain.guard.entry import guard_entry_command
from yesmerge.domain.guard.verdicts import Verdict
from yesmerge.domain.leases import CALLER_SESSION_VARIABLE, SESSION_END, SESSION_GONE
from yesmerge.hooks import guard_lease
from yesmerge.hooks.guard import (
    CONFIRM_RULE,
    GUARD_ERROR_RULE,
    GUARD_LOG,
    GUARD_RUN_POLL_SECONDS,
    GUARD_RUN_WAIT_SECONDS,
    HUMAN_ROUTE,
    MASK,
    PRODUCTION_STEPS,
    ToolCall,
    masked,
    repository_is_private,
)
from yesmerge.hooks.guard_lease import HeldBranch, moved_leases, opened_lease
from yesmerge.models import ProcessRow, YesMergeError
from yesmerge.models.guard import GuardLogLine, GuardMode
from yesmerge.models.work import AcquiredBy, Claim, Intake
from yesmerge.origins import git as origin_git
from yesmerge.origins import processes, task_scheduler
from yesmerge.store.connection import DATABASE_PATH_VARIABLE, DEFAULT_DATABASE_PATH
from yesmerge.store.guard_confirmations import CODE_ALPHABET, CODE_LENGTH
from yesmerge.store.logs import HOME_MARK, home_shortened
from yesmerge.store.migrate import latest_version
from yesmerge.store.rows import utc_text
from yesmerge.store.work import claim, end_lease, find_open_work_item, open_lease_of_branch

SAMPLE = json.loads((Path(__file__).parent / "hook_samples" / "pre_tool_use.json").read_text())
SESSION = SAMPLE["session_id"]
OTHER_SESSION = "session-2"
GUARD_RULES = (Path(__file__).parent / "guard_rules.toml").read_text()
INTAKE = Intake(tier="auto", criterion="criterion 1: a task of an approved design and plan")
DROP_COMMAND = "dropdb db"
PATIENT_TIMEOUT_SECONDS = 30.0

#: Run the guard on the sample with the given fields replaced: the exit status, the standard error,
#: and the standard output.
RunGuard = Callable[..., tuple[int, str, str]]
LogLines = Callable[[str], list[dict[str, object]]]


class Widget:
    """A registered project: its primary checkout on `main` and its worktree of `feature`."""

    def __init__(self, primary: Path, worktree: Path) -> None:
        self.primary = primary
        self.worktree = worktree


def feature_worktree(tmp_path: Path) -> Path:
    """The folder of the worktree of `feature`, under the project's worktrees root."""
    return tmp_path / "worktrees" / "feature"


@pytest.fixture
def repository_folder(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """The primary checkout on `main`, without `origin`, with a worktree of `feature`."""
    primary = make_repository(tmp_path / "widget", None)
    worktree = feature_worktree(tmp_path)
    (primary / "yesmerge.toml").write_text(
        f"[project]\ndefault_branch = \"main\"\nworktrees_root = '{worktree.parent}'\n\n{GUARD_RULES}"
    )
    git(primary, "worktree", "add", "--quiet", "-b", "feature", str(worktree))
    return primary


@pytest.fixture
def widget(registered_checkout: RegisteredCheckout, tmp_path: Path) -> Widget:
    return Widget(registered_checkout.folder, feature_worktree(tmp_path).resolve())


@pytest.fixture(autouse=True)
def patient_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test lets the guard's git calls and locks take the time of a loaded machine, so a slow
    git call does not turn the verdict a test expects into a printed `guard-error`."""
    monkeypatch.setattr("yesmerge.hooks.guard.TIMEOUT_SECONDS", PATIENT_TIMEOUT_SECONDS)


@pytest.fixture
def run_guard(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> RunGuard:
    def run(*options: str, stdin: str | None = None, **fields: object) -> tuple[int, str, str]:
        text = stdin if stdin is not None else json.dumps(SAMPLE | fields, default=str)
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(text.encode()), encoding="ascii"))
        status = main(["hook", "guard", *options])
        out, err = capsys.readouterr()
        return status, err, out

    return run


@pytest.fixture
def log_lines(temporary_state: Path) -> LogLines:
    """Every line of the named log."""

    def lines(name: str) -> list[dict[str, object]]:
        return [
            json.loads(line)
            for path in sorted((temporary_state.parent / "logs").glob(f"{name}-2*.jsonl"))
            for line in path.read_text().splitlines()
        ]

    return lines


def bash(command: str, folder: Path) -> dict[str, object]:
    return {"cwd": str(folder), "tool_name": "Bash", "tool_input": {"command": command}}


def test_a_folder_of_no_registered_project_is_allowed_at_once(  # noqa: PLR0913
    widget: Widget, tmp_path: Path, run_guard: RunGuard, log_lines: LogLines
) -> None:
    assert run_guard(**bash("git push origin main", tmp_path)) == (0, "", "")
    assert log_lines("guard") == []


class Refusal(NamedTuple):
    mode: GuardMode
    command: str
    status: int
    printed: str


@pytest.mark.parametrize(
    "case",
    [
        Refusal("advisory", "gh pr merge 7", 0, ""),
        Refusal("blocking", "gh pr merge 7", 2, "WARNING (merge-route): "),
        Refusal("advisory", "docker volume rm db", 2, "REFUSED (docker-destructive): "),
        Refusal("blocking", "docker volume rm db", 2, "REFUSED (docker-destructive): "),
    ],
    ids=["advisory-warning", "blocking-warning", "advisory-refusal", "blocking-refusal"],
)
def test_a_verdict_that_names_a_rule_is_printed_logged_and_refused_by_the_mode(  # noqa: PLR0913
    widget: Widget, tmp_path: Path, run_guard: RunGuard, log_lines: LogLines, case: Refusal
) -> None:
    (tmp_path / "config.toml").write_text(f'guard_mode = "{case.mode}"\n')
    status, err, out = run_guard(**bash(case.command, widget.worktree))
    assert (status, err.startswith(case.printed), out) == (case.status, True, "")
    (line,) = log_lines("guard")
    assert (line["level"], line["mode"], line["refused"]) == ("INFO", case.mode, case.status == 2)
    assert {key: line[key] for key in ("session_id", "tool_use_id", "tool", "folder", "excerpt")} == {
        "session_id": SESSION,
        "tool_use_id": SAMPLE["tool_use_id"],
        "tool": "Bash",
        "folder": str(widget.worktree),
        "excerpt": case.command,
    }


@pytest.mark.parametrize("mode", ["advisory", "blocking"])
def test_a_powershell_call_is_refused_in_a_registered_project_and_allowed_outside(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    widget: Widget, tmp_path: Path, run_guard: RunGuard, log_lines: LogLines, mode: GuardMode
) -> None:
    """The guard reads only bash, so no rule would judge the command of the PowerShell tool."""
    (tmp_path / "config.toml").write_text(f'guard_mode = "{mode}"\n')
    powershell = {"tool_name": "PowerShell", "tool_input": {"command": "Remove-Item -Recurse C:\\src"}}
    status, err, _out = run_guard(cwd=str(widget.worktree), **powershell)
    assert (status, err.startswith("REFUSED (powershell): ")) == (2, True)
    assert run_guard(cwd=str(tmp_path), **powershell) == (0, "", "")
    assert [(line["tool"], line["refused"]) for line in log_lines("guard")] == [("PowerShell", True)]


def test_a_plain_allow_is_silent_and_a_named_allow_is_logged(
    widget: Widget, run_guard: RunGuard, log_lines: LogLines
) -> None:
    assert run_guard(**bash("ls -la", widget.worktree)) == (0, "", "")
    assert log_lines("guard") == []
    assert run_guard(**bash("echo 'open", widget.worktree)) == (0, "", "")
    assert [line["rule"] for line in log_lines("guard")] == ["guard-unread"]


@pytest.mark.parametrize(
    ("broken", "error"),
    [
        ("input", "ValidationError: 1 validation error for ToolCall; session_id; Field required"),
        ("yesmerge.toml", "YesMergeError: "),
    ],
    ids=["input-without-session-id", "broken-yesmerge-toml"],
)
def test_any_failure_allows_the_call_logs_the_error_and_tells_the_session_and_standard_error(  # noqa: PLR0913
    widget: Widget, run_guard: RunGuard, log_lines: LogLines, broken: str, error: str
) -> None:
    fields = bash("ls", widget.worktree)
    stdin = None
    if broken == "yesmerge.toml":
        (widget.primary / "yesmerge.toml").write_text("[setup\n")
    else:
        without_session = {key: value for key, value in (SAMPLE | fields).items() if key != "session_id"}
        stdin = json.dumps(without_session, default=str)
    status, err, out = run_guard(stdin=stdin, **fields)
    assert status == 0
    context = {"hookEventName": "PreToolUse", "additionalContext": err.rstrip("\n")}
    assert json.loads(out) == {"hookSpecificOutput": context}
    assert err.startswith(f"GUARD FAILED (guard-error), so the call was allowed: {error}")
    assert err.endswith(". To see the verdict on the same input, run yesmerge hook guard --dry-run.\n")
    assert err.count("\n") == 1
    (line,) = log_lines("guard")
    assert (line["level"], line["rule"], line["decision"], line["refused"]) == ("ERROR", "guard-error", "allow", False)
    assert str(line["reason"]).startswith(error.partition(";")[0])


#: The age of the install marker, or None without one, with the rule and the level of a guard
#: failure under it. A marker that a killed deploy left counts no more.
INSTALL_MARKER_CASES = [
    (None, "guard-error", "ERROR"),
    (5, "guard-error-during-install", "WARNING"),
    (entry.INSTALL_MARKER_SECONDS + 5, "guard-error", "ERROR"),
]


@pytest.mark.parametrize(("marker_age_seconds", "rule", "level"), INSTALL_MARKER_CASES)
def test_a_refused_yesmerge_toml_while_a_release_installs_takes_the_rule_and_level_of_the_install(  # noqa: PLR0913 -- one tuple of the three case values would hide their names in the test
    widget: Widget, run_guard: RunGuard, log_lines: LogLines, marker_age_seconds: int | None, rule: str, level: str
) -> None:
    """The deploy fast-forwards the primary checkout before it installs the release, so the release
    installed before once refused `[health]` without `reports_dir`. The session still learns the
    failure."""
    if marker_age_seconds is not None:
        write_install_marker(marker_age_seconds)
    (widget.primary / "yesmerge.toml").write_text('[tiers]\nauto_max_cognitive_delta = "many"\n')
    status, err, _ = run_guard(**bash("ls", widget.worktree))
    assert (status, err.startswith("GUARD FAILED (guard-error), so the call was allowed: YesMergeError: ")) == (
        0,
        True,
    )
    (line,) = log_lines("guard")
    assert (line["rule"], line["level"]) == (rule, level)


def write_install_marker(age_seconds: int) -> None:
    """Write the install marker of `yesmerge.entry` as a deploy did `age_seconds` ago."""
    marker = entry.install_marker()
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    written = time.time() - age_seconds
    os.utime(marker, (written, written))


@pytest.fixture
def impatient_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard waits a tenth of a second for a write lock that a test holds."""
    monkeypatch.setattr("yesmerge.hooks.guard.TIMEOUT_SECONDS", 0.1)


@pytest.mark.usefixtures("impatient_guard")
def test_a_warned_call_whose_row_the_guard_cannot_write_stays_stopped_and_its_repeat_gets_a_code(  # noqa: PLR0913
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, log_lines: LogLines
) -> None:
    call = bash("gh pr merge 7", widget.worktree)
    database.execute("BEGIN IMMEDIATE")
    status, err, out = run_guard(**call)
    database.execute("ROLLBACK")
    unwritten = "The guard could not write the code (OperationalError: database is locked); repeat the call."
    assert (status, err.startswith("WARNING (merge-route): "), err.endswith(f"\n  {unwritten}\n"), out) == (
        2,
        True,
        True,
        "",
    )
    assert "yesmerge confirm" not in err
    (line,) = log_lines("guard")
    assert (line["level"], line["refused"], str(line["reason"]).startswith(unwritten)) == ("WARNING", True, True)
    status, err, _ = run_guard(**call)
    assert (status, "yesmerge confirm " in err) == (2, True)


class MigrationCase(NamedTuple):
    command: str
    status: int
    #: The pattern of the whole standard error.
    printed: str


@pytest.mark.parametrize(
    "case",
    [
        MigrationCase("docker volume rm db", 2, rf"REFUSED \(docker-destructive\): .*\n  {re.escape(HUMAN_ROUTE)}\n"),
        MigrationCase(
            "gh pr merge 7",
            2,
            r"WARNING \(merge-route\): .*\n  The guard could not write the code .*; repeat the call\.\n",
        ),
        MigrationCase("ls", 0, ""),
    ],
    ids=["refusal", "warning", "allow"],
)
@pytest.mark.usefixtures("impatient_guard")
def test_a_call_keeps_its_verdict_while_another_process_migrates_the_database(  # noqa: PLR0913
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, case: MigrationCase
) -> None:
    latest = latest_version()
    database.execute(f"PRAGMA user_version = {latest - 1}")
    database.execute("BEGIN IMMEDIATE")
    try:
        answer, err, out = run_guard(**bash(case.command, widget.worktree))
    finally:
        database.execute("ROLLBACK")
        database.execute(f"PRAGMA user_version = {latest}")
    assert (answer, re.fullmatch(case.printed, err, re.DOTALL) is not None, out) == (case.status, True, "")


def test_an_open_that_fails_on_another_error_than_a_lock_allows_the_call_under_guard_error(
    widget: Widget, run_guard: RunGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable_file(*_: object) -> NoReturn:
        error = sqlite3.OperationalError("disk I/O error")
        error.sqlite_errorcode = sqlite3.SQLITE_IOERR
        raise error

    monkeypatch.setattr("yesmerge.hooks.guard.open_database", unreadable_file)
    status, err, _ = run_guard(**bash("docker volume rm db", widget.worktree))
    assert (status, err.startswith("GUARD FAILED (guard-error), so the call was allowed: OperationalError")) == (
        0,
        True,
    )


def test_a_stopped_call_whose_row_fails_on_another_error_than_a_lock_is_allowed_under_guard_error(  # noqa: PLR0913
    widget: Widget, run_guard: RunGuard, log_lines: LogLines, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read_only_write(*_: object) -> NoReturn:
        error = sqlite3.OperationalError("attempt to write a readonly database")
        error.sqlite_errorcode = sqlite3.SQLITE_READONLY
        raise error

    monkeypatch.setattr("yesmerge.store.guard_confirmations.warning_row", read_only_write)
    status, err, _ = run_guard(**bash("gh pr merge 7", widget.worktree))
    assert (status, err.startswith("GUARD FAILED (guard-error), so the call was allowed: OperationalError")) == (
        0,
        True,
    )
    (line,) = log_lines("guard")
    assert (line["level"], line["rule"]) == ("ERROR", "guard-error")


def test_a_git_read_past_its_timeout_allows_the_call_and_logs_a_warning(  # noqa: PLR0913
    widget: Widget, run_guard: RunGuard, log_lines: LogLines, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A git that sleeps past the guard's timeout, as git did on a loaded machine.
    slow = tmp_path / "slow-git"
    write_program(slow, "git", SLEEPER)
    monkeypatch.setattr("yesmerge.hooks.guard.TIMEOUT_SECONDS", 0.1)
    monkeypatch.setenv("PATH", f"{slow}{os.pathsep}{os.environ['PATH']}")
    status, err, _ = run_guard(**bash("git push origin main", widget.worktree))
    assert (status, err.startswith("GUARD FAILED (guard-error), so the call was allowed: CommandTimedOutError")) == (
        0,
        True,
    )
    (line,) = log_lines("guard")
    assert (line["level"], line["rule"], line["decision"]) == ("WARNING", "guard-error", "allow")
    assert "did not finish within 0.1 s" in str(line["reason"])


def test_a_failed_read_of_the_default_branch_allows_and_logs_only_a_call_that_needs_it(  # noqa: PLR0913
    widget: Widget, run_guard: RunGuard, log_lines: LogLines, monkeypatch: pytest.MonkeyPatch
) -> None:
    (widget.primary / "yesmerge.toml").write_text(
        f"[project]\nworktrees_root = '{widget.worktree.parent}'\n\n{GUARD_RULES}"
    )

    def failed(folder: Path, timeout: float) -> str:
        raise YesMergeError(f"`git -C {folder} symbolic-ref --short refs/remotes/origin/HEAD` exited 128")

    monkeypatch.setattr(origin_git, "fetched_default_branch", failed)
    assert run_guard(**bash("head -5 README.md", widget.worktree)) == (0, "", "")
    status, err, out = run_guard(**bash("git push origin main", widget.worktree))
    assert (status, "GUARD FAILED" in out, err.startswith("GUARD FAILED")) == (0, True, True)
    (line,) = log_lines("guard")
    assert (line["rule"], line["decision"]) == ("guard-error", "allow")
    assert str(line["reason"]).startswith("YesMergeError: `git -C ")


def test_a_project_without_a_default_branch_whose_clone_only_pushed_still_warns_a_commit_on_it(
    widget: Widget, run_guard: RunGuard, tmp_path: Path
) -> None:
    """The route of the quick start, `gh repo create --source . --push`, leaves the clone without
    `origin/HEAD`, and the template of `yesmerge init` leaves out `default_branch`."""
    (widget.primary / "yesmerge.toml").write_text(
        f"[project]\nworktrees_root = '{widget.worktree.parent}'\n\n{GUARD_RULES}"
    )
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--quiet", "--bare", "--initial-branch", "main", str(origin))
    git(widget.primary, "remote", "add", "origin", str(origin))
    git(widget.primary, "push", "--quiet", "--set-upstream", "origin", "main")
    status, err, _ = run_guard(**bash("git commit -m x", widget.primary))
    assert (status, err.startswith("WARNING (commit-on-master): ")) == (2, True)


def test_a_verdict_does_not_read_the_install_of_the_test_run(
    widget: Widget, run_guard: RunGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `uv run` in the same checkout reinstalls YesMerge while the suite runs, and the record of the
    install is missing for that moment, so a test whose verdict reads the record fails at random."""

    def reinstalling() -> NoReturn:
        raise PackageNotFoundError("yesmerge")

    monkeypatch.setattr("yesmerge.store.connection._installed_record", reinstalling)
    status, err, _ = run_guard(**bash("docker volume rm db", widget.worktree))
    assert (status, err.startswith("REFUSED (docker-destructive): ")) == (2, True)


def no_held_files(_timeout: float) -> bool:
    """No other process holds the tool's files. On Windows another worker of the suite runs the same
    Python, which would count as a holder, so each other test that runs the whole hook on a `uv tool`
    command of the tool and expects no held files needs this fake."""
    return False


def test_only_a_tool_install_reads_where_the_tool_came_from(
    widget: Widget, run_guard: RunGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule `tool-install` is the one reader of the installed tool's repository, so a call that
    installs nothing never reads the install's record."""

    def unreadable() -> NoReturn:
        raise PackageNotFoundError("yesmerge")

    monkeypatch.setattr("yesmerge.hooks.guard.installed_repository", unreadable)
    monkeypatch.setattr("yesmerge.hooks.guard.installed_from_index", unreadable)
    monkeypatch.setattr("yesmerge.hooks.guard.windows_tool_files_held", no_held_files)
    assert run_guard(**bash("head -5 README.md", widget.worktree)) == (0, "", "")
    status, err, out = run_guard(**bash("uv tool install yesmerge", widget.worktree))
    assert (status, "GUARD FAILED" in out, err.startswith("GUARD FAILED")) == (0, True, True)


def test_a_tool_from_an_index_takes_a_release_of_the_index(
    widget: Widget, run_guard: RunGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard hook asks the install's record whether the installed tool came from an index, such
    as PyPI, which records no repository."""
    monkeypatch.setattr("yesmerge.hooks.guard.installed_repository", lambda: "")
    monkeypatch.setattr("yesmerge.hooks.guard.installed_from_index", lambda: True)
    monkeypatch.setattr("yesmerge.hooks.guard.windows_tool_files_held", no_held_files)
    assert run_guard(**bash("uv tool upgrade yesmerge", widget.worktree)) == (0, "", "")
    status, err, _ = run_guard(**bash("uv tool uninstall yesmerge", widget.worktree))
    assert (status, "Usual route: uv tool upgrade yesmerge" in err) == (2, True)


#: The pid of the guard's parent in the fake process table, such as the launcher of the tool's Python,
#: and of another process of the tool, such as a review round. Both differ from the pid of the test.
GUARD_PARENT = os.getpid() + 1
OTHER_TOOL_PROCESS = os.getpid() + 2
NO_HOLDER: set[int] = set()


@pytest.mark.parametrize(
    ("platform", "task_files", "holders", "warned"),
    [
        ("windows", ["runner.xml"], NO_HOLDER, True),
        ("windows", ["runner.launch.json"], {OTHER_TOOL_PROCESS}, True),
        ("windows", ["runner.launch.json"], {GUARD_PARENT}, False),
        ("windows", [], NO_HOLDER, False),
        ("macos", ["runner.xml"], {OTHER_TOOL_PROCESS}, False),
    ],
)
def test_an_upgrade_on_windows_waits_until_no_other_process_holds_the_tool_s_files(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    widget: Widget,
    run_guard: RunGuard,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    task_files: list[str],
    holders: set[int],
    warned: bool,  # noqa: FBT001 -- a parameter of the test
) -> None:
    """On native Windows a job of the Task Scheduler or another process of the tool, such as a review
    round, holds the tool's files, so `uv tool upgrade` would stop halfway. The guard knows the jobs by
    their task XML, which `yesmerge service install` writes and `yesmerge service uninstall` removes,
    and the other processes by the holders of the tool's Python, outside the guard's own parents."""
    monkeypatch.setattr("yesmerge.hooks.guard.current_platform", lambda: platform)
    _fake_tool_processes(monkeypatch, [], lambda: holders)
    task_scheduler.TASKS_FOLDER.mkdir(parents=True)
    for name in task_files:
        (task_scheduler.TASKS_FOLDER / name).write_text("")
    assert _upgrade_warned(run_guard, widget) == warned


#: The command line of the Python of the plugin's guard hook on Windows, which Claude Code starts
#: beside the guard's entry for the same call.
PLUGIN_GUARD_COMMAND = (
    r"C:\Users\me\yesmerge\Scripts\python.exe C:\Users\me\.local\bin\yesmerge.exe hook guard --plugin"
)


class FakeClock:
    """The clock of the guard's wait: `sleep` moves `monotonic` on, and takes no real time."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


#: The polls of the guard's wait until its deadline.
POLLS_TO_THE_DEADLINE = round(GUARD_RUN_WAIT_SECONDS / GUARD_RUN_POLL_SECONDS)


@pytest.mark.parametrize(
    ("command", "reads_while_running", "warned", "polls"),
    [
        (PLUGIN_GUARD_COMMAND, 2, False, 2),
        (PLUGIN_GUARD_COMMAND, None, True, POLLS_TO_THE_DEADLINE),
        (None, 2, False, 2),
        ("pythonw.exe -m yesmerge review round", 2, True, 0),
    ],
)
def test_an_upgrade_on_windows_waits_for_the_other_guard_run_of_the_call(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    widget: Widget,
    run_guard: RunGuard,
    monkeypatch: pytest.MonkeyPatch,
    command: str | None,
    reads_while_running: int | None,
    warned: bool,  # noqa: FBT001 -- a parameter of the test
    polls: int,
) -> None:
    """Claude Code starts the guard's entry and the plugin's guard hook of one call at the same time,
    so each run holds the tool's Python while the other checks the holders. The guard waits for
    another guard run to end, also one that the process table does not name yet, and warns only when
    it still runs after the wait. Another process of the tool, such as a review round, gets the
    warning at once. `reads_while_running` counts the reads of the holders that still find the other
    process, and None keeps it running for good. A `command` of None leaves the process out of the
    process table. `polls` counts the pauses of the wait between two reads."""
    clock = FakeClock()
    monkeypatch.setattr("yesmerge.hooks.guard.current_platform", lambda: "windows")
    monkeypatch.setattr("yesmerge.hooks.guard.time", clock)
    started_at = datetime.now(UTC)
    others = (
        []
        if command is None
        else [ProcessRow(pid=OTHER_TOOL_PROCESS, parent_pid=1, started_at=started_at, command=command)]
    )
    reads: list[int] = []

    def holders() -> set[int]:
        reads.append(OTHER_TOOL_PROCESS)
        still_runs = reads_while_running is None or len(reads) <= reads_while_running
        return {OTHER_TOOL_PROCESS} if still_runs else NO_HOLDER

    _fake_tool_processes(monkeypatch, others, holders)
    expected_seconds = pytest.approx(polls * GUARD_RUN_POLL_SECONDS)
    assert (_upgrade_warned(run_guard, widget), clock.now) == (warned, expected_seconds)


def _fake_tool_processes(
    monkeypatch: pytest.MonkeyPatch, others: list[ProcessRow], holders: Callable[[], set[int]]
) -> None:
    """Fake an install of the tool from an index, a process table of the guard under `GUARD_PARENT`
    and of `others`, and the holders of the tool's `python.exe` that `holders` gives at each read."""
    monkeypatch.setattr("yesmerge.hooks.guard.installed_repository", lambda: "")
    monkeypatch.setattr("yesmerge.hooks.guard.installed_from_index", lambda: True)
    own = ProcessRow(pid=os.getpid(), parent_pid=GUARD_PARENT, started_at=datetime.now(UTC), command="python")

    def process_table(_timeout: float) -> list[ProcessRow]:
        return [own, *others]

    def holders_of(file: Path, _timeout: float) -> set[int]:
        return holders() if file.name == "python.exe" else NO_HOLDER

    monkeypatch.setattr(processes, "process_table", process_table)
    monkeypatch.setattr(processes, "holders", holders_of)


def _upgrade_warned(run_guard: RunGuard, widget: Widget) -> bool:
    """Whether the guard warns on `uv tool upgrade yesmerge` with the route of the held files. A call
    that gets no such warning runs."""
    status, err, _ = run_guard(**bash("uv tool upgrade yesmerge", widget.worktree))
    warned = "Usual route: Run `yesmerge service uninstall` first" in err
    assert status == (2 if warned else 0)
    return warned


class RefusedCall(NamedTuple):
    """A call of one refuse rule, and whether it runs in the primary checkout or in the worktree."""

    in_primary: bool
    tool_name: str
    tool_input: dict[str, object]


#: The calls of the three refuse rules, `production-db-drop`, `docker-destructive` and `guard-state`.
REFUSED_CALLS = {
    "production-db-drop": RefusedCall(True, "Bash", {"command": DROP_COMMAND}),
    "docker-destructive": RefusedCall(False, "Bash", {"command": "docker volume rm db"}),
    "guard-state": RefusedCall(
        False, "Write", {"file_path": str(Path.home() / ".config" / "yesmerge" / "config.toml"), "content": "x"}
    ),
}


@pytest.mark.parametrize("rule", list(REFUSED_CALLS))
def test_a_refusal_names_only_the_human_s_route_writes_no_code_and_refuses_its_repeat(  # noqa: PLR0913
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, rule: str
) -> None:
    case = REFUSED_CALLS[rule]
    folder = widget.primary if case.in_primary else widget.worktree
    placed = {"cwd": str(folder), "tool_name": case.tool_name, "tool_input": case.tool_input}
    for _ in range(2):
        status, err, _ = run_guard(**placed)
        assert (status, err.startswith(f"REFUSED ({rule}): "), err.endswith(f"\n  {HUMAN_ROUTE}\n")) == (2, True, True)
        assert "yesmerge confirm" not in err
    assert confirmation_rows(database) == []


def test_the_worker_environment_file_that_the_machine_config_names_is_refused(
    widget: Widget, tmp_path: Path, run_guard: RunGuard
) -> None:
    moved = tmp_path / "secrets" / "worker.env"
    (tmp_path / "config.toml").write_text(f"[usage]\nworker_environment_file = '{moved}'\n")
    write = {"file_path": str(moved), "content": "x"}
    status, err, _ = run_guard(cwd=str(widget.worktree), tool_name="Write", tool_input=write)
    assert (status, err.startswith("REFUSED (guard-state): ")) == (2, True)


def test_a_write_of_the_notices_file_is_warned_with_a_code(widget: Widget, run_guard: RunGuard) -> None:
    write = {"file_path": str(Path.home() / ".config" / "yesmerge" / "notices.env"), "content": "x"}
    status, err, _ = run_guard(cwd=str(widget.worktree), tool_name="Write", tool_input=write)
    assert (status, err.startswith("WARNING (machine-config-folder): "), "yesmerge confirm" in err) == (2, True, True)


def open_lease(  # noqa: PLR0913
    connection: sqlite3.Connection, session_id: str | None, acquired_by: AcquiredBy, branch: str = "feature"
) -> None:
    request = Claim(
        project_id=1,
        branch=branch,
        session_id=session_id,
        acquired_by=acquired_by,
        at=datetime.now(UTC),
        intake=INTAKE,
    )
    claim(connection, request)


@pytest.fixture
def advisory_mode(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text('guard_mode = "advisory"\n')


@pytest.mark.parametrize(
    "case", [(None, (0, "")), (OTHER_SESSION, (2, "WARNING (lease-held)"))], ids=["unheld", "held"]
)
def test_a_merge_moved_from_the_primary_checkout_into_a_worktree_is_judged_by_the_worktrees_lease(  # noqa: PLR0913
    database: sqlite3.Connection,
    widget: Widget,
    run_guard: RunGuard,
    fake_claude: FakeClaude,
    case: tuple[str | None, tuple[int, str]],
) -> None:
    """`case` is the holder of the worktree's lease, and the exit status and the label it gives the merge."""
    holder, refusal = case
    if holder is not None:
        open_lease(database, holder, "human")
        fake_claude.list_session(holder, "interactive", os.getpid())
    status, err, _ = run_guard(**bash(f"cd {widget.worktree.as_posix()} && git merge origin/main", widget.primary))
    assert (status, err.partition(":")[0]) == refusal


def test_a_commit_moved_from_a_worktree_into_the_primary_checkout_is_a_commit_on_the_default_branch(
    widget: Widget, run_guard: RunGuard
) -> None:
    status, err, _ = run_guard(**bash(f"cd {widget.primary.as_posix()} && git commit -m x", widget.worktree))
    assert (status, err.startswith("WARNING (commit-on-master): ")) == (2, True)


@pytest.mark.parametrize("repository", [True, False], ids=["scratch-repository", "no-repository"])
def test_a_commit_outside_every_checkout_of_a_registered_project_is_allowed(  # noqa: PLR0913
    widget: Widget, tmp_path: Path, run_guard: RunGuard, make_repository: MakeRepository, repository: bool
) -> None:
    scratch = make_repository(tmp_path / "scratch", None) if repository else tmp_path
    assert run_guard(**bash(f"git -C {scratch} commit -m x", widget.worktree)) == (0, "", "")


@pytest.mark.parametrize("target", ["yesmerge.toml", ".claude/settings.json", ".claude/settings.local.json"])
def test_yesmerge_s_own_guard_warns_on_a_write_of_its_config_or_its_hooks_on_the_default_branch(
    widget: Widget, run_guard: RunGuard, target: str
) -> None:
    """YesMerge's own `yesmerge.toml` sets the guard's rules, and `.claude/settings.json` holds the Stop
    hook of every YesMerge session, so a write on `main` changes every session before any review."""
    (widget.primary / "yesmerge.toml").unlink(missing_ok=True)
    (widget.primary / "yesmerge.toml").write_text(OWN_PROJECT_CONFIG.read_text())
    write = {"file_path": str(widget.primary / target), "content": "x"}
    status, err, _ = run_guard(cwd=str(widget.primary), tool_name="Write", tool_input=write)
    assert (status, err.startswith("WARNING (protected-path): ")) == (2, True)


def test_the_guard_reads_a_yesmerge_toml_with_a_key_of_a_newer_release(widget: Widget, run_guard: RunGuard) -> None:
    """The primary checkout pulls a merged key before the deploy installs its release, decision D20."""
    (widget.primary / "yesmerge.toml").unlink(missing_ok=True)
    config = widget.primary / "yesmerge.toml"
    config.write_text(f"{OWN_PROJECT_CONFIG.read_text()}\n[future]\nkey = 1\n")
    write = {"file_path": str(config), "content": "x"}
    status, err, _ = run_guard(cwd=str(widget.primary), tool_name="Write", tool_input=write)
    assert (status, err.startswith("WARNING (protected-path): ")) == (2, True)
    assert [(error.split(" sets ")[1], level) for _, error, level in runner_errors()] == [
        ("future, which this release of YesMerge does not define and ignores", "WARNING")
    ]


@pytest.mark.parametrize("broken", ["no-commit", "invalid-gitfile"])
def test_a_write_into_a_repository_without_a_commit_or_with_an_invalid_gitfile_is_allowed(
    widget: Widget, run_guard: RunGuard, broken: str
) -> None:
    """A stage-D check's scratch repository in the worktrees folder, and a worktree whose `.git` file
    a session is repairing."""
    scratch = widget.worktree.parent / "stage-d"
    scratch.mkdir()
    if broken == "no-commit":
        git(scratch, "init", "--quiet", "--initial-branch", "stage-d")
    else:
        (scratch / ".git").write_text("not a gitfile\n")
    write = {"file_path": str(scratch / "notes.md"), "content": "x"}
    assert run_guard(cwd=str(scratch), tool_name="Write", tool_input=write) == (0, "", "")
    assert run_guard(**bash(f"cd {scratch} && git commit -m x", widget.worktree)) == (0, "", "")


def test_a_write_in_the_worktrees_folder_outside_every_checkout_has_no_branch_to_hold(
    widget: Widget, run_guard: RunGuard
) -> None:
    folder = widget.worktree.parent
    write = {"file_path": str(folder / "removed-worktree" / "notes.md"), "content": "x"}
    assert run_guard(cwd=str(folder), tool_name="Write", tool_input=write) == (0, "", "")


def test_a_write_in_the_calls_own_checkout_reads_the_head_once(
    widget: Widget, run_guard: RunGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Path] = []
    real = origin_git.top_folder_and_branch

    def counted(folder: Path, timeout: float) -> tuple[Path, str | None] | None:
        asked.append(folder)
        return real(folder, timeout)

    monkeypatch.setattr(origin_git, "top_folder_and_branch", counted)
    edit = {"file_path": str(widget.worktree / "app" / "x.py"), "old_string": "a", "new_string": "b"}
    assert run_guard(cwd=str(widget.worktree), tool_name="Edit", tool_input=edit) == (0, "", "")
    assert asked == [widget.worktree]


def test_a_write_into_a_checkout_nested_in_the_calls_checkout_reads_the_nested_branch(  # noqa: PLR0913
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, fake_claude: FakeClaude
) -> None:
    nested = widget.primary / ".claude" / "worktrees" / "nested"
    git(widget.primary, "worktree", "add", "--quiet", "-b", "nested", str(nested), "main")
    open_lease(database, OTHER_SESSION, "human", "nested")
    fake_claude.list_session(OTHER_SESSION, "interactive", os.getpid())
    status, err, _ = run_guard(**bash(f"echo x > {(nested / 'notes.md').as_posix()}", widget.primary))
    assert (status, err.startswith("WARNING (lease-held): nested is held by")) == (2, True)


def test_a_read_needs_no_lease(database: sqlite3.Connection, widget: Widget, run_guard: RunGuard) -> None:
    open_lease(database, OTHER_SESSION, "human")
    assert run_guard(**bash("cat app.py", widget.worktree)) == (0, "", "")


def test_the_dry_run_prints_the_verdict_and_writes_nothing(
    widget: Widget, temporary_state: Path, run_guard: RunGuard
) -> None:
    status, err, out = run_guard("--dry-run", **bash("docker volume rm db", widget.worktree))
    assert (status, err) == (0, "")
    assert json.loads(out) | {"reason": ""} == {
        "session_id": SESSION,
        "tool_use_id": SAMPLE["tool_use_id"],
        "tool": "Bash",
        "folder": str(widget.worktree),
        "rule": "docker-destructive",
        "decision": "refuse",
        "mode": "blocking",
        "refused": True,
        "excerpt": "docker volume rm db",
        "reason": "",
    }
    assert not (temporary_state.parent / "logs").exists()


@pytest.fixture
def installed_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The path of the installed tool, which the guard's entry runs, with no program there yet."""
    program = tmp_path / "bin" / "yesmerge"
    monkeypatch.setattr("yesmerge.domain.guard.entry.TOOL_COMMAND", program)
    return program


def write_guard_entry(settings_path: Path) -> None:
    """Write a user settings file whose one entry runs the installed guard on every call it judges."""
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"matcher": GUARD_MATCHER, "hooks": [{"type": "command", "command": guard_entry_command()}]}
    settings_path.write_text(json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8")


@pytest.mark.parametrize(
    ("holds_entry", "program_exists", "judged"),
    [(True, True, False), (False, True, True), (True, False, True)],
    ids=["the entry and its program", "no entry", "the entry without its program"],
)
def test_the_plugin_s_guard_steps_aside_while_the_user_settings_file_runs_the_installed_guard(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    widget: Widget,
    run_guard: RunGuard,
    log_lines: LogLines,
    user_settings: Path,
    installed_tool: Path,
    holds_entry: bool,
    program_exists: bool,
    judged: bool,
) -> None:
    """A guard that judged one call twice would spend the confirmation of a warning on the first
    judgement and refuse the repeat on the second."""
    if program_exists:
        installed_tool.parent.mkdir()
        installed_tool.touch(mode=0o755)
    if holds_entry:
        write_guard_entry(user_settings)
    status, _, _ = run_guard("--plugin", **bash("docker volume rm db", widget.worktree))
    assert (status, len(log_lines("guard"))) == ((2, 1) if judged else (0, 0))


def test_the_plugin_s_guard_reads_the_user_settings_file_of_the_claude_config_folder(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    widget: Widget, run_guard: RunGuard, tmp_path: Path, installed_tool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed_tool.parent.mkdir()
    installed_tool.touch(mode=0o755)
    write_guard_entry(tmp_path / "config" / "settings.json")
    assert run_guard("--plugin", **bash("docker volume rm db", widget.worktree))[0] == 2
    monkeypatch.setenv(CLAUDE_CONFIG_VARIABLE, str(tmp_path / "config"))
    assert run_guard("--plugin", **bash("docker volume rm db", widget.worktree)) == (0, "", "")


def test_the_program_runs_the_guard_before_any_command_module_loads(
    widget: Widget, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stdin = json.dumps(SAMPLE | bash("ls", widget.worktree))
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin.encode()), encoding="ascii"))
    monkeypatch.setattr("sys.argv", ["yesmerge", "hook", "guard", "--dry-run"])
    assert entry.main() == 0
    assert json.loads(capsys.readouterr().out)["decision"] == "allow"
    monkeypatch.setattr("sys.argv", ["yesmerge", "version"])
    assert entry.main() == 0
    assert capsys.readouterr().out.strip()


@pytest.mark.parametrize("arguments", [["hook", "guard"], ["hook", "guard", "--plugin"]], ids=["entry", "plugin"])
@pytest.mark.parametrize("failure", ["import", "run"])
def test_the_program_logs_a_failure_to_import_or_to_run_the_guard_and_lets_the_call_run(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    log_lines: LogLines,
    failure: str,
    arguments: list[str],
) -> None:
    """The guard's own handler cannot log a failure of its import, or of a step after it judged the
    call, so the program logs the line that the health monitor reads, and lets the
    call run."""
    if failure == "import":
        monkeypatch.setitem(sys.modules, "yesmerge.hooks.guard", None)
        reason = "ModuleNotFoundError: import of yesmerge.hooks.guard halted; None in sys.modules"
    else:

        def failed(run: str) -> int:
            raise OSError("No space left on device")

        monkeypatch.setattr("yesmerge.hooks.guard.guard", failed)
        reason = "OSError: No space left on device"
    monkeypatch.setattr("sys.argv", ["yesmerge", *arguments])
    assert entry.main() == 0
    out, err = capsys.readouterr()
    assert err == f"yesmerge hook guard failed and allowed the call: {reason}\n"
    assert json.loads(out) == {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": err[:-1]}}
    (line,) = log_lines("guard")
    assert list(line) == ["at", "level", *GuardLogLine.model_fields]
    assert line["level"] == "ERROR"
    assert GuardLogLine.model_validate({key: value for key, value in line.items() if key != "at"}) == GuardLogLine(
        rule="guard-error", decision="allow", mode=None, refused=False, reason=reason
    )


@pytest.mark.parametrize(("marker_age_seconds", "rule", "level"), INSTALL_MARKER_CASES)
def test_a_failure_to_import_the_guard_while_a_release_installs_takes_the_rule_and_level_of_the_install(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch, log_lines: LogLines, marker_age_seconds: int | None, rule: str, level: str
) -> None:
    """`uv tool install --force` rewrites the files that the guard imports, so the health monitor only
    counts a failure under the install marker. A marker that a killed deploy left counts no more."""
    if marker_age_seconds is not None:
        write_install_marker(marker_age_seconds)
    monkeypatch.setitem(sys.modules, "yesmerge.hooks.guard", None)
    monkeypatch.setattr("sys.argv", ["yesmerge", "hook", "guard"])
    assert entry.main() == 0
    (line,) = log_lines("guard")
    assert (line["rule"], line["level"]) == (rule, level)


def test_a_failed_write_of_the_guard_error_line_joins_the_failure_that_the_session_sees(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(sys.modules, "yesmerge.hooks.guard", None)
    monkeypatch.delenv("YESMERGE_DB")
    monkeypatch.setattr("sys.argv", ["yesmerge", "hook", "guard"])
    assert entry.main() == 0
    context = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert context.endswith(
        "; the guard log was not written: RuntimeError: yesmerge runs from a checkout, "
        f"so it may not write beside {DEFAULT_DATABASE_PATH}"
    )


def test_the_program_holds_the_constants_of_its_guard_error_line_equal_to_their_originals() -> None:
    assert (entry.GUARD_LOG, entry.GUARD_ERROR_RULE, entry.HOME_MARK) == (GUARD_LOG, GUARD_ERROR_RULE, HOME_MARK)
    assert (DATABASE_PATH_VARIABLE, DEFAULT_DATABASE_PATH) == (
        entry.DATABASE_PATH_VARIABLE,
        entry.DEFAULT_DATABASE_PATH,
    )


def test_a_guard_error_line_holds_a_tilde_in_place_of_the_home_folder(
    monkeypatch: pytest.MonkeyPatch, log_lines: LogLines
) -> None:
    monkeypatch.setattr(Path, "home", lambda: Path("/Users/al"))
    entry.append_guard_error(datetime.now(UTC), "OperationalError: unable to open /Users/al/.local/state/yesmerge.db")
    (line,) = log_lines("guard")
    assert line["reason"] == "OperationalError: unable to open ~/.local/state/yesmerge.db"


@pytest.mark.parametrize(
    "text", ["open /Users/al/x", "cd /USERS/AL.", "/Users/alex, /Users/al-old and /Users/al.old", "no path"]
)
def test_the_program_holds_its_copy_of_the_tilde_rule_equal_to_the_rule_of_the_log_writer(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    monkeypatch.setattr(Path, "home", lambda: Path("/Users/al"))
    assert entry.home_shortened(text) == home_shortened(text)


def test_the_program_of_a_checkout_logs_no_guard_error_beside_the_real_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("YESMERGE_DB")
    with pytest.raises(RuntimeError, match="yesmerge runs from a checkout"):
        entry.append_guard_error(datetime.now(UTC), "ImportError: no module")


MIGRATE_COMMAND = "uv run python -m database.migrate apply --target production"


def test_a_hand_typed_apply_warns_in_the_primary_checkout(widget: Widget, run_guard: RunGuard) -> None:
    status, err, _ = run_guard(**bash(MIGRATE_COMMAND, widget.primary))
    assert status == 2
    assert err.startswith(
        "WARNING (production-migration): The command applies migrations to production outside a delivery."
    )
    assert err.splitlines()[-3:] == [f"  {line}" for line in (CONFIRM_RULE, *PRODUCTION_STEPS)]


def test_a_warning_prints_the_production_steps_when_a_production_rule_warns_after_another_rule(
    widget: Widget, run_guard: RunGuard
) -> None:
    status, err, _ = run_guard(**bash(f"gh pr merge 12 && {MIGRATE_COMMAND}", widget.worktree))
    assert (status, err.startswith("WARNING (merge-route): ")) == (2, True)
    assert err.splitlines()[-3:] == [f"  {line}" for line in (CONFIRM_RULE, *PRODUCTION_STEPS)]


@pytest.mark.parametrize(
    ("command", "kept"),
    [
        ('redact --name "Jane Doe" --apply', f"redact --name {MASK} --apply"),
        ("redact --name='Jane Doe'", f"redact --name={MASK}"),
        ("redact --name Jane;echo done", f"redact --name {MASK};echo done"),
        ('redact --name "Jane \\"J\\" Doe"x --apply', f"redact --name {MASK} --apply"),
        ("redact --name 'Jane Doe", f"redact --name {MASK}"),
        ("redact --name $(printf 'Jane Doe') --apply", f"redact --name {MASK}"),
        ("redact --name $(printf %s $(printf Jane) Doe) --apply", f"redact --name {MASK}"),
        ('redact --name "$(printf "Jane Doe")" --apply', f"redact --name {MASK}"),
        ("redact --name `printf Jane Doe` --apply", f"redact --name {MASK}"),
        ('redact --name "`printf Jane Doe`" --apply', f"redact --name {MASK}"),
        ("redact --name \\\n  'Jane Doe' --apply", f"redact --name \\\n  {MASK} --apply"),
        ('redact --name "Jane \\\nDoe" --apply', f"redact --name {MASK} --apply"),
        ("redact -n Jane --name Doe", f"redact -n {MASK} --name {MASK}"),
        ("redact --names Jane --nickname Jo x--name Jane", "redact --names Jane --nickname Jo x--name Jane"),
        ("redact --name", "redact --name"),
    ],
    ids=[
        *("double-quoted", "equals", "operator", "escaped-quote", "open-quote", "substitution"),
        *("nested-substitution", "quoted-substitution", "backtick", "quoted-backtick", "continued-line"),
        *("continued-value", "two-flags", "other-words", "no-value"),
    ],
)
def test_masked_replaces_the_word_after_each_masked_flag(command: str, kept: str) -> None:
    assert masked(command, ["-n", "--name"]) == kept


def test_masked_keeps_a_command_of_a_project_without_masked_flags() -> None:
    assert masked('redact --name "Jane Doe"', []) == 'redact --name "Jane Doe"'


REDACT = 'SHOP_ENV=production uv run python -m scripts.redact_name --apply --name "Jane Doe"'


def test_a_warned_call_keeps_the_masked_flag_s_value_out_of_its_log_line_and_its_row(  # noqa: PLR0913 -- pytest hands each fixture as its own parameter
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, log_lines: LogLines, confirm_as: ConfirmAs
) -> None:
    code = warned_code(run_guard(**bash(REDACT, widget.worktree)))
    kept = REDACT.replace('"Jane Doe"', MASK)
    assert [line["excerpt"] for line in log_lines("guard")] == [kept]
    assert database.execute("SELECT excerpt FROM guard_confirmations").fetchall() == [(kept,)]
    assert confirm_as(SESSION, code)[0] == 0
    assert run_guard(**bash(REDACT, widget.worktree)) == (0, "", "")


#: The packages the guard hook may import, so that the guard adds a median of at most 100 ms to a
#: tool call: the store, the guard's rules and their models, the git origin that its rules ask, the
#: module of the tool's names and the module of the session's user settings file, which import only
#: the standard library, and the platform module, which imports only the models besides it.
LEAN_PACKAGES = (
    "yesmerge.claude_config",
    "yesmerge.config",
    "yesmerge.domain.approvals",
    "yesmerge.domain.grants",
    "yesmerge.domain.guard",
    "yesmerge.hooks",
    "yesmerge.models",
    "yesmerge.names",
    "yesmerge.origins.child_processes",
    "yesmerge.origins.command",
    "yesmerge.origins.git",
    "yesmerge.platform",
    "yesmerge.project",
    "yesmerge.store",
)


def test_the_guard_hook_imports_only_the_store_the_rules_and_their_models() -> None:
    printed = subprocess.run(
        [sys.executable, "-c", "import sys, yesmerge.entry, yesmerge.hooks.guard; print(*sorted(sys.modules))"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    packages = {"yesmerge.entry", "yesmerge.domain", "yesmerge.origins"}
    loaded = {name for name in printed if name.startswith("yesmerge.")} - packages
    assert {name for name in loaded if not name.startswith(LEAN_PACKAGES)} == set()
    assert "argparse" not in printed


def test_the_program_loads_no_other_yesmerge_module_before_it_runs_a_command() -> None:
    """The program logs a failure to import the guard, so its own import needs no YesMerge module."""
    printed = subprocess.run(
        [sys.executable, "-c", "import sys, yesmerge.entry; print(*sorted(sys.modules))"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert {name for name in printed if name.startswith("yesmerge")} == {"yesmerge", "yesmerge.entry"}


MERGE = "gh pr merge 12"
#: The line of a warning that names the code.
CONFIRM_LINE = re.compile(r'If the call is intended: yesmerge confirm (?P<code>\S+) --reason "')
#: Run `yesmerge confirm` as the given session: the exit status and the printed text.
ConfirmAs = Callable[..., tuple[int, str]]


@pytest.fixture
def confirm_as(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> ConfirmAs:
    def run(session_id: str, code: str, reason: str = "the task merges its own scratch PR") -> tuple[int, str]:
        monkeypatch.setenv(CALLER_SESSION_VARIABLE, session_id)
        status = main(["confirm", code, "--reason", reason])
        out, err = capsys.readouterr()
        return status, out + err

    return run


def warned_code(result: tuple[int, str, str]) -> str:
    """The code of a warned call, which exited 2."""
    status, err, _ = result
    match = CONFIRM_LINE.search(err)
    assert status == 2 and match is not None, err
    return match["code"]


def confirmation_rows(connection: sqlite3.Connection) -> list[tuple[str, str, bool, bool]]:
    """Each row's code, rules, and whether it is confirmed and used, the oldest first."""
    return connection.execute(
        "SELECT code, rules, confirmed_at IS NOT NULL, used_at IS NOT NULL FROM guard_confirmations ORDER BY id"
    ).fetchall()


def age_rows(connection: sqlite3.Connection, minutes: int) -> None:
    """Move every warning and every confirmation `minutes` into the past."""
    connection.execute(
        "UPDATE guard_confirmations SET warned_at = :at, confirmed_at = iif(confirmed_at IS NULL, NULL, :at)",
        {"at": utc_text(datetime.now(UTC) - timedelta(minutes=minutes))},
    )


class TestConfirmation:
    def test_a_warned_call_prints_the_fact_the_route_and_a_code_and_leaves_an_unconfirmed_row(
        self, database: sqlite3.Connection, widget: Widget, run_guard: RunGuard
    ) -> None:
        result = run_guard(**bash(MERGE, widget.worktree))
        code = warned_code(result)
        fact, consequence, route, _, confirm_rule = result[1].splitlines()
        assert fact == (
            "WARNING (merge-route): The call merges the pull request without the gate's checks and without the "
            "delivery steps."
        )
        assert (consequence.strip(), route) == (
            "The default branch then holds a change that no check passed and that no delivery deployed.",
            "  Usual route: uv run python -m scripts.dev_cycle.merge_gate deliver <pr>",
        )
        assert confirm_rule == f"  {CONFIRM_RULE}"
        assert len(code) == CODE_LENGTH and set(code) <= set(CODE_ALPHABET)
        assert confirmation_rows(database) == [(code, "merge-route", False, False)]

    def test_one_confirmation_row_names_every_rule_that_warned_on_the_call(  # noqa: PLR0913
        self,
        database: sqlite3.Connection,
        widget: Widget,
        run_guard: RunGuard,
        confirm_as: ConfirmAs,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def docker_destructive(_command: list[str]) -> Verdict:
            return Verdict(decision="warn", rule="docker-destructive", reason="the call deletes volumes")

        monkeypatch.setattr(guard_rules, "docker_destructive", docker_destructive)
        code = warned_code(run_guard(**bash(MERGE, widget.worktree)))
        assert confirmation_rows(database) == [(code, "merge-route, docker-destructive", False, False)]
        assert confirm_as(SESSION, code)[0] == 0
        assert run_guard(**bash(MERGE, widget.worktree)) == (0, "", "")

    def test_the_same_call_warned_twice_reuses_the_row_and_the_code(
        self, database: sqlite3.Connection, widget: Widget, run_guard: RunGuard
    ) -> None:
        first = warned_code(run_guard(**bash(MERGE, widget.worktree)))
        assert warned_code(run_guard(**bash(MERGE, widget.worktree))) == first
        assert len(confirmation_rows(database)) == 1

    def test_a_warning_older_than_10_minutes_gives_way_to_a_new_row_whose_code_confirms(  # noqa: PLR0913
        self, database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, confirm_as: ConfirmAs
    ) -> None:
        first = warned_code(run_guard(**bash(MERGE, widget.worktree)))
        age_rows(database, 11)
        second = warned_code(run_guard(**bash(MERGE, widget.worktree)))
        assert len(confirmation_rows(database)) == 2
        status, printed = confirm_as(SESSION, second)
        assert (status, printed.startswith(f"confirmed {second}: the same call passes once until ")) == (0, True)
        assert run_guard(**bash(MERGE, widget.worktree)) == (0, "", "")
        assert [row[0] for row in confirmation_rows(database)] == [first, second]

    def test_a_confirmed_call_passes_once_and_its_next_repeat_is_warned_with_a_new_code(  # noqa: PLR0913
        self,
        database: sqlite3.Connection,
        widget: Widget,
        run_guard: RunGuard,
        confirm_as: ConfirmAs,
        log_lines: LogLines,
    ) -> None:
        code = warned_code(run_guard(**bash(MERGE, widget.worktree)))
        assert confirm_as(SESSION, code.lower())[0] == 0
        assert run_guard(**bash(MERGE, widget.worktree)) == (0, "", "")
        assert warned_code(run_guard(**bash(MERGE, widget.worktree))) != code
        assert [row[2:] for row in confirmation_rows(database)] == [(True, True), (False, False)]
        allowed = [line for line in log_lines("guard") if line["decision"] == "allow"]
        assert [(line["rule"], line["reason"]) for line in allowed] == [
            ("merge-route", f"confirmed {code}: the task merges its own scratch PR")
        ]

    def test_a_confirmation_lifts_no_warning_of_the_same_text_in_another_folder(  # noqa: PLR0913
        self, database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, confirm_as: ConfirmAs
    ) -> None:
        code = warned_code(run_guard(**bash(MERGE, widget.worktree)))
        assert confirm_as(SESSION, code)[0] == 0
        assert warned_code(run_guard(**bash(MERGE, widget.primary))) != code

    def test_another_session_cannot_confirm_the_code(  # noqa: PLR0913
        self, database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, confirm_as: ConfirmAs
    ) -> None:
        code = warned_code(run_guard(**bash(MERGE, widget.worktree)))
        assert confirm_as(OTHER_SESSION, code) == (
            1,
            f"yesmerge: the code {code} belongs to the warning of another session\n",
        )
        assert warned_code(run_guard(**bash(MERGE, widget.worktree))) == code

    @pytest.mark.parametrize("case", [("gh pr merge 13", 0), (MERGE, 11)], ids=["another-call", "expired-row"])
    def test_a_confirmation_of_another_call_or_of_an_expired_row_allows_nothing(  # noqa: PLR0913
        self,
        database: sqlite3.Connection,
        widget: Widget,
        run_guard: RunGuard,
        confirm_as: ConfirmAs,
        case: tuple[str, int],
    ) -> None:
        repeat, age_minutes = case
        code = warned_code(run_guard(**bash(MERGE, widget.worktree)))
        assert confirm_as(SESSION, code)[0] == 0
        age_rows(database, age_minutes)
        assert warned_code(run_guard(**bash(repeat, widget.worktree))) != code

    @pytest.mark.parametrize(
        "case",
        [
            ("unknown", "yesmerge: no warning and no refusal carries the code {other}\n"),
            ("expired", "yesmerge: the code {code} expired; repeat the call for a new warning and a new code\n"),
            ("confirmed", "yesmerge: the code {code} is confirmed already\n"),
        ],
        ids=["unknown", "expired", "confirmed"],
    )
    def test_confirm_refuses_an_unknown_an_expired_and_a_confirmed_code(  # noqa: PLR0913
        self,
        database: sqlite3.Connection,
        widget: Widget,
        run_guard: RunGuard,
        confirm_as: ConfirmAs,
        case: tuple[str, str],
    ) -> None:
        refused, printed = case
        code = warned_code(run_guard(**bash(MERGE, widget.worktree)))
        other = next(letter * CODE_LENGTH for letter in CODE_ALPHABET if letter * CODE_LENGTH != code)
        if refused == "expired":
            age_rows(database, 11)
        if refused == "confirmed":
            confirm_as(SESSION, code)
        assert confirm_as(SESSION, other if refused == "unknown" else code) == (
            1,
            printed.format(code=code, other=other),
        )

    def test_confirm_refuses_an_empty_reason(
        self, widget: Widget, confirm_as: ConfirmAs, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as refused:
            confirm_as(SESSION, "ACDE", reason="  ")
        assert (refused.value.code, "a blank text" in capsys.readouterr().err) == (2, True)

    def test_a_refusal_is_refused_and_no_confirmed_warning_of_its_call_lifts_it(
        self, database: sqlite3.Connection, widget: Widget, run_guard: RunGuard
    ) -> None:
        command = f"{MERGE} && docker volume rm db"
        status, err, _ = run_guard(**bash(command, widget.worktree))
        fact, consequence, route, human_route = err.splitlines()
        assert status == 2
        assert (
            fact == "REFUSED (docker-destructive): The command deletes Docker volumes, which hold databases and logs."
        )
        assert (consequence, route) == (
            "  Nothing brings the deleted data back.",
            "  Usual route: Restart the containers.",
        )
        assert human_route == f"  {HUMAN_ROUTE}"
        assert confirmation_rows(database) == []
        fingerprint = ToolCall.model_validate(SAMPLE | bash(command, widget.worktree)).fingerprint()
        now = utc_text(datetime.now(UTC))
        database.execute(
            "INSERT INTO guard_confirmations (code, project_id, session_id, rules, fingerprint, excerpt, warned_at, "
            "reason, confirmed_at) VALUES ('ACDE', 1, ?, 'merge-route', ?, ?, ?, 'a reason', ?)",
            (SESSION, fingerprint, command, now, now),
        )
        assert run_guard(**bash(command, widget.worktree))[0] == 2

    def test_help_lifts_the_warning(self, database: sqlite3.Connection, widget: Widget, run_guard: RunGuard) -> None:
        assert run_guard(**bash("gh pr merge --help", widget.worktree)) == (0, "", "")
        warned_code(run_guard(**bash(MERGE, widget.worktree)))


def test_a_fresh_install_without_a_machine_config_stops_a_warned_call(
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard
) -> None:
    warned_code(run_guard(**bash(MERGE, widget.worktree)))
    assert len(confirmation_rows(database)) == 1


@pytest.mark.usefixtures("advisory_mode")
def test_a_warning_in_advisory_mode_is_logged_runs_and_writes_no_row(  # noqa: PLR0913
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, log_lines: LogLines
) -> None:
    assert run_guard(**bash(MERGE, widget.worktree)) == (0, "", "")
    assert [(line["rule"], line["decision"], line["refused"]) for line in log_lines("guard")] == [
        ("merge-route", "warn", False)
    ]
    assert confirmation_rows(database) == []


def test_a_file_write_is_named_by_its_tool_and_path_and_a_command_also_by_its_folder(widget: Widget) -> None:
    def fingerprint(call: dict[str, object]) -> str:
        return ToolCall.model_validate(SAMPLE | call).fingerprint()

    write: dict[str, object] = {"tool_name": "Write", "tool_input": {"file_path": "/x/CLAUDE.md", "content": "a"}}
    assert fingerprint(write | {"cwd": "/a"}) == fingerprint(
        write | {"cwd": "/b", "tool_input": {"file_path": "/x/CLAUDE.md", "content": "b"}}
    )
    assert fingerprint(bash(MERGE, Path("/a"))) != fingerprint(bash(MERGE, Path("/b")))


#: The guard's answer to an allowed call that carries a note, as the session reads it.
def note_of(out: str) -> str:
    output = json.loads(out)["hookSpecificOutput"]
    assert output["hookEventName"] == "PreToolUse"
    return output["additionalContext"]


def open_leases_by_branch(connection: sqlite3.Connection) -> list[tuple[str, str, str | None]]:
    """Each lease's branch, session and end reason, the oldest first."""
    return connection.execute(
        "SELECT work_items.branch, leases.session_id, leases.end_reason FROM leases "
        "JOIN work_items ON work_items.id = leases.work_item_id ORDER BY leases.id"
    ).fetchall()


WRITE_INTO_FEATURE = "touch new.py"


@pytest.mark.usefixtures("own_process_table")
class TestLeaseAtRest:
    @pytest.mark.parametrize(
        "case",
        [
            ((os.getpid, True), "the holder was at rest"),
            ((exited_pid, False), "the holder was gone"),
            (None, "the holder was gone"),
        ],
        ids=["at-rest", "exited", "not-listed"],
    )
    def test_a_write_into_a_branch_whose_holder_is_at_rest_or_gone_runs_and_moves_the_lease(  # noqa: PLR0913
        self,
        database: sqlite3.Connection,
        widget: Widget,
        run_guard: RunGuard,
        fake_claude: FakeClaude,
        case: tuple[tuple[Callable[[], int], bool] | None, str],
    ) -> None:
        """`case` is the listed holder's process and whether its turn ended, or None for a holder that
        the session list does not show, and the clause of the note and the end reason."""
        listed, holder_was = case
        open_lease(database, OTHER_SESSION, "human")
        if listed is not None:
            pid, turn_ended = listed
            fake_claude.list_session(OTHER_SESSION, "interactive", pid())
            if turn_ended:
                fake_claude.end_the_turn(OTHER_SESSION)
        exit_status, err, out = run_guard(**bash(WRITE_INTO_FEATURE, widget.worktree))
        note = f"The lease of feature moved to this session from session {OTHER_SESSION}, and {holder_was}."
        assert (exit_status, err, note_of(out)) == (0, "", note)
        assert open_leases_by_branch(database) == [
            ("feature", OTHER_SESSION, f"takeover by {SESSION}: {holder_was}"),
            ("feature", SESSION, None),
        ]

    def test_a_writer_that_holds_another_branch_runs_and_moves_no_lease(  # noqa: PLR0913
        self, database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, fake_claude: FakeClaude
    ) -> None:
        open_lease(database, OTHER_SESSION, "human")
        open_lease(database, SESSION, "human", "other")
        fake_claude.list_session(OTHER_SESSION, "interactive", os.getpid())
        fake_claude.end_the_turn(OTHER_SESSION)
        exit_status, err, out = run_guard(**bash(WRITE_INTO_FEATURE, widget.worktree))
        assert (exit_status, err) == (0, "")
        assert note_of(out) == (
            f"session {OTHER_SESSION} holds the lease of feature, and the holder was at rest. This session holds "
            "the lease of other, so the lease of feature did not move."
        )
        assert open_leases_by_branch(database) == [("feature", OTHER_SESSION, None), ("other", SESSION, None)]

    def test_a_holder_in_a_turn_is_warned_on_and_a_confirmed_repeat_moves_the_lease(  # noqa: PLR0913
        self,
        database: sqlite3.Connection,
        widget: Widget,
        run_guard: RunGuard,
        fake_claude: FakeClaude,
        confirm_as: ConfirmAs,
    ) -> None:
        open_lease(database, OTHER_SESSION, "human")
        fake_claude.list_session(OTHER_SESSION, "interactive", os.getpid())
        result = run_guard(**bash(WRITE_INTO_FEATURE, widget.worktree))
        code = warned_code(result)
        assert result[1].splitlines()[:3] == [
            f"WARNING (lease-held): feature is held by session {OTHER_SESSION}, which is in the middle of a turn "
            "or runs a job",
            "  Two sessions that write one worktree overwrite each other's files.",
            "  Usual route: Wait until that turn ends, or work in another branch.",
        ]
        assert open_leases_by_branch(database) == [("feature", OTHER_SESSION, None)]
        assert confirm_as(SESSION, code, "the holder left the branch to this session")[0] == 0
        exit_status, err, out = run_guard(**bash(WRITE_INTO_FEATURE, widget.worktree))
        assert (exit_status, err) == (0, "")
        assert "and the holder was in a turn" in note_of(out)
        assert open_leases_by_branch(database)[-1] == ("feature", SESSION, None)

    def test_a_session_list_that_cannot_be_read_warns(  # noqa: PLR0913
        self, database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, fake_claude: FakeClaude
    ) -> None:
        open_lease(database, OTHER_SESSION, "human")
        fake_claude.list_fails = True
        status, err, _ = run_guard(**bash(WRITE_INTO_FEATURE, widget.worktree))
        assert status == 2
        assert err.startswith(
            f"WARNING (lease-held): feature is held by session {OTHER_SESSION}, which may be in the middle of a "
            "turn, because the session list could not be read"
        )

    def test_the_dry_run_moves_no_lease(  # noqa: PLR0913
        self, database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, fake_claude: FakeClaude
    ) -> None:
        open_lease(database, OTHER_SESSION, "human")
        fake_claude.list_session(OTHER_SESSION, "interactive", os.getpid())
        fake_claude.end_the_turn(OTHER_SESSION)
        assert run_guard("--dry-run", **bash(WRITE_INTO_FEATURE, widget.worktree))[0] == 0
        assert open_leases_by_branch(database) == [("feature", OTHER_SESSION, None)]


@pytest.mark.usefixtures("own_process_table")
def test_a_lease_move_is_logged_as_an_allow_of_the_lease_rule(  # noqa: PLR0913
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, fake_claude: FakeClaude, log_lines: LogLines
) -> None:
    open_lease(database, OTHER_SESSION, "human")
    out = run_guard(**bash(WRITE_INTO_FEATURE, widget.worktree))[2]
    assert [(line["rule"], line["decision"], line["reason"]) for line in log_lines("guard")] == [
        ("lease-held", "allow", note_of(out))
    ]


def test_a_write_into_two_held_branches_moves_the_lease_of_the_first_written_branch(  # noqa: PLR0913
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, fake_claude: FakeClaude
) -> None:
    nested = widget.primary / ".claude" / "worktrees" / "nested"
    git(widget.primary, "worktree", "add", "--quiet", "-b", "nested", str(nested), "main")
    open_lease(database, OTHER_SESSION, "human", "nested")
    open_lease(database, "session-3", "human")
    out = run_guard(
        **bash(f"touch {(nested / 'a.md').as_posix()} {(widget.worktree / 'b.md').as_posix()}", widget.primary)
    )[2]
    assert note_of(out).startswith(f"The lease of nested moved to this session from session {OTHER_SESSION}")
    assert open_leases_by_branch(database)[-1] == ("nested", SESSION, None)


@pytest.mark.usefixtures("advisory_mode", "own_process_table")
def test_in_advisory_mode_a_write_runs_and_a_holder_in_a_turn_keeps_its_lease(  # noqa: PLR0913
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, fake_claude: FakeClaude
) -> None:
    open_lease(database, OTHER_SESSION, "human")
    fake_claude.list_session(OTHER_SESSION, "interactive", os.getpid())
    assert run_guard(**bash(WRITE_INTO_FEATURE, widget.worktree)) == (0, "", "")
    assert open_leases_by_branch(database) == [("feature", OTHER_SESSION, None)]


def leases_with_their_kind(connection: sqlite3.Connection) -> list[tuple[str, str, str, str | None]]:
    """Each lease's branch, session, kind of claim and end reason, the oldest first."""
    return connection.execute(
        "SELECT work_items.branch, leases.session_id, leases.acquired_by, leases.end_reason FROM leases "
        "JOIN work_items ON work_items.id = leases.work_item_id ORDER BY leases.id"
    ).fetchall()


def end_the_workers_lease(connection: sqlite3.Connection) -> None:
    """Open the lease of the runner's worker `SESSION` on `feature`, then end it with `session-end`, as
    the worker's process ended while its work item stays open."""
    request = Claim(
        project_id=1, branch="feature", session_id=SESSION, acquired_by="runner", at=datetime.now(UTC), intake=INTAKE
    )
    end_lease(connection, claim(connection, request), SESSION_END, datetime.now(UTC))


RESUMED_NOTE = "This session opened the lease of feature, which no session held."
RESUMED_LEASES = [("feature", SESSION, "runner", SESSION_END), ("feature", SESSION, "human", None)]


def test_a_resumed_session_that_writes_into_its_unleased_branch_opens_a_lease_of_its_own(  # noqa: PLR0913
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, log_lines: LogLines
) -> None:
    end_the_workers_lease(database)
    exit_status, err, out = run_guard(**bash(WRITE_INTO_FEATURE, widget.worktree))
    assert (exit_status, err, note_of(out)) == (0, "", RESUMED_NOTE)
    assert leases_with_their_kind(database) == RESUMED_LEASES
    assert [(line["rule"], line["decision"], line["reason"]) for line in log_lines("guard")] == [
        ("lease-held", "allow", RESUMED_NOTE)
    ]


@pytest.mark.parametrize(
    "case",
    [
        (False, None, (), WRITE_INTO_FEATURE),
        (True, "other", (), WRITE_INTO_FEATURE),
        (True, None, (), "cat app.py"),
        (True, None, ("--dry-run",), WRITE_INTO_FEATURE),
    ],
    ids=["no-work-item", "writer-holds-another-branch", "a-read", "dry-run"],
)
def test_a_write_opens_no_lease_without_a_free_work_item_or_for_a_writer_with_a_lease(  # noqa: PLR0913
    database: sqlite3.Connection,
    widget: Widget,
    run_guard: RunGuard,
    case: tuple[bool, str | None, tuple[str, ...], str],
) -> None:
    """`case` is whether the worker's lease of `feature` ended, the branch the writer holds, and the
    options and the command of the call: each case keeps one fact from letting the guard open a lease."""
    ended, own_branch, options, command = case
    if ended:
        end_the_workers_lease(database)
    if own_branch is not None:
        open_lease(database, SESSION, "human", own_branch)
    before = leases_with_their_kind(database)
    exit_status, _, out = run_guard(*options, **bash(command, widget.worktree))
    assert (exit_status, "opened the lease" in out) == (0, False)
    assert leases_with_their_kind(database) == before


@pytest.mark.usefixtures("fake_github", "own_process_table")
@pytest.mark.parametrize("listed", [True, False], ids=["live", "gone"])
def test_the_sweep_keeps_the_opened_lease_while_its_session_lives_and_ends_it_once_the_session_is_gone(  # noqa: PLR0913
    database: sqlite3.Connection, widget: Widget, run_guard: RunGuard, fake_claude: FakeClaude, listed: bool
) -> None:
    end_the_workers_lease(database)
    if listed:
        fake_claude.list_session(SESSION, "interactive", os.getpid())
    run_guard(**bash(WRITE_INTO_FEATURE, widget.worktree))
    assert main(["lease", "sweep"]) == 0
    assert leases_with_their_kind(database)[-1] == ("feature", SESSION, "human", None if listed else SESSION_GONE)


@pytest.mark.usefixtures("fake_github", "own_process_table")
def test_another_session_takes_over_the_opened_lease_while_the_resumed_session_rests(  # noqa: PLR0913
    database: sqlite3.Connection,
    widget: Widget,
    run_guard: RunGuard,
    fake_claude: FakeClaude,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    end_the_workers_lease(database)
    fake_claude.list_session(SESSION, "interactive", os.getpid())
    run_guard(**bash(WRITE_INTO_FEATURE, widget.worktree))
    fake_claude.end_the_turn(SESSION)
    monkeypatch.chdir(widget.primary)
    monkeypatch.setenv(CALLER_SESSION_VARIABLE, OTHER_SESSION)
    assert main(["takeover", "feature", "--reason", "the resumed session rests"]) == 0
    assert leases_with_their_kind(database)[1:] == [
        ("feature", SESSION, "human", f"takeover by {OTHER_SESSION}: the resumed session rests"),
        ("feature", OTHER_SESSION, "takeover", None),
    ]


def test_a_branch_that_another_session_claimed_after_the_guard_read_it_stays_with_that_session(
    database: sqlite3.Connection, widget: Widget
) -> None:
    end_the_workers_lease(database)
    free = find_open_work_item(database, 1, "feature")
    assert free is not None
    open_lease(database, OTHER_SESSION, "human")
    assert opened_lease(database, [free], SESSION) == ""
    assert leases_with_their_kind(database)[-1] == ("feature", OTHER_SESSION, "human", None)


CHANGED_LEASE_NOTE = "The lease of feature changed while the guard read it, so the lease did not move."


@pytest.mark.parametrize("race", ["the sweep ended the lease", "this session claimed another branch"])
def test_a_lease_that_changed_after_the_guard_read_it_does_not_move(  # noqa: PLR0913
    database: sqlite3.Connection, widget: Widget, monkeypatch: pytest.MonkeyPatch, race: str
) -> None:
    """`race` names what happened between the guard's read of the leases and its move of the lease."""
    open_lease(database, OTHER_SESSION, "human")
    read = open_lease_of_branch(database, 1, "feature")
    assert read is not None
    if race == "the sweep ended the lease":
        end_lease(database, read, SESSION_GONE, datetime.now(UTC))
    else:
        open_lease(database, SESSION, "human", "other")

        def no_lease_read(_connection: sqlite3.Connection, _session_id: str) -> None:
            """The guard's read of the writer's lease, made before this session claimed `other`."""

        monkeypatch.setattr(guard_lease, "open_lease_of_session", no_lease_read)
    before = leases_with_their_kind(database)
    note = moved_leases(database, [HeldBranch(read, "gone")], SESSION)
    assert note == CHANGED_LEASE_NOTE
    assert leases_with_their_kind(database) == before


@pytest.mark.usefixtures("own_process_table", "fake_claude")
def test_a_write_whose_holder_the_sweep_ends_during_the_guard_runs_with_the_note_and_no_guard_error(  # noqa: PLR0913
    database: sqlite3.Connection,
    widget: Widget,
    run_guard: RunGuard,
    log_lines: LogLines,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_lease(database, OTHER_SESSION, "human")

    def claim_after_the_sweep(connection: sqlite3.Connection, request: Claim) -> object:
        """End the holder's lease, as the sweep does, between the guard's read and its move."""
        lease = open_lease_of_branch(connection, 1, "feature")
        assert lease is not None
        end_lease(connection, lease, SESSION_GONE, datetime.now(UTC))
        return claim(connection, request)

    monkeypatch.setattr(guard_lease, "claim", claim_after_the_sweep)
    exit_status, err, out = run_guard(**bash(WRITE_INTO_FEATURE, widget.worktree))
    assert (exit_status, err, note_of(out)) == (0, "", CHANGED_LEASE_NOTE)
    assert GUARD_ERROR_RULE not in [line.get("rule") for line in log_lines(GUARD_LOG)]
    assert open_leases_by_branch(database) == [("feature", OTHER_SESSION, SESSION_GONE)]


@pytest.mark.parametrize(
    ("answer", "private"),
    [("true", True), ("false", False), (YesMergeError("gh: Not Found (HTTP 404)"), False), ("<html>", False)],
)
def test_a_failed_read_of_the_visibility_counts_as_public(
    answer: str | YesMergeError, private: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule `public-text` then warns on a post whose repository GitHub did not answer for."""
    calls: list[tuple[list[str], Path | None]] = []

    def fake_run(command: list[str], _timeout: float, *, folder: Path | None = None, **_options: object) -> str:
        calls.append((command, folder))
        if isinstance(answer, YesMergeError):
            raise answer
        return answer

    monkeypatch.setattr("yesmerge.hooks.guard.run", fake_run)
    folder = Path("checkout")
    assert repository_is_private("{owner}/{repo}", folder) is private
    assert calls == [(["gh", "api", "repos/{owner}/{repo}", "--jq", ".private"], folder)]


@pytest.mark.parametrize(("private", "rule"), [("false", "public-text"), ("true", "")])
def test_the_hook_reads_the_visibility_of_the_repository_of_a_post_that_holds_a_term(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    widget: Widget, run_guard: RunGuard, monkeypatch: pytest.MonkeyPatch, private: str, rule: str
) -> None:
    asked: list[list[str]] = []

    def fake_run(command: list[str], _timeout: float, *, folder: Path | None = None, **_options: object) -> str:
        asked.append([*command, str(folder)])
        return private

    monkeypatch.setattr("yesmerge.hooks.guard.run", fake_run)
    command = f"gh issue comment 3 --repo o/r --body 'see {Path.home().as_posix()}/notes.md'"
    status, _err, out = run_guard("--dry-run", **bash(command, widget.worktree))
    assert (status, json.loads(out)["rule"]) == (0, rule)
    assert asked == [["gh", "api", "repos/o/r", "--jq", ".private", str(widget.worktree)]]


def test_the_hook_refuses_a_post_of_a_secret_to_a_public_repository(
    widget: Widget, run_guard: RunGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hook prints the kind of the secret, never its value."""

    def public_repository(
        _command: list[str], _timeout: float, *, folder: Path | None = None, **_options: object
    ) -> str:
        del folder
        return "false"

    monkeypatch.setattr("yesmerge.hooks.guard.run", public_repository)
    token = "ghp_" + "a1" * 18
    status, err, _out = run_guard(**bash(f"gh issue comment 3 --repo o/r --body 'token {token}'", widget.worktree))
    assert (status, err.startswith("REFUSED (public-text): "), "a GitHub token" in err, token in err) == (
        2,
        True,
        True,
        False,
    )


def test_the_read_of_a_repositorys_visibility_runs_under_the_humans_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, register_app: Callable[[str], Path]
) -> None:
    """The App of a session reaches only the repositories of its owner, so the read drops it."""
    monkeypatch.setenv("GH_CONFIG_DIR", str(register_app("acme")))
    environments: list[dict[str, str] | None] = []

    def gh(command: list[str], timeout: float, *, environment: dict[str, str] | None = None, **_options: object) -> str:
        environments.append(environment)
        return "true"

    monkeypatch.setattr("yesmerge.hooks.guard.run", gh)
    assert repository_is_private("other/tool", tmp_path)
    (environment,) = environments
    assert environment is not None
    assert "GH_CONFIG_DIR" not in environment
