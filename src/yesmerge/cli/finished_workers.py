"""The sweep's archive of the sessions of finished workers, which keeps them out of the sidebar of the
Claude desktop app. A session counts as a finished worker when the runner started each of its leases,
every work item that it held has closed, and its process no longer runs. A session that the human
opened or renamed in the app is left out, and so is a session with an archive mark beside any copy of
its transcript. Each copy of every other finished worker's transcript gets a mark. The transcript stays
as it was."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from yesmerge.domain.leases import RUNNER_WORKER
from yesmerge.models.work import Lease, WorkItem
from yesmerge.origins import claude, desktop, transcripts
from yesmerge.store.connection import Connection
from yesmerge.store.work import every_lease, every_work_item


def archive_finished_workers(connection: Connection, timeout: float) -> None:
    """Mark archived the transcripts of each finished worker that has no archive mark. The session list
    is read, to leave out the workers that still run, only when a session that the leases call finished
    has transcripts to mark. A failed read or write raises `YesMergeError`."""
    sessions = finished_worker_sessions(every_lease(connection), every_work_item(connection))
    if not sessions:
        return
    scan = transcripts.scan_transcripts()
    unmarked = {
        session: paths for session in sessions if (paths := _unmarked_transcripts(scan.transcript_files(session)))
    }
    if not unmarked:
        return
    running = claude.running_session_ids(claude.session_list(timeout))
    at = datetime.now(UTC)
    for session, paths in unmarked.items():
        if session in running:
            continue
        written = [path for path in paths if desktop.mark_archived(path, at)]
        if written:
            print(f"archive: marked the finished worker {session} archived beside {len(written)} transcript(s)")


def _unmarked_transcripts(copies: Sequence[Path]) -> list[Path]:
    """Every copy of a session's transcript, or none when the human opened the session in the app or
    a copy has an archive mark, such as the mark of an unarchive."""
    if any(desktop.opened_in_app(path) or desktop.has_archive_mark(path) for path in copies):
        return []
    return list(copies)


def finished_worker_sessions(leases: Sequence[Lease], items: Sequence[WorkItem]) -> set[str]:
    """The id of each session whose every lease the runner started, on a work item that closed. A
    session with a lease of the human, such as `yesmerge work start`, is left out."""
    closed = {item.id for item in items if item.closed_at is not None}
    finished_sessions: set[str] = set()
    left_out: set[str] = set()
    for lease in leases:
        if lease.session_id is None:
            continue
        finished = lease.acquired_by in RUNNER_WORKER and lease.work_item_id in closed
        (finished_sessions if finished else left_out).add(lease.session_id)
    return finished_sessions - left_out
