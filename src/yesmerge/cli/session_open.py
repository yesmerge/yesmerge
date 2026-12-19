"""Which session the human opens for a branch, and the stop of its live background worker before the
open. The dashboard's route `/api/session/open` and `yesmerge inbox open` both call this module."""

from yesmerge.cli.board_facts import last_turn, newer_answer, newest_session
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


def session_to_open(project: Project, branch: str) -> str | None:
    """The session that `BranchFacts.session_to_open` names for the branch's newest work item: the
    session of the item's newer answer, or else the newest session of the item."""
    with open_database() as connection:
        items = work_items_of_branch(connection, project.id, branch)
        if not items:
            return None
        leases = leases_of(connection, items[-1].id)
        answer = newer_answer(connection, items[-1], leases, last_turn(leases))
        return newest_session(leases) if answer is None else answer.said_in_session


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
