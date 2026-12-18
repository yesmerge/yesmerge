"""Which sessions are workers of the runner, and the archive marks that keep those sessions out of the
sidebar of the Claude desktop app. A session counts as a worker when the runner started each of its
leases, also while the worker runs or waits for the human. A launch marks its worker, and the sweep
marks each worker that has no mark. A session that the human opened or renamed in the app is left out,
and so is a session that the human unarchived. The transcript stays as it was."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from yesmerge.domain.leases import RUNNER_WORKER
from yesmerge.models import YesMergeError
from yesmerge.models.work import Lease, WorkItem
from yesmerge.origins import desktop, transcripts
from yesmerge.store.connection import Connection
from yesmerge.store.work import every_lease


def archive_worker_sessions(connection: Connection) -> None:
    """Mark archived each copy of the transcript of each worker that `_unmarked` lets through. A failed
    read or write raises `YesMergeError`."""
    sessions = worker_sessions(every_lease(connection))
    if not sessions:
        return
    scan = transcripts.scan_transcripts()
    at = datetime.now(UTC)
    for session in sessions:
        written = [path for path in _unmarked(scan.transcript_files(session)) if desktop.mark_archived(path, at)]
        if written:
            print(f"archive: marked the worker {session} archived beside {len(written)} transcript(s)")


def archive_new_worker(session_id: str, worktree: Path) -> None:
    """Mark archived the worker that a launch just started in `worktree`, at the place where the CLI
    writes its transcript, also before the transcript exists. A failed read or mark is printed and fails no
    launch, because the worker runs and the next sweep marks it."""
    scan = transcripts.scan_transcripts()
    try:
        copies = {*scan.transcript_files(session_id), scan.transcript_in(worktree, session_id)}
        for path in _unmarked(sorted(copies)):
            desktop.mark_archived(path, datetime.now(UTC))
    except (OSError, YesMergeError) as error:
        print(f"archive: the next sweep marks the worker {session_id}: {error}")


def _unmarked(copies: Sequence[Path]) -> list[Path]:
    """Each copy of a session's transcript that has no archive mark, or none when the human opened the
    session in the app or unarchived it at any copy."""
    archived = {path: desktop.archive_state(path) for path in copies}
    if False in archived.values() or any(desktop.opened_in_app(path) for path in copies):
        return []
    return [path for path, state in archived.items() if state is None]


def worker_sessions(leases: Sequence[Lease]) -> set[str]:
    """The id of each session whose every lease the runner started. A session with a lease of the
    human, such as `yesmerge work start`, is left out."""
    by_runner = {lease.session_id for lease in leases if lease.acquired_by in RUNNER_WORKER}
    by_others = {lease.session_id for lease in leases if lease.acquired_by not in RUNNER_WORKER}
    return {session for session in by_runner - by_others if session is not None}


def finished_worker_sessions(leases: Sequence[Lease], items: Sequence[WorkItem]) -> set[str]:
    """The id of each session of `worker_sessions` whose every lease is on a work item that closed."""
    closed = {item.id for item in items if item.closed_at is not None}
    unfinished = {lease.session_id for lease in leases if lease.work_item_id not in closed}
    return worker_sessions(leases) - unfinished
