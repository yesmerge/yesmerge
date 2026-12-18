"""The close of a work item, from the command line to the rows: `yesmerge work
close` and the sweep's PR numbers. Fakes stand in for GitHub and the Claude CLI. The
worktrees are those of a real temporary repository."""

import json
import os
import shutil
import sqlite3
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import FakeClaude, FakeGithub, MakeRepository, RegisteredCheckout, git, response_line, write_transcript
from runner_error_lines import runner_errors
from sample_rows import insert
from test_codex import FIRST_COUNT, FIRST_TOTAL, META, SOL_TURN, write_rollout
from test_dashboard_backlog_actions import a_stop_ends_the_process

from yesmerge.cli import ended_worktrees, main
from yesmerge.models import ClaudeSession, YesMergeError
from yesmerge.models.github import Branch
from yesmerge.models.usage import TokenCounts
from yesmerge.models.work import AcquiredBy, Claim, Closing, Intake, NewWorkItem, Outcome, WorkItem
from yesmerge.origins import github
from yesmerge.store.logs import home_shortened, log_folder
from yesmerge.store.projects import add_project
from yesmerge.store.rows import utc_text
from yesmerge.store.runner_errors import RUNNER_ERRORS_LOG
from yesmerge.store.work import (
    add_work_item,
    claim,
    close_work_item,
    end_lease,
    find_open_work_item,
    open_lease_of_branch,
    set_pr_number,
)

pytestmark = pytest.mark.usefixtures("fake_claude", "fake_github", "claude_home")

OPUS = "claude-opus-5-5"
HAIKU = "claude-haiku-5"
INTAKE = Intake(tier="auto", criterion="criterion 1: a task of an approved plan")
NOW = datetime.now(UTC)


@pytest.fixture
def checkout(registered_checkout: RegisteredCheckout) -> Path:
    return registered_checkout.folder


def lease_on(  # noqa: PLR0913
    database: sqlite3.Connection, branch: str, session_id: str, window: tuple[timedelta, timedelta | None]
) -> None:
    """A lease of the session on the branch, from the first time before the test began to the
    second, or still open when the second is None."""
    started, ended = window
    request = Claim(
        project_id=1, branch=branch, session_id=session_id, acquired_by="human", at=NOW - started, intake=INTAKE
    )
    claim(database, request)
    if ended is not None:
        lease = open_lease_of_branch(database, 1, branch)
        assert lease is not None
        end_lease(database, lease, "released", NOW - ended)


def add_item(database: sqlite3.Connection, branch: str, pr_number: int | None = None) -> None:
    """An open work item without a lease, with its PR number when one is given."""
    item = add_work_item(database, NewWorkItem(project_id=1, branch=branch, intake=INTAKE, at=NOW))
    assert item is not None
    if pr_number is not None:
        set_pr_number(database, item, pr_number)


def work_items(database: sqlite3.Connection) -> dict[str, tuple[object, ...]]:
    """Each work item's PR number, and its outcome, or None while it is open, by branch."""
    rows = database.execute("SELECT branch, pr_number, outcome FROM work_items").fetchall()
    return {branch: (pr_number, outcome) for branch, pr_number, outcome in rows}


def stored_usage(database: sqlite3.Connection, branch: str) -> object:
    (usage,) = database.execute("SELECT usage FROM work_items WHERE branch = ?", (branch,)).fetchone()
    return json.loads(usage)


def end_reasons(database: sqlite3.Connection) -> list[str | None]:
    return [reason for (reason,) in database.execute("SELECT end_reason FROM leases ORDER BY id").fetchall()]


def said(claude_home: Path, session_id: str, *responses: tuple[str, str, timedelta, TokenCounts]) -> None:
    """Write the session's model responses, each a message id, a model, the time before the test
    began, and the tokens."""
    lines = [response_line(message_id, model, NOW - ago, counts) for message_id, model, ago, counts in responses]
    write_transcript(claude_home, session_id, lines)


def test_work_close_ends_the_open_lease_and_stores_the_usage_of_every_lease_window(
    claude_home: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    lease_on(database, "feature", "session-1", (timedelta(hours=3), timedelta(hours=2)))
    lease_on(database, "feature", "session-2", (timedelta(hours=1), None))
    said(
        claude_home,
        "session-1",
        ("msg_a", OPUS, timedelta(minutes=150), TokenCounts(input=1, output=2, cache_write=3, cache_read=4)),
        ("msg_after_its_lease", OPUS, timedelta(minutes=90), TokenCounts(input=1000)),
    )
    said(
        claude_home,
        "session-2",
        ("msg_c", OPUS, timedelta(minutes=30), TokenCounts(input=10, output=20, cache_write=30, cache_read=40)),
        ("msg_d", HAIKU, timedelta(minutes=20), TokenCounts(input=5, output=5)),
        ("msg_after_the_close", OPUS, -timedelta(hours=1), TokenCounts(input=1000)),
    )
    assert main(["work", "close", "feature", "--outcome", "completed"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "ended lease 2 of feature: complete",
        "closed the work item of feature as completed",
    ]
    assert end_reasons(database) == ["released", "complete"]
    assert work_items(database) == {"feature": (None, "completed")}
    assert stored_usage(database, "feature") == {
        OPUS: {"input": 11, "output": 22, "cache_write": 33, "cache_read": 44},
        HAIKU: {"input": 5, "output": 5, "cache_write": 0, "cache_read": 0},
    }


def reviewed(database: sqlite3.Connection, vendor: str, session_id: str | None, started: timedelta) -> None:  # noqa: PLR0913
    """A review run of the item of `feature`, which started the time `started` before the test began."""
    head = f"{len(database.execute('SELECT id FROM review_runs').fetchall()):040}"
    run = {
        "work_item_id": 1,
        "head_sha": head,
        "review_number": 1,
        "vendor": vendor,
        "model": OPUS if vendor == "claude" else "gpt-5.6-sol",
        "implementer_model": OPUS,
        "role": "scheduled",
        "status": "ok",
        "independence": "clean",
        "started_at": utc_text(NOW - started),
        "recorded_at": utc_text(NOW - started),
        "reviewer_session_id": session_id,
    }
    insert(database, "review_runs", run)


@pytest.mark.usefixtures("codex_home")
def test_work_close_adds_the_tokens_of_each_reviewer_session_once(  # noqa: PLR0913
    claude_home: Path, codex_home: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    lease_on(database, "feature", "session-1", (timedelta(hours=3), timedelta(hours=2)))
    reviewed(database, "claude", "reviewer-1", timedelta(minutes=100))
    reviewed(database, "claude", "reviewer-1", timedelta(minutes=10))
    reviewed(database, "codex", "codex-1", timedelta(minutes=50))
    reviewed(database, "codex", "codex-missing", timedelta(minutes=40))
    reviewed(database, "claude", None, timedelta(minutes=30))
    said(
        claude_home,
        "reviewer-1",
        ("msg_before_the_run", OPUS, timedelta(minutes=110), TokenCounts(input=1000)),
        ("msg_r", OPUS, timedelta(minutes=90), TokenCounts(input=3, output=4)),
        ("msg_s", OPUS, timedelta(minutes=5), TokenCounts(input=1)),
    )
    write_rollout(codex_home, "codex-1", META, SOL_TURN, FIRST_COUNT)
    assert main(["work", "close", "feature", "--outcome", "completed"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "note: the close counts no tokens of the Codex reviewer of review run 4: "
        "0 rollouts carry the session id codex-missing",
        "closed the work item of feature as completed",
    ]
    assert stored_usage(database, "feature") == {
        OPUS: {"input": 4, "output": 4, "cache_write": 0, "cache_read": 0},
        "gpt-5.6-sol": FIRST_TOTAL.model_dump(),
    }


@pytest.mark.usefixtures("claude_home")
def test_a_codex_rollout_the_tool_cannot_read_fails_the_close(
    codex_home: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    lease_on(database, "feature", "session-1", (timedelta(hours=3), timedelta(hours=2)))
    reviewed(database, "codex", "codex-1", timedelta(minutes=50))
    write_rollout(codex_home, "codex-1", META, '{"type": "event_msg"}')
    assert main(["work", "close", "feature", "--outcome", "completed"]) == 1
    assert "line 2: a record this YesMerge cannot read" in capsys.readouterr().err
    assert work_items(database) == {"feature": (None, None)}


def test_work_close_of_an_item_that_no_lease_holds_closes_it_once(
    checkout: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    lease_on(database, "feature", "session-1", (timedelta(hours=3), timedelta(hours=2)))
    assert main(["work", "close", "feature", "--outcome", "resolved"]) == 0
    assert main(["work", "close", "feature", "--outcome", "completed"]) == 1
    output = capsys.readouterr()
    assert output.out.splitlines() == [
        "closed the work item of feature as resolved",
    ]
    assert output.err == "yesmerge: feature has no open work item\n"
    assert work_items(database) == {"feature": (None, "resolved")}
    assert stored_usage(database, "feature") == {}


def test_work_close_leaves_the_worktree_to_the_sweep(
    checkout: Path, database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker of the branch runs the close from the branch's worktree, in which it still runs."""
    add_item(database, "feature")
    worktree = in_worktree(checkout, "feature")
    monkeypatch.chdir(worktree)
    assert main(["work", "close", "feature", "--outcome", "resolved"]) == 0
    assert worktree.exists()


def in_worktree(checkout: Path, branch: str) -> Path:
    """A new worktree of the new branch beside the checkout, which `yesmerge.toml` gives no teardown step."""
    (checkout / "yesmerge.toml").write_text("")
    worktree = checkout.parent.resolve() / "worktrees" / branch
    git(checkout, "worktree", "add", "--quiet", "-b", branch, str(worktree))
    return worktree


def closed_item(database: sqlite3.Connection, branch: str, outcome: Outcome, ago: timedelta = timedelta(0)) -> None:  # noqa: PLR0913
    """A work item of the branch with no PR, which closed with the outcome `ago` before the test began."""
    add_item(database, branch)
    closing = Closing(work_item=find_item(database, branch), outcome=outcome, usage={}, at=NOW - ago)
    close_work_item(database, closing)


def merged_item(database: sqlite3.Connection, fake_github: FakeGithub, branch: str, pr: int) -> None:  # noqa: PLR0913
    """An open work item of the branch whose PR merged through a delivery that owes an observation."""
    add_item(database, branch, pr)
    fake_github.add(pr, branch, "MERGED")
    delivery = {"work_item_id": find_item(database, branch).id, "evaluated_head": "a" * 40, "stage": 4}
    merged = {"merge_sha": "b" * 40, "merged_at": utc_text(NOW), "migration_files": "[]"}
    insert(database, "deliveries", delivery | merged)


@pytest.mark.parametrize("outcome", ["completed", "resolved", "abandoned", "dropped"])
def test_the_sweep_removes_the_worktree_and_the_branch_of_a_closed_item(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], outcome: Outcome
) -> None:
    closed_item(database, "feature", outcome)
    worktree = in_worktree(checkout, "feature")
    assert main(["lease", "sweep"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"cleanup: removed the worktree {worktree}",
        "cleanup: deleted the branch feature",
    ]
    assert not worktree.exists()
    assert git(checkout, "branch", "--list", "feature") == ""


def test_the_sweep_removes_the_worktree_of_a_resolved_item_with_a_pr_and_of_a_merged_item_that_owes_an_observation(
    checkout: Path, fake_github: FakeGithub, database: sqlite3.Connection
) -> None:
    add_item(database, "resolved-with-a-pr", 7)
    close_work_item(
        database, Closing(work_item=find_item(database, "resolved-with-a-pr"), outcome="resolved", usage={}, at=NOW)
    )
    resolved = in_worktree(checkout, "resolved-with-a-pr")
    merged_item(database, fake_github, "merged", 8)
    merged = in_worktree(checkout, "merged")
    assert main(["lease", "sweep"]) == 0
    assert not resolved.exists()
    assert not merged.exists()
    assert work_items(database) == {"resolved-with-a-pr": (7, "resolved"), "merged": (8, None)}


def test_the_sweep_leaves_the_worktrees_of_live_work_of_changed_work_and_of_no_work_item(  # noqa: PLR0913
    checkout: Path,
    claude_home: Path,
    fake_claude: FakeClaude,
    fake_github: FakeGithub,
    database: sqlite3.Connection,
) -> None:
    """One live session started in the worktree. Another started in the primary checkout, and its
    transcript shows it working in its own worktree 10 minutes ago."""
    closed_item(database, "session-runs", "resolved")
    live = in_worktree(checkout, "session-runs")
    fake_claude.list_session("worker", "background", os.getpid(), "worker01", ("session-runs", live / "src"))
    closed_item(database, "worked-in", "resolved")
    worked_in = in_worktree(checkout, "worked-in")
    fake_claude.list_session("human", "interactive", os.getpid(), place=("widget", checkout))
    record = {"type": "user", "timestamp": (NOW - timedelta(minutes=10)).isoformat(), "cwd": str(worked_in)}
    write_transcript(claude_home, "human", [json.dumps(record)])
    closed_item(database, "changed", "dropped")
    changed = in_worktree(checkout, "changed")
    (changed / "draft.txt").write_text("unsaved work\n")
    no_item = in_worktree(checkout, "made-by-the-desktop-app")
    add_item(database, "open")
    still_open = in_worktree(checkout, "open")
    merged_item(database, fake_github, "merged-and-held", 9)
    lease_on(database, "merged-and-held", "deliverer", (timedelta(hours=1), None))
    fake_claude.list_session("deliverer", "interactive", os.getpid())
    held = in_worktree(checkout, "merged-and-held")
    assert main(["lease", "sweep"]) == 0
    assert all(worktree.exists() for worktree in (live, worked_in, changed, no_item, still_open, held))
    assert runner_errors() == []


def worker_of_closed_item(database: sqlite3.Connection, fake_claude: FakeClaude, acquired_by: AcquiredBy) -> Path:
    """The worktree of `feature` beside the current folder, the checkout, whose work item closed after
    a lease of `acquired_by` for the session `worker`. The session's live process still runs in the
    worktree, and `claude stop` ends it."""
    request = Claim(project_id=1, branch="feature", session_id="worker", acquired_by=acquired_by, at=NOW, intake=INTAKE)
    end_lease(database, claim(database, request), "complete", NOW)
    close_work_item(database, Closing(work_item=find_item(database, "feature"), outcome="completed", usage={}, at=NOW))
    worktree = in_worktree(Path.cwd(), "feature")
    fake_claude.list_session("worker", "background", os.getpid(), "worker01", ("feature", worktree))
    a_stop_ends_the_process(fake_claude)
    return worktree


@pytest.mark.usefixtures("checkout", "own_process_table")
def test_the_sweep_stops_the_worker_of_closed_work_at_rest_in_the_worktree_and_removes_the_worktree(
    fake_claude: FakeClaude, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """Windows lets no process remove a folder in which another process works, so the session goes first."""
    worktree = worker_of_closed_item(database, fake_claude, "runner")
    fake_claude.end_the_turn("worker")
    assert main(["lease", "sweep"]) == 0
    assert fake_claude.stopped == ["worker01"]
    assert capsys.readouterr().out.splitlines() == [
        f"cleanup: stopped the worker worker of closed work, at rest in {worktree}",
        f"cleanup: removed the worktree {worktree}",
        "cleanup: deleted the branch feature",
    ]
    assert not worktree.exists()


@pytest.mark.usefixtures("checkout", "own_process_table")
@pytest.mark.parametrize(("acquired_by", "at_rest"), [("runner", False), ("human", True)])
def test_the_sweep_keeps_the_worktree_of_a_worker_in_a_turn_and_of_a_session_the_human_started(  # noqa: PLR0913 -- pytest gives each fixture and each case value as its own parameter
    fake_claude: FakeClaude, database: sqlite3.Connection, acquired_by: AcquiredBy, at_rest: bool
) -> None:
    worktree = worker_of_closed_item(database, fake_claude, acquired_by)
    if at_rest:
        fake_claude.end_the_turn("worker")
    assert main(["lease", "sweep"]) == 0
    assert fake_claude.stopped == []
    assert worktree.exists()


@pytest.mark.usefixtures("checkout", "own_process_table")
def test_the_sweep_keeps_the_worktree_of_a_worker_that_does_not_stop_and_logs_it_after_a_day(
    fake_claude: FakeClaude, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    worktree = worker_of_closed_item(database, fake_claude, "runner")
    database.execute("UPDATE work_items SET closed_at = ?", (utc_text(NOW - timedelta(days=2)),))
    database.commit()
    fake_claude.end_the_turn("worker")
    fake_claude.stop_fails = True
    assert main(["lease", "sweep"]) == 0
    reason = "the worker worker did not stop: `claude stop` exited 1: no such session"
    assert capsys.readouterr().out.splitlines() == [f"cleanup: left the worktree {worktree}: {reason}"]
    assert worktree.exists()
    error = f"the worktree {worktree} of the ended work of feature stays: {reason}"
    assert runner_errors() == [("acme/widget", home_shortened(error), "ERROR")]


@pytest.mark.usefixtures("checkout", "own_process_table")
def test_the_sweep_keeps_the_worktree_of_a_branch_that_work_start_claims_while_its_worker_stops(
    fake_claude: FakeClaude, database: sqlite3.Connection
) -> None:
    """`yesmerge work start` takes no runner lock, so it can claim the branch while the stop waits."""
    worktree = worker_of_closed_item(database, fake_claude, "runner")
    fake_claude.end_the_turn("worker")
    end_the_process = fake_claude.on_stop
    assert end_the_process is not None

    def claimed_during_the_stop(short_id: str) -> None:
        end_the_process(short_id)
        lease_on(database, "feature", "human", (timedelta(0), None))

    fake_claude.on_stop = claimed_during_the_stop
    assert main(["lease", "sweep"]) == 0
    assert fake_claude.stopped == ["worker01"]
    assert worktree.exists()


@pytest.mark.parametrize("ended_then_reclaimed", [("closed", "start"), ("merged", "start"), ("closed", "adopt")])
def test_the_sweep_keeps_the_worktree_of_a_branch_whose_work_begins_again_during_the_pass(  # noqa: PLR0913
    checkout: Path,
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    ended_then_reclaimed: tuple[str, str],
) -> None:
    """`yesmerge work start` on a closed item creates a new work item with a lease, and on a merged
    item opens a lease on the merged item. `yesmerge lease sweep` adopts an open PR as a new work item
    without a lease.
    The reclaim runs after the sweep read the ended work, while the sweep reads the live sessions."""
    ended, reclaim = ended_then_reclaimed
    if ended == "closed":
        closed_item(database, "feature", "resolved")
    else:
        merged_item(database, fake_github, "feature", 8)
    worktree = in_worktree(checkout, "feature")
    read_live_sessions = ended_worktrees._live_sessions  # pyright: ignore[reportPrivateUsage]

    def reclaimed_while_read(timeout: float, since: datetime) -> list[tuple[ClaudeSession, set[Path]]]:
        if reclaim == "start":
            lease_on(database, "feature", "human", (timedelta(0), None))
        else:
            add_item(database, "feature")
        return read_live_sessions(timeout, since)

    monkeypatch.setattr(ended_worktrees, "_live_sessions", reclaimed_while_read)
    assert main(["lease", "sweep"]) == 0
    assert worktree.exists()


def test_a_worktree_of_ended_work_that_stays_more_than_a_day_goes_to_the_error_log_once(
    checkout: Path, database: sqlite3.Connection
) -> None:
    closed_item(database, "changed", "dropped", ago=timedelta(days=2))
    changed = in_worktree(checkout, "changed")
    (changed / "draft.txt").write_text("unsaved work\n")
    closed_item(database, "recent", "dropped", ago=timedelta(hours=23))
    (in_worktree(checkout, "recent") / "draft.txt").write_text("unsaved work\n")
    assert main(["lease", "sweep"]) == 0
    assert main(["lease", "sweep"]) == 0
    assert runner_errors() == [
        (
            "acme/widget",
            f"the worktree {changed} of the ended work of changed stays: the worktree has changed or untracked "
            "files, so it keeps what the teardown removes",
            "ERROR",
        )
    ]


def test_a_worktree_below_the_home_folder_that_stays_goes_to_the_error_log_once_in_the_tilde_form(
    checkout: Path, database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The log holds the worktree's path in the `~` form, so the second sweep finds the line of the first."""
    monkeypatch.setattr(Path, "home", lambda: checkout.parent)
    closed_item(database, "changed", "dropped", ago=timedelta(days=2))
    changed = in_worktree(checkout, "changed")
    (changed / "draft.txt").write_text("unsaved work\n")
    assert main(["lease", "sweep"]) == 0
    assert main(["lease", "sweep"]) == 0
    ((_, error, _),) = runner_errors()
    assert error.startswith(home_shortened(f"the worktree {changed} of the ended work of changed stays"))
    assert error.startswith("the worktree ~")


def test_a_worktree_that_an_earlier_release_logged_with_its_full_path_goes_to_the_error_log_no_second_time(
    checkout: Path, database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: checkout.parent)
    closed_item(database, "changed", "dropped", ago=timedelta(days=2))
    changed = in_worktree(checkout, "changed")
    (changed / "draft.txt").write_text("unsaved work\n")
    now = datetime.now(UTC)
    earlier = {"at": now.isoformat(), "level": "ERROR", "project": "acme/widget"}
    earlier["error"] = f"the worktree {changed} of the ended work of changed stays: the worktree has changed files"
    log = log_folder() / f"{RUNNER_ERRORS_LOG}-{now:%Y-%m}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(f"{json.dumps(earlier)}\n")
    assert main(["lease", "sweep"]) == 0
    assert [error for _, error, _ in runner_errors()] == [earlier["error"]]


def test_the_sweep_writes_the_pr_number_of_an_open_item_and_leaves_a_held_item_open(  # noqa: PLR0913
    fake_claude: FakeClaude, fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    lease_on(database, "feature", "session-1", (timedelta(hours=1), None))
    fake_claude.list_session("session-1", "interactive", os.getpid())
    fake_github.add(7, "feature", "OPEN")
    fake_github.add(8, "other", "OPEN")
    lease_on(database, "held", "session-2", (timedelta(hours=1), None))
    fake_claude.list_session("session-2", "background", os.getpid(), "held0001")
    set_pr_number(database, find_item(database, "held"), 4)
    fake_github.add(4, "held", "CLOSED")
    assert main(["lease", "sweep"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "not adopted: other: PR #8 carries no tier label",
        "wrote PR #7 to the work item of feature",
    ]
    assert work_items(database) == {"feature": (7, None), "held": (4, None)}
    assert end_reasons(database) == [None, None]


def test_the_sweep_writes_the_pr_numbers_of_the_items_that_no_lease_holds_and_closes_none(  # noqa: PLR0913
    checkout: Path,
    claude_home: Path,
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lease_on(database, "abandoned", "session-9", (timedelta(hours=3), timedelta(hours=2)))
    said(claude_home, "session-9", ("msg_a", OPUS, timedelta(minutes=150), TokenCounts(input=1, output=2)))
    set_pr_number(database, find_item(database, "abandoned"), 1)
    fake_github.add(1, "abandoned", "CLOSED")
    add_item(database, "merged", 2)
    fake_github.add(2, "merged", "MERGED")
    add_item(database, "open-pr", 3)
    fake_github.add(3, "open-pr", "OPEN")
    add_item(database, "unrecorded-closed-pr")
    fake_github.add(5, "unrecorded-closed-pr", "CLOSED")
    add_item(database, "earlier-item-s-pr")
    fake_github.add(6, "earlier-item-s-pr", "CLOSED", NOW - timedelta(days=30))
    add_item(database, "no-pr")
    add_item(database, "in-worktree")
    git(checkout, "worktree", "add", "--quiet", "-b", "in-worktree", str(checkout.parent / "worktrees" / "in-worktree"))
    add_item(database, "worktree-folder-deleted")
    deleted = checkout.parent / "worktrees" / "worktree-folder-deleted"
    git(checkout, "worktree", "add", "--quiet", "-b", "worktree-folder-deleted", str(deleted))
    shutil.rmtree(deleted)

    assert main(["lease", "sweep"]) == 0
    assert capsys.readouterr().out.splitlines() == ["wrote PR #5 to the work item of unrecorded-closed-pr"]
    assert work_items(database) == {
        "abandoned": (1, None),
        "merged": (2, None),
        "open-pr": (3, None),
        "unrecorded-closed-pr": (5, None),
        "earlier-item-s-pr": (None, None),
        "no-pr": (None, None),
        "in-worktree": (None, None),
        "worktree-folder-deleted": (None, None),
    }


def abandoned_in_worktree(checkout: Path, database: sqlite3.Connection, fake_github: FakeGithub, pr: int) -> Path:  # noqa: PLR0913
    """A work item of the branch `abandoned-<pr>` that the supervisor step closed as abandoned, because
    its PR closed without a merge, with its worktree beside the checkout. Returns the worktree."""
    branch = f"abandoned-{pr}"
    add_item(database, branch, pr)
    fake_github.add(pr, branch, "CLOSED")
    close_work_item(database, Closing(work_item=find_item(database, branch), outcome="abandoned", usage={}, at=NOW))
    worktree = checkout.parent.resolve() / "worktrees" / branch
    git(checkout, "worktree", "add", "--quiet", "-b", branch, str(worktree))
    return worktree


def test_the_sweep_tears_down_and_removes_the_worktree_of_an_abandoned_item_and_keeps_a_changed_one(  # noqa: PLR0913
    checkout: Path, fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    log = checkout.parent / "teardown.log"
    print_folder = f"{Path(sys.executable).as_posix()} -c 'import os; print(os.getcwd())' >> {log.as_posix()}"
    teardown = f'[teardown]\nsteps = [{{ name = "database", run = "{print_folder}", timeout = "1m" }}]\n'
    (checkout / "yesmerge.toml").write_text(teardown, encoding="utf-8")
    clean = abandoned_in_worktree(checkout, database, fake_github, 1)
    changed = abandoned_in_worktree(checkout, database, fake_github, 2)
    (changed / "draft.txt").write_text("unsaved work\n", encoding="utf-8")
    assert main(["lease", "sweep"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"cleanup: ran the teardown step database in {clean}",
        f"cleanup: removed the worktree {clean}",
        "cleanup: deleted the branch abandoned-1",
        f"cleanup: left the worktree {changed} and the branch abandoned-2: the worktree has changed or untracked "
        "files, so it keeps what the teardown removes",
    ]
    assert log.read_text(encoding="utf-8").splitlines() == [str(clean)]
    assert not clean.exists()
    assert (changed / "draft.txt").exists()
    assert work_items(database) == {"abandoned-1": (1, "abandoned"), "abandoned-2": (2, "abandoned")}


def test_the_sweep_keeps_the_worktree_of_an_abandoned_item_whose_project_config_it_cannot_read(  # noqa: PLR0913
    checkout: Path, fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    worktree = abandoned_in_worktree(checkout, database, fake_github, 1)
    assert main(["lease", "sweep"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"cleanup: removed nothing of abandoned-1: {checkout} has no yesmerge.toml; `yesmerge init` writes a template",
    ]
    assert worktree.exists()
    assert work_items(database) == {"abandoned-1": (1, "abandoned")}


def find_item(database: sqlite3.Connection, branch: str) -> WorkItem:
    item = find_open_work_item(database, 1, branch)
    assert item is not None
    return item


def test_a_reopened_pr_that_a_closed_item_holds_leaves_the_new_item_as_it_is_and_the_sweep_goes_on(
    fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_item(database, "feature", 5)
    close_work_item(database, Closing(work_item=find_item(database, "feature"), outcome="abandoned", usage={}, at=NOW))
    add_item(database, "feature")
    fake_github.add(5, "feature", "OPEN")
    add_item(database, "later")
    fake_github.add(6, "later", "OPEN")
    assert main(["lease", "sweep"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "PR #5 of feature is already the PR of another work item; the work item of feature is left as it is",
        "wrote PR #6 to the work item of later",
    ]
    rows = database.execute("SELECT branch, pr_number, outcome FROM work_items ORDER BY id").fetchall()
    assert rows == [("feature", 5, "abandoned"), ("feature", None, None), ("later", 6, None)]


def test_a_work_item_that_fails_is_printed_and_the_sweep_goes_on_then_exits_1(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch,
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The live read of the PRs of the branch `unreadable` fails, so its work item fails."""

    def branches(repo: str, names: Sequence[str], timeout: float) -> dict[str, Branch]:
        if "unreadable" in names:
            raise YesMergeError("`gh api graphql` exited 1: HTTP 502")
        return fake_github.branches(repo, names, timeout)

    monkeypatch.setattr(github, "branches", branches)
    add_item(database, "unreadable")
    add_item(database, "closed-pr")
    fake_github.add(5, "closed-pr", "CLOSED")
    assert main(["lease", "sweep"]) == 1
    output = capsys.readouterr()
    assert output.out.splitlines() == ["wrote PR #5 to the work item of closed-pr"]
    assert output.err == "the sweep failed on the work item of unreadable: `gh api graphql` exited 1: HTTP 502\n"
    assert work_items(database) == {"unreadable": (None, None), "closed-pr": (5, None)}


def test_a_project_whose_open_prs_cannot_be_read_is_printed_and_the_sweep_goes_on_then_exits_1(  # noqa: PLR0913
    tmp_path: Path,
    make_repository: MakeRepository,
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    add_project(database, "acme/gadget", make_repository(tmp_path / "gadget", "https://github.com/acme/gadget.git"))
    fake_github.unreachable.add("acme/gadget")
    add_item(database, "closed-pr")
    fake_github.add(5, "closed-pr", "CLOSED")
    assert main(["lease", "sweep"]) == 1
    output = capsys.readouterr()
    assert output.out.splitlines() == ["wrote PR #5 to the work item of closed-pr"]
    assert output.err == (
        "the sweep failed on acme/gadget: `gh api graphql` exited 1: error connecting to api.github.com\n"
    )
