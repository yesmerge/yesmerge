"""The database file, and the one connection a command opens and closes."""

import errno
import json
import os
import sqlite3
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import IO

from pydantic import BaseModel

from yesmerge.models import YesMergeError
from yesmerge.names import TOOL_NAME
from yesmerge.store.migrate import migrate

STATE_FOLDER = Path.home() / ".local" / "state" / TOOL_NAME
DEFAULT_DATABASE_PATH = STATE_FOLDER / f"{TOOL_NAME}.db"
DATABASE_PATH_VARIABLE = "YESMERGE_DB"
BUSY_TIMEOUT_SECONDS = 5.0
#: The pause between two tries of a lock of `take_lock`.
LOCK_RETRY_PAUSE_SECONDS = 0.01
#: The offset of the one byte that a lock of `take_lock` covers on Windows. Windows locks are mandatory,
#: so a lock on the content would block each reader of the file. No file of the tool reaches this offset.
_WINDOWS_LOCK_OFFSET = 2**62
#: The error numbers with which Windows refuses a lock that another handle holds.
_HELD_LOCK_ERRORS = frozenset({errno.EACCES, errno.EDEADLK})
#: The pause between two tries of the switch to WAL mode, which SQLite's busy timeout does not cover
#: while another connection holds the write lock.
WAL_SWITCH_RETRY_PAUSE_SECONDS = 0.01

#: The connection a command opens, named for the code outside `store`, which may not import `sqlite3`.
type Connection = sqlite3.Connection
#: The error of a failed database call, named for the same code.
DatabaseError = sqlite3.Error
#: The error of a database call that the database's state refused, such as a lock held past the busy
#: timeout, named for the same code.
DatabaseOperationalError = sqlite3.OperationalError
#: The bits of an extended SQLite result code that hold its primary code.
_PRIMARY_CODE_BITS = 0xFF
#: The oldest SQLite whose `json_valid(NULL)` gives NULL. An older SQLite, such as 3.40 of Debian 12, gives
#: 0, which fails the CHECK of each JSON column on a NULL, such as `work_items.usage`.
OLDEST_NULL_SAFE_JSON_VALID = (3, 42, 0)


def _replace_old_json_valid(connection: sqlite3.Connection) -> None:
    """On a SQLite older than `OLDEST_NULL_SAFE_JSON_VALID`, make `json_valid` of `connection` call
    `null_safe_json_valid`, so that a NULL passes the CHECK of each JSON column as on a newer SQLite."""
    if sqlite3.sqlite_version_info < OLDEST_NULL_SAFE_JSON_VALID:
        connection.create_function("json_valid", 1, null_safe_json_valid, deterministic=True)


def null_safe_json_valid(value: str | bytes | float | None) -> int | None:
    """`json_valid` with one argument as SQLite 3.42 gives it: NULL for a NULL, 0 for a blob and for a
    text that holds no JSON, and 1 for every other value. Python's parser also accepts `NaN` and
    `Infinity`, which SQLite refuses."""
    if value is None:
        return None
    if isinstance(value, bytes):
        return 0
    try:
        json.loads(str(value))
    except json.JSONDecodeError:
        return 0
    return 1


def is_busy(error: sqlite3.OperationalError) -> bool:
    """Whether SQLite raised the error for a wait on another writer's lock that passed the busy
    timeout, which a retry clears once the writer is done."""
    return error.sqlite_errorcode & _PRIMARY_CODE_BITS == sqlite3.SQLITE_BUSY


class _DirectoryInfo(BaseModel):
    editable: bool = False


class _VcsInfo(BaseModel):
    commit_id: str = ""
    requested_revision: str = ""


class _DirectUrl(BaseModel):
    url: str = ""
    dir_info: _DirectoryInfo | None = None
    vcs_info: _VcsInfo | None = None


def database_path() -> Path:
    """`chosen_database_path`, which an editable install may not use when it is the real database,
    so that no checkout under development migrates the real database or writes beside it. Only a
    release installed with `uv tool install` writes the real database."""
    path = chosen_database_path()
    if live_database_chosen() and is_editable_record(_installed_record()):
        raise YesMergeError(
            f"this {TOOL_NAME} runs from an editable install, so it may not write {path} "
            f"or the files beside it; set {DATABASE_PATH_VARIABLE} to a database file of its own"
        )
    return path


def chosen_database_path() -> Path:
    """`YESMERGE_DB` when set, otherwise the real database."""
    override = os.environ.get(DATABASE_PATH_VARIABLE)
    return Path(override) if override else DEFAULT_DATABASE_PATH


def live_database_chosen() -> bool:
    """Whether `chosen_database_path` names the machine's live database, `DEFAULT_DATABASE_PATH`, also
    through a symbolic link."""
    return chosen_database_path().resolve() == DEFAULT_DATABASE_PATH.resolve()


def creation_time(path: Path) -> datetime | None:
    """The moment at which the file system created the file `path`, such as the moment of a copy that
    `sqlite3 .backup` made. None when the file does not exist yet, and when the file system keeps no such
    moment, as on Linux."""
    try:
        status = path.stat()
    except FileNotFoundError:
        return None
    birth: float | None = getattr(status, "st_birthtime", None)
    return None if birth is None else datetime.fromtimestamp(birth, UTC)


@cache
def installed_repository() -> str:
    """The URL the installed tool came from, such as `https://github.com/msoikis/devcycle`, or empty
    when its install recorded none."""
    record = _installed_record()
    return "" if record is None else _DirectUrl.model_validate_json(record).url


@cache
def installed_from_index() -> bool:
    """Whether the installed tool came from a package index, such as PyPI. An installer writes
    `direct_url.json` for a source of a URL or a folder, and none for a release of an index."""
    return _installed_record() is None


@cache
def installed_revision() -> str:
    """`revision_of_record` of the installed tool's record."""
    return revision_of_record(_installed_record())


def revision_of_record(direct_url: str | None) -> str:
    """The git revision that a distribution's `direct_url.json` records: the commit, which names one
    version of every file, else the tag or the branch that the install asked for, or empty for an
    install from a folder or without a record."""
    if direct_url is None:
        return ""
    vcs = _DirectUrl.model_validate_json(direct_url).vcs_info
    return "" if vcs is None else vcs.commit_id or vcs.requested_revision


@cache
def _installed_record() -> str | None:
    """The `direct_url.json` of the installed tool, the record of where it came from."""
    from importlib.metadata import distribution  # noqa: PLC0415 -- the guard imports this module on every tool call

    return distribution(TOOL_NAME).read_text("direct_url.json")


def is_editable_record(direct_url: str | None) -> bool:
    """Whether a distribution's `direct_url.json` marks an editable install, as `uv sync` and
    `uv run` make of a clone. A release installed from a git tag or a wheel is not one."""
    if direct_url is None:
        return False
    directory = _DirectUrl.model_validate_json(direct_url).dir_info
    return directory is not None and directory.editable


@contextmanager
def open_database(busy_timeout: float = BUSY_TIMEOUT_SECONDS) -> Generator[sqlite3.Connection]:
    """`open_unmigrated_database`, which also migrates the database before the block."""
    with open_unmigrated_database(busy_timeout) as connection:
        migrate(connection)
        yield connection


@contextmanager
def open_unmigrated_database(busy_timeout: float = BUSY_TIMEOUT_SECONDS) -> Generator[sqlite3.Connection]:
    """Open the database in WAL mode with foreign keys on, at the schema version it has, and close it
    on exit. A write waits at most `busy_timeout` seconds for another writer. On an old SQLite, a NULL
    passes the CHECK of each JSON column, as `_replace_old_json_valid` says."""
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, autocommit=True, timeout=busy_timeout)
    try:
        _replace_old_json_valid(connection)
        _enter_wal_mode(connection, busy_timeout)
        connection.execute("PRAGMA foreign_keys = ON")
        yield connection
    finally:
        connection.close()


def take_lock(handle: IO[str] | IO[bytes], wait_seconds: float | None) -> None:
    """Take an exclusive lock on the open file `handle`, with a new try every `LOCK_RETRY_PAUSE_SECONDS`
    until `wait_seconds` seconds have passed. A `wait_seconds` of 0 tries once, and None waits without a
    limit. A lock not taken in time raises the error of a SQLite lock held past the busy timeout. The
    close of `handle` frees the lock."""
    deadline = None if wait_seconds is None else time.monotonic() + wait_seconds
    while not _tried_lock(handle, blocking=wait_seconds is None):
        if deadline is not None and time.monotonic() >= deadline:
            raise _busy_error(Path(handle.name))
        time.sleep(LOCK_RETRY_PAUSE_SECONDS)


def _tried_lock(handle: IO[str] | IO[bytes], *, blocking: bool) -> bool:
    """Try once to take an exclusive lock on `handle`, and say whether this process holds it now. With
    `blocking`, POSIX waits until the lock is free. Windows has no such wait, so there the caller
    tries again. Each platform imports only its own lock module."""
    if sys.platform == "win32":
        return _tried_windows_lock(handle.fileno())
    import fcntl

    try:
        fcntl.flock(handle, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _tried_windows_lock(descriptor: int) -> bool:
    """Try once to lock the byte at `_WINDOWS_LOCK_OFFSET` of the file of `descriptor`, and say
    whether this process holds it now. The position of `descriptor` stays where it was."""
    import msvcrt

    position = os.lseek(descriptor, 0, os.SEEK_CUR)
    os.lseek(descriptor, _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
    try:
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    except OSError as error:
        if error.errno not in _HELD_LOCK_ERRORS:
            raise
        return False
    finally:
        os.lseek(descriptor, position, os.SEEK_SET)
    return True


def _busy_error(lock: Path) -> sqlite3.OperationalError:
    """The error that SQLite raises for a lock held past the busy timeout, for the lock file `lock`."""
    error = sqlite3.OperationalError(f"database is locked: another process holds {lock}")
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    error.sqlite_errorname = "SQLITE_BUSY"
    return error


def _enter_wal_mode(connection: sqlite3.Connection, busy_timeout: float) -> None:
    """Switch the database to WAL mode, and start a new try until `busy_timeout` seconds have passed.
    On a file not yet in WAL mode, SQLite fails the switch at once, without its busy timeout, while
    another connection holds the file's write lock, such as a second process that migrates the same
    new file."""
    deadline = time.monotonic() + busy_timeout
    while True:
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as error:
            if not is_busy(error) or time.monotonic() >= deadline:
                raise
            time.sleep(WAL_SWITCH_RETRY_PAUSE_SECONDS)


@contextmanager
def open_read_only() -> Generator[sqlite3.Connection]:
    """Open the database with `open_file_read_only`, from a release or an editable install alike."""
    with open_file_read_only(chosen_database_path()) as connection:
        yield connection


@contextmanager
def open_file_read_only(path: Path) -> Generator[sqlite3.Connection]:
    """Open a SQLite file as it is, without migrating it, on a connection through which SQLite
    refuses every write to the file. A missing file is refused, not created."""
    if not path.is_file():
        raise YesMergeError(f"no database at {path}")
    connection = sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True, timeout=BUSY_TIMEOUT_SECONDS
    )
    try:
        yield connection
    finally:
        connection.close()
