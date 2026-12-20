"""The lease rules: when an open lease no longer holds its work item, the end reasons that the rules
write, the rule of a worker at rest, and the runner's takeover rule."""

from collections.abc import Container, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from yesmerge.domain.turn_end import DONE_TURN_END_LINE
from yesmerge.models import ClaudeSession, FrozenModel, YesMergeError
from yesmerge.models.work import AcquiredBy, BranchLease, Claim, Lease, LeaseEnd, LeaseHeldError

#: The `acquired_by` of a lease whose holder is the runner's own worker. Only the leases of the wedge
#: resumes of 2026-10-03 to 2026-10-05 and `yesmerge lease resume` hold `resume`.
RUNNER_WORKER: frozenset[AcquiredBy] = frozenset({"runner", "resume"})
#: The variable in which the Claude CLI gives every command it runs the id of its session: which
#: session runs the command.
CALLER_SESSION_VARIABLE = "CLAUDE_CODE_SESSION_ID"
SESSION_GONE = "session-gone"
SESSION_END = "session-end"
GATE_DONE = "gate-done"
RELEASED = "released"
#: The end of the open lease of a work item that `yesmerge work close` closes.
COMPLETE = "complete"
#: The end of a lease that the removed command `yesmerge import work` recorded from a transcript,
#: already ended. Old lease rows still carry it.
IMPORTED = "imported"
LAUNCH_FAILED = "launch-failed: "
NEVER_BOUND = f"{LAUNCH_FAILED}the session never appeared"
#: The start of the end of a lease whose `claude --bg` timed out or printed no short id, so that its
#: worker may run.
START_OUTCOME_UNKNOWN = f"{LAUNCH_FAILED}the worker may have started: "
#: The starts of the `launch-failed` end reasons after which a worker may run.
_MAYBE_STARTED = (NEVER_BOUND, START_OUTCOME_UNKNOWN)
#: The end of the lease of an interactive session that rested an hour on a tier-auto PR, which the
#: supervisor step ends so that a runner worker takes the PR on. The schema's check of the end
#: reasons allows the form `takeover by <who>: <why>`.
IDLE_INTERACTIVE_TAKEOVER = "takeover by supervisor: idle interactive holder"
#: A pass stops the runner's worker that has rested this long since its turn ended at a stop for the human,
#: at `GATE: done` or with no turn-end line. Its process holds memory a launch needs, and a relaunch
#: resumes its session.
IDLE_STOP = timedelta(minutes=30)
#: What happens to the runner's own worker at rest, as `rest_verdict` says.
type RestVerdict = Literal["stop", "takeover", "keep"]


def stale_lease_reason(  # noqa: PLR0913
    lease: Lease, running_session_ids: Container[str], now: datetime, bind_timeout: timedelta
) -> str | None:
    """Why an open lease no longer holds its work item, or None while it does. A lease holds while
    its session is in the session list with a live process. A lease the runner opened also holds
    for `bind_timeout` after it opened, while its worker starts, whether or not the launch has
    bound the worker's session to it yet."""
    if lease.session_id is not None and lease.session_id in running_session_ids:
        return None
    if lease.acquired_by in RUNNER_WORKER and now - lease.started_at < bind_timeout:
        return None
    return NEVER_BOUND if lease.session_id is None else SESSION_GONE


def started_no_worker(lease: Lease) -> bool:
    """Whether the lease ended at a launch that failed before its worker started, such as a failed
    stage A. A lease that the sweep ended as never bound followed a start that succeeded, and a lease
    of `START_OUTCOME_UNKNOWN` may have one."""
    reason = lease.end_reason or ""
    return reason.startswith(LAUNCH_FAILED) and not reason.startswith(_MAYBE_STARTED)


def no_worker_started(leases: Sequence[Lease]) -> bool:
    """Whether the leases of one work item show that no worker session ever started. The item has a
    lease, and no lease started a worker."""
    return bool(leases) and all(started_no_worker(lease) for lease in leases)


def late_worker(  # noqa: PLR0913
    branch: str, worktree: Path, sessions: Sequence[ClaudeSession], running_session_ids: Container[str]
) -> str | None:
    """The id of the runner's worker on `branch` that the session list showed only after its launch
    stopped waiting: the one background session named after the branch, started in the branch's
    worktree, whose process lives. None when no session matches. Two or more matching sessions
    refuse, because none of them can be told for the worker."""
    matches = [
        session.session_id
        for session in sessions
        if session.kind == "background"
        and session.name == branch
        and session.cwd.resolve() == worktree.resolve()
        and session.session_id in running_session_ids
    ]
    if len(matches) > 1:
        raise YesMergeError(
            f"{len(matches)} live background sessions named {branch} run in {worktree}: {', '.join(matches)}"
        )
    return matches[0] if matches else None


def takeover_claim(held: BranchLease, session_id: str, why: str) -> Claim:
    """The claim by which a session takes a branch from its holder now. The claim ends the holder's
    lease with `takeover by <session>: <why>`."""
    return Claim(
        project_id=held.project_id,
        branch=held.branch,
        session_id=session_id,
        acquired_by="takeover",
        at=datetime.now(UTC),
        ends=LeaseEnd(lease=held, reason=f"takeover by {session_id}: {why}"),
    )


def rest_verdict(turn_end_line: str | None, human_stop: bool, rested: timedelta) -> RestVerdict:
    """What happens to the runner's own worker that has rested for `rested`, as `rest_began_at_turn_end`
    of `yesmerge.cli.sessions` reads the rest, at its last turn-end line or with no turn-end line. A worker
    at a turn-end line that is no stop for the human and not `GATE: done` waits on no one, so a launch takes the
    worker over at any rest. Every other worker stops after `IDLE_STOP`, before the launches of the
    pass. Before that, a launch takes over a worker at `GATE: done`, and keeps a worker at a stop for
    the human or with no turn-end line. The takeover is `takeover`."""
    if turn_end_line is not None and not human_stop and turn_end_line != DONE_TURN_END_LINE:
        return "takeover"
    if rested >= IDLE_STOP:
        return "stop"
    return "takeover" if turn_end_line == DONE_TURN_END_LINE else "keep"


class Holder(FrozenModel):
    """The live holder of a branch's open lease, as the takeover rule reads it."""

    lease: BranchLease
    idle: bool
    turn_end_line: str | None
    #: Whether the last turn-end line is `GATE: decision`, `GATE: hold`, or an approval that its PR still wants,
    #: and no recorded answer of the human answers it.
    human_stop: bool
    #: How long the holder has rested, as `rest_began_at_turn_end` of `yesmerge.cli.sessions` says.
    rested: timedelta


def takeover(holder: Holder) -> LeaseEnd:
    """The runner's takeover of a live holder: its own worker at rest when `rest_verdict`
    says takeover. Every other holder refuses the launch, and the refusal names the holder. A pass
    stops its own stalled worker before the launches, as `stall_stop_reason` of
    `yesmerge.domain.runner` says."""
    lease = holder.lease
    if (
        lease.acquired_by in RUNNER_WORKER
        and holder.idle
        and rest_verdict(holder.turn_end_line, holder.human_stop, holder.rested) == "takeover"
    ):
        return LeaseEnd(lease=lease, reason=f"takeover by runner: idle at {holder.turn_end_line}")
    raise LeaseHeldError(lease, of_session=False)
