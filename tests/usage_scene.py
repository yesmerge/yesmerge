"""The project `acme/widget` as the Usage tab and the History tab read it, over one week. `conftest.py`
loads this module as a plugin, so each test file gets the fixtures `usage_widget` and `usage_client`:
the tests of the core's chart and the tests of the tiles, the strips and the tables of the add-on
`insights`.

The week started 30 hours before the current hour. A sample at each whole hour reads a weekly
percentage that rises one point an hour, and each hour before the current one holds one response of
$15 of list price. Every rate is therefore 1% of the week for $15, and each row is 1% of the week."""

import html
import os
import re
import subprocess
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from conftest import FakeGithub, MakeRepository, git
from dashboard_pages import (
    dashboard_client,
)
from fastapi.testclient import TestClient
from sample_rows import insert

from yesmerge.dashboard import server
from yesmerge.domain.pricing import hour_of
from yesmerge.models.github import ChangedFile, ClosedPullRequestTitle
from yesmerge.origins import github
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.projects import add_project
from yesmerge.store.rows import utc_text

NOW = datetime.now(UTC)
HOUR = timedelta(hours=1)
WEEK = timedelta(days=7)
CURRENT_HOUR = hour_of(NOW)
WEEK_START = CURRENT_HOUR - 30 * HOUR
RESET = WEEK_START + timedelta(days=7)
FIRST_SAMPLE = WEEK_START - 30 * HOUR
#: The newest sample lies inside the current hour, and less than 30 minutes before now.
NEWEST_SAMPLE_AT = CURRENT_HOUR + (NOW - CURRENT_HOUR) / 2
TIDY, HOTFIX = 1, 2
#: The fixture's `yesmerge.toml`, which the fixture commits 40 hours before the week's start.
CONFIG = '[project]\ndefault_branch = "main"\n'
CONFIG_COMMIT_HOURS = -40
#: The text that turns `[tiers] approve_every_pr` on.
SWITCH_ON = "\n[tiers]\napprove_every_pr = true\n"
AFTER_THE_FIRST_LEASE = ("waiting for the human", "waiting for a session")
#: One million input tokens of the pinned Opus price cost $15.
DOLLARS_15 = {"input": 1_000_000, "output": 0, "cache_write": 0, "cache_read": 0}


def at(hours: float) -> str:
    """The stored time `hours` after the week's start."""
    return utc_text(WEEK_START + hours * HOUR)


def commit_at(checkout: Path, hours: float, message: str) -> None:
    """Commit every file of the checkout, dated `hours` after the week's start."""
    date = (WEEK_START + hours * HOUR).isoformat()
    git(checkout, "add", ".")
    subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--quiet", "--message", message],
        cwd=checkout,
        env={**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date},
        check=True,
    )


def no_closed_pull_requests(repo: str, day: date, timeout: float) -> list[ClosedPullRequestTitle]:
    return []


def changed(path: str) -> ChangedFile:
    return ChangedFile(path=path, additions=1, deletions=0, status="modified", previous_path=None)


def code_files(repo: str, number: int, timeout: float) -> list[ChangedFile]:
    return [changed("src/widget.py")]


def spec_files(repo: str, number: int, timeout: float) -> list[ChangedFile]:
    return [changed("docs/specs/tidy-design.md")]


@pytest.fixture
def usage_widget(  # noqa: PLR0913
    tmp_path: Path,
    make_repository: MakeRepository,
    pinned_opus_price: None,
    monkeypatch: pytest.MonkeyPatch,
    fake_github: FakeGithub,
) -> Path:
    checkout = make_repository(tmp_path / "widget", None)
    (checkout / "yesmerge.toml").write_text(CONFIG)
    commit_at(checkout, CONFIG_COMMIT_HOURS, "the configuration")
    git(checkout, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setattr(github, "pull_requests_closed_since", no_closed_pull_requests)
    monkeypatch.setattr(github, "files", code_files)
    with open_database() as connection:
        add_project(connection, "acme/widget", checkout)
        _write_work(connection)
        _write_samples(connection)
        _write_rows(connection, Path(f"{checkout}-worktrees"))
        blocks = [
            ("memory", at(-10), at(-7)),
            ("stale", at(-2), at(1)),
            ("memory", at(3), at(4)),
            ("pace", at(25), None),
        ]
        for cause, started, ended in blocks:
            block = {"cause": cause, "reason": f"{cause}: the reason", "started_at": started, "ended_at": ended}
            insert(connection, "launch_blocks", block)
    return checkout


def _write_work(connection: Connection) -> None:
    """TIDY: a lease of the runner for 20 hours, tests passed at hour 10, a Claude review at hour 20 and
    the merge and the close at hour 21. HOTFIX: an item of no plan, without a lease, closed at hour 26."""
    for item_id, branch, pr_number, closed in [(TIDY, "tidy/T1", 11, 21), (HOTFIX, "hotfix", None, 26)]:
        item = {"id": item_id, "project_id": 1, "branch": branch, "pr_number": pr_number, "started_at": at(0)}
        insert(connection, "work_items", item | {"closed_at": at(closed), "outcome": "completed", "usage": None})
    lease = {"work_item_id": TIDY, "session_id": "s-worker", "acquired_by": "runner", "started_at": at(0)}
    insert(connection, "leases", lease | {"ended_at": at(20), "end_reason": "complete"})
    evidence = {"work_item_id": TIDY, "head_sha": "h1", "check": "tests", "passed": 1, "detail": "ok", "at": at(10)}
    insert(connection, "evidence_checks", evidence)
    run = {"work_item_id": TIDY, "head_sha": "h1", "review_number": 1, "vendor": "claude", "model": "claude-opus-5-5"}
    run |= {"implementer_model": "claude-opus-5-5", "role": "scheduled", "status": "ok", "independence": "clean"}
    insert(
        connection,
        "review_runs",
        run | {"started_at": at(20), "recorded_at": at(21), "reviewer_session_id": "s-review"},
    )
    delivery = {"work_item_id": TIDY, "evaluated_head": "h1", "stage": 4, "merge_sha": "m", "merged_at": at(21)}
    insert(connection, "deliveries", delivery | {"closed_at": at(21)})


def _write_samples(connection: Connection) -> None:
    """A sample at each whole hour, and a newer one in the current hour that reads the same percentage."""
    moment = FIRST_SAMPLE
    while moment <= CURRENT_HOUR:
        _sample(connection, moment, moment)
        moment += HOUR
    _sample(connection, NEWEST_SAMPLE_AT, CURRENT_HOUR)


def _sample(connection: Connection, moment: datetime, percent_of: datetime) -> None:
    """The previous week reads 70 minus its hours before the reset. The current week reads one more
    than its hours since its start."""
    hours = (percent_of - WEEK_START) / HOUR
    start = WEEK_START if hours >= 0 else WEEK_START - timedelta(days=7)
    sample = {
        "vendor": "claude",
        "at": utc_text(moment),
        "failed": 0,
        "seven_day_percent": 70 + hours if hours < 0 else hours + 1,
    }
    sample |= {"seven_day_resets_at": utc_text(start + timedelta(days=7)), "window_started_at": utc_text(start)}
    insert(
        connection, "usage_samples", sample | {"five_hour_percent": 12.0, "five_hour_resets_at": utc_text(NOW + HOUR)}
    )


def _write_rows(connection: Connection, worktrees: Path) -> None:
    """One $15 row in each hour before the current one: the worker of TIDY for 20 hours, its reviewer
    for 2, then a human for 4 hours in the worktree of HOTFIX and 4 hours elsewhere. Before the week,
    a human elsewhere. One more row of TIDY's worker, of a model without a price."""
    for hour in range(-30, 30):
        session, cwd = "s-old", "/elsewhere"
        if 0 <= hour < 20:
            session, cwd = "s-worker", str(worktrees / "tidy/T1")
        elif 20 <= hour < 22:
            session = "s-review"
        elif 22 <= hour < 26:
            session, cwd = "s-human", str(worktrees / "hotfix")
        elif hour >= 26:
            session = "s-human"
        insert(connection, "usage_attributions", _row(f"m{hour}", session, cwd, hour + 0.5))
    insert(connection, "usage_attributions", _row("m-new", "s-worker", str(worktrees / "tidy/T1"), 5.5, "claude-new"))


def _row(message_id: str, session: str, cwd: str, hours: float, model: str = "claude-opus-5-5") -> dict[str, str | int]:  # noqa: PLR0913
    row = {"message_id": message_id, "session_id": session, "file_created_at": at(-30), "at": at(hours)}
    return row | {"model": model, "cwd": cwd} | DOLLARS_15


def text_of(page: str) -> str:
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", page).split()))


#: The local days of the current week: its first day, which starts at the week's start, the full day after it, and
#: the day of the reset. The last day of the week before is the day of the moment just before the week's start.
FIRST_DAY = WEEK_START.astimezone().date()
FULL_DAY = FIRST_DAY + timedelta(days=1)
LAST_DAY = (RESET - timedelta(microseconds=1)).astimezone().date()
LAST_DAY_BEFORE = (WEEK_START - timedelta(microseconds=1)).astimezone().date()
FIRST_DAY_BEFORE = (WEEK_START - WEEK).astimezone().date()
ONE_DAY = timedelta(days=1)


def local_midnight(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time()).astimezone()


@pytest.fixture
def usage_client(usage_widget: Path) -> Generator[TestClient]:
    with dashboard_client(server.create_app()) as opened:
        yield opened
