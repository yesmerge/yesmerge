"""The guard's reading and moving of another session's lease, and its opening of a lease of a branch
that no session holds. Only a write into a branch that another session holds, or into a branch whose
open work item no lease holds, imports this module. Only the first of the two waits for the session
list."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from yesmerge.config import load_machine_config
from yesmerge.domain.guard import HolderState
from yesmerge.domain.leases import stale_lease_reason, takeover_claim
from yesmerge.domain.wedge import at_rest
from yesmerge.models import YesMergeError
from yesmerge.models.work import BranchLease, Claim, LeaseChangedError, LeaseHeldError, WorkItem
from yesmerge.origins import claude, processes
from yesmerge.store.connection import Connection
from yesmerge.store.work import claim, open_lease_of_session


@dataclass(frozen=True)
class HeldBranch:
    """A written branch whose open lease another session holds, and what the guard knows of the holder."""

    lease: BranchLease
    state: HolderState


def held_branches(leases: Sequence[BranchLease], project_markers: Sequence[str], timeout: float) -> list[HeldBranch]:
    """Each lease with the state of its holder, from one read of the session list and the process
    table. A holder of a list that cannot be read is unknown."""
    try:
        sessions = claude.session_list(timeout)
        table = processes.process_table(timeout)
    except YesMergeError:
        return [HeldBranch(lease, "unknown") for lease in leases]
    running = claude.running_session_ids(sessions)
    bind_timeout = load_machine_config().lease_bind_timeout()
    now = datetime.now(UTC)

    def state(lease: BranchLease) -> HolderState:
        if stale_lease_reason(lease, running, now, bind_timeout) is not None:
            return "gone"
        session = next((session for session in sessions if session.session_id == lease.session_id), None)
        return "at rest" if session is not None and at_rest(session, table, project_markers) else "in a turn"

    return [HeldBranch(lease, state(lease)) for lease in leases]


def moved_leases(connection: Connection, held: Sequence[HeldBranch], session_id: str) -> str:
    """Move each held lease to the writer while the writer holds no open lease, since the store
    allows a session one, and return the note that tells the writer who held each branch. A lease
    that changed after the guard read it does not move."""
    own = open_lease_of_session(connection, session_id)
    own_branch = None if own is None else own.branch
    notes: list[str] = []
    for branch in held:
        lease, holder_was = branch.lease, f"the holder was {branch.state}"
        if own_branch is not None:
            notes.append(
                f"{lease.held_by} holds the lease of {lease.branch}, and {holder_was}. This session holds the "
                f"lease of {own_branch}, so the lease of {lease.branch} did not move."
            )
            continue
        try:
            claim(connection, takeover_claim(lease, session_id, holder_was))
        except LeaseChangedError, LeaseHeldError:
            # The holder's lease ended or moved, or this session claimed a branch, since the guard read the leases.
            notes.append(f"The lease of {lease.branch} changed while the guard read it, so the lease did not move.")
            continue
        own_branch = lease.branch
        notes.append(f"The lease of {lease.branch} moved to this session from {lease.held_by}, and {holder_was}.")
    return " ".join(notes)


def opened_lease(connection: Connection, free: Sequence[WorkItem], session_id: str) -> str:
    """Open a lease of the first free work item for the writer while the writer holds no open lease,
    and return the note that tells the writer. The board, the runner and the guard then read the
    writer as the branch's holder. A writer with a lease, or no free work item, opens none."""
    if not free or open_lease_of_session(connection, session_id) is not None:
        return ""
    item = free[0]
    request = Claim(
        project_id=item.project_id,
        branch=item.branch,
        session_id=session_id,
        acquired_by="human",
        at=datetime.now(UTC),
    )
    try:
        claim(connection, request)
    except LeaseHeldError:
        # Another session claimed the branch, or this session another branch, since the guard read the leases.
        return ""
    return f"This session opened the lease of {item.branch}, which no session held."
