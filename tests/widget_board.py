"""The project `acme/widget` as the board reads it: a clone of a bare `origin`, the fake GitHub of
`conftest.FakeGithub`, and the leases, transcripts and launch notes of its work. PR #1 on `widget/T1`
merged. PR #2 on `widget/T2` is open at tier human, and the runner's worker of `widget/T2` is gone at
`GATE: waiting`. PR #9 on `fix/typo` is open and has no work item. The branch `widget/T4` has a throttled launch note and no PR,
so no row of the board shows it. `yesmerge board` and the dashboard's board read the same project.
`conftest.py` loads this module as a plugin, so each test file gets the fixtures `board_github`,
`board_checkout`, `board_database` and `board_client`."""

import os
import sqlite3
from collections.abc import Generator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import (
    CALL_TIMEOUT,
    FakeClaude,
    FakeGithub,
    MakeRepository,
    RegisteredCheckout,
    git,
    registered,
    response_line,
    write_transcript,
)
from dashboard_pages import dashboard_client, with_limit_bars
from fastapi.testclient import TestClient
from sample_rows import insert

from yesmerge.dashboard import server
from yesmerge.domain.backlog import ItemText, item_body
from yesmerge.domain.clock import local_day_start
from yesmerge.models.answers import NewHumanAnswer
from yesmerge.models.deliveries import DeliveryStep
from yesmerge.models.github import BACKLOG_LABEL, NO_SUB_ISSUES, BacklogIssue, PullRequestState
from yesmerge.models.launch_notes import LaunchNote
from yesmerge.models.tier_changes import Tier
from yesmerge.models.usage import TokenCounts
from yesmerge.models.work import AcquiredBy, Claim, Intake, Lease
from yesmerge.store.human_answers import add_answer
from yesmerge.store.launch_notes import put_launch_note
from yesmerge.store.rows import utc_text
from yesmerge.store.work import claim, end_lease

REPO = "acme/widget"
HEAD = "c" * 40
YESMERGE_TOML = """
[project]
default_branch = "main"
"""
MODEL = "claude-opus-5-5"
THROTTLE = "the worker cap of 2 is reached"
TASK_TIERS: dict[str, Tier] = {"widget/T2": "human", "widget/T4": "auto", "backlog/40": "human", "backlog/41": "auto"}


#: The body of each PR of the widget, whose intake line passes the gate's check.
PULL_REQUEST_BODY = 'Tier: human — list: "spend"\n\nWhat the PR builds.'
#: How long before the fake's `now` each PR of the widget opened.
PULL_REQUEST_AGE = timedelta(hours=30)


def widget_opened(fake: FakeGithub) -> datetime:
    """When each PR of the widget opened."""
    return fake.now - PULL_REQUEST_AGE


def add_widget_pull_requests(fake: FakeGithub) -> None:
    """PR #1 on `widget/T1`, which merged three days ago, and the open PRs #2 on `widget/T2` and #9 on
    `fix/typo`, all mergeable at `HEAD` with an intake line. A branch without a PR was never pushed."""
    fake.every_branch_pushed = False
    fake.head_sha = HEAD
    fake.merge_base = "b" * 40
    fake.mergeable = "MERGEABLE"
    pulls: tuple[tuple[int, str, PullRequestState], ...] = (
        (1, "widget/T1", "MERGED"),
        (2, "widget/T2", "OPEN"),
        (9, "fix/typo", "OPEN"),
    )
    for number, branch, state in pulls:
        fake.add(number, branch, state, widget_opened(fake))
        fake.bodies[number] = PULL_REQUEST_BODY
    fake.closed_at[1] = fake.now - timedelta(days=3)


def add_other_issue(fake: FakeGithub, number: int, title: str) -> None:
    """Open issue `number` without the label `backlog`, such as a parent issue."""
    fake.issues[number] = (title, "")
    fake.labels[number] = []
    fake.created[number] = widget_opened(fake)


def replace_backlog(fake: FakeGithub, issues: Sequence[BacklogIssue]) -> None:
    """Make `issues` the whole open backlog of the widget."""
    for number in [issue.number for issue in fake.open_backlog_issues(REPO, CALL_TIMEOUT)]:
        del fake.issues[number]
        fake.parents.pop(number, None)
    for issue in issues:
        fake.put_issue(issue)


def widget_checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """The primary checkout, a clone of a bare `origin`."""
    return make_repository.cloned(tmp_path, {"yesmerge.toml": YESMERGE_TOML})


def add_widget_work(connection: sqlite3.Connection, now: datetime, claude_home: Path) -> None:
    """Add to the registered project the work item of T2, whose human session ended at
    `GATE: decision` and whose runner's worker, started today and gone now, ended at `GATE: waiting`,
    and the throttled launch note of T4."""
    first = open_lease(connection, "widget/T2", "session-old", "human", now - timedelta(hours=30))
    end_lease(connection, first, "session-gone", now - timedelta(hours=20))
    open_lease(connection, "widget/T2", "session-new", "runner", local_day_start(now))
    respond(claude_home, "session-old", "Pick one.\n\nGATE: decision", now - timedelta(hours=25))
    respond(claude_home, "session-new", "Waiting.\n\nGATE: waiting for #9 to merge", now - timedelta(hours=2))
    note = LaunchNote(
        project_id=1,
        branch="widget/T4",
        kind="throttled",
        reason=THROTTLE,
        since=now - timedelta(minutes=12),
    )
    put_launch_note(connection, note)


def add_open_delivery(  # noqa: PLR0913 -- one model of the delivery would serve only this insert
    connection: sqlite3.Connection, branch: str, pr: int, merged_at: datetime
) -> None:
    """Add a work item of the branch and its open delivery, whose probes passed and whose owner is gone."""
    item = {"project_id": 1, "branch": branch, "pr_number": pr, "started_at": utc_text(merged_at)}
    insert(connection, "work_items", item)
    [item_id] = connection.execute("SELECT id FROM work_items WHERE branch = ?", (branch,)).fetchone()
    row = {"work_item_id": item_id, "evaluated_head": HEAD, "stage": DeliveryStep.VERIFIED, "merge_sha": "def"}
    insert(connection, "deliveries", row | {"merged_at": utc_text(merged_at)})


def open_lease(  # noqa: PLR0913
    connection: sqlite3.Connection, branch: str, session: str, acquired_by: AcquiredBy, at: datetime
) -> Lease:
    """Open a lease of the branch, creating its work item at the branch's tier."""
    intake = Intake(tier=TASK_TIERS[branch], criterion="criterion 1")
    request = Claim(project_id=1, branch=branch, session_id=session, acquired_by=acquired_by, at=at, intake=intake)
    return claim(connection, request)


def respond(claude_home: Path, session: str, text: str, at: datetime) -> None:  # noqa: PLR0913
    write_transcript(claude_home, session, [response_line(f"msg-{session}-{at}", MODEL, at, TokenCounts(), text)])


def hold_by_a_live_worker(fake_claude: FakeClaude, session: str, status: str) -> None:
    """`session` is listed as a background session of this test's own process, at `status`."""
    fake_claude.list_session(session, "background", os.getpid(), f"short-{session}")
    fake_claude.sessions[-1] |= {"status": status, "waitingFor": "permission prompt"}


def a_stop_ends_the_process(fake_claude: FakeClaude) -> None:
    """`claude stop` lists the stopped session without a process, as the CLI does."""

    def exit_the_process(short_id: str) -> None:
        stopped = next(session for session in fake_claude.sessions if session["id"] == short_id)
        stopped |= {"pid": None, "status": None}

    fake_claude.on_stop = exit_the_process


def answer_in_another_session(connection: sqlite3.Connection, said_at: datetime) -> None:
    """Record the human's answer on PR #2, said at `said_at` in the session `session-answer`."""
    answer = NewHumanAnswer(
        project_id=1,
        number=2,
        comment_id=1,
        said_at=said_at,
        words="Leave the switches out.",
        said_in_session="session-answer",
        body="The human answered with this message:\n\n> Leave the switches out.",
        recorded_at=said_at,
    )
    add_answer(connection, answer)


def backlog_issue(  # noqa: PLR0913
    number: int, labels: tuple[str, ...], days_ago: int, recurrences: str = "", after: tuple[int, ...] = ()
) -> BacklogIssue:
    """Backlog issue `number` with the label `backlog` after `labels`, opened `days_ago` days ago."""
    body = (
        item_body(ItemText(why=f"Why {number}.", where=f"app/{number}.py:3", source="daily review", after=after))
        + recurrences
    )
    created = datetime.now(UTC) - timedelta(days=days_ago)
    return BacklogIssue(
        number=number,
        title=f"Issue {number}",
        body=body,
        labels=(*labels, BACKLOG_LABEL),
        created_at=created,
        parent=None,
        sub_issues=NO_SUB_ISSUES,
        author="acme",
        author_role="OWNER",
    )


#: The open backlog issues of the widget: #43 at tier auto, and #40, #41 and #42 at tier human.
ISSUES = [
    backlog_issue(43, ("tier:auto",), 1),
    backlog_issue(
        40, ("tier:human",), 9, "\n## Recurrence\n\n- 2026-09-20, daily review\n- 2026-09-24, daily review\n"
    ),
    backlog_issue(41, ("tier:human", "cleanup"), 5),
    backlog_issue(42, ("tier:human",), 3),
]


@pytest.fixture
def board_github(fake_github: FakeGithub) -> FakeGithub:
    """The fake GitHub of the widget, with the PRs of `add_widget_pull_requests` and a backlog of `ISSUES`."""
    add_widget_pull_requests(fake_github)
    for issue in ISSUES:
        fake_github.put_issue(issue)
    return fake_github


@pytest.fixture
def board_registration(
    tmp_path: Path, make_repository: MakeRepository, monkeypatch: pytest.MonkeyPatch
) -> Generator[RegisteredCheckout]:
    """The registered widget checkout, as the current folder. A plugin cannot override
    `repository_folder` of `conftest`, so the fixture registers the clone itself."""
    with registered(widget_checkout(tmp_path, make_repository), monkeypatch) as opened:
        yield opened


@pytest.fixture
def board_checkout(board_registration: RegisteredCheckout) -> Path:
    return board_registration.folder


@pytest.fixture
def worktree_of_t2(tmp_path: Path, board_checkout: Path) -> Path:
    """The worktree of the branch of T2, outside the primary checkout."""
    worktree = tmp_path / "worktrees" / "T2"
    git(board_checkout, "worktree", "add", "-b", "widget/T2", str(worktree))
    return worktree


@pytest.fixture
def board_database(  # noqa: PLR0913
    board_registration: RegisteredCheckout,
    board_github: FakeGithub,
    fake_claude: FakeClaude,
    claude_home: Path,
    midday_time: None,
) -> sqlite3.Connection:
    """The widget's work, added after the local zone is set. Its runner's lease of T2 opens at local
    midnight, so the lease is today's and past its bind timeout."""
    add_widget_work(board_registration.connection, board_github.now, claude_home)
    return board_registration.connection


@pytest.fixture
def board_client(board_database: sqlite3.Connection) -> Generator[TestClient]:
    """A test client of the dashboard over the widget's work, after the first build of the limit bars."""
    with dashboard_client(server.create_app()) as opened:
        yield with_limit_bars(opened)
