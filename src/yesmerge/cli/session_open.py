"""The newest session of a branch, the refusal of a second session beside a live one, and the stop of a
session's live background worker before the human opens the session. The dashboard's server and
`yesmerge inbox open` both call this module."""

from datetime import UTC, datetime

from yesmerge.cli.board_facts import SeenProcesses, newest_session
from yesmerge.cli.runner import InteractiveSearch, interactive_session_in_the_worktree
from yesmerge.config import load_machine_config
from yesmerge.domain.stop_notices import session_link
from yesmerge.domain.turn_end import last_turn_end_line
from yesmerge.domain.wedge import activity_at_open
from yesmerge.models import ClaudeSession, Project, YesMergeError
from yesmerge.origins import claude, git, processes, transcripts
from yesmerge.project import load_project_config
from yesmerge.store.connection import open_database
from yesmerge.store.work import leases_of, work_items_of_branch


class WorkerInATurnError(YesMergeError):
    """The worker works, and the human did not confirm the stop."""


class SecondSessionError(YesMergeError):
    """Another live interactive session works in the worktree of the branch."""

    def __init__(self, session: ClaudeSession, branch: str) -> None:
        super().__init__(
            f'the interactive session "{session.name}" ({session.session_id}) works in the worktree of {branch}; '
            f"answer the task there{_link_note(session)}"
        )
        self.session_id: str = session.session_id


def newest_session_of_branch(project: Project, branch: str) -> str | None:
    """The session of the newest lease whose session has a transcript, of the branch's newest work item."""
    with open_database() as connection:
        items = work_items_of_branch(connection, project.id, branch)
        return newest_session(leases_of(connection, items[-1].id)) if items else None


def refuse_a_second_session(project: Project, branch: str, session_id: str | None) -> None:
    """Raise `SecondSessionError` while a live interactive session other than `session_id`, the session to
    open, works in the worktree of the branch. The session list and the process table are read at this moment. The primary
    checkout counts as no worktree of a branch, because sessions on any work run there. A read that
    fails raises `YesMergeError`."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = project.primary_checkout
    worktree = git.worktree_of_branch(checkout, branch, timeout)
    if worktree is None or worktree.resolve() == checkout.resolve():
        return
    with open_database() as connection:
        items = work_items_of_branch(connection, project.id, branch)
        leases = leases_of(connection, items[-1].id) if items else []
    markers = load_project_config(checkout).runner.job_command_markers
    search = InteractiveSearch(SeenProcesses.read(timeout), datetime.now(UTC), markers, left_out=session_id)
    live = interactive_session_in_the_worktree(worktree, leases, search)
    if live is not None:
        raise SecondSessionError(live, branch)


def _link_note(session: ClaudeSession) -> str:
    """The Remote Control link of the session as the end of a sentence, why the link cannot be read, or
    nothing for a session without a link."""
    try:
        found = claude.remote_control_id(session.session_id)
    except (YesMergeError, OSError, UnicodeError) as error:
        return f" (no Remote Control link: {error})"
    return "" if found is None else f": {session_link(found).url}"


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
