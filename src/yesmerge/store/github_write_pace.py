"""The pace of the writes to GitHub: the processes of one home folder make them one after another, with
a pause after each one. GitHub asks for both in its best practices for the REST API, and can block or
hide an account that writes faster. The lock file `WRITE_LOCK` serializes the writes, and its time of
change is the end of the last one."""

import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from yesmerge.store.connection import STATE_FOLDER, take_lock

#: The one lock file of every process of this home folder. It does not move with `YESMERGE_DB`, and a
#: command run from a clone writes it too, because a process with a database of its own, such as a
#: stage-D check, writes to the same GitHub.
WRITE_LOCK = STATE_FOLDER / "github-writes.lock"
#: The shortest time from the end of one write to the start of the next. GitHub asks for at least one
#: second: https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api
WRITE_PAUSE_SECONDS = 1.0


@contextmanager
def paced_write() -> Generator[None]:
    """Run the block, which makes one write to GitHub, while no other process or thread writes, and at
    least `WRITE_PAUSE_SECONDS` after the last write ended. A write that fails counts too, because
    GitHub may have received it."""
    WRITE_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with WRITE_LOCK.open("a", encoding="utf-8") as lock:
        take_lock(lock, None)
        time.sleep(seconds_to_wait(WRITE_LOCK, time.time()))
        try:
            yield
        finally:
            WRITE_LOCK.touch()


def seconds_to_wait(lock: Path, now: float) -> float:
    """How long a write at `now` waits after the last write, whose end is the time of change of `lock`.
    An end after `now`, as a clock that was set back leaves it, makes the write wait one whole pause."""
    elapsed = max(0.0, now - lock.stat().st_mtime)
    return max(0.0, WRITE_PAUSE_SECONDS - elapsed)
