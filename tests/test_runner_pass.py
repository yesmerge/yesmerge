"""`yesmerge runner pass` and the hand-off of `yesmerge complete`, from the command line to the rows
and the printed lines: the order of the steps, the launches, the stops of idle and stalled workers,
the backlog start and the hand-off. `runner_pass_scene` holds the scene."""

import os
import re
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TextIO

import pytest
from conftest import (
    CALL_TIMEOUT,
    GIGABYTE,
    FakeDesktop,
    FakeMachine,
    MakeRepository,
    change_settings,
    exited_pid,
    git,
    response_line,
    write_transcript,
)
from runner_error_lines import runner_error_fields, runner_errors
from runner_pass_scene import (
    PASS_LINE,
    PASS_STEPS,
    SCENE_FIXTURES,
    SECONDS,
    Scene,
    a_worker_resting_on_pr_9,
    add_checkout,
    fill_the_board,
    hold_hotfix,
    passed,
    printed,
    resumed_session,
)
from sample_rows import insert, insert_a_running_delivery

from yesmerge import config, entry
from yesmerge.cli import machine_reading, main, runner, runner_pass
from yesmerge.cli.backup import COPY_NAME, backup_folder
from yesmerge.cli.board_facts import SeenProcesses, board_facts
from yesmerge.cli.error_log import GITHUB_SERVER_FAILURE, GITHUB_SIGNED_OUT, GITHUB_UNREACHABLE
from yesmerge.cli.gate import GateRun
from yesmerge.cli.machine_reading import WorkerFootprintLine
from yesmerge.cli.runner_lock import LOCK_FILE_NAME, runner_lock
from yesmerge.cli.service import (
    RUNNER_LABEL,
)
from yesmerge.domain.backlog import HOLD_LABEL, URGENT_LABEL, ItemText, item_body
from yesmerge.domain.clock import next_local_day_start
from yesmerge.domain.direction import DIRECTION_LABEL
from yesmerge.domain.display import local_time
from yesmerge.domain.runner import DAILY_CAP_REACHED
from yesmerge.models import ProcessRow, YesMergeError
from yesmerge.models.board import BoardFacts
from yesmerge.models.github import (
    BACKLOG_LABEL,
    IssueReference,
    ListedIssue,
    OpenItem,
    OpenPullRequests,
    PullRequestState,
)
from yesmerge.models.obs_github import GithubObservation
from yesmerge.models.usage import FailedRow, LaunchBlockScope, Sample, TokenCounts
from yesmerge.models.work import AcquiredBy, Intake
from yesmerge.origins import agent_clis, claude_limits, github, launchd, processes
from yesmerge.origins import git as origin_git
from yesmerge.origins.launchd import SERVICE_NAME_VARIABLE
from yesmerge.project import format_duration
from yesmerge.store import connection
from yesmerge.store import runner_errors as runner_error_log
from yesmerge.store.connection import database_path
from yesmerge.store.launch_notes import find_launch_note
from yesmerge.store.logs import LoggedLine, logged_between
from yesmerge.store.obs_github import put_observation
from yesmerge.store.rows import utc_text
from yesmerge.store.usage import add_usage_row, newest_sample, open_launch_block

pytestmark = pytest.mark.usefixtures(*SCENE_FIXTURES)
#: How long a thread that holds the runner's lock waits for a command to block on the lock.
LOCK_WAIT_TIMEOUT_SECONDS = 30
#: How long a command pauses before it takes the runner's lock, as on a busy machine.
COMMAND_DELAY_BEFORE_THE_LOCK_SECONDS = 0.5


def test_a_pass_covers_each_project_whose_runner_is_on_and_goes_past_a_project_that_fails(  # noqa: PLR0913
    scene: Scene, tmp_path: Path, make_repository: MakeRepository, capsys: pytest.CaptureFixture[str]
) -> None:
    scene.open_pull_requests("feature/1")
    add_checkout(tmp_path, make_repository, "acme/second", '[runner]\nworker_model = "exit 3"\n')
    change_settings("acme/second", {"runner_enabled": True})
    add_checkout(tmp_path, make_repository, "acme/off", '[runner]\nworker_model = "echo claude-opus-5-5"\n')
    capsys.readouterr()
    assert main(["runner", "pass"]) == 1
    out, err = capsys.readouterr()
    headings = [match[1] for line in out.splitlines() if (match := PASS_LINE.match(line)) and "the pass: acme/" in line]
    assert headings == ["the pass: acme/second", "the pass: acme/widget"]
    assert any(re.fullmatch(rf"\d\d:\d\d the pass: acme/second {SECONDS}", line) for line in out.splitlines())
    assert any("feature/1: launched worker 00000001 in lease 1; took " in line for line in out.splitlines())
    assert "yesmerge: acme/second: step [runner] worker_model (`exit 3`) exited 3" in err


def test_an_unexpected_exception_of_one_project_fails_only_that_project_and_its_health_step_still_runs(  # noqa: PLR0913
    scene: Scene,
    tmp_path: Path,
    make_repository: MakeRepository,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bare `StopIteration` of `board_facts` of 2026-10-30, which no step expects, in the first project."""
    scene.open_pull_requests("feature/1")
    add_checkout(tmp_path, make_repository, "acme/second", "")
    change_settings("acme/second", {"runner_enabled": True})

    def stops_on_acme_second(run: GateRun, seen: SeenProcesses) -> BoardFacts:
        if run.project.repo == "acme/second":
            raise StopIteration
        return board_facts(run, seen)

    monitored: list[str] = []

    def monitor(run: GateRun, *, dry_run: bool) -> None:
        monitored.append(f"health {run.project.repo}")

    def check_vendors(run: GateRun, *, dry_run: bool) -> None:
        monitored.append(f"vendors {run.project.repo}")
        if run.project.repo == "acme/widget":
            raise RuntimeError("the vendor step broke")

    def check_release(run: GateRun, *, dry_run: bool) -> None:
        monitored.append(f"release {run.project.repo}")

    def notify_reviewer_failures(run: GateRun, *, dry_run: bool) -> None:
        monitored.append(f"reviewers {run.project.repo}")

    monkeypatch.setattr(runner_pass, "board_facts", stops_on_acme_second)
    monkeypatch.setattr(runner_pass, "monitor", monitor)
    monkeypatch.setattr(runner_pass, "check_vendors", check_vendors)
    monkeypatch.setattr(runner_pass, "check_release", check_release)
    monkeypatch.setattr(runner_pass, "notify_reviewer_failures", notify_reviewer_failures)
    capsys.readouterr()
    assert main(["runner", "pass"]) == 1
    out, err = capsys.readouterr()
    assert any("feature/1: launched worker 00000001 in lease 1; took " in line for line in out.splitlines())
    assert monitored == [
        *("health acme/second", "vendors acme/second", "release acme/second", "reviewers acme/second"),
        *("health acme/widget", "vendors acme/widget", "release acme/widget", "reviewers acme/widget"),
    ]
    vendor_failure = f"vendors: failed: {runner_pass.UNEXPECTED_FAILURE}: RuntimeError: the vendor step broke"
    assert any(line.endswith(vendor_failure) for line in out.splitlines())
    assert f"yesmerge: acme/second: {runner_pass.UNEXPECTED_FAILURE}: StopIteration\n" in err
    assert "Traceback" not in err
    [(project, error, level), (vendor_project, vendor_error, _)] = runner_errors()
    assert (project, level) == ("acme/second", "ERROR")
    assert error.startswith(f"{runner_pass.UNEXPECTED_FAILURE}:\nTraceback (most recent call last):\n")
    assert error.endswith("in stops_on_acme_second\n    raise StopIteration\nStopIteration")
    assert vendor_project == "acme/widget"
    assert vendor_error.startswith(f"the vendor step failed: {runner_pass.UNEXPECTED_FAILURE}:\nTraceback")
    assert vendor_error.endswith("RuntimeError: the vendor step broke")


def test_a_launch_that_cannot_reach_github_logs_nothing_after_the_pass_s_line(  # noqa: PLR0913
    scene: Scene, tmp_path: Path, make_repository: MakeRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_checkout(tmp_path, make_repository, "acme/second", "")
    change_settings("acme/second", {"runner_enabled": True})
    scene.github.unreachable |= {"acme/second"}

    def ls_remote_times_out(folder: Path, branch: str, timeout_seconds: float) -> bool:
        raise YesMergeError(
            f"`git -C {folder} ls-remote --heads origin refs/heads/{branch}` did not finish within 30.0 s"
        )

    monkeypatch.setattr(origin_git, "has_remote_branch", ls_remote_times_out)
    main(["runner", "pass"])
    assert [(line["project"], line["error"]) for line in runner_error_fields()] == [(None, GITHUB_UNREACHABLE)]


@pytest.mark.parametrize("registers_home", [True, False], ids=["the-home-repository", "only-another-repository"])
def test_a_pass_whose_gh_is_signed_out_logs_one_critical_line_and_sends_one_notice_per_sign_out(  # noqa: PLR0913 -- six fixtures and parameters, which a model would only rename
    scene: Scene,
    tmp_path: Path,
    make_repository: MakeRepository,
    fake_desktop: FakeDesktop,
    monkeypatch: pytest.MonkeyPatch,
    registers_home: bool,
) -> None:
    """The scene registers `acme/widget`, which sends the notice on a machine without the home repository."""
    if registers_home:
        home = config.MachineConfig().supervisor.home_repository
        add_checkout(tmp_path, make_repository, home, "")
        change_settings(home, {"runner_enabled": True})
    signed_in = github.open_pull_requests

    def signed_out(repo: str, timeout: float) -> OpenPullRequests:
        raise YesMergeError("`gh api graphql` exited 4: To get started with GitHub CLI, please run:  gh auth login")

    monkeypatch.setattr(github, "open_pull_requests", signed_out)
    main(["runner", "pass"])
    main(["runner", "pass"])
    assert [(line["project"], line["error"], line["level"]) for line in runner_error_fields()] == [
        (None, GITHUB_SIGNED_OUT, "CRITICAL"),
        (None, GITHUB_SIGNED_OUT, "CRITICAL"),
    ]
    assert fake_desktop.banners == [GITHUB_SIGNED_OUT]

    for failure_text, message in [
        ("error connecting to api.github.com", GITHUB_UNREACHABLE),
        ("gh: Service Unavailable (HTTP 503)", GITHUB_SERVER_FAILURE),
    ]:

        def failing(repo: str, timeout: float, failure_text: str = failure_text) -> OpenPullRequests:
            raise YesMergeError(f"`gh api graphql --paginate --slurp` exited 1: {failure_text}")

        monkeypatch.setattr(github, "open_pull_requests", failing)
        main(["runner", "pass"])
        line = runner_error_fields()[-1]
        assert (line["project"], line["error"], line["level"]) == (None, message, "WARNING")
        monkeypatch.setattr(github, "open_pull_requests", signed_out)
        main(["runner", "pass"])
        assert fake_desktop.banners == [GITHUB_SIGNED_OUT]
    monkeypatch.setattr(github, "open_pull_requests", signed_in)
    main(["runner", "pass"])
    monkeypatch.setattr(github, "open_pull_requests", signed_out)
    main(["runner", "pass"])
    assert fake_desktop.banners == [GITHUB_SIGNED_OUT, GITHUB_SIGNED_OUT]


def test_a_project_whose_checkout_is_gone_is_printed_and_the_pass_goes_on(  # noqa: PLR0913
    scene: Scene, tmp_path: Path, make_repository: MakeRepository, capsys: pytest.CaptureFixture[str]
) -> None:
    scene.open_pull_requests("feature/1")
    gone = add_checkout(tmp_path, make_repository, "acme/gone", "")
    change_settings("acme/gone", {"runner_enabled": True})
    # A move takes the checkout away on every platform. Windows refuses the delete of the read-only
    # object files of git.
    gone.rename(tmp_path / "moved-away")
    capsys.readouterr()
    assert main(["runner", "pass"]) == 1
    out, err = capsys.readouterr()
    assert any("feature/1: launched worker 00000001 in lease 1; took " in line for line in out.splitlines())
    assert f"yesmerge: acme/gone: {gone} is not a primary checkout" in err


def test_a_dry_run_prints_every_branch_that_waits_in_order_and_writes_nothing(  # noqa: PLR0913
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fill_the_board(scene)

    def no_reader(*arguments: object) -> str:
        raise AssertionError("a dry run read the Codex limits or the Gemini limits")

    monkeypatch.setattr(runner_pass, "read_codex", no_reader)
    monkeypatch.setattr(runner_pass, "read_gemini", no_reader)
    before = scene.leases()
    assert passed(capsys, "--dry-run") == [
        "feature/5: would open a lease for the runner",
        "fix/old: would open a lease for the runner",
        "hotfix: would open a lease for the runner",
        "backlog/44: would open a lease for the runner",
    ]
    assert scene.leases() == before
    assert scene.database.execute("SELECT count(*) FROM launch_notes").fetchone() == (0,)
    assert scene.database.execute("SELECT count(*) FROM obs_github").fetchone() == (0,)
    assert scene.database.execute("SELECT count(*) FROM usage_samples").fetchone() == (1,)
    assert scene.database.execute("SELECT count(*) FROM usage_cursors").fetchone() == (0,)
    assert scene.database.execute("SELECT count(*) FROM launch_blocks").fetchone() == (0,)
    assert (scene.claude.started, scene.claude.stopped, scene.github.comments, fake_desktop.banners) == ([], [], [], [])


def test_a_pass_runs_the_usage_steps_and_the_footprint_log_before_the_first_project_and_a_failure_fails_nothing(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    write_transcript(
        scene.claude_home, "worker-1", [response_line("msg-A", "claude-opus-5-5", now, TokenCounts(output=7))]
    )
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    assert re.fullmatch(r"the Codex reader: failed row: command_failed at \S+ \S+", lines[0])
    assert lines[1] == "the Codex reader: the session files: no Codex reading in the rollouts"
    assert re.fullmatch(r"the Gemini reader: failed row: command_failed at \S+ \S+", lines[2])
    assert lines[3:7] == [
        "the tailer: transcripts read: 1, response records: 1",
        "the footprint log: no worker is in a turn",
        "the cache prune: cached copies removed: 0",
        "the pass: acme/widget",
    ]
    # No branch waits, so the pass starts no turn for the Claude limits and prints no pacing line.
    assert not [line for line in lines if line.startswith(("the sampler: ", "the pacing: "))]
    assert scene.database.execute("SELECT vendor, failed, kind FROM usage_samples ORDER BY at, vendor").fetchall() == [
        ("claude", 0, None),
        ("codex", 1, "command_failed"),
        ("gemini", 1, "command_failed"),
    ]
    assert scene.database.execute("SELECT message_id, output FROM usage_attributions").fetchall() == [("msg-A", 7)]

    def broken(*arguments: object) -> str:
        raise sqlite3.OperationalError("database is locked")

    steps = (
        "read_codex",
        "read_gemini",
        "attribute_transcripts",
        "log_worker_footprints",
        "prune_observations",
    )
    for step in steps:
        monkeypatch.setattr(runner_pass, step, broken)
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    assert lines[:6] == [
        "the Codex reader: failed: database is locked",
        "the Gemini reader: failed: database is locked",
        "the tailer: failed: database is locked",
        "the footprint log: failed: database is locked",
        "the cache prune: failed: database is locked",
        "the pass: acme/widget",
    ]
    assert runner_errors() == [
        (None, "the Codex reader failed: database is locked", "ERROR"),
        (None, "the Gemini reader failed: database is locked", "ERROR"),
        (None, "the tailer failed: database is locked", "ERROR"),
        (None, "the footprint log failed: database is locked", "ERROR"),
        (None, "the cache prune failed: database is locked", "ERROR"),
    ]


def test_a_pass_with_a_waiting_branch_takes_the_claude_sample_and_the_pacing_line_before_the_first_launch(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The newest Claude sample is five minutes old, past the sampler's shortest gap. The turn of the
    test gives the same sample at the time of the turn."""
    scene.open_pull_requests("feature/1")
    stored = newest_sample(scene.database, "claude")
    assert stored is not None

    def read_limits(turn: claude_limits.LimitsTurn, at: datetime) -> Sample:
        return stored.model_copy(update={"at": at})

    monkeypatch.setattr(claude_limits, "read_limits", read_limits)
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    project = lines.index("the pass: acme/widget")
    assert lines[project + 1].startswith("the sampler: sample: at ")
    assert lines[project + 2].startswith("feature/1: launched worker ")
    assert scene.database.execute("SELECT count(*) FROM usage_samples WHERE vendor = 'claude'").fetchone() == (2,)


def test_a_pass_of_the_runner_job_reports_an_unloaded_dashboard_and_a_backup_without_a_copy_for_two_days(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backup job, installed three days ago, wrote its last copy 50 hours ago, and launchd lost
    the dashboard job. A pass outside the runner job reads no job."""
    capsys.readouterr()
    assert not [line for line in printed(capsys) if "the job check: " in line and "took" not in line]
    monkeypatch.setenv(SERVICE_NAME_VARIABLE, RUNNER_LABEL)
    listed = f"PID\tStatus\tLabel\n{os.getpid()}\t0\t{RUNNER_LABEL}\n-\t0\t{launchd.label('backup')}\n"

    def launchctl(command: Sequence[str], timeout: float) -> str:
        return listed

    monkeypatch.setattr(launchd, "run", launchctl)
    property_list = launchd.definition_files("backup", launchd.definition_folder())[0]
    property_list.parent.mkdir(parents=True)
    property_list.write_text("")
    installed = time.time() - timedelta(days=3).total_seconds()
    os.utime(property_list, (installed, installed))
    last_copy = (datetime.now(UTC) - timedelta(hours=50)).replace(microsecond=0)
    backups = backup_folder()
    backups.mkdir()
    (backups / last_copy.strftime(COPY_NAME)).write_text("")
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    unloaded = (
        f"launchd has not loaded the job {launchd.label('dashboard')}, so the runner's watchdog does not run either"
    )
    late = f"the job {launchd.label('backup')} has written no copy since {local_time(last_copy)}"
    assert [line for line in lines if line.startswith("the job check: ")][:2] == [
        f"the job check: {unloaded}",
        f"the job check: {late}",
    ]
    assert runner_errors() == [(None, unloaded, "ERROR"), (None, late, "ERROR")]


@pytest.mark.usefixtures("scene")
def test_a_pass_renews_each_github_app_and_logs_a_failed_renewal(
    capsys: pytest.CaptureFixture[str], register_app: Callable[[str], Path]
) -> None:
    """The first pass finds the token of the App alive. Before the second pass, the token has expired
    and the App's key is gone, so the renewal fails."""
    gh_folder = register_app("acme")
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    [renewed] = [line for line in lines if line.startswith("the GitHub Apps: ")]
    assert re.fullmatch(r"the GitHub Apps: acme-yesmerge\[bot\]: token until \d\d:\d\d", renewed)
    assert runner_errors() == []
    expired = time.time() - 2 * 3600
    os.utime(gh_folder / "hosts.yml", (expired, expired))
    (gh_folder.parent / "1.pem").unlink()
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    [failed] = [line for line in lines if line.startswith("the GitHub Apps: ")]
    assert failed.startswith("the GitHub Apps: failed: the GitHub App of acme got no token: ")
    [(project, error, level)] = runner_errors()
    assert (project, error.split(":")[0], level) == (None, "the GitHub Apps failed", "ERROR")


def test_a_pass_runs_the_start_check_of_each_agent_cli_and_logs_each_failure_at_error(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first pass finds every CLI started, and the second pass finds `codex` hung at its start. A
    pass clears the quarantine flags of each CLI before the start checks."""
    checked: list[tuple[str, Path]] = []
    cleared: list[str] = []
    hung: set[str] = set()

    def failed_start(program: str, folder: Path, _environment: Mapping[str, str]) -> agent_clis.FailedStart | None:
        checked.append((program, folder))
        message = f"`{program} --version` did not finish within 20.0 s"
        return agent_clis.FailedStart(exit_status=-9, message=message, output="") if program in hung else None

    monkeypatch.setattr(agent_clis, "failed_start", failed_start)

    def clear_quarantine(program: str, _environment: Mapping[str, str]) -> None:
        cleared.append(program)

    monkeypatch.setattr(agent_clis, "clear_quarantine", clear_quarantine)
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    assert sorted(checked) == [("agy", Path.home()), ("claude", Path.home()), ("codex", Path.home())]
    assert sorted(cleared) == ["agy", "claude", "codex"]
    assert not [line for line in lines if line.startswith("the start check: ")]
    assert runner_errors() == []
    hung.add("codex")
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    failure = "`codex` failed, exit -9: `codex --version` did not finish within 20.0 s"
    assert f"the start check: {failure}" in lines
    assert runner_errors() == [(None, f"the start check of the pass: the agent CLI {failure}", "ERROR")]


def test_a_pass_leaves_out_the_start_check_of_an_agent_cli_other_than_claude_that_is_not_on_the_path(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The PATH finds no CLI, so the pass checks only `claude`, whose missing program still logs its
    failure at ERROR, because every worker runs on Claude Code."""
    checked: list[str] = []

    def failed_start(program: str, _folder: Path, _environment: Mapping[str, str]) -> agent_clis.FailedStart:
        checked.append(program)
        return agent_clis.FailedStart(exit_status=127, message=f"`{program}` is not on the PATH", output="")

    def not_on_the_path(_program: str, _environment: Mapping[str, str]) -> bool:
        return False

    monkeypatch.setattr(agent_clis, "on_the_path", not_on_the_path)
    monkeypatch.setattr(agent_clis, "failed_start", failed_start)
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    failure = "`claude` failed, exit 127: `claude` is not on the PATH"
    assert checked == ["claude"]
    assert [line for line in lines if line.startswith("the start check: ")] == [f"the start check: {failure}"]
    assert runner_errors() == [(None, f"the start check of the pass: the agent CLI {failure}", "ERROR")]


def test_a_pass_removes_the_cached_copies_older_than_a_day_except_those_read_at_any_age(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    two_days_ago = datetime.now(UTC) - timedelta(days=2)
    copies: list[tuple[str, str, datetime]] = [
        ("diff", "7", two_days_ago),
        ("files", "7", two_days_ago),
        ("issue", "7", two_days_ago),
        ("pr", "8", datetime.now(UTC)),
    ]
    for kind, key, observed_at in copies:
        put_observation(
            scene.database,
            GithubObservation(project_id=1, kind=kind, key=key, payload="sample", observed_at=observed_at),
        )
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    assert "the cache prune: cached copies removed: 1" in lines
    kept = scene.database.execute("SELECT kind, key FROM obs_github WHERE key IN ('7', '8') ORDER BY kind")
    assert kept.fetchall() == [("files", "7"), ("issue", "7"), ("pr", "8")]


def test_an_error_log_that_cannot_be_written_is_printed_and_the_pass_goes_on(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*arguments: object) -> str:
        raise sqlite3.OperationalError("database is locked")

    def unwritable(*arguments: object) -> None:
        raise PermissionError("logs is read-only")

    monkeypatch.setattr(runner_pass, "read_codex", broken)
    monkeypatch.setattr(runner_error_log, "append_log_line", unwritable)
    assert main(["runner", "pass"]) == 0
    printed_lines = capsys.readouterr()
    assert "yesmerge: the runner's error log could not be written: logs is read-only\n" in printed_lines.err
    assert any(line.endswith("the pass: acme/widget") for line in printed_lines.out.splitlines())


class LoggedFootprint(WorkerFootprintLine, LoggedLine):
    """A line of the worker footprint log as a reader reads it."""


def test_a_pass_logs_the_footprint_of_the_process_tree_of_each_worker_in_a_turn(
    scene: Scene, machine: FakeMachine, capsys: pytest.CaptureFixture[str]
) -> None:
    scene.work_item("hotfix")
    scene.lease("hotfix", "worker-9", "runner", ended=False)
    scene.claude.list_session("worker-9", "background", os.getpid(), "work0009")
    # A process outside the worker's tree, which the log leaves out.
    other_process = os.getpid() + 1
    machine.footprint_of = {os.getpid(): 384 * 1024**2, other_process: 1024**3}
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    assert "the footprint log: hotfix: session worker-9 holds 0.38 GB" in lines
    now = datetime.now(UTC)
    logged = logged_between(machine_reading.WORKER_FOOTPRINT_LOG, LoggedFootprint, now - timedelta(hours=1), now)
    assert [line.model_dump(exclude={"at"}) for line in logged] == [
        {"session_id": "worker-9", "branch": "hotfix", "footprint_bytes": 384 * 1024**2}
    ]


def test_a_pass_goes_past_a_refused_branch_and_ends_its_launches_at_the_machine_s_refusal(
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    """The machine allows three workers, the workers of feature/6 and backlog/43 run, and the primary
    checkout holds feature/5."""
    fill_the_board(scene)
    git(scene.checkout, "switch", "--quiet", "--create", "feature/5")
    config.MACHINE_CONFIG_PATH.write_text("worker_cap = 3\n")
    out = printed(capsys)
    lines = [match[1] for line in out if (match := PASS_LINE.match(line))]
    assert [line for line in lines if not line.startswith(PASS_STEPS)] == [
        "the pass: acme/widget",
        f"feature/5: skipped: is checked out in the primary checkout {scene.checkout}; switch the primary checkout "
        "back to main before a worker can start",
        "fix/old: launched worker 00000001 in lease 3",
        "hotfix: skipped: is throttled: the worker cap of 3 is reached: 3 run or are starting; "
        "the machine refuses every further launch of this pass",
    ]
    launched = next(
        index for index, line in enumerate(out) if "fix/old: launched worker 00000001 in lease 3; took " in line
    )
    worktree = scene.checkout.parent / "worktrees" / "fix" / "old"
    assert out[launched + 1 : launched + 5] == [
        "  fix/old: opened lease 3 for the runner",
        f"  worktree {worktree} created",
        "  fix/old: started worker 00000001",
        "  fix/old: lease 3 is bound to session 00000001-session",
    ]
    assert [start.arguments[2] for start in scene.claude.started] == ["fix/old"]
    throttled = find_launch_note(scene.database, 1, "hotfix")
    assert throttled is not None
    assert throttled.kind == "throttled"
    assert fake_desktop.banners == []


def test_a_pass_whose_launch_budget_runs_out_after_a_launch_leaves_the_branches_left_for_the_next_pass(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The first launch lasts the whole budget, which the fake start ends after its real start."""
    fill_the_board(scene)
    config.MACHINE_CONFIG_PATH.write_text("worker_cap = 9\n")
    real_start = runner.start

    def start_that_uses_the_budget(launch: runner.Launch, after: str | None) -> str:
        outcome = real_start(launch, after)
        monkeypatch.setattr(runner_pass, "PASS_LAUNCH_BUDGET", timedelta())
        return outcome

    monkeypatch.setattr(runner_pass, "start", start_that_uses_the_budget)
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    assert [line for line in lines if not line.startswith(PASS_STEPS)][:3] == [
        "the pass: acme/widget",
        "feature/5: launched worker 00000001 in lease 3",
        f"the pass: the launch budget of {format_duration(timedelta())} ran out, so the next pass tries the 3 branches left",
    ]
    assert [start.arguments[2] for start in scene.claude.started] == ["feature/5"]


def test_a_block_stays_open_while_its_cause_refuses_and_ends_at_the_start_of_the_first_pass_it_refuses_nothing(
    scene: Scene, machine: FakeMachine, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pace block from an earlier pass, then two passes short of memory, then a pass with memory."""
    fill_the_board(scene)
    earlier = datetime.now(UTC) - timedelta(minutes=10)
    open_launch_block(scene.database, LaunchBlockScope(cause="pace", project_id=None, branch=None), "pace: x", earlier)
    machine.free_bytes = GIGABYTE
    before_the_first = datetime.now(UTC)
    printed(capsys)
    printed(capsys)
    blocks = scene.database.execute("SELECT cause, reason, started_at, ended_at FROM launch_blocks ORDER BY id")
    (pace, memory) = blocks.fetchall()
    assert pace[:2] == ("pace", "pace: x")
    assert before_the_first <= datetime.fromisoformat(pace[3]) <= datetime.fromisoformat(memory[2])
    assert (memory[0], memory[3]) == ("memory", None)

    machine.free_bytes = 64 * GIGABYTE
    before_the_third = datetime.now(UTC)
    printed(capsys)
    (ended,) = scene.database.execute("SELECT ended_at FROM launch_blocks WHERE cause = 'memory'").fetchone()
    assert before_the_third <= datetime.fromisoformat(ended) <= datetime.now(UTC)
    assert scene.claude.started


def test_a_dry_run_prints_the_refusal_of_the_pacing_rule_and_opens_no_block(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    fill_the_board(scene)
    scene.database.execute("UPDATE usage_samples SET five_hour_percent = 85")
    scene.database.commit()
    assert passed(capsys, "--dry-run")[0] == (
        "feature/5: skipped: is throttled: five_hour: five-hour usage 85%, ceiling 80%; "
        "the machine refuses every further launch of this pass"
    )
    assert scene.database.execute("SELECT count(*) FROM launch_notes").fetchone() == (0,)
    assert scene.database.execute("SELECT count(*) FROM launch_blocks").fetchone() == (0,)


def test_a_dry_run_with_a_stale_sample_launches_unpaced(scene: Scene, capsys: pytest.CaptureFixture[str]) -> None:
    fill_the_board(scene)
    scene.database.execute("UPDATE usage_samples SET at = ?", (utc_text(datetime.now(UTC) - timedelta(hours=2)),))
    scene.database.commit()
    assert passed(capsys, "--dry-run")[0] == "feature/5: would open a lease for the runner"


def test_a_pass_on_a_stale_sample_launches_and_holds_one_stale_block_with_one_warning_until_a_fresh_sample(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The newest Claude sample is two hours old, and the turn of the sampler fails, so the first pass
    stores a failed row of kind `network`. Two passes run on the stale sample, then a third on a
    fresh sample."""
    fill_the_board(scene)
    two_hours_ago = datetime.now(UTC) - timedelta(hours=2)
    scene.database.execute("UPDATE usage_samples SET at = ?", (utc_text(two_hours_ago),))
    scene.database.commit()
    before_the_first = datetime.now(UTC)
    first = printed(capsys)
    second = printed(capsys)
    stale = "stale: the newest sample is 120 minutes old, over 60 minutes; the newest failed row, network, was 0 minutes ago"
    assert f"the pacing: launches unpaced: {stale}" in [match[1] for line in first if (match := PASS_LINE.match(line))]
    assert any("the pacing: launches unpaced: stale: " in line for line in second)
    assert scene.claude.started
    blocks = scene.database.execute("SELECT cause, project_id, branch, reason, started_at, ended_at FROM launch_blocks")
    [(cause, project_id, branch, reason, started_at, ended_at)] = blocks.fetchall()
    assert (cause, project_id, branch, reason, ended_at) == ("stale", None, None, stale, None)
    assert before_the_first <= datetime.fromisoformat(started_at) <= datetime.now(UTC)
    assert runner_errors() == [(None, f"the pass launches unpaced: {stale}", "WARNING")]

    scene.database.execute("UPDATE usage_samples SET at = ? WHERE failed = 0", (utc_text(datetime.now(UTC)),))
    scene.database.commit()
    before_the_third = datetime.now(UTC)
    third = printed(capsys)
    assert not any("the pacing: " in line for line in third if PASS_LINE.match(line))
    (ended,) = scene.database.execute("SELECT ended_at FROM launch_blocks").fetchone()
    assert before_the_third <= datetime.fromisoformat(ended) <= datetime.now(UTC)
    assert len(runner_errors()) == 1


def test_a_pass_with_no_branch_that_waits_keeps_the_stale_block_open(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """An earlier pass opened the block of a stale sample. This pass has no branch to launch, so it
    takes no sample and reads no pacing, and the block stays open."""
    two_hours_ago = datetime.now(UTC) - timedelta(hours=2)
    scene.database.execute("UPDATE usage_samples SET at = ?", (utc_text(two_hours_ago),))
    open_launch_block(scene.database, runner_pass.STALE_BLOCK, "stale: an earlier pass", two_hours_ago)
    scene.database.commit()
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    assert not [line for line in lines if line.startswith(("the sampler: ", "the pacing: "))]
    assert scene.database.execute("SELECT cause, ended_at FROM launch_blocks").fetchall() == [("stale", None)]
    assert runner_errors() == []


def test_a_pass_after_a_rate_limited_row_starts_no_worker_and_holds_its_block_until_a_sample(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The newest Claude sample is two hours old, and the newest failed row after it has the kind
    `rate_limited`. The sampler of the test stores no row. The second pass runs on a fresh sample."""
    fill_the_board(scene)

    def stores_no_row(*arguments: object) -> str:
        return ""

    monkeypatch.setattr(runner_pass, "take_sample", stores_no_row)
    now = datetime.now(UTC)
    scene.database.execute("UPDATE usage_samples SET at = ?", (utc_text(now - timedelta(hours=2)),))
    add_usage_row(scene.database, "claude", FailedRow(at=now - timedelta(minutes=5), kind="rate_limited"))
    scene.database.commit()
    # The pass may take more than a minute, so the age in each reason may be 6 minutes or more.
    refusal = re.compile(
        r"rate_limited: a Claude usage reading \d+ minutes ago failed with rate_limited, and no sample came after "
        r"it, so the subscription's limit is spent"
    )
    first = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    assert any(re.fullmatch(f"the pacing: launches refused: {refusal.pattern}", line) for line in first)
    assert not scene.claude.started
    open_blocks = "SELECT cause, project_id, branch, reason FROM launch_blocks WHERE ended_at IS NULL"
    [(cause, project_id, branch, reason)] = scene.database.execute(open_blocks).fetchall()
    assert (cause, project_id, branch) == ("rate_limited", None, None)
    assert refusal.fullmatch(reason)
    assert runner_errors() == []

    scene.database.execute("UPDATE usage_samples SET at = ? WHERE failed = 0", (utc_text(datetime.now(UTC)),))
    scene.database.commit()
    second = printed(capsys)
    assert not any("the pacing: " in line for line in second if PASS_LINE.match(line))
    assert scene.claude.started
    assert scene.database.execute(open_blocks).fetchall() == []


def test_a_dry_run_asks_the_pacing_rule_about_the_project_s_worker_model(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The project's workers run on a Fable model, and the Fable percentage is at its ceiling."""
    fill_the_board(scene)
    toml = scene.checkout / "yesmerge.toml"
    toml.write_text(toml.read_text().replace("echo claude-opus-5-5", "echo claude-fable-5-1"))
    scene.database.execute("UPDATE usage_samples SET fable_percent = 95")
    scene.database.commit()
    assert passed(capsys, "--dry-run")[0] == "feature/5: skipped: is throttled: fable: Fable usage 95%, ceiling 90%"


def test_a_pass_skips_a_branch_checked_out_in_the_primary_checkout_and_starts_no_worker_there(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    scene.open_pull_requests("feature/1", "feature/2", "feature/3")
    git(scene.checkout, "switch", "--quiet", "--create", "feature/1")
    assert passed(capsys) == [
        f"feature/1: skipped: is checked out in the primary checkout {scene.checkout}; switch the primary checkout "
        "back to main before a worker can start",
        "feature/2: launched worker 00000001 in lease 1",
        "feature/3: launched worker 00000002 in lease 2",
    ]
    assert [start.arguments[2] for start in scene.claude.started] == ["feature/2", "feature/3"]
    assert [lease[0] for lease in scene.leases()] == ["feature/2", "feature/3"]


def test_a_launch_refuses_the_primary_checkout_that_switched_to_its_branch_after_the_first_check(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.open_pull_requests("feature/1", "feature/2", "feature/3")
    git(scene.checkout, "switch", "--quiet", "--create", "feature/1")

    # The first check read the worktrees before the primary checkout switched to feature/1.
    def no_worktree_yet(checkout: Path, branch: str, timeout: float) -> Path | None:
        return None

    monkeypatch.setattr(runner, "worktree_of_branch", no_worktree_yet)
    refusal = (
        f"feature/1 is checked out in the primary checkout {scene.checkout}; switch the primary checkout back to "
        "main before a worker can start"
    )
    assert passed(capsys)[0] == f"feature/1: skipped: {refusal.removeprefix('feature/1 ')}"
    assert [start.arguments[2] for start in scene.claude.started] == ["feature/2", "feature/3"]
    assert scene.leases()[0] == ("feature/1", None, "runner", f"launch-failed: {refusal}")
    assert runner_errors() == [("acme/widget", f"feature/1: launch-failed: {refusal}", "ERROR")]


def test_a_pass_that_finds_the_runner_s_lock_held_names_when_its_holder_took_it_and_launches_nothing(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    for _ in range(2):
        with runner_lock(wait=False):
            pass
    with runner_lock(wait=False):
        (line,) = passed(capsys)
    assert re.fullmatch(r"the pass: another process holds the runner's lock, since \d{4}-\d\d-\d\d \d\d:\d\d", line)
    assert scene.claude.started == []


@pytest.mark.parametrize(
    ("command", "exit_code"),
    [(["lease", "sweep"], 0), (["runner", "launch", "stray", "--prompt", "hi"], 1)],
    ids=["a-sweep", "a-launch"],
)
@pytest.mark.usefixtures("scene")
def test_a_sweep_and_a_launch_wait_for_the_runner_s_lock_and_say_so(  # noqa: PLR0913
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, command: list[str], exit_code: int
) -> None:
    """The launch refuses its branch once it holds the lock. The dashboard's Start now launches through
    the same `launch_in`. The command reaches the lock late, and the holder keeps the lock until the
    command waits for it."""
    held, waiting = threading.Event(), threading.Event()
    real_tried_lock = connection._tried_lock  # pyright: ignore[reportPrivateUsage] - the one step of take_lock that waits

    def tried_lock_that_says_when_it_waits(file: TextIO, *, blocking: bool) -> bool:
        # Only the runner's lock counts, because the line of a step in the log of tool runs takes a lock too.
        if blocking and Path(file.name).name == LOCK_FILE_NAME:
            waiting.set()
        return real_tried_lock(file, blocking=blocking)

    monkeypatch.setattr(connection, "_tried_lock", tried_lock_that_says_when_it_waits)

    def database_path_reached_late() -> Path:
        if threading.current_thread() is threading.main_thread():
            time.sleep(COMMAND_DELAY_BEFORE_THE_LOCK_SECONDS)
        return database_path()

    monkeypatch.setattr("yesmerge.cli.runner_lock.database_path", database_path_reached_late)

    def hold_until_the_command_waits() -> None:
        with runner_lock(wait=False):
            held.set()
            waiting.wait(timeout=LOCK_WAIT_TIMEOUT_SECONDS)

    holder = threading.Thread(target=hold_until_the_command_waits)
    holder.start()
    held.wait()
    assert main(command) == exit_code
    holder.join()
    assert waiting.is_set()
    assert "another process holds the runner's lock" in capsys.readouterr().out


def approve_hotfix(scene: Scene) -> None:
    yes = {"work_item_id": 1, "decision": "yes", "said_at": "2026-09-26T07:00:00.000000+00:00", "words": "yes"}
    insert(
        scene.database, "approvals", yes | {"said_in_session": "s", "head_sha": "abc", "recorded_at": yes["said_at"]}
    )


def run_a_live_worker(scene: Scene) -> None:
    scene.lease("hotfix", "worker-9", "runner", ended=False)
    scene.claude.list_session("worker-9", "background", os.getpid(), "work0009")


def wait_for_the_human_s_yes(scene: Scene) -> None:
    """The work item of #9 is at tier human, and its worker, gone now, asked for the human's yes."""
    scene.database.execute(
        "UPDATE tier_changes SET tier = 'human', cause = 'B list: small spend' WHERE work_item_id = 1"
    )
    scene.lease("hotfix", "worker-9", "runner", ended=True)
    scene.respond("worker-9", "The brief.\nGATE: approval #9")


def answer_the_human_while_waiting_for_the_yes(scene: Scene) -> None:
    """The worker of #9 asked for the yes, and then answered a question of the human at `GATE: reply`,
    as the worker of #3222 did before a pass started a second session of #3221."""
    wait_for_the_human_s_yes(scene)
    scene.answer_the_human("worker-9")


@pytest.mark.parametrize(
    "case",
    [hold_hotfix, run_a_live_worker, wait_for_the_human_s_yes, answer_the_human_while_waiting_for_the_yes],
    ids=["a-hold", "a-live-worker", "a-human-gate", "a-reply-after-the-human-gate"],
)
def test_a_pass_never_tries_a_pr_that_the_board_holds_back(
    scene: Scene, capsys: pytest.CaptureFixture[str], case: Callable[[Scene], None]
) -> None:
    """#9 on `hotfix` reads orphaned unless the case holds it back, and #1 on feature/1 reads orphaned."""
    scene.github.add(9, "hotfix", "OPEN", labels=["tier:auto"])
    scene.work_item("hotfix")
    scene.open_pull_requests("feature/1")
    case(scene)
    lines = passed(capsys, "--dry-run")
    assert [line.split(":")[0] for line in lines] == ["feature/1"]


def approve_hotfix_whose_task_checks_fail(scene: Scene) -> None:
    """#9 on `hotfix` is at tier human, its worker asked for the yes and exited, and the human then
    said yes. Its gate fails task checks, such as `mergeable`."""
    scene.github.add(9, "hotfix", "OPEN", labels=["tier:human"])
    scene.work_item("hotfix")
    wait_for_the_human_s_yes(scene)
    approve_hotfix(scene)


def test_a_pass_resumes_the_worker_of_an_approved_pr_whose_task_checks_fail(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    approve_hotfix_whose_task_checks_fail(scene)
    assert passed(capsys) == ["hotfix: launched worker 00000001 in lease 2"]
    assert scene.claude.started[0].arguments[-3:-1] == ["--resume", "worker-9"]


def test_a_pass_launches_no_worker_on_a_branch_while_a_delivery_of_its_pr_runs(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The `yesmerge deliver` of #9 runs as this test's own process. Once that process ends, the next
    pass resumes the worker, which carries the open delivery on."""
    approve_hotfix_whose_task_checks_fail(scene)
    insert_a_running_delivery(scene.database, processes.process_table(CALL_TIMEOUT)[0])
    lines = passed(capsys)
    assert lines == [
        f"hotfix: skipped: `yesmerge deliver 9` runs as process {os.getpid()}, and that delivery carries the PR"
    ]
    assert scene.claude.started == []
    scene.database.execute("UPDATE deliveries SET owner_pid = ?", (exited_pid(),))
    assert passed(capsys) == ["hotfix: launched worker 00000001 in lease 2"]


def test_a_pr_whose_worker_waits_is_resumed_once_and_then_held_to_the_relaunch_cap(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The runner's worker of #9 ended its turn at `GATE: waiting` and exited, as a real worker did
    before the runner resumed it 35 times."""
    scene.github.add(9, "hotfix", "OPEN", labels=["tier:auto"])
    scene.work_item("hotfix")
    scene.lease("hotfix", "worker-9", "runner", ended=True)
    scene.respond("worker-9", "Waiting.\nGATE: waiting for #8 to merge")
    assert passed(capsys) == ["hotfix: launched worker 00000001 in lease 2"]
    assert scene.claude.started[0].arguments[-3:-1] == ["--resume", "worker-9"]

    scene.claude.sessions.clear()
    bind_timeout = timedelta(minutes=config.MachineConfig().lease_bind_timeout_minutes)
    past_the_start = utc_text(datetime.now(UTC) - bind_timeout - timedelta(minutes=1))
    scene.database.execute("UPDATE leases SET started_at = ? WHERE id = 2", (past_the_start,))
    (line,) = passed(capsys)
    assert line.startswith("hotfix: skipped: relaunched 1 of 3 times today, next after ")
    assert scene.leases()[-1] == ("hotfix", "00000001-session", "runner", "session-gone")


@pytest.mark.parametrize("labels", [(), (DIRECTION_LABEL,)], ids=["a-backlog-issue", "a-direction-issue"])
def test_a_branch_whose_after_wait_ended_after_its_last_relaunch_starts_at_the_next_pass(
    scene: Scene, capsys: pytest.CaptureFixture[str], labels: tuple[str, ...]
) -> None:
    """The runner's worker of PR #9 of issue #50, which carries `labels`, waits until issue #7 of the
    After line of #50 closes.
    While #7 is open, the pass after a relaunch holds the branch to the hour window. The first pass
    after #7 closes starts the branch, and the pass after that start holds the branch again. Each
    relaunch's worker exits past the bind timeout, and #7 closes between the two relaunches."""
    branch = "backlog/50"
    scene.github.add(9, branch, "OPEN", labels=["tier:auto"])
    scene.file_issue(50, *labels, after=(7,))
    scene.github.issues[7] = ("Issue 7", "")
    scene.github.labels[7] = []
    scene.work_item(branch)
    scene.lease(branch, "worker-9", "runner", ended=True)
    scene.respond("worker-9", "Waiting.\nGATE: waiting for #7 to close")
    assert passed(capsys) == [f"{branch}: launched worker 00000001 in lease 2"]
    past_the_bind = datetime.now(UTC) - timedelta(minutes=config.MachineConfig().lease_bind_timeout_minutes)

    def gone_since(lease_id: int, started: datetime) -> None:
        scene.claude.sessions.clear()
        scene.database.execute("UPDATE leases SET started_at = ? WHERE id = ?", (utc_text(started), lease_id))

    gone_since(2, past_the_bind - timedelta(minutes=3))
    (line,) = passed(capsys)
    assert line.startswith(f"{branch}: skipped: relaunched 1 of 3 times today, next after ")
    scene.github.closed[7] = "completed"
    scene.github.closed_at[7] = past_the_bind - timedelta(minutes=2)
    assert passed(capsys) == [f"{branch}: launched worker 00000002 in lease 3"]
    gone_since(3, past_the_bind - timedelta(minutes=1))
    (line,) = passed(capsys)
    assert line.startswith(f"{branch}: skipped: relaunched 2 of 3 times today, next after ")


@pytest.mark.parametrize(
    ("earlier", "lease_id"), [("worker-9", 3), (None, 2)], ids=["the-earlier-session-that-ran-a-turn", "a-fresh-worker"]
)
def test_a_relaunch_resumes_no_session_whose_launch_failed_before_its_first_turn(  # noqa: PLR0913
    scene: Scene, capsys: pytest.CaptureFixture[str], earlier: str | None, lease_id: int
) -> None:
    """The newest worker of #9, `failed-9`, never ran a turn and wrote no transcript, as a job that
    Claude Code fails with "source session not found" writes none. The relaunch resumes the `earlier`
    session that ran a turn, or without one starts a fresh worker."""
    scene.github.add(9, "hotfix", "OPEN", labels=["tier:auto"])
    scene.work_item("hotfix")
    if earlier is not None:
        scene.lease("hotfix", earlier, "runner", ended=True)
        scene.respond(earlier, "Waiting.\nGATE: waiting for #8 to merge")
    scene.lease("hotfix", "failed-9", "runner", ended=True)
    assert passed(capsys) == [f"hotfix: launched worker 00000001 in lease {lease_id}"]
    assert resumed_session(scene.claude.started[0].arguments) == earlier


@pytest.mark.parametrize("asked", [False, True], ids=["no-question", "a-question-of-the-human"])
def test_the_board_reads_the_last_turn_of_the_newest_session_that_ran_one(
    scene: Scene, capsys: pytest.CaptureFixture[str], asked: bool
) -> None:
    """The worker of #9 ended its turn at a decision for the human, and the relaunch after it never ran
    a turn. The board reads #9 waiting for the human, and the pass launches nothing. A later answer of
    the worker to a question of the human, at `GATE: reply`, leaves the decision standing."""
    scene.github.add(9, "hotfix", "OPEN", labels=["tier:auto"])
    scene.work_item("hotfix")
    scene.lease("hotfix", "worker-9", "runner", ended=True)
    scene.respond("worker-9", "Pick one.\nGATE: decision")
    if asked:
        scene.answer_the_human("worker-9")
    scene.lease("hotfix", "failed-9", "runner", ended=True)
    assert passed(capsys) == ["the pass: no branch waits"]
    assert scene.claude.started == []


#: How long ago the worker of `feature/x` ended its turn in `test_a_pass_stops_...`.
RESTED = timedelta(minutes=40)
#: Why a pass stops that worker when its last turn-end line is `GATE: decision`.
IDLE_AT_A_DECISION = f"idle at GATE: decision for {RESTED // timedelta(minutes=1)} minutes"


@dataclass(frozen=True)
class IdleWorker:
    """The worker of `feature/x` in one case: its turn-end line, how long ago it ended its turn, who
    opened its lease, whether that lease ended, whether it is between turns, how long ago its job
    timeline last moved, if it has one, and how long ago a later turn without a turn-end line ended, if
    one ran."""

    turn_end_line: str
    rested: timedelta = RESTED
    acquired_by: AcquiredBy = "runner"
    lease_ended: bool = False
    between_turns: bool = True
    progress: timedelta | None = None
    later_turn: timedelta | None = None


@pytest.mark.parametrize(
    ("worker", "stopped"),
    [
        (IdleWorker("GATE: decision"), True),
        (IdleWorker("GATE: done", lease_ended=True), True),
        (IdleWorker("GATE: decision", rested=timedelta(minutes=10)), False),
        (IdleWorker("GATE: decision", progress=timedelta(minutes=5)), False),
        (IdleWorker("GATE: decision", later_turn=timedelta(minutes=5)), False),
        (IdleWorker("GATE: decision", between_turns=False), False),
        (IdleWorker("GATE: waiting for CI"), False),
        (IdleWorker("GATE: decision", acquired_by="human"), False),
    ],
    ids=[
        "idle-at-a-decision",
        "idle-at-done",
        "rested-too-short",
        "progress-since-the-turn-end-line",
        "a-later-turn-without-a-turn-end-line",
        "in-a-turn",
        "idle-at-a-wait",
        "a-human-s-session",
    ],
)
def test_a_pass_stops_the_runner_s_worker_idle_at_a_human_stop_or_at_done_for_half_an_hour(  # noqa: PLR0913
    scene: Scene, capsys: pytest.CaptureFixture[str], worker: IdleWorker, stopped: bool
) -> None:
    """The worker of `feature/x`, a branch the board does not show, rests after its turn. The pass
    leaves the worker's lease to the worker's SessionEnd hook, which the fake Claude CLI does not run."""
    scene.lease("feature/x", "worker-x", worker.acquired_by, ended=worker.lease_ended)
    scene.claude.list_session("worker-x", "background", os.getpid(), "work000x")
    if worker.between_turns:
        scene.claude.end_the_turn("worker-x")
    scene.respond("worker-x", f"The brief.\n{worker.turn_end_line}", worker.rested)
    if worker.progress is not None:
        timeline = scene.claude_home / "jobs" / "work000x" / "timeline.jsonl"
        timeline.parent.mkdir(parents=True)
        timeline.write_text(f'{{"at": "{(datetime.now(UTC) - worker.progress).isoformat()}"}}\n')
    if worker.later_turn is not None:
        later = datetime.now(UTC) - worker.later_turn
        write_transcript(scene.claude_home, "worker-x", [response_line("m-later", "m", later, TokenCounts(), "Done.")])
    reason = f"idle at {worker.turn_end_line} for {RESTED // timedelta(minutes=1)} minutes"
    if stopped:
        assert passed(capsys, "--dry-run")[0] == f"feature/x: would stop session worker-x: {reason}"
        assert scene.claude.stopped == []
    stop_lines = [f"feature/x: stopped session worker-x: {reason}"] if stopped else []
    close_lines = (
        [
            'supervisor: feature/x is "no PR, no lease, no worktree": closed its work item as dropped, because it has '
            "no PR, no lease and no worktree"
        ]
        if worker.lease_ended
        else []
    )
    assert passed(capsys) == [*stop_lines, "the pass: no branch waits", *close_lines]
    assert scene.claude.stopped == (["work000x"] if stopped else [])
    assert scene.leases()[-1][3] == ("session-gone" if worker.lease_ended else None)


def test_a_stopped_worker_s_session_end_hook_ends_its_lease_and_the_pass_goes_on(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The SessionEnd hook of the stopped worker ends its lease as `session-end` before `claude stop`
    returns, as the hook of `backlog/300` did on 2026-10-05."""
    scene.lease("feature/x", "worker-x", "runner", ended=False)
    scene.claude.list_session("worker-x", "background", os.getpid(), "work000x")
    scene.claude.end_the_turn("worker-x")
    scene.respond("worker-x", "Pick one.\nGATE: decision", RESTED)

    def end_the_lease_as_the_hook_does(short_id: str) -> None:
        scene.database.execute(
            "UPDATE leases SET ended_at = ?, end_reason = 'session-end' WHERE session_id = ? AND ended_at IS NULL",
            (utc_text(datetime.now(UTC)), "worker-x"),
        )
        scene.database.commit()

    scene.claude.on_stop = end_the_lease_as_the_hook_does
    scene.open_pull_requests("feature/1")
    lines = passed(capsys)
    assert lines[0] == f"feature/x: stopped session worker-x: {IDLE_AT_A_DECISION}"
    assert lines[1] == "feature/1: launched worker 00000001 in lease 2"
    assert scene.leases()[0][3] == "session-end"


def test_a_stop_that_fails_is_printed_and_the_pass_goes_on(scene: Scene, capsys: pytest.CaptureFixture[str]) -> None:
    scene.lease("feature/x", "worker-x", "runner", ended=False)
    scene.claude.list_session("worker-x", "background", os.getpid(), "work000x")
    scene.claude.end_the_turn("worker-x")
    scene.respond("worker-x", "Pick one.\nGATE: decision", RESTED)
    scene.claude.stop_fails = True
    scene.open_pull_requests("feature/1")
    lines = passed(capsys)
    failure = f"could not stop session worker-x, {IDLE_AT_A_DECISION}: `claude stop` exited 1: no such session"
    assert lines[0] == f"feature/x: {failure}"
    assert lines[1] == "feature/1: launched worker 00000001 in lease 2"
    assert scene.leases()[0][3] is None
    assert runner_errors() == [("acme/widget", f"feature/x: {failure}", "ERROR")]


#: How long the worker of #9 in `a_worker_resting_on_pr_9` rests in the case that a pass stops.
RESTED_WITHOUT_A_TURN_END_LINE = timedelta(minutes=40)


def test_a_pass_stops_a_runner_worker_that_rests_half_an_hour_with_no_turn_end_line_and_resumes_it(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The idle stop runs before the launches, so the launch of the same pass resumes the session of #9."""
    a_worker_resting_on_pr_9(scene, RESTED_WITHOUT_A_TURN_END_LINE)
    reason = "idle without a turn-end line for 40 minutes"
    assert passed(capsys, "--dry-run") == [
        f"hotfix: would stop session worker-9: {reason}",
        "hotfix: skipped: has the open lease 1",
    ]
    assert scene.claude.stopped == []

    assert passed(capsys) == [
        f"hotfix: stopped session worker-9: {reason}",
        "hotfix: launched worker 00000001 in lease 2",
    ]
    assert scene.claude.stopped == ["work0009"]
    assert resumed_session(scene.claude.started[0].arguments) == "worker-9"


@pytest.mark.parametrize(
    ("rested", "acquired_by"),
    [(timedelta(minutes=20), "runner"), (RESTED_WITHOUT_A_TURN_END_LINE, "human")],
    ids=["rested-under-half-an-hour", "a-background-session-of-the-human"],
)
def test_a_pass_leaves_a_worker_that_rested_under_half_an_hour_and_a_background_session_of_the_human(  # noqa: PLR0913
    scene: Scene, capsys: pytest.CaptureFixture[str], rested: timedelta, acquired_by: AcquiredBy
) -> None:
    a_worker_resting_on_pr_9(scene, rested, acquired_by)
    assert passed(capsys) == ["hotfix: skipped: has the open lease 1"]
    assert scene.claude.stopped == []


@pytest.mark.parametrize(("resting", "reads"), [(False, (1, 1)), (True, (4, 3))], ids=["no-holder", "a-resting-worker"])
def test_a_dry_run_shares_one_session_list_and_process_table_read_between_the_board_and_the_stops(  # noqa: PLR0913
    scene: Scene,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    resting: bool,
    reads: tuple[int, int],
) -> None:
    """`reads` counts the reads of the session list and of the process table. The board and the stops
    share the read before the stops. The supervisor step reads the list and the table again after the
    launches, and only when a subject has a lease. The launch of the resting worker's branch keeps its
    own fresh reads."""
    read_table = processes.process_table
    table_calls: list[float] = []

    def counted_table(timeout: float) -> list[ProcessRow]:
        table_calls.append(timeout)
        return list(read_table(timeout))

    monkeypatch.setattr(processes, "process_table", counted_table)
    if resting:
        a_worker_resting_on_pr_9(scene, timedelta(minutes=70))
    passed(capsys, "--dry-run")
    assert (scene.claude.list_reads, len(table_calls)) == reads


#: How long the stalled worker of #9 has made no progress.
STALLED_FOR = timedelta(hours=2)


@pytest.mark.parametrize(
    ("turn_end_line", "acquired_by", "stopped"),
    [
        (None, "runner", True),
        ("GATE: done", "resume", True),
        ("GATE: decision", "runner", False),
        (None, "human", False),
    ],
    ids=[
        "without-a-turn-end-line",
        "an-old-resume-after-done",
        "after-a-decision",
        "a-background-session-of-the-human",
    ],
)
def test_a_pass_stops_the_runner_s_stalled_worker_and_relaunches_its_branch_under_the_relaunch_cap(  # noqa: PLR0913
    scene: Scene, capsys: pytest.CaptureFixture[str], turn_end_line: str | None, acquired_by: AcquiredBy, stopped: bool
) -> None:
    """The worker of #9 is in a turn, and its job timeline has been silent for two hours. The pass
    stops it, and the launch that follows relaunches #9, so the relaunch cap counts the relaunch."""
    a_worker_resting_on_pr_9(scene, STALLED_FOR, acquired_by)
    scene.claude.sessions[-1] |= {"status": "busy"}
    if turn_end_line is not None:
        brief = response_line(
            "m-brief", "m", datetime.now(UTC) - STALLED_FOR, TokenCounts(), f"The brief.\n{turn_end_line}"
        )
        write_transcript(scene.claude_home, "worker-9", [brief])
    timeline = scene.claude_home / "jobs" / "work0009" / "timeline.jsonl"
    timeline.parent.mkdir(parents=True)
    timeline.write_text(f'{{"at": "{(datetime.now(UTC) - STALLED_FOR).isoformat()}"}}\n')
    stop = f"hotfix: stopped session worker-9: stalled: no progress for {STALLED_FOR // timedelta(minutes=1)} minutes"
    lines = passed(capsys)
    if not stopped:
        assert stop not in lines
        assert scene.claude.stopped == []
        return
    assert lines[:2] == [stop, "hotfix: launched worker 00000001 in lease 2"]
    assert scene.claude.stopped == ["work0009"]
    assert scene.leases()[-1][2] == "runner"


def test_the_backlog_auto_start_starts_the_oldest_issue_comments_on_it_and_stops_at_the_daily_cap(
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    """A human works on #41, #42 carries the hold label, and #43 and #44
    wait, one with each tier label. A human's start counts toward no daily cap. At the cap, the pass
    passes over every backlog issue in one line."""
    change_settings("acme/widget", {"daily_cap": 2})
    for number in range(41, 45):
        scene.file_issue(number)
    scene.github.labels[42].append(HOLD_LABEL)
    scene.github.add(90, "feature", "MERGED")
    scene.lease("backlog/41", "human-41", "human", ended=False)
    scene.claude.list_session("human-41", "interactive", os.getpid())
    assert passed(capsys) == ["backlog/43: launched worker 00000001 in lease 2"]
    assert scene.github.comments == [(43, "Started automatically: worker on branch backlog/43.")]
    assert passed(capsys) == ["backlog/44: launched worker 00000002 in lease 3"]
    scene.file_issue(46)
    scene.file_issue(47, after=(90,))
    midnight = local_time(next_local_day_start(datetime.now(UTC)))
    assert passed(capsys) == [
        f"the pass: passes over the backlog issues: {DAILY_CAP_REACHED}: 2 of 2 starts today opened a PR or still run, next after {midnight}",
        "the pass: no branch waits",
    ]
    assert [number for number, _ in scene.github.comments] == [43, 44]
    untiered = (
        "SELECT count(*) FROM tier_changes JOIN work_items ON work_items.id = work_item_id WHERE branch IN (?, ?)"
    )
    assert scene.database.execute(untiered, ("backlog/43", "backlog/44")).fetchone() == (0,)
    assert fake_desktop.banners == []


def test_at_the_daily_cap_a_pass_starts_an_urgent_issue_and_passes_over_the_others(
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    change_settings("acme/widget", {"daily_cap": 1})
    scene.file_issue(43)
    assert passed(capsys) == ["backlog/43: launched worker 00000001 in lease 1"]
    scene.file_issue(44)
    scene.file_issue(45)
    scene.github.labels[45].append(URGENT_LABEL)
    assert passed(capsys) == ["backlog/45: launched worker 00000002 in lease 2"]
    midnight = local_time(next_local_day_start(datetime.now(UTC)))
    assert passed(capsys) == [
        f"the pass: passes over the backlog issues: {DAILY_CAP_REACHED}: 2 of 1 starts today opened a PR or still run, next after {midnight}",
        "the pass: no branch waits",
    ]


def test_a_pass_and_a_launch_follow_the_daily_cap_that_the_human_chose_on_the_dashboard(
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    scene.file_issue(43)
    change_settings("acme/widget", {"daily_cap": 0})
    assert DAILY_CAP_REACHED in passed(capsys)[0]
    with pytest.raises(YesMergeError, match="0 of 0 starts today"):
        runner.launch_in(scene.checkout, "backlog/43", None)
    change_settings("acme/widget", {"daily_cap": 2})
    assert passed(capsys) == ["backlog/43: launched worker 00000001 in lease 1"]
    scene.file_issue(44)
    assert passed(capsys) == ["backlog/44: launched worker 00000002 in lease 2"]


def test_many_branches_that_wait_for_the_human_hold_no_backlog_start(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """A human works on issue #60 at tier human, and the pass starts issue #61, which carries the
    label of tier human, with the prompt that names each merged item of its After line."""
    scene.github.add(90, "feature", "MERGED")
    human = Intake(tier="human", criterion="significant changes in the UI")
    scene.lease("backlog/60", "human-60", "human", ended=False, intake=human)
    scene.claude.list_session("human-60", "interactive", os.getpid())
    scene.file_issue(60)
    scene.file_issue(61, after=(90,))
    assert passed(capsys) == ["backlog/61: launched worker 00000001 in lease 2"]
    assert "- #90 merged" in scene.claude.started[-1].arguments[-1]


def test_a_backlog_issue_waits_for_every_item_of_its_after_line_while_the_item_is_open(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """Issue #50 and issue #51 wait for issue #52 and PR #91. Issue #52 carries the hold label. Merged
    PR #91 releases issue #51, and issue #52, closed as not planned, releases issue #50. The worker
    prompt marks the dropped item undone. The pass starts the oldest issue first, one a pass."""
    scene.github.add(91, "feature", "OPEN")
    scene.file_issue(50, after=(52, 91))
    scene.file_issue(51, after=(91,))
    scene.file_issue(52)
    scene.github.labels[52].append(HOLD_LABEL)
    assert not [line for line in passed(capsys) if line.startswith("backlog/")]
    scene.github.add(91, "feature", "MERGED")
    assert passed(capsys) == ["backlog/51: launched worker 00000001 in lease 1"]
    assert not [line for line in passed(capsys) if line.startswith("backlog/")]
    scene.github.closed[52] = "not_planned"
    assert passed(capsys) == ["backlog/50: launched worker 00000002 in lease 2"]
    assert "- #52 undone: closed as not planned\n- #91 merged" in scene.claude.started[-1].arguments[-1]


@pytest.mark.parametrize("item_state", ["CLOSED", None], ids=["pr-closed-without-a-merge", "not-on-github"])
def test_a_backlog_issue_starts_once_its_after_line_names_an_item_that_ended_without_its_work(
    scene: Scene, capsys: pytest.CaptureFixture[str], item_state: PullRequestState | None
) -> None:
    """Issue #50 names #77: a PR that closed without a merge, or a number that GitHub does not hold.
    The pass starts the issue, and the worker prompt marks the item undone."""
    if item_state is not None:
        scene.github.add(77, "feature", item_state)
    scene.file_issue(50, after=(77,))
    assert passed(capsys) == ["backlog/50: launched worker 00000001 in lease 1"]
    assert "- #77 undone: " in scene.claude.started[-1].arguments[-1]


def test_a_strangers_open_issue_keeps_its_tier_label_and_holds_back_an_issue_that_names_it(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """Stranger's issue #50 carries a tier label, and backlog issue #51 names #50 in its After line.
    The pass keeps the label, says why, and starts no worker on either issue until #50 closes."""
    scene.github.issues[50] = (github.STRANGER_TEXT, github.STRANGER_TEXT)
    scene.github.labels[50] = ["tier:human"]
    scene.github.strangers.add(50)
    scene.file_issue(51, after=(50,))
    lines = passed(capsys)
    assert "#50: leaves its tier label: a stranger's issue never joins the backlog" in lines
    assert scene.github.labels[50] == ["tier:human"]
    assert not [line for line in lines if line.startswith(("backlog/50", "backlog/51: launched"))]
    scene.github.closed[50] = "completed"
    assert passed(capsys) == ["backlog/51: launched worker 00000001 in lease 1"]


def test_a_pass_replaces_the_tier_labels_of_an_open_issue_with_the_mark_before_it_reads_the_backlog(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """An older filer opened issue #50 with a tier label and without the mark.
    Issue #51 carries the mark, both tier labels and another label. Open PR #9 keeps its tier label.
    A dry run writes nothing. The pass that replaces the labels starts issue #50."""
    scene.github.add(9, "hotfix", "OPEN", labels=["tier:auto"])
    scene.github.issues[50] = ("Issue 50", item_body(ItemText(why="because", where="a.py", source="a test")))
    scene.github.labels[50] = ["tier:human"]
    scene.file_issue(51, "tier:auto", "cleanup", "tier:human")
    before = {number: list(scene.github.labels[number]) for number in (9, 50, 51)}
    replaced = "tier:human with the label backlog", "tier:auto, tier:human with the label backlog"
    dry_run = [line for line in passed(capsys, "--dry-run") if line.startswith("#")]
    assert dry_run == [f"#50: would replace {replaced[0]}", f"#51: would replace {replaced[1]}"]
    assert {number: scene.github.labels[number] for number in before} == before
    lines = passed(capsys)
    assert [line for line in lines if line.startswith("#")] == [
        f"#50: replaced {replaced[0]}",
        f"#51: replaced {replaced[1]}",
    ]
    assert "backlog/50: launched worker 00000002 in lease 2" in lines
    assert {number: scene.github.labels[number] for number in before} == {
        9: ["tier:auto"],
        50: [BACKLOG_LABEL],
        51: [BACKLOG_LABEL, "cleanup"],
    }
    assert not [line for line in passed(capsys) if line.startswith("#")]


def test_a_pass_reads_the_open_items_once_for_the_tier_labels_and_the_after_lines(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #50 waits for open PR #91, so its After line needs the open items too."""
    scene.github.add(91, "feature", "OPEN")
    scene.file_issue(50, after=(91,))
    reads: list[str] = []

    def open_items(repo: str, timeout: float) -> list[OpenItem]:
        reads.append(repo)
        return scene.github.open_items(repo, timeout)

    monkeypatch.setattr(github, "open_items", open_items)
    assert not [line for line in passed(capsys) if line.startswith("backlog/")]
    assert reads == ["acme/widget"]


def test_one_worker_starts_for_the_file_of_two_direction_issues_and_the_issues_on_the_file_wait(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """Direction issues #60 and #61 both name `a.py`, as two commands that
    filed at the same moment leave them. Issue #62 names `a.py` too. The pass starts #60
    alone, and #62 waits with a throttled note that names the file. Once #60 closes by `yesmerge
    challenge close`, and #61 by a close on GitHub, the next pass starts #62 and writes no failed note
    for #60."""
    for number, labels in (
        (60, ["direction", BACKLOG_LABEL]),
        (61, ["direction", BACKLOG_LABEL]),
        (62, [BACKLOG_LABEL]),
    ):
        scene.github.issues[number] = (
            f"Issue {number}",
            item_body(ItemText(why="because", where="a.py", source="issue-count")),
        )
        scene.github.labels[number] = labels
    assert passed(capsys) == [
        "backlog/60: launched worker 00000001 in lease 1",
        "backlog/62: waits while direction issue #60 checks a.py",
    ]
    assert "direction issue #60" in scene.claude.started[-1].arguments[-1]
    note = find_launch_note(scene.database, 1, "backlog/62")
    assert note is not None
    assert (note.kind, note.reason) == ("throttled", "waits while direction issue #60 checks a.py")
    assert main(["challenge", "close", "60", "--note", "keep: the issues are ordinary work"]) == 0
    scene.github.closed[61] = "not_planned"
    assert passed(capsys) == ["backlog/62: launched worker 00000002 in lease 2"]
    assert find_launch_note(scene.database, 1, "backlog/62") is None
    outcomes = dict(scene.database.execute("SELECT branch, outcome FROM work_items").fetchall())
    assert outcomes["backlog/60"] == "resolved"


def test_a_pass_prints_the_seconds_of_each_step_project_and_launch_and_no_skip_of_an_older_note(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """fix/old carries a throttled note from before the pass, whose skip an earlier pass printed."""
    scene.open_pull_requests("feature/1")
    scene.note("fix/old", "throttled")
    out = printed(capsys)
    timed = [re.sub(r"\d+\.\d s", "N s", match[0][6:]) for line in out if (match := re.match(r"^\d\d:\d\d .*$", line))]
    for line in (
        "the sweep: took N s",
        "the pacing: took N s",
        "feature/1: launched worker 00000001 in lease 1; took N s",
        "the pass: acme/widget took N s",
    ):
        assert line in timed
    assert not [line for line in out if line.startswith("skipped the launch note of fix/old")]


def test_the_hand_off_runs_a_pass(scene: Scene, capsys: pytest.CaptureFixture[str]) -> None:
    scene.open_pull_requests("feature/1")
    runner_pass.hand_off(7, "feature/7")
    assert any(
        "feature/1: launched worker 00000001 in lease 1; took " in line for line in capsys.readouterr().out.splitlines()
    )


@pytest.mark.usefixtures("scene")
@pytest.mark.parametrize(
    "run", [lambda: main(["runner", "pass"]), lambda: runner_pass.hand_off(7, "feature/7")], ids=["pass", "hand-off"]
)
def test_a_pass_that_fails_outside_its_steps_and_projects_prints_and_logs_one_line(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, run: Callable[[], object]
) -> None:
    def failing_list(connection: sqlite3.Connection) -> list[object]:
        raise YesMergeError("the database is locked")

    monkeypatch.setattr(runner_pass, "list_projects", failing_list)
    run()
    assert capsys.readouterr().err == "yesmerge: the pass failed: the database is locked\n"
    assert runner_errors() == [(None, "the pass failed: the database is locked", "ERROR")]


def test_a_machine_config_that_the_pass_cannot_read_is_printed_and_logged(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "config.toml").write_text("worker_cap = 0\n")
    assert main(["runner", "pass"]) == 1
    assert capsys.readouterr().err.startswith("yesmerge: the pass failed: ")
    [(project, error, level)] = runner_errors()
    assert (project, level) == (None, "ERROR")
    assert error.startswith("the pass failed: ")


@pytest.fixture
def run_the_pass_with_a_closed_reader(monkeypatch: pytest.MonkeyPatch) -> Callable[[], int]:
    """A run of the program `yesmerge runner pass` whose standard output and standard error are pipes
    without a reader. The run sets the two streams itself, because pytest sets its own streams again
    between a fixture and its test. Standard error writes each line at once, as Python opens it."""

    def run() -> int:
        monkeypatch.setattr(sys, "argv", ["yesmerge", "runner", "pass"])
        for name, buffering in (("stdout", -1), ("stderr", 1)):
            read_end, write_end = os.pipe()
            os.close(read_end)
            stream = os.fdopen(write_end, "w", buffering, encoding="utf-8")
            monkeypatch.setattr(sys, name, stream)
            monkeypatch.setattr(sys, f"__{name}__", stream)
        return entry.main()

    return run


def test_a_pass_whose_reader_closed_the_pipe_still_launches_and_logs_no_error_of_the_pipe(  # noqa: PLR0913 -- one fixture that bundles the four would serve only this test
    scene: Scene, tmp_path: Path, make_repository: MakeRepository, run_the_pass_with_a_closed_reader: Callable[[], int]
) -> None:
    """`yesmerge runner pass 2>&1 | head -5`, after `head` ended. The project acme/second fails, so the
    pass also prints to standard error."""
    scene.open_pull_requests("feature/1")
    add_checkout(tmp_path, make_repository, "acme/second", '[runner]\nworker_model = "exit 3"\n')
    change_settings("acme/second", {"runner_enabled": True})
    assert run_the_pass_with_a_closed_reader() == 1
    assert len(scene.claude.started) == 1
    [(project, error, _)] = runner_errors()
    assert project == "acme/second"
    assert "Broken pipe" not in error


#: The `after` line of each sub-issue of #40 beside #50, in the case where some of them waited for #50.
_WAITING_SIBLINGS = {51: (50,), 52: (50, 53), 54: (), 55: (50,), 56: (50, 57), 58: (50, 9)}
#: A parent of #50 in another repository than the project's `acme/widget`.
_GADGET_PLAN = IssueReference(repo="acme/gadget", number=40)


@pytest.mark.parametrize(
    ("parent", "afters", "outside", "printed"),
    [
        (40, _WAITING_SIBLINGS, (), "Plan #40: #60 unblocked #51, #56, #58"),
        (40, _WAITING_SIBLINGS, (51,), "Plan #40: #60 unblocked #56, #58"),
        (40, {54: ()}, (), "Plan #40: #60 unblocked nothing else"),
        (_GADGET_PLAN, _WAITING_SIBLINGS, (51,), "Plan acme/gadget#40: #60 unblocked #56, #58"),
        (None, _WAITING_SIBLINGS, (), None),
    ],
    ids=[
        "siblings-that-waited",
        "a-sibling-of-another-repository",
        "no-sibling-waited",
        "a-parent-of-another-repository",
        "no-parent",
    ],
)
def test_the_hand_off_prints_the_sub_issues_that_the_merge_unblocked(  # noqa: PLR0913
    scene: Scene,
    capsys: pytest.CaptureFixture[str],
    parent: int | IssueReference | None,
    afters: dict[int, tuple[int, ...]],
    outside: tuple[int, ...],
    printed: str | None,
) -> None:
    """PR #60 of `backlog/50` merged, and issue #50 closed. With `_WAITING_SIBLINGS` under #40, the
    merge unblocks #51, whose `after` line names #50 alone, #56, whose line also names #57, which closed
    as not planned, and #58, whose line also names the merged PR #9. The merge leaves #52 waiting for
    the open issue #53. #54 names no item, and #55 closed already. A sibling in `outside` lies in another
    repository, whose `after` line names #50 of that repository and not this #50. A parent of
    another repository, `_GADGET_PLAN`, lists its sub-issues there and is named with its repository.
    A parent whose sub-issues wait for nothing prints `nothing else`, and an issue without a parent
    prints no line."""
    scene.github.add(60, "backlog/50", "MERGED")
    scene.github.add(9, "other", "MERGED")
    scene.file_issue(50)
    scene.github.closed[50] = "completed"
    for number, after in {**afters, 53: (), 57: ()}.items():
        scene.file_issue(number, after=after)
    scene.github.closed |= {55: "completed", 57: "not_planned"}
    scene.github.repositories |= dict.fromkeys([50, *afters], "acme/widget")
    scene.github.repositories |= dict.fromkeys(outside, "acme/gadget")
    if isinstance(parent, IssueReference):
        scene.github.outside_parents |= dict.fromkeys([50, *afters], parent)
    elif parent is not None:
        scene.github.parents |= dict.fromkeys([50, *afters], parent)
    runner_pass.hand_off(60, "backlog/50")
    plan_lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("Plan ")]
    assert plan_lines == ([] if printed is None else [printed])


def test_a_failed_print_of_the_sub_issues_still_runs_the_pass(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreachable(repo: str, number: int, timeout: float) -> list[ListedIssue]:
        raise YesMergeError("GitHub cannot be reached")

    monkeypatch.setattr(github, "sub_issues", unreachable)
    scene.open_pull_requests("feature/1")
    scene.github.add(60, "backlog/50", "MERGED")
    scene.file_issue(50)
    scene.github.parents[50] = 40
    scene.github.closed[50] = "completed"
    runner_pass.hand_off(60, "backlog/50")
    captured = capsys.readouterr()
    assert captured.err == "could not print the sub-issues that #60 unblocked: GitHub cannot be reached\n"
    assert runner_errors() == [
        (None, "could not print the sub-issues that #60 unblocked: GitHub cannot be reached", "ERROR")
    ]
    assert any("feature/1: launched worker 00000001 in lease 1; took " in line for line in captured.out.splitlines())


def test_a_worker_model_command_that_fails_refuses_a_pass_and_a_dry_run_names_it(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    scene.open_pull_requests("feature/1")
    config_file = scene.checkout / "yesmerge.toml"
    config_file.write_text(config_file.read_text().replace('"echo claude-opus-5-5"', '"exit 3"'))
    assert main(["runner", "pass"]) == 1
    assert "step [runner] worker_model (`exit 3`) exited 3" in capsys.readouterr().err
    assert scene.claude.started == []
    [(project, error, level)] = runner_errors()
    assert (project, level) == ("acme/widget", "ERROR")
    assert "step [runner] worker_model (`exit 3`) exited 3" in error
    lines = passed(capsys, "--dry-run")
    assert len(runner_errors()) == 1
    assert lines[0].startswith("the pass: a pass would refuse every launch: step [runner] worker_model (`exit 3`)")
    assert lines[1] == "feature/1: would open a lease for the runner"


@pytest.mark.usefixtures("scene")
@pytest.mark.parametrize(
    ("error", "printed", "logged_start"),
    [
        (
            YesMergeError("`gh api` exited 1: HTTP 502"),
            "`gh api` exited 1: HTTP 502",
            "`gh api` exited 1: HTTP 502",
        ),
        (
            KeyError("source"),
            f"{runner_pass.UNEXPECTED_FAILURE}: KeyError: 'source'",
            f"{runner_pass.UNEXPECTED_FAILURE}:\nTraceback (most recent call last):\n",
        ),
    ],
)
def test_a_failure_of_the_health_step_is_printed_and_logged_and_fails_nothing(  # noqa: PLR0913
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    printed: str,
    logged_start: str,
) -> None:
    def failing(run: object, *, dry_run: bool) -> None:
        raise error

    monkeypatch.setattr(runner_pass, "monitor", failing)
    assert main(["runner", "pass"]) == 0
    assert any(line.endswith(f"health: failed: {printed}") for line in capsys.readouterr().out.splitlines())
    project, logged, level = runner_errors()[-1]
    assert (project, level) == ("acme/widget", "ERROR")
    assert logged.startswith(f"the health monitor failed: {logged_start}")
