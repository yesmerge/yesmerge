"""The archive marks of the sessions of workers, from `yesmerge lease sweep` and from a launch to the
marks beside the transcripts. Fakes stand in for GitHub and the Claude CLI."""

import json
import os
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import FakeClaude, write_transcript

from yesmerge.cli import main
from yesmerge.cli.worker_sessions import archive_new_worker, finished_worker_sessions, worker_sessions
from yesmerge.models import YesMergeError
from yesmerge.models.work import AcquiredBy, Claim, Closing, Lease, LeaseEnd, WorkItem
from yesmerge.origins import desktop
from yesmerge.store.work import claim, close_work_item, find_open_work_item, open_lease_of_branch

pytestmark = pytest.mark.usefixtures("fake_claude", "fake_github", "registered_checkout")

NOW = datetime.now(UTC)
#: The longest path that Windows takes in its classic form, on a machine with the default of no long paths.
WINDOWS_PATH_LIMIT = 260
#: A project folder whose name holds a deep path, within the 255 characters of one name.
LONG_PROJECT_FOLDER = "C--Users-alice-" + "a" * 200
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


def hidden_by_the_app(path: Path) -> bool:
    """Whether the app's sidebar leaves the session out: a mark says archived at a time no earlier than
    the last change of the transcript."""
    mark = mark_of(path)
    changed_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    return mark is not None and mark["archived"] is True and changed_at <= datetime.fromisoformat(str(mark["at"]))


def test_the_sweep_marks_archived_the_sessions_of_workers_and_no_session_of_the_human(
    claude_home: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """A finished worker and a worker of open work get the mark. A session of
    the human, a worker that the human opened in the app and one that the human unarchived get none."""
    for session in ("finished", "waiting", "unarchived", "opened"):
        lease_on(database, session, "runner")
    lease_on(database, "human", "human")
    close(database, "finished")
    sessions = ("finished", "waiting", "human", "unarchived", "opened")
    paths = {session: transcript(claude_home, session) for session in sessions}
    (claude_home / "projects" / "-src-widget" / "opened").mkdir()
    (claude_home / "projects" / "-src-widget" / "opened" / "custom-title.json").write_text('{"title": "a worker"}')
    unarchive = {"archived": False, "at": NOW.isoformat(), "by": "human"}
    (claude_home / "projects" / "-src-widget" / "unarchived").mkdir()
    (claude_home / "projects" / "-src-widget" / "unarchived" / "archived.json").write_text(json.dumps(unarchive))
    assert main(["lease", "sweep"]) == 0
    assert "archive: marked the worker finished archived beside 1 transcript(s)" in capsys.readouterr().out
    hidden = {session for session, path in paths.items() if hidden_by_the_app(path)}
    assert hidden == {"finished", "waiting"}
    assert [mark_of(paths[session]) for session in ("human", "opened")] == [None] * 2
    assert mark_of(paths["unarchived"]) == unarchive
    assert main(["lease", "sweep"]) == 0
    assert "archive:" not in capsys.readouterr().out


def test_a_marked_worker_stays_hidden_while_it_writes_its_transcript(
    claude_home: Path, database: sqlite3.Connection
) -> None:
    lease_on(database, "live", "runner")
    path = transcript(claude_home, "live")
    assert main(["lease", "sweep"]) == 0
    later = (NOW + timedelta(days=30)).timestamp()
    os.utime(path, (later, later))
    assert hidden_by_the_app(path)


def test_a_new_worker_is_hidden_before_its_transcript_exists(claude_home: Path) -> None:
    archive_new_worker("new", Path("/src/widget.2"))
    path = claude_home / "projects" / "-src-widget-2" / "new.jsonl"
    path.write_text('{"type": "user"}\n')
    assert hidden_by_the_app(path)


def test_a_relaunched_worker_that_the_human_opened_in_the_app_gets_no_mark(claude_home: Path) -> None:
    path = transcript(claude_home, "opened")
    (path.parent / "opened").mkdir()
    (path.parent / "opened" / "custom-title.json").write_text('{"title": "a worker"}')
    archive_new_worker("opened", Path("/src/widget"))
    assert mark_of(path) is None


def test_the_sweep_marks_a_copy_of_the_transcript_that_has_no_mark_yet(
    claude_home: Path, database: sqlite3.Connection
) -> None:
    """The first copy holds its mark, and a failed write or a later move left the second one without."""
    lease_on(database, "moved", "runner")
    assert desktop.mark_archived(transcript(claude_home, "moved"), NOW)
    moved = claude_home / "projects" / "-src-widget-moved" / "moved.jsonl"
    moved.parent.mkdir()
    moved.write_text('{"type": "user"}\n')
    assert main(["lease", "sweep"]) == 0
    assert hidden_by_the_app(moved)


def test_a_mark_in_another_form_counts_as_unarchived_and_a_failed_read_raises(tmp_path: Path) -> None:
    (tmp_path / "s-1").mkdir()
    (tmp_path / "s-1" / "archived.json").write_text("{")
    assert desktop.archive_state(tmp_path / "s-1.jsonl") is False
    (tmp_path / "s-2" / "archived.json").mkdir(parents=True)
    with pytest.raises(YesMergeError, match="could not be read"):
        desktop.archive_state(tmp_path / "s-2.jsonl")


def test_a_projects_folder_that_cannot_be_read_fails_no_launch(
    claude_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (claude_home / "projects").rmdir()
    archive_new_worker("new", Path("/src/widget"))
    assert "archive: the next sweep marks the worker new:" in capsys.readouterr().out


def test_the_archive_reads_no_session_list(
    claude_home: Path, database: sqlite3.Connection, fake_claude: FakeClaude
) -> None:
    """The one read of the session list is the sweep's end of the stale leases."""
    lease_on(database, "finished", "runner")
    close(database, "finished")
    path = transcript(claude_home, "finished")
    lease_on(database, "waiting", "runner")
    assert main(["lease", "sweep"]) == 0
    assert hidden_by_the_app(path)
    assert fake_claude.list_reads == 1


def test_a_failed_mark_of_a_new_worker_is_printed_and_fails_no_launch(
    claude_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = transcript(claude_home, "new")
    (path.parent / "new").write_text("a file where the folder of the mark goes")
    archive_new_worker("new", Path("/src/widget"))
    assert "archive: the next sweep marks the worker new: the archive mark" in capsys.readouterr().out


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
    assert desktop.archive_state(path) is None
    assert desktop.mark_archived(path, NOW)
    first = (tmp_path / "s-1" / "archived.json").read_text(encoding="utf-8")
    assert desktop.archive_state(path) is True
    assert not desktop.mark_archived(path, NOW + timedelta(hours=1))
    assert (tmp_path / "s-1" / "archived.json").read_text(encoding="utf-8") == first
    assert [entry.name for entry in (tmp_path / "s-1").iterdir()] == ["archived.json"]


def test_each_read_and_write_of_a_session_folder_takes_its_long_path_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folders: list[Path] = []

    def record(path: Path) -> Path:
        folders.append(path)
        return path

    monkeypatch.setattr(desktop, "long_path", record)
    path = tmp_path / "s-1.jsonl"
    assert desktop.mark_archived(path, NOW)
    assert desktop.archive_state(path) is True
    assert not desktop.opened_in_app(path)
    folder = tmp_path / "s-1"
    assert folders == [folder, folder, folder]


# Only a Windows machine with the default of no long paths, the registry value LongPathsEnabled at 0,
# fails this test without the long-path form; the test above covers the form on every platform.
@pytest.mark.skipif(sys.platform != "win32", reason="only Windows limits a classic path to 260 characters")
def test_a_mark_whose_path_passes_the_windows_path_limit_is_written_and_read(tmp_path: Path) -> None:
    path = tmp_path / LONG_PROJECT_FOLDER / "00000001-session.jsonl"
    assert len(str(path.with_suffix("") / "archived.json")) > WINDOWS_PATH_LIMIT
    assert desktop.mark_archived(path, NOW)
    assert desktop.archive_state(path) is True
    assert not desktop.opened_in_app(path)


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
    ("leases", "workers", "finished"),
    [
        ([lease("s", "runner", 1)], {"s"}, {"s"}),
        ([lease("s", "resume", 1)], {"s"}, {"s"}),
        ([lease("s", "runner", 2)], {"s"}, NONE),
        ([lease("s", "human", 1)], NONE, NONE),
        ([lease("s", "takeover", 1)], NONE, NONE),
        ([lease("s", "runner", 1), lease("s", "resume", 2)], {"s"}, NONE),
        ([lease("s", "runner", 1), lease("s", "human", 1)], NONE, NONE),
        ([lease(None, "runner", 1)], NONE, NONE),
    ],
)
def test_a_worker_holds_only_leases_of_the_runner_and_a_finished_one_only_on_closed_work(
    leases: list[Lease], workers: set[str], finished: set[str]
) -> None:
    assert worker_sessions(leases) == workers
    assert finished_worker_sessions(leases, [item(1, closed=True), item(2, closed=False)]) == finished
