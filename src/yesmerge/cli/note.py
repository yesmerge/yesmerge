"""`yesmerge note`: the launch notes, which say why the runner did not start a branch. Each command
acts on the project whose repository holds the current folder."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, TypeAdapter

from yesmerge.config import load_machine_config
from yesmerge.domain.display import local_time
from yesmerge.models import Project, YesMergeError
from yesmerge.models.approvals import HumanWords
from yesmerge.models.launch_notes import LaunchNote, LaunchNoteKind
from yesmerge.origins import git
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.launch_notes import (
    clear_launch_note,
    find_launch_note,
    launch_notes_of_project,
    put_launch_note,
    settle_launch_note,
)
from yesmerge.store.logs import append_log_line
from yesmerge.store.projects import registered_project

#: The log of the notes the human cleared, `cleared-<year>-<month>.jsonl`.
CLEARED_LOG = "cleared"

_NOTE: TypeAdapter[LaunchNote | None] = TypeAdapter(LaunchNote | None)
_NOTES = TypeAdapter(list[LaunchNote])


class _ClearedNote(BaseModel):
    repo: str
    branch: str
    kind: LaunchNoteKind
    since: AwareDatetime
    note_reason: str
    clear_reason: str
    human_words: str | None


def put(branch: str, kind: LaunchNoteKind, reason: str) -> int:
    """Write the branch's note. A note that replaces an older one keeps the time of the first refusal."""
    with project_database() as (connection, project):
        note = LaunchNote(project_id=project.id, branch=branch, kind=kind, reason=reason, since=datetime.now(UTC))
        print(f"launch note of {note_text(put_launch_note(connection, note))}")
    return 0


def settle(branch: str) -> int:
    """Remove the branch's throttled or failed note. A capped note stays."""
    with project_database() as (connection, project):
        note = settle_launch_note(connection, project.id, branch)
    if note is None:
        print(f"{branch} carries no launch note")
    elif note.kind == "capped":
        print(f"kept the capped launch note of {branch}, which only `yesmerge note clear` removes")
    else:
        print(f"settled the {note.kind} launch note of {branch}")
    return 0


def clear(branch: str, reason: str, words: HumanWords | None) -> int:
    """Remove the branch's note of any kind, and log the note with the reason and the human's quoted
    words when the command named them."""
    with project_database() as (connection, project):
        note = clear_launch_note(connection, project.id, branch)
    if note is None:
        raise YesMergeError(f"{branch} carries no launch note")
    at = datetime.now(UTC)
    fields = _ClearedNote(
        repo=project.repo,
        branch=branch,
        kind=note.kind,
        since=note.since,
        note_reason=note.reason,
        clear_reason=reason,
        human_words=None if words is None else words.words,
    )
    append_log_line(CLEARED_LOG, at, "INFO", fields)
    print(f"cleared the launch note of {note_text(note)}")
    return 0


def show(branch: str, as_json: bool) -> int:
    """Print the branch's note. The JSON of a branch without a note is `null`."""
    with project_database() as (connection, project):
        note = find_launch_note(connection, project.id, branch)
    if as_json:
        print(_NOTE.dump_json(note).decode())
    else:
        print(f"{branch} carries no launch note" if note is None else note_text(note))
    return 0


def list_all(as_json: bool) -> int:
    """Print every note of the project, by branch."""
    with project_database() as (connection, project):
        notes = launch_notes_of_project(connection, project.id)
    if as_json:
        print(_NOTES.dump_json(notes).decode())
    else:
        print("\n".join(map(note_text, notes)) or "no launch note")
    return 0


def note_text(note: LaunchNote) -> str:
    return f"{note.branch}: {note.kind} since {local_time(note.since)}: {note.reason}"


@contextmanager
def project_database() -> Generator[tuple[Connection, Project]]:
    """The database, and the project whose repository holds the current folder."""
    checkout = git.primary_checkout(Path.cwd(), load_machine_config().call_timeout_seconds)
    with open_database() as connection:
        yield connection, registered_project(connection, checkout)


def refuse_outside_primary_checkout(project: Project, command: str, timeout: float) -> None:
    """Refuse the command `yesmerge <command>` when the current folder lies in a checkout other
    than the project's primary checkout, such as a worktree, and name the primary checkout."""
    top = git.top_folder(Path.cwd(), timeout)
    if top.resolve() != project.primary_checkout.resolve():
        raise YesMergeError(f"yesmerge {command} runs only in the primary checkout {project.primary_checkout}")
