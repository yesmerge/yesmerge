"""`yesmerge deliveries --json`: every delivery of the project, the delivery that blocks the next
merge and whether that delivery is stuck, from one read of the database. The command acts on the
project whose repository holds the current folder."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated

from pydantic import AwareDatetime, PlainSerializer

from yesmerge.cli.note import project_database
from yesmerge.config import load_machine_config
from yesmerge.domain.deliveries import blocking_delivery, is_stuck
from yesmerge.models import FrozenModel
from yesmerge.models.deliveries import DeliveryFacts, Probe
from yesmerge.models.work import Outcome
from yesmerge.origins import processes
from yesmerge.project import load_project_config
from yesmerge.store.deliveries import deliveries_of_project

#: A time as the command prints it: local, with its offset, to the second.
LocalTime = Annotated[AwareDatetime, PlainSerializer(lambda moment: moment.astimezone().isoformat(timespec="seconds"))]


class _ShownVerification(FrozenModel):
    measured_at: LocalTime | None
    probes: tuple[Probe, ...]


class _ShownDelivery(FrozenModel):
    id: int
    pr: int
    branch: str
    stage: int
    evaluated_head: str
    merge_sha: str | None
    merged_at: LocalTime | None
    deployed_at: LocalTime | None
    migration_files: tuple[str, ...] | None
    verification: _ShownVerification | None
    note: str | None
    closed_at: LocalTime | None
    owner_pid: int | None
    owner_alive: bool
    outcome: Outcome | None


class _Deliveries(FrozenModel):
    """The row that blocks the next merge, whether it is stuck, and every row."""

    blocking: int | None
    stuck: bool
    deliveries: tuple[_ShownDelivery, ...]


def deliveries_json() -> int:
    """Print the deliveries of the project as JSON."""
    now = datetime.now(UTC)
    with project_database() as (connection, project):
        rows = deliveries_of_project(connection, project.id)
    config = load_project_config(project.primary_checkout)
    blocking = blocking_delivery(rows)
    live = _live_owners(rows)
    shown = _Deliveries(
        blocking=None if blocking is None else blocking.id,
        stuck=blocking is not None and is_stuck(blocking, now, config.deliver.time_limit()),
        deliveries=tuple(
            _ShownDelivery.model_validate(
                row.model_dump() | {"pr": row.pr_number, "owner_alive": (row.owner_pid, row.owner_started_at) in live}
            )
            for row in rows
        ),
    )
    print(shown.model_dump_json())
    return 0


def owner_lives(row: DeliveryFacts, timeout: float) -> bool:
    """Whether the `yesmerge deliver` process that the delivery names its owner still runs."""
    if row.owner_pid is None or row.owner_started_at is None:
        return False
    return processes.is_alive(row.owner_pid, row.owner_started_at, timeout)


def _live_owners(rows: Sequence[DeliveryFacts]) -> set[tuple[int | None, datetime | None]]:
    """The pid and the start time of each live process, from one process table read only when a row
    names an owner."""
    if all(row.owner_pid is None for row in rows):
        return set()
    return {(row.pid, row.started_at) for row in processes.process_table(load_machine_config().call_timeout_seconds)}
