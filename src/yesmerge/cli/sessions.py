"""`yesmerge sessions`: the live Claude sessions and the work item each holds."""

from datetime import datetime

from yesmerge.config import load_machine_config
from yesmerge.domain.display import local_time
from yesmerge.domain.turn_end import TurnEndLine, last_turn_end_line
from yesmerge.models import ClaudeSession
from yesmerge.origins import claude, transcripts
from yesmerge.store.connection import open_database
from yesmerge.store.projects import list_projects
from yesmerge.store.work import open_leases


def sessions() -> int:
    """Print each session of the session list whose process lives, the oldest first, with the work
    item of its open lease, its start, its last activity and its last turn-end line."""
    listed = claude.session_list(load_machine_config().call_timeout_seconds)
    with open_database() as connection:
        lease_of_session = {lease.session_id: lease for lease in open_leases(connection)}
        repo_of_project = {project.id: project.repo for project in list_projects(connection)}
    live = sorted((session for session in listed if claude.has_live_process(session)), key=lambda s: s.started_at)
    if not live:
        print("no live session")
    for session in live:
        lease = lease_of_session.get(session.session_id)
        work_item = "none" if lease is None else f"{lease.branch} of {repo_of_project[lease.project_id]}"
        print(f'session {session.session_id}, {session.kind}, "{session.name}"')
        print(f"  work item      {work_item}")
        print(f"  started        {local_time(session.started_at)}")
        print(f"  last activity  {last_activity_text(session)}")
        print(f"  last turn end  {last_turn_end_line(transcripts.response_texts(session.session_id)) or 'none'}")
    return 0


def rest_began(session: ClaudeSession, fallback: datetime) -> datetime:
    """When the session's rest began: at its last activity, or at `fallback` without one. A later turn
    without a turn-end line restarts the rest."""
    return claude.last_activity(session) or fallback


def rest_began_at_turn_end(
    session: ClaudeSession, turn_end: TurnEndLine | None, lease_started_at: datetime
) -> datetime:
    """When the session's rest began, as `rest_began` says, from its newest turn-end line, or from the
    start of its lease without one."""
    return rest_began(session, lease_started_at if turn_end is None else turn_end.at)


def last_activity_text(session: ClaudeSession) -> str:
    """When the session last acted, in local time, by `last_activity`."""
    moment = claude.last_activity(session)
    return "none recorded" if moment is None else local_time(moment)
