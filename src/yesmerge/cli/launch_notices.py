"""The notices of the launch notes: the runner pass sends the notice of each launch note of a
project. The module `yesmerge.notices` sends every notice."""

from dataclasses import dataclass
from datetime import datetime

from yesmerge.domain.display import local_time
from yesmerge.domain.launch_notes import ANY_OUTCOME, closed_after_note
from yesmerge.models import Project
from yesmerge.models.launch_notes import LaunchNote
from yesmerge.models.notice_clocks import launch_item_key
from yesmerge.models.notices import Notice, NoticeClass
from yesmerge.notices import send_notice
from yesmerge.store.connection import Connection
from yesmerge.store.launch_notes import launch_notes_of_project
from yesmerge.store.work import work_items_of_branch

#: How much of a note's reason a notice carries. `yesmerge note show` prints all of it.
_REASON_CHARACTERS = 200


@dataclass(frozen=True)
class PassStart:
    """When a runner pass started, and the launch notes of the project that the pass read then."""

    started: datetime
    notes: frozenset[LaunchNote]

    def changed(self, note: LaunchNote, closed_at: datetime | None) -> bool:
        """Whether the note is not one of the notes of the start, or its work item closed at
        `closed_at` after the start."""
        return note not in self.notes or (closed_at is not None and closed_at >= self.started)


def notify_project_launches(connection: Connection, project: Project, timeout: float, *, since: PassStart) -> bool:  # noqa: PLR0913
    """Send the notice of each launch note of the project, and skip a note whose work item closed after
    the note. A throttled note sends no notice, because a throttle ends without the human. Print a
    skip only when the note is not one of the notes that the pass read at its start, or when its work
    item closed after the start, so that the passes print each skip once. Return False when a send
    failed."""
    all_sent = True
    for note in launch_notes_of_project(connection, project.id):
        if note.kind == "throttled":
            if since.changed(note, None):
                print(f"skipped the launch note of {note.branch}: a throttle ends without the human")
            continue
        closed_at = closed_after_note(note, work_items_of_branch(connection, project.id, note.branch), ANY_OUTCOME)
        if closed_at is None:
            all_sent &= send_launch_notice(connection, project, note, timeout)
        elif since.changed(note, closed_at):
            print(f"skipped the launch note of {note.branch}: its work item closed at {local_time(closed_at)}")
    return all_sent


def send_launch_notice(connection: Connection, project: Project, note: LaunchNote, timeout: float) -> bool:  # noqa: PLR0913
    """Send the notice of the launch note, once per note and kind. A capped branch needs the human,
    and a failed launch is only to watch. Return False when a send failed."""
    notice_class = NoticeClass.NEEDS_YOU if note.kind == "capped" else NoticeClass.WATCH
    notice = Notice(
        item_key=launch_item_key(note.branch), text=_launch_notice_text(project, note), notice_class=notice_class
    )
    return send_notice(connection, project, notice, timeout)


def _launch_notice_text(project: Project, note: LaunchNote) -> str:
    """The notice of a launch note, with the last line of its reason, which names what failed. The notice
    starts with the project's repository, because every project shares the Slack channels and the banner."""
    last_line = note.reason.rsplit("\n", 1)[-1]
    reason = last_line if len(last_line) <= _REASON_CHARACTERS else f"{last_line[: _REASON_CHARACTERS - 1]}…"
    text = f"{project.repo}: {note.branch} did not launch, {note.kind} since {local_time(note.since)}: {reason}"
    if note.kind == "capped":
        return f"{text}. Only the human clears it: yesmerge note clear {note.branch} --reason <why>"
    return text
