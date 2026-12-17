"""`take_lock` across two processes: the other process holds the lock in a child interpreter, as a
second run of a command would."""

import re
import subprocess
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

from yesmerge.store.connection import DatabaseOperationalError, take_lock

#: The code with which a child interpreter holds the lock on the file of its argument, says so, and
#: closes the file when its standard input gets a line.
_HOLDER = """
import sys
from yesmerge.store.connection import take_lock

with open(sys.argv[1], "a") as handle:
    take_lock(handle, None)
    print("held", flush=True)
    sys.stdin.readline()
"""
#: How long the test gives a waiting lock to return too early.
_EARLY_RETURN_SECONDS = 0.3
#: The longest wait for the lock after the holder closes its file.
_WAIT_LIMIT_SECONDS = 10.0


@contextmanager
def held_by_another_process(path: Path) -> Generator[subprocess.Popen[str]]:
    """Hold the lock on `path` in a child interpreter until the caller writes a line to its standard
    input or the block ends."""
    with subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as holder:
        assert holder.stdout is not None
        assert holder.stdout.readline() == "held\n"
        try:
            yield holder
        finally:
            release(holder)


def release(holder: subprocess.Popen[str]) -> None:
    """Let the child interpreter `holder` close its file and exit, unless it has already exited."""
    if holder.poll() is None:
        assert holder.stdin is not None
        holder.stdin.write("\n")
        holder.stdin.flush()
        holder.wait(_WAIT_LIMIT_SECONDS)


@pytest.mark.parametrize("wait_seconds", [0, 0.05])
def test_a_lock_that_another_process_holds_raises_after_the_wait(tmp_path: Path, wait_seconds: float) -> None:
    lock = tmp_path / "test.lock"
    with (
        held_by_another_process(lock),
        lock.open("a") as handle,
        pytest.raises(DatabaseOperationalError, match=re.escape(f"another process holds {lock}")),
    ):
        take_lock(handle, wait_seconds)


def test_the_second_process_waits_until_the_first_closes_its_file(tmp_path: Path) -> None:
    lock = tmp_path / "test.lock"
    with held_by_another_process(lock) as holder, lock.open("a") as handle:
        waiter = threading.Thread(target=take_lock, args=(handle, None))
        waiter.start()
        waiter.join(_EARLY_RETURN_SECONDS)
        assert waiter.is_alive()
        release(holder)
        waiter.join(_WAIT_LIMIT_SECONDS)
        assert not waiter.is_alive()


def test_another_process_reads_the_content_of_a_locked_file(tmp_path: Path) -> None:
    """Windows locks are mandatory, so the lock covers one byte past the content."""
    lock = tmp_path / "test.lock"
    lock.write_text("since 10:15\n")
    with held_by_another_process(lock):
        assert lock.read_text() == "since 10:15\n"
