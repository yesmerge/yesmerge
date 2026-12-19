"""`yesmerge backup`: a copy of the database in the `backups` folder beside it, or with `--to` in a
file that the caller names.
The folder moves with `YESMERGE_DB`, so the real database's copies sit in
`~/.local/state/yesmerge/backups/`. The backup without `--to` also trims the output logs of the
scheduled jobs, which nothing else rotates."""

import re
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from yesmerge.models import YesMergeError
from yesmerge.names import TOOL_NAME
from yesmerge.store.connection import DatabaseError, database_path
from yesmerge.store.logs import log_folder
from yesmerge.store.read_only import check_copy, write_copy
from yesmerge.store.runner_errors import log_runner_error

#: The copies kept. The daily backup job makes one copy a day, so the copies reach a week back.
KEPT_COPIES = 7
#: The lines past which the backup moves a scheduled job's output log into `<name>.1`. The runner job
#: writes about 3,000 lines a day to `runner.out.log`, so the log and `<name>.1` reach about three
#: days back or more.
LAUNCHD_LOG_MAX_LINES = 10_000
#: The output logs of the scheduled jobs, as `models/scheduled_jobs.py` names them.
_LAUNCHD_LOG_PATTERNS = ("*.out.log", "*.err.log")
#: A copy's name holds its time in UTC at a fixed width, after the name of the tool.
_COPY_TIME = "%Y%m%dT%H%M%S.%fZ"
COPY_NAME = f"{TOOL_NAME}-{_COPY_TIME}.db"
_COPY_NAME_PATTERN = re.compile(rf"{TOOL_NAME}-(?P<time>\d{{8}}T\d{{6}}\.\d{{6}}Z)\.db")


def backup() -> int:
    """Write a new copy, remove the oldest copies past the newest `KEPT_COPIES`, then trim the
    launchd logs. A failed backup goes to the runner's error log, and then raises."""
    try:
        _write_a_copy_and_prune()
        _trim_launchd_logs()
    except (YesMergeError, OSError, DatabaseError) as error:
        log_runner_error(None, f"the backup failed: {error}")
        raise
    return 0


def backup_to(copy: Path) -> int:
    """Write a new copy to `copy`, such as the copy that an agent tries a change on. The copies of the
    `backups` folder stay as they are, so a session's copy never pushes a daily copy out."""
    try:
        copy.parent.mkdir(parents=True, exist_ok=True)
        # The copy takes its name only once it is whole. A hard link, unlike a rename, refuses a name
        # that exists, so no run replaces the file of another run.
        with TemporaryDirectory(prefix=f".{TOOL_NAME}-copy-", dir=copy.parent) as folder:
            whole_copy = Path(folder) / copy.name
            write_copy(whole_copy)
            check_copy(whole_copy)
            copy.hardlink_to(whole_copy)
    except (YesMergeError, OSError, DatabaseError) as error:
        raise YesMergeError(f"the copy to {copy} failed: {error}") from error
    print(f"wrote {copy}")
    return 0


def _write_a_copy_and_prune() -> None:
    """Write a new copy, then remove the oldest copies past the newest `KEPT_COPIES`. A file of
    another name in the folder is not a copy and stays."""
    folder = backup_folder()
    folder.mkdir(parents=True, exist_ok=True)
    copy = folder / datetime.now(UTC).strftime(COPY_NAME)
    # A copy takes its name only once it is whole and passed its check, so a copy that fails or
    # stops part way never counts as one of the kept copies, and never pushes a good copy out.
    partial = copy.with_name(f"{copy.name}.partial")
    try:
        write_copy(partial)
        check_copy(partial)
        partial.rename(copy)
    finally:
        # The prune matches no partial file, so a failed copy would stay for good.
        partial.unlink(missing_ok=True)
    print(f"wrote {copy}")
    for old_copy in _copies_oldest_first(folder)[:-KEPT_COPIES]:
        # A backup running at the same time may have removed the copy already.
        old_copy.unlink(missing_ok=True)
        print(f"removed {old_copy}")


def backup_folder() -> Path:
    """The folder of the copies, beside the database."""
    return database_path().parent / "backups"


def newest_copy_time() -> datetime | None:
    """The time of the newest copy, by its name, or None when the folder holds no copy."""
    folder = backup_folder()
    copies = _copies_oldest_first(folder) if folder.exists() else []
    if not copies:
        return None
    return _copy_time(copies[-1])


def _copies_oldest_first(folder: Path) -> list[Path]:
    """The copies in `folder`, ordered by the time in their names."""
    return sorted((path for path in folder.iterdir() if _COPY_NAME_PATTERN.fullmatch(path.name)), key=_copy_time)


def _copy_time(copy: Path) -> datetime:
    """The time that the name of a copy holds."""
    match = _COPY_NAME_PATTERN.fullmatch(copy.name)
    if match is None:
        raise ValueError(f"{copy.name} is no name of a copy")
    return datetime.strptime(match["time"], _COPY_TIME).replace(tzinfo=UTC)


def _trim_launchd_logs() -> None:
    """Move each scheduled job's output log of more than `LAUNCHD_LOG_MAX_LINES` lines into
    `<name>.1`, then empty the log. The log is emptied in place, because launchd and systemd keep the
    file of a running job open and append to it. `<name>.1` holds the whole log, so a `text` health source
    reads its unread lines there by the offset of its cursor, as `whole_lines_since` of
    `origins/log_sources.py` says. A line that a job writes between the read and the emptying is
    lost."""
    folder = log_folder()
    for path in sorted(path for pattern in _LAUNCHD_LOG_PATTERNS for path in folder.glob(pattern)):
        content = path.read_bytes()
        if content.count(b"\n") <= LAUNCHD_LOG_MAX_LINES:
            continue
        moved = path.with_name(f"{path.name}.1")
        moved.write_bytes(content)
        with path.open("r+b") as file:
            file.truncate(0)
        print(f"moved {path} to {moved}")
