"""Slots that processes of the machine share: each slot is one lock file, which one process holds at a
time with the exclusive lock of `take_lock`. The operating system frees the lock when the holder exits,
even when the holder is killed. The holder can write a text into its lock file that names it, for a
process that waits for the lock."""

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path
from time import sleep
from typing import IO, NamedTuple

from yesmerge.store.connection import DatabaseOperationalError, take_lock


def write_holder(lock: IO[str], holder: str) -> None:
    """Replace the text of the lock file `lock`, whose lock this process holds, with `holder`, the text
    that names the holder for a process that waits for the lock. On Windows the lock covers one byte
    far past the text, so the text stays readable."""
    lock.truncate(0)
    lock.write(holder)
    lock.flush()


def read_holder(lock: IO[str]) -> str:
    """The text that the last holder of the lock file `lock` wrote, or an empty text when no holder has
    written one. The text stays after its holder ends, until the next holder replaces it."""
    lock.seek(0)
    return lock.read().strip()


class HeldLock(NamedTuple):
    """A lock file that this process holds, and the descriptor of the lock. A child process that
    inherits the descriptor holds the lock until the child exits too."""

    path: Path
    descriptor: int


@contextmanager
def held_lock(locks: Sequence[Path], wait_seconds: float) -> Generator[HeldLock]:
    """Hold the first lock file of `locks` that no other process or thread holds, and yield it
    until the `with` block of the caller ends. When another holder holds every lock file, wait
    `wait_seconds` and look again."""
    if not locks:
        raise ValueError("held_lock needs at least one lock file")
    locks[0].parent.mkdir(parents=True, exist_ok=True)
    while True:
        for path in locks:
            with path.open("a", encoding="utf-8") as lock:
                try:
                    take_lock(lock, 0)
                except DatabaseOperationalError:
                    continue
                yield HeldLock(path, lock.fileno())
                return
        sleep(wait_seconds)
