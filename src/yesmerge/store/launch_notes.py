"""The `launch_notes` table: why the runner did not start a branch."""

import sqlite3

from yesmerge.models import YesMergeError
from yesmerge.models.launch_notes import LaunchNote
from yesmerge.models.notice_clocks import launch_item_key
from yesmerge.store.notice_clocks import delete_notice_clock
from yesmerge.store.rows import fetch_all, fetch_one, insert_returning
from yesmerge.store.transaction import write_transaction

_INSERT = (
    "INSERT INTO launch_notes (project_id, branch, kind, reason, since) VALUES (?, ?, ?, ?, ?) "
    "ON CONFLICT (project_id, branch)"
)


def put_launch_note(connection: sqlite3.Connection, note: LaunchNote) -> LaunchNote:
    """Write the note of a branch, and return the stored note. A note that replaces an older one
    keeps the older `since`, the time of the first refusal. A capped note that replaces a note of
    another kind deletes the notice clock of the branch's item, so that the cap gets its own notice. A
    change between a failed and a throttled note keeps the clock, because a throttled note sends no
    notice. Only `clear_launch_note` removes a capped note, so the store refuses to replace one with
    another kind."""
    with write_transaction(connection):
        current = find_launch_note(connection, note.project_id, note.branch)
        if current is not None and current.kind == "capped" and note.kind != "capped":
            raise YesMergeError(f"{note.branch} carries a capped launch note, which only the human clears")
        if current is not None and current.kind != "capped" and note.kind == "capped":
            delete_notice_clock(connection, note.project_id, launch_item_key(note.branch))
        return insert_returning(
            connection,
            LaunchNote,
            f"{_INSERT} DO UPDATE SET kind = excluded.kind, reason = excluded.reason RETURNING *",
            _values(note),
        )


def settle_launch_note(connection: sqlite3.Connection, project_id: int, branch: str) -> LaunchNote | None:
    """Remove the branch's throttled or failed note, and return the note the branch carried. A
    capped note stays, because only `clear_launch_note` removes it."""
    with write_transaction(connection):
        note = find_launch_note(connection, project_id, branch)
        if note is not None and note.kind != "capped":
            _remove(connection, note)
        return note


def clear_launch_note(connection: sqlite3.Connection, project_id: int, branch: str) -> LaunchNote | None:
    """Remove the branch's note of any kind, and return it. None when the branch carries no note."""
    with write_transaction(connection):
        note = find_launch_note(connection, project_id, branch)
        if note is not None:
            _remove(connection, note)
        return note


def find_launch_note(connection: sqlite3.Connection, project_id: int, branch: str) -> LaunchNote | None:
    return fetch_one(
        connection, LaunchNote, "SELECT * FROM launch_notes WHERE project_id = ? AND branch = ?", (project_id, branch)
    )


def launch_notes_of_project(connection: sqlite3.Connection, project_id: int) -> list[LaunchNote]:
    """Every note of the project, by branch."""
    return fetch_all(
        connection, LaunchNote, "SELECT * FROM launch_notes WHERE project_id = ? ORDER BY branch", (project_id,)
    )


def capped_branches(connection: sqlite3.Connection, project_id: int) -> frozenset[str]:
    """The branches of the project whose capped note refuses every launch until the human clears it."""
    return frozenset(note.branch for note in launch_notes_of_project(connection, project_id) if note.kind == "capped")


def _remove(connection: sqlite3.Connection, note: LaunchNote) -> None:
    """Remove the note inside the caller's write transaction, and delete the notice clock of its
    item, so that the next refusal of the branch gets its notice at once."""
    connection.execute("DELETE FROM launch_notes WHERE project_id = ? AND branch = ?", (note.project_id, note.branch))
    delete_notice_clock(connection, note.project_id, launch_item_key(note.branch))


def _values(note: LaunchNote) -> tuple[object, ...]:
    return (note.project_id, note.branch, note.kind, note.reason, note.since)
