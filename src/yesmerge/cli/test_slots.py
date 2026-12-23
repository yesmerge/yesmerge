"""The machine's one test slot for full runs of `[checks] tests`, the lock file `test-slots/tests.lock`
beside the database file, and the queue of the runs that wait for it, the folder `test-slots/queue/`.
Each waiting run holds the lock of its own ticket in the queue. The merge-result rerun of
`yesmerge deliver`, which every other PR of the project waits for, goes before each waiting run of
`yesmerge evidence run`. The run in the slot writes its holder line into the slot's lock file: its
program, its PR, its checkout, its process id and its start time. A run that waits
`SLOT_WAIT_LIMIT_MINUTES` for the slot fails, and its error names the holder line."""

import os
import sys
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep, time_ns
from typing import IO, NamedTuple

from yesmerge.models import YesMergeError
from yesmerge.store.connection import DatabaseOperationalError, database_path, take_lock
from yesmerge.store.slot_locks import read_holder, write_holder
from yesmerge.store.tool_runs import SLOT_WAIT_PURPOSE, EndedRun, RunPurpose, log_ended_run

#: The folder beside the database file that holds the slot's lock file and the queue.
SLOTS_FOLDER_NAME = "test-slots"
#: The lock file of the machine's one test slot.
SLOT_FILE_NAME = "tests.lock"
#: The folder, inside the slots folder, that holds one ticket per waiting run.
QUEUE_FOLDER_NAME = "queue"
#: How long a waiting run sleeps before it looks again at the queue and the slot.
SLOT_WAIT_SECONDS = 5.0
#: The longest wait for the slot, twice the longest wait in the log of tool runs from 2026-11-03 to
#: 2026-12-16, 28.4 minutes. A longer wait means a stuck holder.
SLOT_WAIT_LIMIT_MINUTES = 60
#: What the error of the wait limit names when no holder has written a holder line into the slot's
#: lock file yet.
_NO_HOLDER_LINE = "a run that has not written its holder line yet"
#: The shortest wait for the slot that a run writes to the log of tool runs. A shorter wait is the
#: time of the lock calls themselves.
LEAST_LOGGED_WAIT_SECONDS = 1.0
#: The place in the queue of a waiting run with no live ticket before its own, because the run in the
#: slot is number 1.
_FIRST_WAITING_PLACE = 2
#: The digits of the time of a request in a ticket's name, so that the order of the names is the
#: order of the requests.
_ASKED_DIGITS = 20


class SlotKind(NamedTuple):
    """The kind of a run that asks for the slot: its `rank` in the queue, where a lower rank goes
    first, and the `program` that the line of its wait in the log of tool runs names."""

    rank: int
    program: str


#: The merge-result rerun of `yesmerge deliver`, which goes before every evidence run.
DELIVERY_RERUN = SlotKind(rank=0, program="yesmerge deliver")
#: The checks of `yesmerge evidence run`.
EVIDENCE_RUN = SlotKind(rank=1, program="yesmerge evidence run")
#: The tests of `yesmerge project trial`, which serve no PR.
READINESS_TRIAL = SlotKind(rank=1, program="yesmerge project trial")


@contextmanager
def test_slot(kind: SlotKind, pr: int | None, checkout: Path) -> Generator[int]:
    """Wait in the queue for the machine's test slot, hold the slot for the tests of PR `pr`, or of no
    PR when `pr` is None, in `checkout` while the `with` block runs, and yield the descriptor of the
    slot's lock. A command
    that inherits the descriptor keeps the slot held until the command exits, even when this process
    is killed first. A run that waited `LEAST_LOGGED_WAIT_SECONDS` or longer writes the wait to the
    log of tool runs, which the strips draw."""
    folder = database_path().parent / SLOTS_FOLDER_NAME
    queue = folder / QUEUE_FOLDER_NAME
    queue.mkdir(parents=True, exist_ok=True)
    asked = datetime.now(UTC)
    with (folder / SLOT_FILE_NAME).open("a+", encoding="utf-8") as slot:
        with _ticket(queue, kind.rank) as ticket:
            _wait_in_queue(ticket, slot)
        took = datetime.now(UTC)
        served = "no PR" if pr is None else f"PR #{pr}"
        write_holder(slot, f"{kind.program}, {served}, {checkout}, pid {os.getpid()}, since {took:%H:%M:%S} UTC")
        waited = (took - asked).total_seconds()
        print(f"took the test slot after {waited:.0f} seconds of waiting", flush=True)
        if waited >= LEAST_LOGGED_WAIT_SECONDS:
            purpose = RunPurpose(name=SLOT_WAIT_PURPOSE, pr=pr)
            log_ended_run(EndedRun(program=kind.program, purpose=purpose, end="exit", exit_status=0, duration_s=waited))
        yield slot.fileno()


@contextmanager
def _ticket(queue: Path, rank: int) -> Generator[Path]:
    """Create this run's ticket in `queue`, hold its lock while the `with` block runs, then close and
    remove the ticket. The wait for the lock outlasts a reader that tests the new ticket."""
    path = queue / f"{rank}-{time_ns():0{_ASKED_DIGITS}d}-{os.getpid()}.ticket"
    try:
        with path.open("a") as handle:
            take_lock(handle, None)
            yield path
    finally:
        _remove_ticket(path)


def _remove_ticket(path: Path) -> None:
    """Remove this run's closed ticket. On Windows, a reader that has the ticket open for its test
    makes the removal fail. The ticket then stays, and since nobody locks it, it counts as no live
    ticket."""
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        if sys.platform != "win32":
            raise


def _wait_in_queue(ticket: Path, slot: IO[str]) -> None:
    """Look at once, and again every `SLOT_WAIT_SECONDS`, until no live ticket stands before `ticket`
    and a try of the slot's lock takes it. Print the run's place in the queue at the first look that
    does not take the slot, and again at each change of the place. Raise `YesMergeError` with the
    run's place and the holder line once the wait reaches `SLOT_WAIT_LIMIT_MINUTES`. A place after
    number 2 says that a live ticket also blocks the run."""
    shown = None
    deadline = monotonic() + SLOT_WAIT_LIMIT_MINUTES * 60
    while True:
        ahead = _live_tickets_before(ticket)
        if ahead == 0 and _took(slot):
            return
        place = _FIRST_WAITING_PLACE + ahead
        if monotonic() >= deadline:
            holder = read_holder(slot) or _NO_HOLDER_LINE
            raise YesMergeError(
                f"waited {SLOT_WAIT_LIMIT_MINUTES} minutes for a test slot, number {place} in the queue; held by: {holder}"
            )
        if place != shown:
            print(f"waits for a test slot, number {place} in the queue", flush=True)
            shown = place
        sleep(SLOT_WAIT_SECONDS)


def _live_tickets_before(ticket: Path) -> int:
    """The count of tickets whose names sort before `ticket` and whose lock another run holds."""
    return sum(_is_live(other) for other in ticket.parent.glob("*.ticket") if other.name < ticket.name)


def _is_live(ticket: Path) -> bool:
    """Whether another run holds the lock of `ticket`. A ticket removed since the list counts as gone."""
    try:
        with ticket.open() as handle:
            return not _took(handle)
    except FileNotFoundError:
        return False


def _took(handle: IO[str]) -> bool:
    """Try once to lock the open file `handle`, and say whether this process holds the lock now."""
    try:
        take_lock(handle, 0)
    except DatabaseOperationalError:
        return False
    return True
