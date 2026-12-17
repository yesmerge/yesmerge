"""The lease commands end to end, from the command line to the rows: `yesmerge work start`,
`yesmerge lease` and `yesmerge takeover`. Fakes stand in for the Claude CLI and GitHub, so no test
reads the real session list or a real transcript, stops a real session or asks GitHub."""

import os
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import FakeClaude, MakeRepository, RegisteredCheckout, exited_pid, git
from runner_error_lines import runner_errors

from yesmerge.cli import main
from yesmerge.domain.display import local_time
from yesmerge.models.work import AcquiredBy, Claim, Intake
from yesmerge.store.connection import open_database
from yesmerge.store.work import claim

START_FEATURE = ["work", "start", "feature", "--tier", "auto", "--reason", "criterion 1: a task of an approved plan"]
#: The second step fails on its first run in a worktree and passes on every later run.
YESMERGE_TOML = """
[setup]
steps = [
    { name = "sync", run = "touch synced", timeout = "30s" },
    { name = "flaky", run = "test -f tried || { touch tried; exit 1; }", timeout = "30s" },
]
"""
#: The default worktrees folder beside the checkout `widget`, which `YESMERGE_TOML` keeps.
WORKTREES_FOLDER = "widget-worktrees"


pytestmark = pytest.mark.usefixtures("fake_claude", "fake_github", "claude_home")


@pytest.fixture
def repository_folder(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A clone of a bare `origin` whose `main` holds the `yesmerge.toml`."""
    return make_repository.cloned(tmp_path, {"yesmerge.toml": YESMERGE_TOML})


@pytest.fixture
def checkout(registered_checkout: RegisteredCheckout, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The registered clone, as the current folder of a Claude session with the id `session-1`."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-1")
    return registered_checkout.folder


@pytest.fixture
def database(checkout: Path, registered_checkout: RegisteredCheckout) -> sqlite3.Connection:
    return registered_checkout.connection


def leases(database: sqlite3.Connection) -> list[tuple[object, ...]]:
    """Every lease row: its id, branch, session, kind of claim and end reason."""
    return database.execute(
        "SELECT leases.id, branch, session_id, acquired_by, end_reason FROM leases "
        "JOIN work_items ON work_items.id = work_item_id ORDER BY leases.id"
    ).fetchall()


def act_as(monkeypatch: pytest.MonkeyPatch, session_id: str) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session_id)


def test_a_rerun_after_a_failed_setup_step_keeps_the_lease_and_continues(
    tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(START_FEATURE) == 1
    failed = capsys.readouterr()
    assert "step flaky (`test -f tried" in failed.err
    assert "the lease of feature stays with this session" in failed.err
    assert leases(database) == [(1, "feature", "session-1", "human", None)]
    worktree = tmp_path / WORKTREES_FOLDER / "feature"
    assert (worktree / "synced").is_file()
    assert git(worktree, "rev-parse", "HEAD") == git(tmp_path / "widget", "rev-parse", "origin/main")

    assert main(START_FEATURE) == 0
    assert capsys.readouterr().out.splitlines() == [
        "this session holds lease 1 of feature; continuing from its worktree",
        f"worktree {worktree} exists",
        "step sync: done",
        "step flaky: done",
        f"ready: feature in {worktree}",
    ]
    assert leases(database) == [(1, "feature", "session-1", "human", None)]
    assert database.execute("SELECT tier, cause FROM tier_changes").fetchall() == [
        ("auto", "criterion 1: a task of an approved plan")
    ]


def test_a_tier_auto_start_needs_no_reason_and_a_tier_human_start_does(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        main(["work", "start", "feature", "--tier", "human"])
    assert "--tier human needs --reason" in capsys.readouterr().err
    main(["work", "start", "feature", "--tier", "auto"])
    assert database.execute("SELECT tier, cause FROM tier_changes").fetchall() == [("auto", "")]


def test_a_start_with_a_reason_and_no_tier_is_refused(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        main(["work", "start", "feature", "--reason", "a note"])
    assert "--reason needs --tier" in capsys.readouterr().err
    assert database.execute("SELECT count(*) FROM work_items").fetchone() == (0,)


def test_a_start_without_a_tier_creates_an_untiered_work_item(database: sqlite3.Connection) -> None:
    main(["work", "start", "feature"])
    assert database.execute("SELECT branch, closed_at FROM work_items").fetchall() == [("feature", None)]
    assert database.execute("SELECT count(*) FROM tier_changes").fetchone() == (0,)


def claim_for_the_runner(branch: str, session_id: str | None = None, age: timedelta = timedelta()) -> None:
    """Open the runner's claim of `branch`, `age` ago, bound to `session_id` when one is given."""
    request = Claim(
        project_id=1,
        branch=branch,
        session_id=session_id,
        acquired_by="runner",
        at=datetime.now(UTC) - age,
        intake=Intake(tier="auto", criterion="criterion 1: a task"),
    )
    with open_database() as connection:
        claim(connection, request)


def hold_feature_by_a_runner_worker() -> None:
    """Open lease 1 of feature as the runner's lease of the session `worker-1`, an hour ago, past
    the time a starting worker gets."""
    claim_for_the_runner("feature", "worker-1", timedelta(hours=1))


@pytest.mark.usefixtures("jerusalem_time")
def test_a_live_holder_refuses_another_claim_and_is_named(  # noqa: PLR0913
    fake_claude: FakeClaude, claude_home: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    hold_feature_by_a_runner_worker()
    fake_claude.list_session("worker-1", "background", os.getpid(), "work0001")
    (claude_home / "jobs" / "work0001").mkdir(parents=True)
    (claude_home / "jobs" / "work0001" / "timeline.jsonl").write_text('{"at": "2026-09-24T16:18:00Z"}\n')
    capsys.readouterr()
    assert main(START_FEATURE) == 1
    refusal = capsys.readouterr().err.splitlines()
    assert refusal[0] == "yesmerge: feature has the open lease 1"
    assert refusal[1] == (
        '  holder     session worker-1, background, "background worker", alive, last activity 2026-09-24 19:18'
    )
    assert refusal[2].startswith("  since      ")
    assert refusal[3] == '  take over  yesmerge takeover feature --reason "<why>"'
    assert leases(database) == [(1, "feature", "worker-1", "runner", None)]


def test_a_refusal_still_names_the_lease_when_the_session_list_fails(
    fake_claude: FakeClaude, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    hold_feature_by_a_runner_worker()
    fake_claude.list_fails = True
    assert main(START_FEATURE) == 1
    assert capsys.readouterr().err.splitlines()[-1] == (
        "yesmerge: the open lease 1 of feature is held by session worker-1; "
        "the session list could not be read: `claude agents --json` exited 1: not logged in"
    )
    assert leases(database) == [(1, "feature", "worker-1", "runner", None)]


@pytest.mark.parametrize("listed", [False, True], ids=["not-listed", "dead-process"])
def test_a_gone_holder_s_lease_ends_as_session_gone(  # noqa: PLR0913
    fake_claude: FakeClaude, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], listed: bool
) -> None:
    hold_feature_by_a_runner_worker()
    if listed:
        fake_claude.list_session("worker-1", "background", exited_pid(), "work0001")
    capsys.readouterr()
    main(START_FEATURE)
    assert capsys.readouterr().out.splitlines()[0] == "ended lease 1 of feature: session-gone"
    assert leases(database) == [
        (1, "feature", "worker-1", "runner", "session-gone"),
        (2, "feature", "session-1", "human", None),
    ]


def test_a_session_that_holds_a_lease_is_refused_a_second_one(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    main(START_FEATURE)
    capsys.readouterr()
    assert (
        main(["work", "start", "other", "--tier", "human", "--reason", 'B list: "significant changes in the UI"']) == 1
    )
    refusal = capsys.readouterr().err.splitlines()
    assert refusal[0].startswith("yesmerge: session session-1 already holds lease 1 of feature, since ")
    assert refusal[1] == "  give it back with  yesmerge lease end feature"
    assert database.execute("SELECT branch FROM work_items").fetchall() == [("feature",)]


def test_the_holder_gives_its_lease_back_and_the_branch_is_free(
    monkeypatch: pytest.MonkeyPatch, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    main(START_FEATURE)
    act_as(monkeypatch, "session-2")
    assert main(["lease", "end", "feature"]) == 1
    act_as(monkeypatch, "session-1")
    assert main(["lease", "end", "feature"]) == 0
    act_as(monkeypatch, "session-2")
    main(START_FEATURE)
    output = capsys.readouterr()
    assert "lease 1 of feature is held by session session-1, not by this session" in output.err
    assert "ended lease 1 of feature: released" in output.out
    assert leases(database) == [
        (1, "feature", "session-1", "human", "released"),
        (2, "feature", "session-2", "human", None),
    ]


def test_the_runner_s_claim_binds_to_one_session(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    claim_for_the_runner("plan/T1")
    assert main(["lease", "bind", "plan/T1", "--session", "worker-1"]) == 0
    assert main(["lease", "bind", "plan/T1", "--session", "worker-1"]) == 0
    assert main(["lease", "bind", "plan/T1", "--session", "worker-2"]) == 1
    assert "lease 1 of plan/T1 is bound to session worker-1" in capsys.readouterr().err
    assert leases(database) == [(1, "plan/T1", "worker-1", "runner", None)]


def test_the_sweep_ends_only_the_leases_that_no_longer_hold(
    fake_claude: FakeClaude, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    intake = Intake(tier="auto", criterion="criterion 1: a task")
    rows: list[tuple[str, str | None, AcquiredBy, timedelta]] = [
        ("stale-claim", None, "runner", timedelta(minutes=10)),
        ("fresh-claim", None, "runner", timedelta(minutes=9)),
        ("gone", "gone-session", "human", timedelta(hours=1)),
        ("live", "live-session", "human", timedelta(hours=1)),
        ("starting", "starting-session", "runner", timedelta(minutes=9)),
        ("never-started", "never-started-session", "runner", timedelta(minutes=10)),
    ]
    for branch, session_id, acquired_by, age in rows:
        request = Claim(
            project_id=1, branch=branch, session_id=session_id, acquired_by=acquired_by, at=now - age, intake=intake
        )
        claim(database, request)
    fake_claude.list_session("live-session", "background", os.getpid(), "live0001")
    fake_claude.list_session("starting-session", "background", None, "star0001")
    assert main(["lease", "sweep"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "ended lease 3 of gone: session-gone",
        "ended lease 1 of stale-claim: launch-failed: the session never appeared",
        "ended lease 6 of never-started: session-gone",
    ]
    assert [row[4] for row in leases(database)] == [
        "launch-failed: the session never appeared",
        None,
        "session-gone",
        None,
        None,
        "session-gone",
    ]
    assert runner_errors() == [("acme/widget", "stale-claim: launch-failed: the session never appeared", "ERROR")]


def claim_late_by_the_runner(  # noqa: PLR0913
    database: sqlite3.Connection, checkout: Path, fake_claude: FakeClaude, branch: str
) -> None:
    """Open the runner's claim of `branch` an hour ago, which no launch bound, while the worker that
    its launch stopped waiting for runs in the branch's worktree as the session `late-worker`."""
    worktree = checkout.parent / WORKTREES_FOLDER / branch
    git(checkout, "worktree", "add", "--quiet", "-b", branch, str(worktree))
    request = Claim(
        project_id=1,
        branch=branch,
        session_id=None,
        acquired_by="runner",
        at=datetime.now(UTC) - timedelta(hours=1),
        intake=Intake(tier="auto", criterion="criterion 1: a task"),
    )
    claim(database, request)
    fake_claude.list_session("late-worker", "background", os.getpid(), "late0001", (branch, worktree))


def test_the_sweep_binds_a_runner_claim_to_the_worker_its_launch_stopped_waiting_for(  # noqa: PLR0913
    checkout: Path, fake_claude: FakeClaude, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    claim_late_by_the_runner(database, checkout, fake_claude, "late")
    claim_for_the_runner("elsewhere")
    database.execute("UPDATE leases SET started_at = (SELECT started_at FROM leases WHERE id = 1)")
    database.commit()
    capsys.readouterr()
    assert main(["lease", "sweep"]) == 0
    assert capsys.readouterr().out.splitlines()[:2] == [
        "bound lease 1 of late to session late-worker, whose launch stopped waiting for it",
        "ended lease 2 of elsewhere: launch-failed: the session never appeared",
    ]
    assert leases(database) == [
        (1, "late", "late-worker", "runner", None),
        (2, "elsewhere", None, "runner", "launch-failed: the session never appeared"),
    ]


def test_the_sweep_leaves_a_runner_claim_that_two_live_workers_match(  # noqa: PLR0913
    checkout: Path, fake_claude: FakeClaude, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    claim_late_by_the_runner(database, checkout, fake_claude, "late")
    fake_claude.sessions.append(fake_claude.sessions[-1] | {"sessionId": "second-worker", "id": "late0002"})
    assert main(["lease", "sweep"]) == 0
    assert (
        capsys.readouterr()
        .out.splitlines()[0]
        .startswith("lease 1 of late could not be judged: 2 live background sessions named late run in ")
    )
    assert leases(database) == [(1, "late", None, "runner", None)]


def test_a_claim_is_refused_while_the_worker_of_the_runner_s_unbound_claim_runs(  # noqa: PLR0913
    checkout: Path, fake_claude: FakeClaude, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    claim_late_by_the_runner(database, checkout, fake_claude, "feature")
    assert main(START_FEATURE) == 1
    assert "feature has the open lease 1" in capsys.readouterr().err
    assert leases(database) == [(1, "feature", "late-worker", "runner", None)]


def test_a_takeover_stops_the_worker_of_the_runner_s_unbound_claim(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch, checkout: Path, fake_claude: FakeClaude, database: sqlite3.Connection
) -> None:
    claim_late_by_the_runner(database, checkout, fake_claude, "feature")
    act_as(monkeypatch, "session-2")
    assert main(["takeover", "feature", "--reason", "the worker stopped answering"]) == 0
    assert fake_claude.stopped == ["late0001"]
    assert leases(database) == [
        (1, "feature", "late-worker", "runner", "takeover by session-2: the worker stopped answering"),
        (2, "feature", "session-2", "takeover", None),
    ]


@pytest.mark.usefixtures("own_process_table")
def test_a_takeover_is_refused_while_an_interactive_holder_is_in_a_turn(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch,
    fake_claude: FakeClaude,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    main(START_FEATURE)
    fake_claude.list_session("session-1", "interactive", os.getpid())
    act_as(monkeypatch, "session-2")
    capsys.readouterr()
    assert main(["takeover", "feature", "--reason", "the holder stopped answering"]) == 1
    refusal = capsys.readouterr().err.splitlines()
    assert refusal[0] == (
        "yesmerge: feature is held by an interactive session in the middle of a turn, and nothing stops it from "
        "outside; run this command again once that turn ends"
    )
    assert refusal[1] == (
        '  holder     session session-1, interactive, "interactive worker", alive, last activity none recorded'
    )
    assert fake_claude.stopped == []
    assert leases(database) == [(1, "feature", "session-1", "human", None)]


@pytest.mark.usefixtures("own_process_table")
def test_a_takeover_takes_the_lease_of_an_interactive_holder_at_rest_without_stopping_it(
    monkeypatch: pytest.MonkeyPatch, fake_claude: FakeClaude, database: sqlite3.Connection
) -> None:
    main(START_FEATURE)
    fake_claude.list_session("session-1", "interactive", os.getpid())
    fake_claude.end_the_turn("session-1")
    act_as(monkeypatch, "session-2")
    assert main(["takeover", "feature", "--reason", "the holder stopped at a gate"]) == 0
    assert fake_claude.stopped == []
    assert leases(database) == [
        (1, "feature", "session-1", "human", "takeover by session-2: the holder stopped at a gate"),
        (2, "feature", "session-2", "takeover", None),
    ]


@pytest.mark.parametrize(
    ("bound_to", "holder"),
    [(None, "a runner claim that no session has taken yet"), ("gone-worker", "session gone-worker")],
    ids=["unbound", "bound-to-a-gone-worker"],
)
@pytest.mark.parametrize(
    "start",
    [(0, 10), (30, 11)],
    ids=["opened-on-the-minute", "opened-within-a-minute"],
)
def test_a_takeover_of_a_runner_s_lease_names_when_its_bind_timeout_frees_it(  # noqa: PLR0913
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    bound_to: str | None,
    holder: str,
    start: tuple[int, int],
) -> None:
    """`start` is the seconds past the minute at which the lease opened, and the minutes from that
    minute to the free time that the refusal prints."""
    seconds_past_the_minute, minutes_to_the_printed_free_time = start
    claim_for_the_runner("feature")
    if bound_to is not None:
        main(["lease", "bind", "feature", "--session", bound_to])
    minute = datetime.now(UTC).replace(second=0, microsecond=0)
    started_at = minute + timedelta(seconds=seconds_past_the_minute)
    database.execute("UPDATE leases SET started_at = ?", (started_at.isoformat(),))
    database.commit()
    capsys.readouterr()
    assert main(["takeover", "feature", "--reason", "the holder stopped answering"]) == 1
    frees_at = minute + timedelta(minutes=minutes_to_the_printed_free_time)
    assert capsys.readouterr().err.splitlines() == [
        f"yesmerge: feature is held by {holder}, which the session list does not show",
        "  a runner's lease holds for lease_bind_timeout_minutes = 10 after it opens, while its worker starts",
        f"  since      {local_time(started_at)}",
        f"  frees at   {local_time(frees_at)}; run this command again then",
    ]
    assert leases(database) == [(1, "feature", bound_to, "runner", None)]


@pytest.mark.parametrize(
    ("holder", "stopped"),
    [
        (("background", os.getpid), ["hold0001"]),
        (("background", exited_pid), []),
        (("interactive", exited_pid), []),
        (None, []),
    ],
    ids=["running-background", "exited-background", "exited-interactive", "not-listed"],
)
def test_a_takeover_stops_a_running_background_holder_and_proceeds_past_a_gone_one(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch,
    fake_claude: FakeClaude,
    database: sqlite3.Connection,
    holder: tuple[str, Callable[[], int]] | None,
    stopped: list[str],
) -> None:
    main(START_FEATURE)
    if holder is not None:
        kind, pid = holder
        fake_claude.list_session("session-1", kind, pid(), "hold0001" if kind == "background" else None)
    act_as(monkeypatch, "session-2")
    assert main(["takeover", "feature", "--reason", "the holder stopped answering"]) == 0
    assert fake_claude.stopped == stopped
    assert leases(database) == [
        (1, "feature", "session-1", "human", "takeover by session-2: the holder stopped answering"),
        (2, "feature", "session-2", "takeover", None),
    ]


def test_a_pushed_branch_gets_its_worktree_as_it_was_pushed(tmp_path: Path, checkout: Path) -> None:
    upstream = tmp_path / "upstream"
    git(upstream, "checkout", "--quiet", "-b", "feature")
    git(upstream, "commit", "--quiet", "--allow-empty", "--message", "pushed work")
    git(upstream, "push", "--quiet", str(tmp_path / "origin.git"), "feature")
    main(START_FEATURE)
    assert git(tmp_path / WORKTREES_FOLDER / "feature", "rev-parse", "HEAD") == git(upstream, "rev-parse", "HEAD")


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (START_FEATURE, "CLAUDE_CODE_SESSION_ID is not set"),
        (["takeover", "feature", "--reason", "why"], "CLAUDE_CODE_SESSION_ID is not set"),
        (["lease", "bind", "feature", "--session", "worker-1"], "feature has no open lease"),
        (["lease", "end", "feature"], "feature has no open lease"),
    ],
    ids=["work-start", "takeover", "bind", "end"],
)
def test_a_command_without_what_it_needs_is_refused(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch,
    checkout: Path,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    message: str,
) -> None:
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert main(command) == 1
    assert message in capsys.readouterr().err
