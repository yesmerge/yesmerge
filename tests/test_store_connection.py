"""`is_busy`, `open_database` and `open_read_only` of the store's connection module, on the errors
and the locks of SQLite itself, and on a wrong path of the database variable."""

import sqlite3
import threading
from pathlib import Path

import pytest

from yesmerge.models import YesMergeError
from yesmerge.store import connection as connection_module
from yesmerge.store.connection import (
    is_busy,
    null_safe_json_valid,
    open_database,
    open_read_only,
)

#: Seconds after which the other connection gives its lock back, well inside the busy timeout.
_LOCK_RELEASE_SECONDS = 0.2
#: The SQLite of Debian 12, whose json_valid(NULL) gives 0.
_DEBIAN_12_SQLITE = (3, 40, 1)


@pytest.mark.parametrize(
    ("value", "valid"),
    [(None, None), ('{"a": [1]}', 1), ("null", 1), (7, 1), ("{", 0), ("", 0), (b"{}", 0)],
    ids=["null", "object", "json null", "number", "broken text", "empty text", "blob"],
)
def test_the_null_safe_json_valid_gives_null_only_for_a_null(
    value: str | bytes | float | None, valid: int | None
) -> None:
    assert null_safe_json_valid(value) == valid


@pytest.mark.parametrize(
    ("version", "replaced"),
    [(_DEBIAN_12_SQLITE, True), ((3, 41, 2), True), ((3, 42, 0), False)],
    ids=["debian 12", "newest whose json_valid(NULL) gives 0", "oldest whose json_valid(NULL) gives NULL"],
)
@pytest.mark.usefixtures("temporary_state")
def test_the_open_replaces_json_valid_only_on_a_sqlite_older_than_3_42(
    monkeypatch: pytest.MonkeyPatch, version: tuple[int, int, int], replaced: bool
) -> None:
    monkeypatch.setattr(sqlite3, "sqlite_version_info", version)
    with open_database() as connection:
        own_function = connection.execute(
            "SELECT 1 FROM pragma_function_list WHERE name = 'json_valid' AND narg = 1 AND builtin = 0"
        ).fetchone()
    assert (own_function is not None) == replaced


@pytest.mark.usefixtures("temporary_state")
def test_on_an_old_sqlite_a_json_column_takes_a_null_and_refuses_broken_json(monkeypatch: pytest.MonkeyPatch) -> None:
    checked: list[str | bytes | float | None] = []

    def recorded(value: str | bytes | float | None) -> int | None:
        checked.append(value)
        return null_safe_json_valid(value)

    monkeypatch.setattr(sqlite3, "sqlite_version_info", _DEBIAN_12_SQLITE)
    monkeypatch.setattr(connection_module, "null_safe_json_valid", recorded)
    with open_database() as connection:
        checked.clear()
        connection.execute("CREATE TABLE json_rows (value TEXT CHECK (json_valid(value)))")
        connection.execute("INSERT INTO json_rows VALUES (NULL)")
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            connection.execute("INSERT INTO json_rows VALUES ('{')")
    assert checked == [None, "{"]


def _write_error(path: Path, *, locked: bool) -> sqlite3.OperationalError:
    """The error of a write that another writer's lock blocks, or of a write into a read-only file."""
    sqlite3.connect(path, autocommit=True).execute("CREATE TABLE IF NOT EXISTS t (x)")
    holder = sqlite3.connect(path, autocommit=True)
    if locked:
        holder.execute("BEGIN IMMEDIATE")
    writer = sqlite3.connect(path if locked else f"file:{path}?mode=ro", uri=not locked, timeout=0.01)
    try:
        writer.execute("INSERT INTO t VALUES (1)")
    except sqlite3.OperationalError as error:
        return error
    finally:
        holder.close()
        writer.close()
    raise AssertionError("the write succeeded")


@pytest.mark.parametrize(("locked", "busy"), [(True, True), (False, False)], ids=["locked", "read-only"])
def test_only_a_wait_on_another_writer_s_lock_is_busy(tmp_path: Path, locked: bool, busy: bool) -> None:
    assert is_busy(_write_error(tmp_path / "test.db", locked=locked)) is busy


def _hold_write_lock(path: Path) -> sqlite3.Connection:
    """Another connection that holds the write lock of a new database file, the lock under which SQLite
    fails a switch to WAL mode at once instead of waiting out the busy timeout."""
    path.parent.mkdir(parents=True, exist_ok=True)
    holder = sqlite3.connect(path, autocommit=True, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    return holder


def test_the_first_open_waits_for_another_connection_s_lock(temporary_state: Path) -> None:
    holder = _hold_write_lock(temporary_state)
    release = threading.Timer(_LOCK_RELEASE_SECONDS, lambda: holder.execute("ROLLBACK"))
    release.start()
    try:
        with open_database() as connection:
            assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    finally:
        release.join()
        holder.close()


def test_the_first_open_fails_on_a_lock_held_past_the_busy_timeout(temporary_state: Path) -> None:
    holder = _hold_write_lock(temporary_state)
    try:
        with pytest.raises(sqlite3.OperationalError) as raised, open_database(busy_timeout=0.1):
            pass
        assert is_busy(raised.value)
    finally:
        holder.close()


@pytest.mark.parametrize("wrong_path", ["databases/typo.db", "databases"], ids=["missing", "folder"])
def test_a_read_only_open_of_a_wrong_path_creates_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong_path: str
) -> None:
    folder = tmp_path / "databases"
    folder.mkdir()
    monkeypatch.setenv("YESMERGE_DB", str(tmp_path / wrong_path))
    with pytest.raises(YesMergeError, match="no database at"), open_read_only():
        pass
    assert list(folder.iterdir()) == []
