"""The project `acme/widget` as the Reviews tab reads it: two merged PRs, their reviewer runs and
findings, an escape, and a git repository that holds the two merge commits. The rows are written
straight into the tables. `conftest.py` loads this module as a plugin, so each test file gets the
fixtures `reviews_widget` and `reviews_client`: the tests of the core's tiles and the tests of the
drill-down of the add-on `insights`."""

from collections.abc import Generator
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest
from conftest import MakeRepository, git
from dashboard_pages import dashboard_client
from fastapi.testclient import TestClient
from sample_rows import insert

from yesmerge.dashboard import server
from yesmerge.domain.review_tiles import tile_weeks
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.projects import add_project
from yesmerge.store.rows import utc_text

CODE_PR, PROSE_PR = 1, 2
#: Why the round's launch skipped a run, as `round1_skip_reason` writes it.
SKIP_REASON = "its week is at 40% in a sample 3 minutes old, at or over the pace line of 28.6%"
#: The one file that each PR's merge brought.
FILES = {CODE_PR: "app.py", PROSE_PR: "notes/guide.md"}


def merge_time() -> datetime:
    """The noon of the Monday of the newest report week, when each PR merged. Under `midday_time` the
    local clock reads about noon, far from the Sunday 06:00 that starts a new report week, so the
    newest week stays the same through the test."""
    return datetime.combine(tile_weeks(datetime.now(UTC))[-1].first + timedelta(days=1), time(12)).astimezone()


def commit_file(checkout: Path, path: str) -> str:
    """Commit one new file, and return the commit."""
    (checkout / path).parent.mkdir(parents=True, exist_ok=True)
    (checkout / path).write_text(f"{path}\n")
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", f"add {path}")
    return git(checkout, "rev-parse", "HEAD")


@pytest.fixture
def reviews_widget(tmp_path: Path, make_repository: MakeRepository, midday_time: None) -> Path:
    """The registered project `acme/widget`. PR 1 merged a code file with a review whose finding was
    accepted and serious, and a second round. PR 2 merged a prose file with one declined finding, and
    an escape names it."""
    checkout = make_repository(tmp_path / "widget", None)
    (checkout / "yesmerge.toml").write_text('[project]\ndefault_branch = "main"\n')
    merges = {item: commit_file(checkout, path) for item, path in FILES.items()}
    with open_database() as connection:
        add_project(connection, "acme/widget", checkout)
        for item, merge in merges.items():
            write_merged_pr(connection, item, merge)
        _write_finding(connection, CODE_PR, "none")
        _write_finding(connection, PROSE_PR, "2")
        insert(
            connection,
            "work_items",
            {"id": 3, "project_id": 1, "branch": "repair", "started_at": utc_text(merge_time())},
        )
        insert(
            connection,
            "escapes",
            {"work_item_id": 3, "introduced_pr": 100 + PROSE_PR, "stage": "E", "cause": "no-test"},
        )
    return checkout


def write_merged_pr(connection: Connection, item: int, merge: str) -> None:
    """The work item, the reviewer runs and the delivery of a PR merged at `merge_time`. The code PR
    has two rounds, and every other PR one."""
    started = utc_text(merge_time() - timedelta(hours=3))
    work_item = {"id": item, "project_id": 1, "branch": f"backlog/{item}", "pr_number": 100 + item}
    insert(connection, "work_items", work_item | {"started_at": started})
    rounds = (1, 2) if item == CODE_PR else (1,)
    for number in rounds:
        run = {"id": item * 10 + number, "work_item_id": item, "head_sha": f"h{number}", "review_number": number}
        run |= {"vendor": "claude", "model": "claude-opus-5-5", "implementer_model": "claude-opus-5-5"}
        run |= {"role": "scheduled", "status": "ok", "independence": "clean"}
        insert(connection, "review_runs", run | {"started_at": started, "recorded_at": started})
    delivery = {"work_item_id": item, "evaluated_head": "h", "stage": 4, "merge_sha": merge}
    insert(connection, "deliveries", delivery | {"merged_at": utc_text(merge_time())})


def _write_finding(connection: Connection, item: int, gate_failed: str) -> None:
    """A finding of score 8 on the file of the PR's merge, at its first round."""
    finding = {"run_id": item * 10 + 1, "artifact": "code", "dedup_key": f"{item}-finding", "score": 8}
    finding |= {"path": FILES[item], "severity_claimed": "must-fix", "gate_failed": gate_failed}
    insert(connection, "review_findings", finding | {"fix_disposition": "as-proposed"})


@pytest.fixture
def reviews_client(reviews_widget: Path) -> Generator[TestClient]:
    with dashboard_client(server.create_app()) as opened:
        yield opened
