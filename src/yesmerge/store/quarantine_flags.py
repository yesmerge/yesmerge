"""The writer of the log of quarantine flags, `quarantine-flags-<year>-<month>.jsonl`, which the health
monitor reads. Its source in `yesmerge.toml` gives each issue the label `human-action`. A line at
WARNING names a program file of an agent CLI whose unapproved flag YesMerge removed. A line at
CRITICAL names a file that kept its flag, because the file failed its signature check, so the file
is not the vendor's program. The lock `quarantine-flags.lock` beside the database file lets one
process at a time read and remove the flags."""

import sys
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Literal

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.store.connection import database_path
from yesmerge.store.logs import append_log_line
from yesmerge.store.slot_locks import held_lock

QUARANTINE_FLAGS_LOG = "quarantine-flags"
LOCK_FILE_NAME = f"{QUARANTINE_FLAGS_LOG}.lock"
#: How long a start check waits before it looks again at a lock that another process holds. One
#: holder reads the flags of one CLI, which took less than 1 second on 2026-11-16.
_LOCK_WAIT_SECONDS = 0.2


class QuarantineFlagLine(FrozenModel):
    """One line of the log: the agent CLI, such as `codex`, the path of its program file, and the text
    whose signature the health monitor files."""

    program: str
    file: str
    message: str


def log_quarantine_flag(line: QuarantineFlagLine, level: Literal["CRITICAL", "WARNING"]) -> None:
    """Append `line` at `level` to the log. A log that cannot be written is printed to standard error,
    and the caller goes on."""
    try:
        append_log_line(QUARANTINE_FLAGS_LOG, datetime.now(UTC), level, line)
    except (OSError, YesMergeError) as log_error:
        print(f"yesmerge: the log of quarantine flags could not be written: {log_error}", file=sys.stderr)


@contextmanager
def quarantine_lock() -> Generator[None]:
    """Hold the machine's lock of the quarantine flags, and wait while another process holds it. Two
    start checks that run at once then remove each flag once, and log each removal once."""
    with held_lock([database_path().parent / LOCK_FILE_NAME], _LOCK_WAIT_SECONDS):
        yield
