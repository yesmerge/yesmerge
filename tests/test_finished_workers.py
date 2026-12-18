"""The sweep's archive of the sessions of finished workers, from `yesmerge lease sweep` to the archive
marks beside the transcripts. Fakes stand in for GitHub and the Claude CLI."""

import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import FakeClaude, write_transcript

from yesmerge.cli import main
from yesmerge.cli.finished_workers import finished_worker_sessions
from yesmerge.models.work import AcquiredBy, Claim, Closing, Lease, LeaseEnd, WorkItem
from yesmerge.origins import desktop
from yesmerge.store.work import claim, close_work_item, find_open_work_item, open_lease_of_branch

pytestmark = pytest.mark.usefixtures("fake_claude", "fake_github", "registered_checkout")

NOW = datetime.now(UTC)
#: No session id.
NONE: set[str] = set()


def lease_on(database: sqlite3.Connection, session_id: str, acquired_by: AcquiredBy) -> None:
    """A lease of the session on the open work item of the branch of the same name, which a claim
    creates when the branch has none."""
    request = Claim(
        project_id=1, branch=session_id, session_id=session_id, acquired_by=acquired_by, at=NOW, untiered=True
    )
    claim(database, request)


def close(database: sqlite3.Connection, branch: str) -> None:
    """Close the open work item of the branch, which ends its open lease."""
    item = find_open_work_item(database, 1, branch)
    assert item is not None
    lease = open_lease_of_branch(database, 1, branch)
    ends = None if lease is None else LeaseEnd(lease=lease, reason="complete")
    close_work_item(database, Closing(work_item=item, outcome="completed", usage={}, at=NOW, ends=ends))


def transcript(claude_home: Path, session_id: str) -> Path:
    write_transcript(claude_home, session_id, ['{"type": "user"}'])
    return claude_home / "projects" / "-src-widget" / f"{session_id}.jsonl"


def mark_of(path: Path) -> dict[str, object] | None:
    mark = path.parent / path.stem / "archived.json"
    return json.loads(mark.read_text(encoding="utf-8")) if mark.exists() else None


def test_the_sweep_marks_archived_only_the_sessions_of_finished_workers(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    claude_home: Path,
    database: sqlite3.Connection,
    fake_claude: FakeClaude,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A finished worker gets the mark. A worker of open work, a live worker, a session of the human, a
    worker that the human opened in the app and a session whose human unarchived it get none. Once every finished
    worker has its mark, the sweep reads no session list for the archive."""
    lease_on(database, "finished", "runner")
    close(database, "finished")
    lease_on(database, "waiting", "runner")
    lease_on(database, "live", "runner")
    close(database, "live")
    fake_claude.list_session("live", "background", os.getpid(), "live0001")
    lease_on(database, "human", "human")
    close(database, "human")
    lease_on(database, "unarchived", "runner")
    close(database, "unarchived")
    lease_on(database, "opened", "runner")
    close(database, "opened")
    paths = {session: transcript(claude_home, session) for session in ("finished", "waiting", "live", "human")}
    paths["unarchived"] = transcript(claude_home, "unarchived")
    paths["opened"] = transcript(claude_home, "opened")
    (claude_home / "projects" / "-src-widget" / "opened").mkdir()
    (claude_home / "projects" / "-src-widget" / "opened" / "custom-title.json").write_text('{"title": "a worker"}')
    unarchive = {"archived": False, "at": NOW.isoformat(), "by": "human"}
    (claude_home / "projects" / "-src-widget" / "unarchived").mkdir()
    (claude_home / "projects" / "-src-widget" / "unarchived" / "archived.json").write_text(json.dumps(unarchive))
    assert main(["lease", "sweep"]) == 0
    assert "archive: marked the finished worker finished archived beside 1 transcript(s)" in capsys.readouterr().out
    mark = mark_of(paths["finished"])
    assert mark is not None
    assert mark["archived"] is True
    assert mark["by"] == "sdk"
    assert datetime.fromisoformat(str(mark["at"])) >= datetime.fromtimestamp(paths["finished"].stat().st_mtime, UTC)
    assert [mark_of(paths[session]) for session in ("waiting", "live", "human", "opened")] == [None] * 4
    assert mark_of(paths["unarchived"]) == unarchive
    fake_claude.sessions.clear()
    close(database, "waiting")
    assert main(["lease", "sweep"]) == 0
    assert mark_of(paths["live"]) is not None
    assert mark_of(paths["waiting"]) is not None
    capsys.readouterr()
    fake_claude.list_fails = True
    assert main(["lease", "sweep"]) == 0
    assert "archive:" not in capsys.readouterr().out


def test_a_session_with_a_mark_beside_one_copy_of_its_transcript_gets_no_other_mark(
    claude_home: Path, database: sqlite3.Connection
) -> None:
    """The human unarchived the session in the folder that it moved to, and the first folder has no mark."""
    lease_on(database, "moved", "runner")
    close(database, "moved")
    first = transcript(claude_home, "moved")
    moved = claude_home / "projects" / "-src-widget-moved" / "moved.jsonl"
    moved.parent.mkdir()
    moved.write_text('{"type": "user"}\n')
    unarchive = {"archived": False, "at": NOW.isoformat(), "by": "human"}
    (moved.parent / "moved").mkdir()
    (moved.parent / "moved" / "archived.json").write_text(json.dumps(unarchive))
    assert main(["lease", "sweep"]) == 0
    assert mark_of(first) is None
    assert mark_of(moved) == unarchive


def test_a_failed_mark_fails_the_sweep_and_names_the_mark(
    claude_home: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    lease_on(database, "finished", "runner")
    close(database, "finished")
    path = transcript(claude_home, "finished")
    (path.parent / "finished").write_text("a file where the folder of the mark goes")
    assert main(["lease", "sweep"]) == 1
    assert str(path.parent / "finished" / "archived.json") in capsys.readouterr().err


def test_a_mark_that_exists_is_never_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "s-1.jsonl"
    path.touch()
    assert not desktop.has_archive_mark(path)
    assert desktop.mark_archived(path, NOW)
    first = (tmp_path / "s-1" / "archived.json").read_text(encoding="utf-8")
    assert desktop.has_archive_mark(path)
    assert not desktop.mark_archived(path, NOW + timedelta(hours=1))
    assert (tmp_path / "s-1" / "archived.json").read_text(encoding="utf-8") == first
    assert [entry.name for entry in (tmp_path / "s-1").iterdir()] == ["archived.json"]


def lease(session_id: str | None, acquired_by: AcquiredBy, work_item_id: int) -> Lease:
    return Lease(
        id=0,
        work_item_id=work_item_id,
        session_id=session_id,
        acquired_by=acquired_by,
        started_at=NOW,
        ended_at=NOW,
        end_reason="complete",
    )


def item(work_item_id: int, closed: bool) -> WorkItem:
    return WorkItem(
        id=work_item_id,
        project_id=1,
        branch=f"branch-{work_item_id}",
        pr_number=None,
        started_at=NOW,
        closed_at=NOW if closed else None,
        outcome="completed" if closed else None,
        usage=None,
    )


@pytest.mark.parametrize(
    ("leases", "finished"),
    [
        ([lease("s", "runner", 1)], {"s"}),
        ([lease("s", "resume", 1)], {"s"}),
        ([lease("s", "runner", 2)], NONE),
        ([lease("s", "human", 1)], NONE),
        ([lease("s", "takeover", 1)], NONE),
        ([lease("s", "runner", 1), lease("s", "resume", 2)], NONE),
        ([lease("s", "runner", 1), lease("s", "human", 1)], NONE),
        ([lease(None, "runner", 1)], NONE),
    ],
)
def test_a_finished_worker_holds_only_leases_of_the_runner_on_closed_work(
    leases: list[Lease], finished: set[str]
) -> None:
    assert finished_worker_sessions(leases, [item(1, closed=True), item(2, closed=False)]) == finished


def test_the_sweep_without_finished_workers_reads_the_session_list_only_for_the_open_lease(
    database: sqlite3.Connection, fake_claude: FakeClaude
) -> None:
    lease_on(database, "waiting", "runner")
    assert main(["lease", "sweep"]) == 0
    assert fake_claude.list_reads == 1
