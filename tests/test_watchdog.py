"""The runner watchdog: the heartbeat that only the scheduled runner
job writes, and the one restart and the one notice of each stale heartbeat time."""

import re
import shlex
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import FakeDesktop, FakeSlack, MakeRepository, change_settings
from runner_error_lines import runner_errors

from yesmerge.cli import main, runner_pass, watchdog
from yesmerge.cli.service import RUNNER_LABEL
from yesmerge.cli.watchdog import (
    CHECK_INTERVAL,
    HEARTBEAT_FILE_NAME,
    NOTICE_ITEM_KEY,
    RESTART_DID_NOT_HELP_KEY,
    STATE_FILE_NAME,
    WatchdogState,
    check_heartbeat,
    is_stale,
    stale_after,
)
from yesmerge.config import MachineConfig
from yesmerge.domain.display import local_time
from yesmerge.domain.runner import PASS_INTERVAL, PASS_LAUNCH_BUDGET, PASS_TAIL
from yesmerge.models import YesMergeError
from yesmerge.origins import launchd
from yesmerge.origins.launchd import SERVICE_NAME_VARIABLE
from yesmerge.project.templates import write_template_files
from yesmerge.store.connection import open_database
from yesmerge.store.notice_clocks import find_notice_clock
from yesmerge.store.projects import add_project, project_of_repo

NOW = datetime(2026, 10, 7, 12, 0, tzinfo=UTC)
#: A dashboard that started long before `NOW`, so a missing heartbeat is stale.
LONG_RUNNING = NOW - timedelta(hours=1)
#: The launchd domain of the jobs, which `launchd.gui_domain` reads from the user id. The tests run
#: launchd's code on every platform, and Windows has no user id.
GUI_DOMAIN = "gui/501"
KICKSTART = ("launchctl", "kickstart", "-k", f"{GUI_DOMAIN}/{RUNNER_LABEL}")


class FakeLaunchctl:
    """The `launchctl` calls of a test, or a failing `launchctl` when `fails` is set."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.fails = False

    def run(self, command: Sequence[str], timeout: float) -> str:
        self.calls.append(tuple(command))
        if self.fails:
            raise YesMergeError("`launchctl kickstart` exited 113: Could not find service")
        return ""


@pytest.fixture
def fake_launchctl(monkeypatch: pytest.MonkeyPatch) -> FakeLaunchctl:
    fake = FakeLaunchctl()
    monkeypatch.setattr(launchd, "run", fake.run)
    monkeypatch.setattr(launchd, "gui_domain", lambda: GUI_DOMAIN)
    return fake


@pytest.fixture
def home_project(tmp_path: Path, make_repository: MakeRepository) -> None:
    """The default home repository, registered, whose project sends the notice."""
    checkout = make_repository(tmp_path / "yesmerge", None)
    write_template_files(checkout)
    with open_database() as connection:
        add_project(connection, MachineConfig().supervisor.home_repository, checkout)


def write_beside_database(temporary_state: Path, file_name: str, text: str) -> None:
    temporary_state.parent.mkdir(exist_ok=True)
    (temporary_state.parent / file_name).write_text(text, encoding="utf-8")


def write_heartbeat_at(temporary_state: Path, moment: datetime, duration: str = "\nthe pass took 1.0 s\n") -> None:
    """The heartbeat of a pass that ended at `moment`, then `duration`, which an older pass left out."""
    write_beside_database(temporary_state, HEARTBEAT_FILE_NAME, f"{moment.isoformat()}{duration}")


def kept_state(temporary_state: Path) -> WatchdogState | None:
    path = temporary_state.parent / STATE_FILE_NAME
    return WatchdogState.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else None


def notice_text(last_pass: str) -> str:
    return f"The heartbeat of the runner job {RUNNER_LABEL} {last_pass}, so the watchdog restarted the job"


def no_job_check(now: datetime, timeout: float) -> str:
    """The job check of a pass of the runner job, which these tests leave out."""
    return ""


@pytest.mark.parametrize(
    ("service_name", "writes"),
    [(RUNNER_LABEL, True), ("com.yesmerge.dashboard", False), (None, False)],
    ids=["the-runner-job", "another-job", "unset"],
)
def test_only_a_pass_of_the_scheduled_runner_job_writes_the_heartbeat(  # noqa: PLR0913
    temporary_state: Path, monkeypatch: pytest.MonkeyPatch, service_name: str | None, writes: bool
) -> None:
    if service_name is None:
        monkeypatch.delenv(SERVICE_NAME_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(SERVICE_NAME_VARIABLE, service_name)
    monkeypatch.setattr(runner_pass, "check_the_jobs", no_job_check)
    before = datetime.now(UTC)
    assert main(["runner", "pass"]) == 0
    heartbeat = temporary_state.parent / HEARTBEAT_FILE_NAME
    assert heartbeat.exists() == writes
    if writes:
        ended, took = heartbeat.read_text(encoding="utf-8").splitlines()
        assert before <= datetime.fromisoformat(ended) <= datetime.now(UTC)
        assert re.fullmatch(r"the pass took \d+\.\d s", took)


@pytest.mark.parametrize(
    ("failing_step", "writes"),
    [("close_launch_blocks", False), ("_pass_project", True)],
    ids=["the-pass-crashes", "one-project-fails"],
)
@pytest.mark.usefixtures("home_project", "fake_github")
def test_a_scheduled_pass_writes_the_heartbeat_when_it_ends_and_not_when_it_crashes(  # noqa: PLR0913
    temporary_state: Path, monkeypatch: pytest.MonkeyPatch, failing_step: str, writes: bool
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise YesMergeError(f"{failing_step} failed")

    monkeypatch.setenv(SERVICE_NAME_VARIABLE, RUNNER_LABEL)
    monkeypatch.setattr(runner_pass, "check_the_jobs", no_job_check)
    monkeypatch.setattr(runner_pass, failing_step, fail)
    assert main(["runner", "pass"]) == 1
    assert (temporary_state.parent / HEARTBEAT_FILE_NAME).exists() == writes


@pytest.mark.parametrize(
    ("missing", "short_by", "stale"),
    [
        (False, timedelta(seconds=1), False),
        (False, timedelta(), True),
        (True, timedelta(seconds=1), False),
        (True, timedelta(), True),
    ],
    ids=["a-second-short-of-stale", "stale", "missing-on-a-new-dashboard", "missing-after-the-stale-limit"],
)
@pytest.mark.usefixtures("temporary_state")
def test_a_heartbeat_is_stale_from_the_stale_limit_and_a_missing_one_once_the_dashboard_ran_that_long(
    missing: bool, short_by: timedelta, stale: bool
) -> None:
    moment = NOW - stale_after() + short_by
    if missing:
        assert is_stale(None, moment, NOW) == stale
    else:
        assert is_stale(moment, LONG_RUNNING, NOW) == stale


def write_project(make_repository: MakeRepository, checkout: Path, toml: str) -> Path:
    """A primary checkout whose `yesmerge.toml` holds `toml`."""
    repository = make_repository(checkout, None)
    (repository / "yesmerge.toml").write_text(toml, encoding="utf-8")
    return repository


@pytest.mark.usefixtures("temporary_state")
def test_the_stale_limit_adds_the_launch_budget_and_the_longest_setup_of_a_project_whose_runner_is_on(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    """The runner of acme/long is off, acme/broken holds no valid `yesmerge.toml`, and the
    `yesmerge.toml` of acme/locked cannot be read, so none of the three counts. The runner of every
    other project is on."""
    assert stale_after() == PASS_INTERVAL + PASS_LAUNCH_BUDGET + PASS_TAIL
    steps = '[setup]\nsteps = [{{ name = "sync", run = "uv sync", timeout = "{0}" }}, {{ name = "b", run = "b", timeout = "2m" }}]\n'
    projects = {
        "acme/widget": steps.format("10m"),
        "acme/small": steps.format("1m"),
        "acme/long": steps.format("1h"),
        "acme/broken": "[runner\n",
        "acme/locked": steps.format("1h"),
    }
    with open_database() as connection:
        for repo, toml in projects.items():
            add_project(connection, repo, write_project(make_repository, tmp_path / repo, toml))
    for repo in projects.keys() - {"acme/long"}:
        change_settings(repo, {"runner_enabled": True})
    # A folder in place of the file makes its read fail on every platform. Windows keeps a file readable
    # whatever its mode.
    locked = tmp_path / "acme/locked" / "yesmerge.toml"
    locked.unlink()
    locked.mkdir()
    assert stale_after() == PASS_INTERVAL + PASS_LAUNCH_BUDGET + timedelta(minutes=12) + PASS_TAIL


@pytest.mark.usefixtures("home_project")
def test_a_stale_heartbeat_draws_one_restart_and_one_notice_across_a_dashboard_restart(  # noqa: PLR0913
    temporary_state: Path,
    fake_launchctl: FakeLaunchctl,
    fake_desktop: FakeDesktop,
    fake_slack: FakeSlack,
    capsys: pytest.CaptureFixture[str],
) -> None:
    last_pass = NOW - timedelta(minutes=20)
    write_heartbeat_at(temporary_state, last_pass)
    check_heartbeat(LONG_RUNNING, NOW)
    text = notice_text(f"was last written at {local_time(last_pass)}")
    item_key = f"{NOTICE_ITEM_KEY}:{last_pass.isoformat()}"
    assert capsys.readouterr().out.splitlines() == [text, f"{item_key}: sent the banner and the Slack line"]
    assert kept_state(temporary_state) == WatchdogState(
        heartbeat=last_pass, restarted=True, notified=True, restarted_at=NOW
    )
    # A restarted dashboard starts again from `watchdog.json`.
    check_heartbeat(NOW, NOW + CHECK_INTERVAL)
    assert fake_launchctl.calls == [KICKSTART]
    stale = f"the heartbeat of the runner job {RUNNER_LABEL} was last written at {local_time(last_pass)}"
    assert runner_errors() == [(None, f"{stale}, so the watchdog restarted the job", "ERROR")]
    assert fake_desktop.banners == fake_slack.lines == [text]
    with open_database() as connection:
        assert find_notice_clock(connection, 1, item_key) is not None


@pytest.mark.usefixtures("temporary_state", "fake_launchctl")
def test_a_machine_that_never_registered_the_home_repository_sends_the_notice_through_its_project(
    tmp_path: Path, make_repository: MakeRepository, fake_desktop: FakeDesktop
) -> None:
    checkout = make_repository(tmp_path / "widget", None)
    write_template_files(checkout)
    with open_database() as connection:
        add_project(connection, "acme/widget", checkout)
    check_heartbeat(LONG_RUNNING, NOW)
    assert fake_desktop.banners == [notice_text("is missing")]


@pytest.mark.usefixtures("home_project")
def test_a_heartbeat_that_moves_clears_the_state_and_its_next_stall_within_the_hour_draws_both_again(
    temporary_state: Path, fake_launchctl: FakeLaunchctl, fake_desktop: FakeDesktop
) -> None:
    check_heartbeat(LONG_RUNNING, NOW)
    assert kept_state(temporary_state) == WatchdogState(heartbeat=None, restarted=True, notified=True, restarted_at=NOW)
    write_heartbeat_at(temporary_state, NOW)
    check_heartbeat(LONG_RUNNING, NOW + CHECK_INTERVAL)
    assert kept_state(temporary_state) is None
    check_heartbeat(LONG_RUNNING, NOW + stale_after())
    assert kept_state(temporary_state) == WatchdogState(
        heartbeat=NOW, restarted=True, notified=True, restarted_at=NOW + stale_after()
    )
    assert fake_launchctl.calls == [KICKSTART, KICKSTART]
    assert fake_desktop.banners == [
        notice_text("is missing"),
        notice_text(f"was last written at {local_time(NOW)}"),
    ]


@pytest.mark.parametrize("duration", ["\nthe pass took 1.0 s\n", ""], ids=["with-the-duration", "a-one-line-heartbeat"])
@pytest.mark.usefixtures("home_project")
def test_a_fresh_heartbeat_draws_nothing(temporary_state: Path, fake_launchctl: FakeLaunchctl, duration: str) -> None:
    write_heartbeat_at(temporary_state, NOW - timedelta(minutes=5), duration)
    check_heartbeat(LONG_RUNNING, NOW)
    assert fake_launchctl.calls == []
    assert kept_state(temporary_state) is None


@pytest.mark.usefixtures("home_project")
def test_a_failed_restart_still_sends_the_notice_and_names_the_failure(  # noqa: PLR0913
    temporary_state: Path,
    fake_launchctl: FakeLaunchctl,
    fake_desktop: FakeDesktop,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_launchctl.fails = True
    check_heartbeat(LONG_RUNNING, NOW)
    with open_database() as connection:
        primary_checkout = project_of_repo(connection, MachineConfig().supervisor.home_repository).primary_checkout
    assert fake_desktop.banners == [
        f"The heartbeat of the runner job {RUNNER_LABEL} is missing, and the watchdog's restart of the job "
        "failed, as the dashboard's log says"
    ]
    assert capsys.readouterr().err.splitlines() == [
        f"yesmerge: the runner watchdog could not restart {RUNNER_LABEL}: "
        "`launchctl kickstart` exited 113: Could not find service",
        "watchdog:runner:missing: found no Slack webhook in SLACK_YESMERGE_WEBHOOK_URL, so the notice reaches no"
        f" Slack channel; `yesmerge doctor --project {shlex.quote(str(primary_checkout))}` shows each Slack variable that it finds",
    ]
    assert kept_state(temporary_state) == WatchdogState(heartbeat=None, restarted=False, notified=True)
    assert runner_errors() == [
        (
            None,
            f"the heartbeat of the runner job {RUNNER_LABEL} is missing, and the watchdog could not restart the job: "
            "`launchctl kickstart` exited 113: Could not find service",
            "CRITICAL",
        )
    ]


@pytest.mark.usefixtures("home_project")
def test_a_failed_send_is_sent_again_by_the_next_check_with_no_second_restart(
    temporary_state: Path, fake_launchctl: FakeLaunchctl, fake_desktop: FakeDesktop
) -> None:
    fake_desktop.fails = True
    check_heartbeat(LONG_RUNNING, NOW)
    assert kept_state(temporary_state) == WatchdogState(
        heartbeat=None, restarted=True, notified=False, restarted_at=NOW
    )
    fake_desktop.fails = False
    check_heartbeat(LONG_RUNNING, NOW + CHECK_INTERVAL)
    check_heartbeat(LONG_RUNNING, NOW + 2 * CHECK_INTERVAL)
    assert kept_state(temporary_state) == WatchdogState(heartbeat=None, restarted=True, notified=True, restarted_at=NOW)
    assert fake_desktop.banners == [notice_text("is missing")]
    assert fake_launchctl.calls == [KICKSTART]


#: Two crashes of a pass in the runner job's error log, with a line of the sweep between them, and a
#: blank line in the newer traceback.
CRASHES = (
    "Traceback (most recent call last):\n"
    '  File "runner_pass.py", line 1, in run\n'
    "KeyError: 'old'\n"
    "yesmerge: msoikis/devcycle: the sweep failed\n"
    "Traceback (most recent call last):\n"
    '  File "runner_pass.py", line 2, in run\n'
    "    close_launch_blocks()\n"
    "\n"
    "sqlite3.OperationalError: no such column: started\n"
)


def error_log_path(temporary_state: Path) -> Path:
    """The runner job's `runner.err.log` in the logs folder beside the database."""
    return temporary_state.parent / "logs" / "runner.err.log"


def write_error_log(temporary_state: Path, text: str | None) -> Path:
    """The runner job's `runner.err.log`, holding `text`, or no log for None."""
    error_log = error_log_path(temporary_state)
    if text is not None:
        error_log.parent.mkdir(parents=True, exist_ok=True)
        error_log.write_text(text, encoding="utf-8")
    return error_log


def did_not_help_text(last_pass: str, traceback: str) -> str:
    return (
        f"The watchdog's restart of the runner job {RUNNER_LABEL} at {local_time(NOW)} did not help: no pass "
        f"has written the heartbeat since, and the heartbeat {last_pass}. {traceback}"
    )


@pytest.mark.parametrize(
    ("log_text", "traceback"),
    [
        (CRASHES, "The newest traceback of {log} ends with: sqlite3.OperationalError: no such column: started"),
        (
            "yesmerge: msoikis/devcycle: the sweep failed\nTraceback (most recent call last):\n",
            "{log} holds no traceback",
        ),
        (None, "{log} holds no traceback"),
    ],
    ids=["two-tracebacks", "an-unfinished-traceback", "no-log"],
)
@pytest.mark.usefixtures("home_project", "fake_launchctl")
def test_a_heartbeat_still_stale_once_the_restarted_pass_should_have_ended_draws_one_second_notice(  # noqa: PLR0913
    temporary_state: Path, fake_desktop: FakeDesktop, log_text: str | None, traceback: str
) -> None:
    error_log = write_error_log(temporary_state, log_text)
    last_pass = NOW - stale_after()
    write_heartbeat_at(temporary_state, last_pass)
    check_heartbeat(LONG_RUNNING, NOW)
    pass_length = stale_after() - PASS_INTERVAL
    check_heartbeat(LONG_RUNNING, NOW + pass_length - timedelta(seconds=1))
    first = notice_text(f"was last written at {local_time(last_pass)}")
    assert fake_desktop.banners == [first]
    check_heartbeat(LONG_RUNNING, NOW + pass_length)
    check_heartbeat(LONG_RUNNING, NOW + pass_length + CHECK_INTERVAL)
    second = did_not_help_text(f"was last written at {local_time(last_pass)}", traceback.format(log=error_log))
    assert fake_desktop.banners == [first, second]
    state = kept_state(temporary_state)
    assert state is not None
    assert state.after_restart_notified
    item_key = f"{NOTICE_ITEM_KEY}:{last_pass.isoformat()}:{RESTART_DID_NOT_HELP_KEY}"
    with open_database() as connection:
        assert find_notice_clock(connection, 1, item_key) is not None


@pytest.mark.parametrize("restart_fails", [True, False], ids=["a-failed-restart", "a-state-of-an-earlier-watchdog"])
@pytest.mark.usefixtures("home_project")
def test_a_restart_with_no_recorded_time_draws_no_second_notice(  # noqa: PLR0913
    temporary_state: Path, fake_launchctl: FakeLaunchctl, fake_desktop: FakeDesktop, restart_fails: bool
) -> None:
    if restart_fails:
        fake_launchctl.fails = True
        check_heartbeat(LONG_RUNNING, NOW)
    else:
        earlier = '{"heartbeat": null, "restarted": true, "notified": true}'
        write_beside_database(temporary_state, STATE_FILE_NAME, earlier)
    banners = list(fake_desktop.banners)
    check_heartbeat(LONG_RUNNING, NOW + stale_after())
    assert fake_desktop.banners == banners


@pytest.mark.usefixtures("home_project", "fake_launchctl")
def test_a_failed_send_of_the_second_notice_is_sent_again_by_the_next_check(
    temporary_state: Path, fake_desktop: FakeDesktop
) -> None:
    error_log = error_log_path(temporary_state)
    check_heartbeat(LONG_RUNNING, NOW)
    fake_desktop.fails = True
    later = NOW + stale_after() - PASS_INTERVAL
    check_heartbeat(LONG_RUNNING, later)
    state = kept_state(temporary_state)
    assert state is not None
    assert not state.after_restart_notified
    fake_desktop.fails = False
    check_heartbeat(LONG_RUNNING, later + CHECK_INTERVAL)
    check_heartbeat(LONG_RUNNING, later + 2 * CHECK_INTERVAL)
    assert fake_desktop.banners == [
        notice_text("is missing"),
        did_not_help_text("is missing", f"{error_log} holds no traceback"),
    ]


def test_of_two_dashboards_only_the_one_that_creates_the_state_acts(
    temporary_state: Path, fake_launchctl: FakeLaunchctl, monkeypatch: pytest.MonkeyPatch
) -> None:
    claimed = WatchdogState(heartbeat=None, restarted=False, notified=False)
    write_beside_database(temporary_state, STATE_FILE_NAME, claimed.model_dump_json())
    # The other dashboard read no state, before this one created the file.
    monkeypatch.setattr(watchdog, "_read_state", lambda: None)
    check_heartbeat(LONG_RUNNING, NOW)
    assert fake_launchctl.calls == []
    assert kept_state(temporary_state) == claimed


@pytest.mark.parametrize(
    ("file_name", "text", "error"),
    [
        (HEARTBEAT_FILE_NAME, "yesterday", "which is no time"),
        (HEARTBEAT_FILE_NAME, "2026-10-07T12:00:00", "which carries no time zone"),
        (STATE_FILE_NAME, "{}", "is no watchdog state"),
    ],
)
def test_an_unreadable_file_raises_an_error_that_names_the_file(  # noqa: PLR0913
    temporary_state: Path, file_name: str, text: str, error: str
) -> None:
    write_beside_database(temporary_state, file_name, text)
    with pytest.raises(YesMergeError, match=error):
        check_heartbeat(LONG_RUNNING, NOW)


class _StoppedError(Exception):
    """Ends the watchdog's loop in a test."""


def test_the_thread_prints_a_failed_check_and_checks_again(
    temporary_state: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_beside_database(temporary_state, HEARTBEAT_FILE_NAME, "yesterday")
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise _StoppedError

    monkeypatch.setattr(time, "sleep", sleep)
    with pytest.raises(_StoppedError):
        watchdog._watch(NOW)  # pyright: ignore[reportPrivateUsage]
    errors = capsys.readouterr().err.splitlines()
    assert len(errors) == 2
    assert errors[0].startswith("yesmerge: the runner watchdog failed: ")
    assert sleeps == [CHECK_INTERVAL.total_seconds()] * 2
    logged = runner_errors()
    assert [(project, level) for project, _, level in logged] == [(None, "ERROR")] * 2
    assert logged[0][1].startswith("the runner watchdog failed: ")


def test_the_dashboard_s_watchdog_runs_in_a_daemon_thread_from_the_dashboard_s_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watched: list[tuple[datetime, bool]] = []

    def watch(started: datetime) -> None:
        watched.append((started, threading.current_thread().daemon))

    monkeypatch.setattr(watchdog, "_watch", watch)
    before = datetime.now(UTC)
    watchdog.start_watchdog()
    for thread in threading.enumerate():
        if thread.name == "the runner watchdog":
            thread.join()
    ((started, daemon),) = watched
    assert before <= started <= datetime.now(UTC)
    assert daemon
