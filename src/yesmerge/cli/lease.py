"""`yesmerge lease` and `yesmerge takeover`: who holds a branch.
Each command of this module acts on the project whose repository holds the current folder.
`sweep.py` holds `yesmerge lease sweep`, which sweeps every project."""

import os
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from yesmerge.cli.sessions import last_activity_text
from yesmerge.config import MachineConfig, load_machine_config
from yesmerge.domain.display import local_time, next_whole_minute
from yesmerge.domain.leases import (
    CALLER_SESSION_VARIABLE,
    NEVER_BOUND,
    RELEASED,
    late_worker,
    stale_lease_reason,
    takeover_claim,
)
from yesmerge.domain.wedge import at_rest
from yesmerge.models import ClaudeSession, YesMergeError
from yesmerge.models.work import BranchLease, LeaseEnd, LeaseHeldError
from yesmerge.origins import claude, git, processes
from yesmerge.project import load_project_config
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.projects import project_of_id, registered_project
from yesmerge.store.work import bind_lease, claim, end_lease, open_lease_of_branch, open_lease_of_session

#: The variable that Claude Code sets in the environment of every session's commands: whether a
#: session runs the command at all, or the human's terminal does.
SESSION_MARKER_VARIABLE = "CLAUDECODE"


def stale_lease_end(connection: Connection, held: BranchLease | None, config: MachineConfig) -> LeaseEnd | None:
    """The end that a claim of a branch writes first: the end of the branch's open lease when its
    holder is gone, and None when the branch has no open lease. A lease that still holds refuses the
    claim, and so does a lease whose holder the session list cannot tell. A runner's claim whose
    worker runs is first bound to that worker, and then refuses the claim too."""
    if held is None:
        return None
    try:
        sessions = claude.session_list(config.call_timeout_seconds)
    except YesMergeError as error:
        raise YesMergeError(_unread_session_list_refusal(LeaseHeldError(held, of_session=False), error)) from error
    held = bind_a_late_worker(connection, held, sessions, config)
    reason = lease_stale_reason(held, sessions, config)
    if reason is None:
        raise LeaseHeldError(held, of_session=False)
    return LeaseEnd(lease=held, reason=reason)


def bind_a_late_worker(  # noqa: PLR0913
    connection: Connection, lease: BranchLease, sessions: Sequence[ClaudeSession], config: MachineConfig
) -> BranchLease:
    """Bind a runner's claim that would end as never bound to the worker its launch stopped waiting
    for, while that worker runs, and return the lease as it now reads."""
    if lease_stale_reason(lease, sessions, config) != NEVER_BOUND:
        return lease
    checkout = project_of_id(connection, lease.project_id).primary_checkout
    session_id = late_worker_of_branch(checkout, lease.branch, sessions, config.call_timeout_seconds)
    if session_id is None:
        return lease
    bind_lease(connection, lease, session_id)
    print(f"bound lease {lease.id} of {lease.branch} to session {session_id}, whose launch stopped waiting for it")
    return lease.model_copy(update={"session_id": session_id})


def late_worker_of_branch(checkout: Path, branch: str, sessions: Sequence[ClaudeSession], timeout: float) -> str | None:  # noqa: PLR0913
    """The id of the runner's worker on `branch` that `late_worker` finds in the branch's worktree
    of the project at `checkout`. None when the branch has no worktree or no such worker runs."""
    worktree = git.worktree_of_branch(checkout, branch, timeout)
    running = claude.running_session_ids(sessions)
    return None if worktree is None else late_worker(branch, worktree, sessions, running)


def bind(branch: str, session_id: str) -> int:
    """`yesmerge lease bind`: give the runner's lease of a branch the session the runner started."""
    checkout = _primary_checkout()
    with open_database() as connection, naming_the_holder():
        lease = _required(open_lease_of_branch(connection, registered_project(connection, checkout).id, branch), branch)
        if lease.session_id not in (None, session_id):
            raise YesMergeError(f"lease {lease.id} of {branch} is bound to session {lease.session_id}")
        if lease.session_id is None:
            bind_lease(connection, lease, session_id)
    print(f"lease {lease.id} of {branch} is bound to session {session_id}")
    return 0


def end(branch: str) -> int:
    """`yesmerge lease end`: the holder gives its lease back."""
    checkout = _primary_checkout()
    with open_database() as connection:
        lease = _required(open_lease_of_branch(connection, registered_project(connection, checkout).id, branch), branch)
        if lease.session_id != caller_session_id():
            raise YesMergeError(f"lease {lease.id} of {branch} is held by {lease.held_by}, not by this session")
        end_lease(connection, lease, RELEASED, _now())
    print(f"ended lease {lease.id} of {branch}: {RELEASED}")
    return 0


def takeover(branch: str, why: str) -> int:
    """`yesmerge takeover`: end the holder's lease and open one for this session. An
    interactive holder at rest keeps running without its lease."""
    caller = caller_session_id()
    config = load_machine_config()
    checkout = git.primary_checkout(Path.cwd(), config.call_timeout_seconds)
    with open_database() as connection, naming_the_holder():
        project = registered_project(connection, checkout)
        held = _required(open_lease_of_branch(connection, project.id, branch), branch)
        if held.session_id == caller:
            raise YesMergeError(f"this session already holds {branch}")
        # The claim's index would refuse this too, but only after the holder was stopped.
        own = open_lease_of_session(connection, caller)
        if own is not None:
            raise LeaseHeldError(own, of_session=True)
        sessions = claude.session_list(config.call_timeout_seconds)
        held = bind_a_late_worker(connection, held, sessions, config)
        markers = load_project_config(project.primary_checkout).runner.job_command_markers
        _stop_the_holder(held, sessions, config, markers)
        lease = claim(connection, takeover_claim(held, caller, why))
    print(f"took over {branch}: ended lease {held.id}, opened lease {lease.id} for session {caller}")
    return 0


def caller_session_id() -> str:
    session_id = os.environ.get(CALLER_SESSION_VARIABLE)
    if not session_id:
        raise YesMergeError(f"{CALLER_SESSION_VARIABLE} is not set; run this command from a Claude session")
    return session_id


@contextmanager
def naming_the_holder() -> Generator[None]:
    """Turn a refused lease into a refusal that names the holder: its session, its
    kind, its start and its last activity, from the session list."""
    try:
        yield
    except LeaseHeldError as held:
        raise YesMergeError(_refusal(held)) from held


def _refusal(held: LeaseHeldError) -> str:
    holder = held.holder
    if held.of_session:
        return (
            f"session {holder.session_id} already holds lease {holder.id} of {holder.branch}, "
            f"since {local_time(holder.started_at)}\n  give it back with  yesmerge lease end {holder.branch}"
        )
    try:
        sessions = claude.session_list(load_machine_config().call_timeout_seconds)
    except YesMergeError as error:
        return _unread_session_list_refusal(held, error)
    return "\n".join(
        [
            f"{holder.branch} has the open lease {holder.id}",
            *_holder_lines(holder, sessions),
            f'  take over  yesmerge takeover {holder.branch} --reason "<why>"',
        ]
    )


def _unread_session_list_refusal(held: LeaseHeldError, error: YesMergeError) -> str:
    """The refusal of a claim whose holder the session list cannot tell."""
    return f"{held}; the session list could not be read: {error}"


def _holder_lines(lease: BranchLease, sessions: Sequence[ClaudeSession]) -> list[str]:
    session = _listed(sessions, lease.session_id)
    holder = lease.held_by if lease.session_id is None else _session_text(lease.session_id, session)
    return [f"  holder     {holder}", f"  since      {local_time(lease.started_at)}"]


def _session_text(session_id: str, session: ClaudeSession | None) -> str:
    if session is None:
        return f"session {session_id}, gone from the session list"
    process = "alive" if claude.has_live_process(session) else "its process has exited"
    activity = f"last activity {last_activity_text(session)}"
    return f'session {session_id}, {session.kind}, "{session.name}", {process}, {activity}'


def _stop_the_holder(  # noqa: PLR0913
    held: BranchLease, sessions: Sequence[ClaudeSession], config: MachineConfig, project_markers: Sequence[str]
) -> None:
    """Stop a background holder that runs. Leave an interactive holder at rest running, and refuse
    while an interactive holder is in a turn, because nothing stops it from outside. Refuse while a
    runner's lease whose session the session list does not show is inside its bind timeout. A
    holder that is gone needs nothing, by the rule that `work start` and the sweep use."""
    if lease_stale_reason(held, sessions, config) is not None:
        return
    holder = _listed(sessions, held.session_id)
    if holder is None:
        raise YesMergeError(_bind_timeout_refusal(held, config))
    if holder.kind == "interactive":
        if at_rest(holder, processes.process_table(config.call_timeout_seconds), project_markers):
            return
        raise YesMergeError(
            "\n".join(
                [
                    f"{held.branch} is held by an interactive session in the middle of a turn, and nothing stops "
                    "it from outside; run this command again once that turn ends",
                    *_holder_lines(held, sessions),
                ]
            )
        )
    claude.stop_session(holder, config.call_timeout_seconds)


def _bind_timeout_refusal(held: BranchLease, config: MachineConfig) -> str:
    """The refusal of a takeover of a runner's lease that the session list does not show, which holds
    until its bind timeout runs out. The free time is rounded up to the next whole minute, so a run at
    any moment of the printed minute passes."""
    frees_at = next_whole_minute(held.started_at + config.lease_bind_timeout())
    return "\n".join(
        [
            f"{held.branch} is held by {held.held_by}, which the session list does not show",
            f"  a runner's lease holds for lease_bind_timeout_minutes = {config.lease_bind_timeout_minutes:g} "
            "after it opens, while its worker starts",
            f"  since      {local_time(held.started_at)}",
            f"  frees at   {local_time(frees_at)}; run this command again then",
        ]
    )


def lease_stale_reason(lease: BranchLease, sessions: Sequence[ClaudeSession], config: MachineConfig) -> str | None:
    """Why the lease is stale, as `stale_lease_reason` says, or None while the lease holds."""
    return stale_lease_reason(lease, claude.running_session_ids(sessions), _now(), config.lease_bind_timeout())


def _required(lease: BranchLease | None, branch: str) -> BranchLease:
    if lease is None:
        raise YesMergeError(f"{branch} has no open lease")
    return lease


def _listed(sessions: Sequence[ClaudeSession], session_id: str | None) -> ClaudeSession | None:
    return next((session for session in sessions if session.session_id == session_id), None)


def _primary_checkout() -> Path:
    return git.primary_checkout(Path.cwd(), load_machine_config().call_timeout_seconds)


def _now() -> datetime:
    return datetime.now(UTC)
