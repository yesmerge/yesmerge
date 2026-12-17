"""The machine reading, the workers in a turn and the kernel's memory readings that the worker cap
and the memory check of a launch read, and the worker footprint log of the pass. The dashboard's
limits read the machine reading too."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, NonNegativeInt

from yesmerge.cli.board_facts import SeenProcesses
from yesmerge.config import MachineConfig
from yesmerge.domain.leases import stale_lease_reason
from yesmerge.domain.runner import GIGABYTE, MachineReading
from yesmerge.domain.wedge import in_turn, wedge_verdict
from yesmerge.models import ClaudeSession, ProcessRow
from yesmerge.models.work import BranchLease
from yesmerge.origins import claude, processes
from yesmerge.project import load_project_config
from yesmerge.store.connection import Connection
from yesmerge.store.logs import append_log_line
from yesmerge.store.projects import project_of_id
from yesmerge.store.work import open_leases

WORKER_FOOTPRINT_LOG = "worker-footprint"


@dataclass(frozen=True)
class _Worker:
    """A live background session in a turn that holds an open lease, with its process."""

    session: ClaudeSession
    pid: int
    lease: BranchLease


class WorkerFootprintLine(BaseModel):
    """One line of the worker footprint log: a worker's physical footprint at one runner pass. The
    largest line of a session is the peak the passes saw."""

    session_id: str
    branch: str
    footprint_bytes: NonNegativeInt


def machine_reading(  # noqa: PLR0913
    connection: Connection, machine: MachineConfig, now: datetime, seen: SeenProcesses
) -> MachineReading:
    """The workers of every project's open leases, the runner's leases whose worker has no process
    yet, and the kernel's memory readings. The reading counts the workers that run only when the
    machine sets a worker cap, because only the cap check of `machine_refusal` reads the count."""
    leases = open_leases(connection)
    live = _live_sessions(seen)
    workers = _workers_in_a_turn(leases, live)
    waiting = [lease for lease in leases if lease.session_id not in live]
    timeout, bind_timeout = machine.call_timeout_seconds, machine.lease_bind_timeout()
    return MachineReading(
        running=None if machine.worker_cap is None else _running_workers(connection, workers, seen, now),
        held_bytes=tuple(_footprints_of_workers(workers, seen.table, timeout)),
        starting=sum(stale_lease_reason(lease, (), now, bind_timeout) is None for lease in waiting),
        pressure=processes.memory_pressure(timeout),
        memory=processes.physical_memory(timeout),
    )


def _running_workers(connection: Connection, workers: Sequence[_Worker], seen: SeenProcesses, now: datetime) -> int:  # noqa: PLR0913
    """How many of the workers in a turn are not wedged. Each worker's wedge verdict reads its own
    project's job markers, so an unreadable `yesmerge.toml` of a project with a worker refuses the
    count."""
    markers = {
        project_id: _job_command_markers(connection, project_id)
        for project_id in {worker.lease.project_id for worker in workers}
    }
    return sum(
        wedge_verdict(
            worker.session,
            claude.last_progress_of(worker.session),
            seen.table,
            now,
            project_markers=markers[worker.lease.project_id],
        )
        is None
        for worker in workers
    )


def log_worker_footprints(connection: Connection, timeout: float, now: datetime) -> str:
    """Append a line of the worker footprint log for each worker in a turn. Return one line of text
    for each worker, or one line that says no worker is in a turn."""
    seen = SeenProcesses.read(timeout)
    workers = _workers_in_a_turn(open_leases(connection), _live_sessions(seen))
    lines: list[str] = []
    for worker, footprint in zip(workers, _footprints_of_workers(workers, seen.table, timeout), strict=True):
        session_id = worker.session.session_id
        append_log_line(
            WORKER_FOOTPRINT_LOG,
            now,
            "INFO",
            WorkerFootprintLine(session_id=session_id, branch=worker.lease.branch, footprint_bytes=footprint),
        )
        lines.append(f"{worker.lease.branch}: session {session_id} holds {footprint / GIGABYTE:.2f} GB")
    return "\n".join(lines) or "no worker is in a turn"


def _footprints_of_workers(workers: Sequence[_Worker], table: Sequence[ProcessRow], timeout: float) -> list[int]:
    """The physical footprint of the process tree of each worker, in the order of `workers`. No
    worker calls no `top`."""
    footprint_of = processes.footprints(timeout) if workers else {}
    return [processes.tree_footprint_bytes(worker.pid, table, footprint_of) for worker in workers]


def _live_sessions(seen: SeenProcesses) -> dict[str, ClaudeSession]:
    """The sessions whose process lives, by session id."""
    return {session.session_id: session for session in seen.sessions if claude.has_live_process(session)}


def _workers_in_a_turn(leases: Sequence[BranchLease], live: Mapping[str, ClaudeSession]) -> list[_Worker]:
    """The live background sessions in a turn that hold one of `leases`."""
    return [
        _Worker(session, session.pid, lease)
        for lease in leases
        if lease.session_id is not None
        and (session := live.get(lease.session_id)) is not None
        and session.pid is not None
        and session.kind == "background"
        and in_turn(session)
    ]


def _job_command_markers(connection: Connection, project_id: int) -> list[str]:
    """The `[runner] job_command_markers` of the project."""
    return load_project_config(project_of_id(connection, project_id).primary_checkout).runner.job_command_markers
