"""`yesmerge heartbeat <log>`: one heartbeat of a long job. The command waits until ten minutes
pass or the job ends, prints the newest line of the job's log and whether the job still runs, and
exits. A desktop session runs the command as a background Bash call, which wakes the session when
the command exits. Any other session runs the command in the foreground, on the output file of a job
that Claude Code moved to the background at the timeout of its Bash call. The job runs while a
process holds the log open, as the shell's redirection of the job's output does. A job that still
runs while its log has not changed for two heartbeats may hang, such as a deadlocked test or a
prompt that waits for input. For such a job the command prints one more line, and appends a line at
WARNING to the log of stalls, `heartbeat-stalls-<year>-<month>.jsonl`, so that a later session can
count the stalls. A stall leaves the job running, and the command still exits 0."""

import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from yesmerge.config import load_machine_config
from yesmerge.domain.display import local_clock
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.origins import processes
from yesmerge.store.logs import append_log_line

#: How long one heartbeat waits for the job to end.
HEARTBEAT_SECONDS = 600.0
#: How often the heartbeat checks whether a process still holds the log open.
CHECK_SECONDS = 10.0
#: How long the log of a running job stays unchanged before the heartbeat reports a stall: two
#: heartbeats, so that one quiet phase of a job, such as a slow test, prints no stall.
STALL_SECONDS = 2 * HEARTBEAT_SECONDS
HEARTBEAT_STALLS_LOG = "heartbeat-stalls"
#: How many bytes at the end of the log the heartbeat reads to find the newest line.
_TAIL_BYTES = 65536
_SECONDS_PER_MINUTE = 60


class HeartbeatStallLine(FrozenModel):
    """One line of the log of stalls: the job's log, how many whole minutes the log stayed unchanged,
    and the text that the heartbeat printed."""

    log: str
    unchanged_minutes: int
    message: str


def heartbeat(log: Path) -> int:
    """Wait until `HEARTBEAT_SECONDS` pass or no process holds the log open, then print the newest
    line of the log and whether the job still runs. For a job that still runs, print and log the stall
    that `stall_line` finds. A missing log gets `CHECK_SECONDS` to appear, as
    the log of a job started just before the heartbeat may need, and raises after that."""
    timeout = load_machine_config().call_timeout_seconds
    if not log.is_file():
        time.sleep(CHECK_SECONDS)
    deadline = time.monotonic() + HEARTBEAT_SECONDS
    holders = _holders(log, timeout)
    while holders and time.monotonic() < deadline:
        time.sleep(CHECK_SECONDS)
        holders = _holders(log, timeout)
    print(f"newest line of {log}: {newest_line(log)}")
    if not holders:
        print("the job ended")
        return 0
    print("the job still runs; run `yesmerge heartbeat` again")
    stall = stall_line(log, datetime.now(UTC), holders)
    if stall is not None:
        print(stall.message)
        _log_stall(stall)
    return 0


def newest_line(log: Path) -> str:
    """The last line of the log that holds more than blank space, read from the end of the log."""
    with log.open("rb") as file:
        file.seek(max(0, log.stat().st_size - _TAIL_BYTES))
        tail = file.read().decode(errors="replace")
    lines = [line.strip() for line in tail.splitlines()]
    return next((line for line in reversed(lines) if line), "the log is empty")


def stall_line(log: Path, now: datetime, holders: set[int]) -> HeartbeatStallLine | None:
    """The stall of a running job whose log has not changed for `STALL_SECONDS` or longer at `now`,
    or None while the log changed more recently. The text names the pid of each process in `holders`,
    the processes that hold the log open, so that the session can read them with `ps`."""
    changed = datetime.fromtimestamp(log.stat().st_mtime, UTC)
    unchanged_seconds = (now - changed).total_seconds()
    if unchanged_seconds < STALL_SECONDS:
        return None
    minutes = int(unchanged_seconds // _SECONDS_PER_MINUTE)
    pids = ", ".join(str(pid) for pid in sorted(holders))
    message = (
        f"stall: the log has not changed since {local_clock(changed, now)}, for {minutes} minutes, "
        f"and the job may hang; the processes that hold the log open: {pids}"
    )
    return HeartbeatStallLine(log=str(log), unchanged_minutes=minutes, message=message)


def _log_stall(stall: HeartbeatStallLine) -> None:
    """Append the stall at WARNING to the log of stalls. When the write fails, print the error to
    standard error, and let the heartbeat exit 0, because the session has already read the stall."""
    try:
        append_log_line(HEARTBEAT_STALLS_LOG, datetime.now(UTC), "WARNING", stall)
    except (OSError, YesMergeError) as log_error:
        print(f"yesmerge: YesMerge could not write the log of heartbeat stalls: {log_error}", file=sys.stderr)


def _holders(log: Path, timeout: float) -> set[int]:
    """The pid of each process that holds the log open. The job runs while the set holds a pid. A log
    that does not exist raises, because `lsof` exits 1 on a missing file as on a file that no process
    holds."""
    if not log.is_file():
        raise YesMergeError(f"{log} is no file. Start the job with its output redirected to the log first")
    return processes.holders(log, timeout)
