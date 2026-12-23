"""The queue for the machine's one test slot of `yesmerge.cli.test_slots`. A child process holds the
tickets of the other runs, as another run of the machine holds its own ticket."""

import os
import re
import subprocess
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
from conftest import slot_lock_file

from yesmerge.cli import test_slots
from yesmerge.cli.test_slots import (
    DELIVERY_RERUN,
    EVIDENCE_RUN,
    QUEUE_FOLDER_NAME,
    READINESS_TRIAL,
    SLOT_WAIT_LIMIT_MINUTES,
    SLOT_WAIT_SECONDS,
)
from yesmerge.models import YesMergeError
from yesmerge.store.connection import DatabaseOperationalError, take_lock

#: The program of the child process: lock the file of its argument, say so, and hold the lock until
#: its standard input closes.
_HOLDER = """
import sys
from yesmerge.store.connection import take_lock
with open(sys.argv[1], "a") as lock:
    take_lock(lock, None)
    print("locked", flush=True)
    sys.stdin.read()
"""
#: The time of a request in the name of a ticket that asked before every run of a test.
_EARLY = 1


def _ticket(rank: int, asked: int = _EARLY) -> Path:
    """The path of a ticket of another run, with `rank` and the time `asked` of its request."""
    queue = slot_lock_file().parent / QUEUE_FOLDER_NAME
    queue.mkdir(parents=True, exist_ok=True)
    return queue / f"{rank}-{asked:020d}-1.ticket"


@contextmanager
def _held_by_another_process(path: Path) -> Generator[Callable[[], None]]:
    """Hold the lock of `path` in a child process, and yield the call that ends the child, which
    frees the lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", _HOLDER, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    assert child.stdout is not None and child.stdout.readline() == "locked\n"

    def end() -> None:
        if child.stdin is not None and not child.stdin.closed:
            child.stdin.close()
        child.wait()

    try:
        yield end
    finally:
        end()


def _is_free(path: Path) -> bool:
    """Whether no process holds the lock of `path`."""
    with path.open("a") as lock:
        try:
            take_lock(lock, 0)
        except DatabaseOperationalError:
            return False
        return True


def _no_wait(seconds: float) -> None:
    raise AssertionError(f"the run waited {seconds} seconds for the test slot")


def test_a_delivery_rerun_takes_the_slot_before_an_evidence_run_that_asked_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(test_slots, "sleep", _no_wait)
    with _held_by_another_process(_ticket(EVIDENCE_RUN.rank)), test_slots.test_slot(DELIVERY_RERUN, 7, Path.cwd()):
        assert not _is_free(slot_lock_file())


def test_an_evidence_run_waits_behind_a_live_delivery_ticket(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run behind one live ticket is number 3 in the queue, after the run in the slot and that ticket."""
    waits: list[float] = []
    with _held_by_another_process(_ticket(DELIVERY_RERUN.rank)) as delivery_ends:

        def delivery_ends_while_the_run_sleeps(seconds: float) -> None:
            waits.append(seconds)
            delivery_ends()

        monkeypatch.setattr(test_slots, "sleep", delivery_ends_while_the_run_sleeps)
        with test_slots.test_slot(EVIDENCE_RUN, 7, Path.cwd()):
            pass
    assert waits == [SLOT_WAIT_SECONDS]
    assert capsys.readouterr().out.splitlines()[0] == "waits for a test slot, number 3 in the queue"


def test_a_ticket_that_nobody_locks_counts_as_no_live_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    """A killed waiter leaves its ticket, and the ticket blocks nobody."""
    _ticket(DELIVERY_RERUN.rank).touch()
    monkeypatch.setattr(test_slots, "sleep", _no_wait)
    with test_slots.test_slot(EVIDENCE_RUN, 7, Path.cwd()):
        assert not _is_free(slot_lock_file())


def test_a_new_run_leaves_a_free_slot_to_an_older_run_whose_ticket_is_live(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The slot frees while the run sleeps between two looks, and the older run's ticket stays live
    through the next look."""
    slot = slot_lock_file()
    free_between_looks: list[bool] = []
    with (
        _held_by_another_process(slot) as holder_ends,
        _held_by_another_process(_ticket(EVIDENCE_RUN.rank)) as older_run_ends,
    ):

        def sleep_between_looks(seconds: float) -> None:
            holder_ends()
            free_between_looks.append(_is_free(slot))
            if len(free_between_looks) == 2:
                older_run_ends()

        monkeypatch.setattr(test_slots, "sleep", sleep_between_looks)
        with test_slots.test_slot(EVIDENCE_RUN, 7, Path.cwd()):
            pass
    assert free_between_looks == [True, True]
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert lines[0] == "waits for a test slot, number 3 in the queue"
    assert lines[1].startswith("took the test slot after ")


def test_a_run_removes_its_own_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(test_slots, "sleep", _no_wait)
    with test_slots.test_slot(EVIDENCE_RUN, 7, Path.cwd()):
        pass
    assert list((slot_lock_file().parent / QUEUE_FOLDER_NAME).iterdir()) == []


@pytest.mark.parametrize(
    ("kind", "pr", "served"),
    [(DELIVERY_RERUN, 7, "yesmerge deliver, PR #7"), (READINESS_TRIAL, None, "yesmerge project trial, no PR")],
    ids=["a PR", "no PR"],
)
def test_the_run_in_the_slot_writes_its_holder_line_into_the_slot_s_lock_file(  # noqa: PLR0913 -- pytest hands each fixture and each parametrized value as its own argument
    monkeypatch: pytest.MonkeyPatch, kind: test_slots.SlotKind, pr: int | None, served: str
) -> None:
    monkeypatch.setattr(test_slots, "sleep", _no_wait)
    checkout = Path("/checkout")
    with test_slots.test_slot(kind, pr, checkout):
        holder = slot_lock_file().read_text(encoding="utf-8")
    line = rf"{served}, {re.escape(str(checkout))}, pid {os.getpid()}, since \d\d:\d\d:\d\d UTC"
    assert re.fullmatch(line, holder)


@pytest.mark.parametrize(
    ("written", "named"),
    [
        (
            "yesmerge evidence run, PR #5, /other, pid 4121, since 18:26:49 UTC",
            "yesmerge evidence run, PR #5, /other, pid 4121, since 18:26:49 UTC",
        ),
        ("", "a run that has not written its holder line yet"),
    ],
    ids=["a-holder-line", "no-holder-line-yet"],
)
def test_a_run_that_waits_the_limit_fails_with_the_holder_line_and_removes_its_ticket(
    monkeypatch: pytest.MonkeyPatch, written: str, named: str
) -> None:
    """Two sleeps of half the limit each bring the wait to the limit."""
    now = [0.0]
    monkeypatch.setattr(test_slots, "monotonic", lambda: now[0])

    def half_the_limit_passes(seconds: float) -> None:
        now[0] += SLOT_WAIT_LIMIT_MINUTES * 60 / 2

    monkeypatch.setattr(test_slots, "sleep", half_the_limit_passes)
    slot = slot_lock_file()
    slot.parent.mkdir(parents=True, exist_ok=True)
    slot.write_text(written, encoding="utf-8")
    with (
        _held_by_another_process(slot),
        pytest.raises(YesMergeError) as refusal,
        test_slots.test_slot(EVIDENCE_RUN, 7, Path.cwd()),
    ):
        pass
    assert (
        str(refusal.value)
        == f"waited {SLOT_WAIT_LIMIT_MINUTES} minutes for a test slot, number 2 in the queue; held by: {named}"
    )
    assert now[0] == SLOT_WAIT_LIMIT_MINUTES * 60
    assert list((slot.parent / QUEUE_FOLDER_NAME).iterdir()) == []
