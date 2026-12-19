"""The pause between two writes to GitHub, also between two threads, which the lock keeps apart as it
keeps two processes apart."""

import os
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from yesmerge.models import YesMergeError
from yesmerge.origins import github
from yesmerge.store import github_write_pace

REPO = "acme/shop"
#: A pause that a test can wait for, and that is far longer than a write of a fake.
SHORT_PAUSE_SECONDS = 0.2
NOW = 1_000_000.0


@pytest.fixture
def short_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github_write_pace, "WRITE_PAUSE_SECONDS", SHORT_PAUSE_SECONDS)


@pytest.fixture
def pause_of_one_second(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github_write_pace, "WRITE_PAUSE_SECONDS", 1.0)


@pytest.fixture
def write_times(monkeypatch: pytest.MonkeyPatch) -> list[tuple[float, float]]:
    """The start and the end of each call of gh, in the order of the ends."""
    times: list[tuple[float, float]] = []

    def timed(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        start = time.time()
        time.sleep(SHORT_PAUSE_SECONDS / 10)
        times.append((start, time.time()))
        return ""

    monkeypatch.setattr(github, "run", timed)
    return times


def label_issue(number: int) -> None:
    """Make one write to GitHub."""
    github.add_label(REPO, number, "backlog", 5)


def pauses(times: Sequence[tuple[float, float]]) -> list[float]:
    return [start - end for (_, end), (start, _) in zip(times, times[1:], strict=False)]


@pytest.mark.usefixtures("short_pause")
def test_a_write_starts_a_pause_after_the_write_before_it_ended(write_times: list[tuple[float, float]]) -> None:
    for number in (1, 2, 3):
        label_issue(number)
    # The file system can store a time of change slightly before the clock's own reading.
    assert [pause >= SHORT_PAUSE_SECONDS * 0.9 for pause in pauses(write_times)] == [True, True]


@pytest.mark.usefixtures("short_pause")
def test_a_write_waits_for_the_write_of_a_process_with_another_database(
    write_times: list[tuple[float, float]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A lock of each database would let the third write start at once, because the last write of the
    # first database ended more than one pause before.
    for database in ("first", "second", "first"):
        monkeypatch.setenv("YESMERGE_DB", str(tmp_path / database / "yesmerge.db"))
        label_issue(1)
    assert [pause >= SHORT_PAUSE_SECONDS * 0.9 for pause in pauses(write_times)] == [True, True]


@pytest.mark.usefixtures("short_pause")
def test_writes_that_start_at_once_run_one_after_another(write_times: list[tuple[float, float]]) -> None:
    with ThreadPoolExecutor(3) as writers:
        list(writers.map(label_issue, (1, 2, 3)))
    assert [pause >= SHORT_PAUSE_SECONDS * 0.9 for pause in pauses(write_times)] == [True, True]


@pytest.mark.usefixtures("short_pause")
def test_a_write_starts_a_pause_after_a_failed_write(monkeypatch: pytest.MonkeyPatch) -> None:
    times: list[tuple[float, float]] = []

    def refused(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        now = time.time()
        times.append((now, now))
        raise YesMergeError("HTTP 403")

    monkeypatch.setattr(github, "run", refused)
    for number in (1, 2):
        with pytest.raises(YesMergeError, match="HTTP 403"):
            label_issue(number)
    assert [pause >= SHORT_PAUSE_SECONDS * 0.9 for pause in pauses(times)] == [True]


@pytest.mark.usefixtures("pause_of_one_second")
@pytest.mark.parametrize(
    ("last_write_ended", "wait"),
    [
        pytest.param(NOW - 60, 0.0, id="long ago"),
        pytest.param(NOW - 0.25, 0.75, id="within the pause"),
        pytest.param(NOW + 3600, 1.0, id="after now, by a clock that was set back"),
    ],
)
def test_the_wait_is_what_is_left_of_the_pause(last_write_ended: float, wait: float, tmp_path: Path) -> None:
    lock = tmp_path / "writes.lock"
    lock.touch()
    os.utime(lock, (last_write_ended, last_write_ended))
    assert github_write_pace.seconds_to_wait(lock, NOW) == wait
