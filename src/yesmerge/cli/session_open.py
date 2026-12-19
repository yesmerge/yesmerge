"""The newest session of a branch, and the stop of a session's live background worker before the human
opens the session. The dashboard's server and `yesmerge inbox open` both call this module."""

from yesmerge.cli.board_facts import newest_session
from yesmerge.config import load_machine_config
from yesmerge.domain.turn_end import last_turn_end_line
from yesmerge.domain.wedge import activity_at_open
from yesmerge.models import Project, YesMergeError
from yesmerge.origins import claude, processes, transcripts
from yesmerge.project import load_project_config
from yesmerge.store.connection import open_database
from yesmerge.store.work import leases_of, work_items_of_branch


class WorkerInATurnError(YesMergeError):
    """The worker works, and the human did not confirm the stop."""


def newest_session_of_branch(project: Project, branch: str) -> str | None:
    """The session of the newest lease whose session has a transcript, of the branch's newest work item."""
    with open_database() as connection:
        items = work_items_of_branch(connection, project.id, branch)
        return newest_session(leases_of(connection, items[-1].id)) if items else None


def stop_the_live_worker(project: Project, session_id: str, *, interrupt: bool) -> bool:
    """Stop the live background worker of the session, wait until its process has exited, and say
    whether a worker was stopped. The session list and the process table are read at this moment. A
    worker in a turn or on a job raises `WorkerInATurnError` without `interrupt`. A read or a stop that
    fails raises `YesMergeError`."""
    timeout = load_machine_config().call_timeout_seconds
    markers = load_project_config(project.primary_checkout).runner.job_command_markers
    listed = next((one for one in claude.session_list(timeout) if one.session_id == session_id), None)
    turn_end_line = last_turn_end_line(transcripts.response_texts(session_id))
    doing = activity_at_open(listed, processes.process_table(timeout), markers, turn_end_line)
    if listed is None or doing is None:
        return False
    if doing == "working" and not interrupt:
        raise WorkerInATurnError(f"the worker of session {session_id} is in the middle of a turn or of a job")
    claude.stop_and_wait(listed, timeout)
    return True
