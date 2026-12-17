"""The runner's lock, `runner.lock` beside the database file. A pass, a launch and a sweep each hold
it, so a sweep never ends a claim whose stage A still runs. The file holds the local time at which
its holder took it."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime

from yesmerge.domain.display import local_time
from yesmerge.models import YesMergeError
from yesmerge.store.connection import DatabaseOperationalError, database_path, take_lock
from yesmerge.store.slot_locks import read_holder, write_holder

LOCK_FILE_NAME = "runner.lock"


class RunnerLockHeldError(YesMergeError):
    """Another process holds the runner's lock."""


@contextmanager
def runner_lock(*, wait: bool) -> Generator[None]:
    """Hold the runner's lock. When another process holds it, wait for it and say so, or without
    `wait` raise `RunnerLockHeldError`, which names when that process took it."""
    path = database_path().parent / LOCK_FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as file:
        try:
            take_lock(file, 0)
        except DatabaseOperationalError:
            held = f"another process holds the runner's lock, since {read_holder(file) or 'a moment ago'}"
            if not wait:
                raise RunnerLockHeldError(held) from None
            print(f"{held}; waiting for it")
            take_lock(file, None)
        write_holder(file, local_time(datetime.now(UTC)))
        yield
