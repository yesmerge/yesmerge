"""`yesmerge confirmations`: the guard confirmations of the last days, newest first, each with its
project, the branch of its lease, its session, its rules, its call and its reason."""

import sqlite3
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from sample_rows import PARENT_ROWS, insert

from yesmerge.cli import main
from yesmerge.domain.display import local_time
from yesmerge.store.connection import open_database
from yesmerge.store.rows import utc_text

NOW = datetime.now(UTC)
#: The session, project, confirmation time and whether the warning was confirmed, of each row.
ROWS = (
    ("s-recent-session", 1, NOW - timedelta(hours=2), True),
    ("s-other", 2, NOW - timedelta(days=3), True),
    ("s-open", 1, NOW - timedelta(hours=1), False),
    ("s-old", 1, NOW - timedelta(days=9), True),
)


@pytest.fixture
def connection() -> Generator[sqlite3.Connection]:
    with open_database() as opened:
        insert(opened, *PARENT_ROWS[0])
        insert(opened, "projects", {"id": 2, "repo": "acme/gadget", "primary_checkout": "/src/gadget"})
        started = utc_text(NOW - timedelta(days=1))
        insert(opened, "work_items", {"id": 1, "project_id": 1, "branch": "backlog/7", "started_at": started})
        lease = {"work_item_id": 1, "session_id": "s-recent-session", "acquired_by": "human", "started_at": started}
        insert(opened, "leases", lease)
        for index, (session, project_id, at, confirmed) in enumerate(ROWS):
            row = {"code": f"AC{index}E", "project_id": project_id, "session_id": session, "rules": "merge-route"}
            row |= {"fingerprint": session, "excerpt": f"gh pr merge {index}", "warned_at": utc_text(at)}
            if confirmed:
                row |= {"reason": f"the reason of {session}", "confirmed_at": utc_text(at)}
            insert(opened, "guard_confirmations", row)
        yield opened


def lines_of(index: int, repo: str, branch: str = "no lease") -> list[str]:
    """The lines of the row `index` of `ROWS`, whose project has the repository `repo` and whose session
    held a lease of `branch` at the warning."""
    session, _, at, _ = ROWS[index]
    return [
        f"{local_time(at)}  {repo}  {branch}  session {session}  merge-route",
        f"  call: gh pr merge {index}",
        f"  reason: the reason of {session}",
    ]


RECENT = lines_of(0, "acme/widget", "backlog/7")
OTHER = lines_of(1, "acme/gadget")
OLD = lines_of(3, "acme/widget")


@pytest.mark.usefixtures("connection")
@pytest.mark.parametrize(
    ("arguments", "lines"),
    [
        ([], [*RECENT, *OTHER]),
        (["--days", "10"], [*RECENT, *OTHER, *OLD]),
        (["--project", "acme/widget"], RECENT),
        (["--days", "1", "--project", "acme/gadget"], ["no guard confirmation in the last 1 days"]),
    ],
    ids=["seven-days-every-project", "ten-days", "one-project", "none-in-the-window"],
)
def test_the_command_lists_the_confirmed_warnings_of_the_window_newest_first(
    capsys: pytest.CaptureFixture[str], arguments: list[str], lines: list[str]
) -> None:
    assert main(["confirmations", *arguments]) == 0
    assert capsys.readouterr().out.splitlines() == lines


@pytest.mark.usefixtures("connection")
def test_a_project_that_is_not_registered_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["confirmations", "--project", "acme/other"]) != 0
    assert "no project of acme/other is registered" in capsys.readouterr().err


def test_a_call_of_two_lines_shows_on_one_line(
    connection: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    row = {"code": "AC9E", "project_id": 1, "session_id": "s-two", "rules": "tool-install", "fingerprint": "s-two"}
    row |= {"excerpt": "cd /src/widget\nuv tool install .", "warned_at": utc_text(NOW)}
    insert(
        connection,
        "guard_confirmations",
        row | {"reason": "a first line\na second line", "confirmed_at": utc_text(NOW)},
    )
    assert main(["confirmations", "--days", "1"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1:3] == ["  call: cd /src/widget; uv tool install .", "  reason: a first line; a second line"]
