"""The two commands that read the whole database and never change it: `yesmerge backup` and
`yesmerge sql --readonly`."""

import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from conftest import LATEST_VERSION
from platform_marks import only_on_posix
from runner_error_lines import runner_errors
from sample_rows import PARENT_ROWS, T0

from yesmerge.cli import main
from yesmerge.cli.backup import KEPT_COPIES
from yesmerge.cli.sql import HIDDEN_TABLES_VARIABLE
from yesmerge.store.connection import database_path
from yesmerge.store.read_only import write_copy

#: The bytes of a b-tree page's header that the damaged copy overwrites.
PAGE_HEADER_SIZE = 16

TABLES = tuple(table for table, _ in PARENT_ROWS)


def run(capsys: pytest.CaptureFixture[str], *arguments: str) -> list[str]:
    """Run `yesmerge` with `arguments`, check that it exits 0, and return its output lines."""
    assert main(list(arguments)) == 0
    return capsys.readouterr().out.splitlines()


def refusal(capsys: pytest.CaptureFixture[str], *arguments: str) -> str:
    """Run `yesmerge` with `arguments`, check that it exits 1 and prints nothing, and return its error."""
    assert main(list(arguments)) == 1
    out, err = capsys.readouterr()
    assert out == ""
    return err


def backup(capsys: pytest.CaptureFixture[str]) -> Path:
    """Run `yesmerge backup` and return the copy it wrote."""
    wrote = run(capsys, "backup")[0]
    return Path(wrote.removeprefix("wrote "))


def state(connection: sqlite3.Connection) -> tuple[int, dict[str, int]]:
    """The schema version, and the row count of each table of the sample rows."""
    (version,) = connection.execute("PRAGMA user_version").fetchone()
    counts = {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in TABLES}
    return version, counts


def test_the_copy_holds_the_database_with_the_part_still_in_the_wal_file(
    connection: sqlite3.Connection, temporary_state: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The fixture's connection is still open, so the sample rows sit in the WAL file.
    assert temporary_state.with_name(f"{temporary_state.name}-wal").stat().st_size > 0
    copy = backup(capsys)
    assert copy.parent == temporary_state.parent / "backups"
    with closing(sqlite3.connect(copy)) as copied:
        assert copied.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert state(copied) == state(connection) == (LATEST_VERSION, dict.fromkeys(TABLES, 1))


def test_the_copy_keeps_the_schema_version_the_tool_does_not_know(
    connection: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    connection.execute("PRAGMA user_version = 99")
    with closing(sqlite3.connect(backup(capsys))) as copied:
        assert state(copied)[0] == 99


def test_a_backup_past_the_kept_copies_removes_the_oldest(
    connection: sqlite3.Connection, temporary_state: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = temporary_state.parent / "backups"
    folder.mkdir()
    (folder / "yesmerge-before-the-move.db").write_text("a copy the human made\n")
    kept = [backup(capsys) for _ in range(KEPT_COPIES)]
    [wrote, removed] = run(capsys, "backup")
    newest = Path(wrote.removeprefix("wrote "))
    assert removed == f"removed {kept[0]}"
    assert sorted(folder.iterdir()) == sorted([folder / "yesmerge-before-the-move.db", *kept[1:], newest])


@pytest.mark.usefixtures("connection")
def test_a_backup_moves_each_launchd_log_of_more_lines_into_its_dot_one_file(
    temporary_state: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("yesmerge.cli.backup.LAUNCHD_LOG_MAX_LINES", 2)
    logs = temporary_state.parent / "logs"
    logs.mkdir(exist_ok=True)
    (logs / "runner.out.log").write_text("one\ntwo\nthree\nhalf")
    (logs / "runner.err.log").write_text("one\ntwo\n")
    (logs / "runner-errors-2026-10.jsonl").write_text("one\ntwo\nthree\n")
    moved = logs / "runner.out.log.1"
    assert run(capsys, "backup")[1:] == [f"moved {logs / 'runner.out.log'} to {moved}"]
    assert (logs / "runner.out.log").read_text() == ""
    assert moved.read_text() == "one\ntwo\nthree\nhalf"
    assert (logs / "runner.err.log").read_text() == "one\ntwo\n"
    assert (logs / "runner-errors-2026-10.jsonl").read_text() == "one\ntwo\nthree\n"


def test_a_copy_that_stops_part_way_leaves_no_file(
    connection: sqlite3.Connection, temporary_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_part_way(target: Path) -> None:
        target.write_bytes(b"the first pages")
        raise OSError("No space left on device")

    monkeypatch.setattr("yesmerge.cli.backup.write_copy", fail_part_way)
    with pytest.raises(OSError, match="No space left on device"):
        main(["backup"])
    assert list((temporary_state.parent / "backups").iterdir()) == []
    assert runner_errors() == [(None, "the backup failed: No space left on device", "ERROR")]


def test_a_copy_to_a_named_file_works_while_no_process_has_the_database_open(
    connection: sqlite3.Connection, temporary_state: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    expected = state(connection)
    kept = [backup(capsys) for _ in range(KEPT_COPIES)]
    connection.close()
    # The last close removes the WAL file, without which `sqlite3 -readonly` of macOS opens no database.
    assert not temporary_state.with_name(f"{temporary_state.name}-wal").exists()
    copy = temporary_state.parent / "new folder" / "copy.db"
    assert run(capsys, "backup", "--to", str(copy)) == [f"wrote {copy}"]
    with closing(sqlite3.connect(copy)) as copied:
        assert state(copied) == expected
    assert sorted((temporary_state.parent / "backups").iterdir()) == kept


@pytest.mark.usefixtures("connection")
def test_a_copy_to_a_file_that_exists_is_refused_and_the_file_stays(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    existing = tmp_path / "copy.db"
    existing.touch()
    error = refusal(capsys, "backup", "--to", str(existing))
    assert error.startswith(f"yesmerge: the copy to {existing} failed: ")
    assert existing.read_bytes() == b""


def write_a_damaged_copy(target: Path) -> None:
    """Write a whole copy, then overwrite the header of its last page, so that SQLite still opens
    the copy and `quick_check` reports the damage."""
    write_copy(target)
    with closing(sqlite3.connect(target)) as connection:
        (page_size,) = connection.execute("PRAGMA page_size").fetchone()
    with target.open("r+b") as copy:
        copy.seek(target.stat().st_size - page_size)
        copy.write(b"\xff" * PAGE_HEADER_SIZE)


def write_a_file_that_is_no_database(target: Path) -> None:
    target.write_bytes(b"not a database" * 512)


@pytest.mark.parametrize(
    ("write", "result"),
    [
        (write_a_damaged_copy, r"\*\*\* in database main \*\*\*"),
        (write_a_file_that_is_no_database, "file is not a database"),
    ],
    ids=["damaged", "not-a-database"],
)
@pytest.mark.usefixtures("connection")
def test_a_copy_that_fails_its_check_replaces_no_older_copy(  # noqa: PLR0913
    temporary_state: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    write: Callable[[Path], None],
    result: str,
) -> None:
    folder = temporary_state.parent / "backups"
    kept = [backup(capsys) for _ in range(KEPT_COPIES)]
    monkeypatch.setattr("yesmerge.cli.backup.write_copy", write)
    error = rf"the copy {re.escape(str(folder / 'yesmerge-'))}\S+\.db\.partial failed its check: {result}"
    assert re.match(f"yesmerge: {error}", refusal(capsys, "backup"))
    assert sorted(folder.iterdir()) == kept
    [(project, message, level)] = runner_errors()
    assert (project, level) == (None, "ERROR")
    assert re.match(f"the backup failed: {error}", message)


@only_on_posix
def test_a_copy_to_a_name_that_sqlite_reads_as_memory_is_a_file(
    connection: sqlite3.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = database_path().parent
    monkeypatch.chdir(folder)
    assert run(capsys, "backup", "--to", ":memory:") == ["wrote :memory:"]
    with closing(sqlite3.connect(folder / ":memory:")) as copied:
        assert state(copied) == state(connection)


@pytest.mark.usefixtures("connection")
def test_a_copy_takes_its_name_only_once_it_is_whole(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = tmp_path / "copy.db"

    def write_while_the_name_is_free(target: Path) -> None:
        write_copy(target)
        assert not copy.exists()

    monkeypatch.setattr("yesmerge.cli.backup.write_copy", write_while_the_name_is_free)
    assert run(capsys, "backup", "--to", str(copy)) == [f"wrote {copy}"]
    assert copy.exists()


@pytest.mark.usefixtures("connection")
def test_a_copy_below_a_file_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "no-folder").touch()
    copy = tmp_path / "no-folder" / "copy.db"
    assert refusal(capsys, "backup", "--to", str(copy)).startswith(f"yesmerge: the copy to {copy} failed: ")
    assert runner_errors() == []


@pytest.mark.usefixtures("connection")
def test_a_copy_to_a_named_file_that_fails_its_check_leaves_no_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("yesmerge.cli.backup.write_copy", write_a_file_that_is_no_database)
    copy = tmp_path / "folder" / "copy.db"
    error = refusal(capsys, "backup", "--to", str(copy))
    assert error.startswith(f"yesmerge: the copy to {copy} failed: ")
    assert error.endswith("failed its check: file is not a database\n")
    assert list(copy.parent.iterdir()) == []
    assert runner_errors() == []


def test_a_select_prints_the_columns_then_the_rows(
    connection: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = run(capsys, "sql", "--readonly", "SELECT id, branch, pr_number, started_at FROM work_items")
    assert lines == ["id\tbranch\tpr_number\tstarted_at", f"1\tparent\tNULL\t{T0}"]


def test_a_value_prints_on_one_line(capsys: pytest.CaptureFixture[str], connection: sqlite3.Connection) -> None:
    query = "SELECT 'one' || char(9) || 'two' || char(10) || 'three\\four' AS text"
    assert run(capsys, "sql", "--readonly", query) == ["text", "one\\ttwo\\nthree\\\\four"]


@pytest.mark.parametrize(
    ("query", "error"),
    [
        ("INSERT INTO projects (repo, primary_checkout) VALUES ('acme/other', '/src/other')", "attempt to write"),
        ("UPDATE work_items SET branch = 'renamed'", "attempt to write"),
        ("DELETE FROM review_runs", "attempt to write"),
        ("DROP TABLE review_runs", "attempt to write"),
        ("PRAGMA user_version = 99", "attempt to write"),
        ("SELECT 1; DELETE FROM review_runs", "You can only execute one statement at a time"),
        ("SELECT * FROM no_such_table", "no such table: no_such_table"),
    ],
    ids=["insert", "update", "delete", "drop", "pragma", "two-statements", "invalid"],
)
def test_a_refused_statement_prints_the_error_and_the_database_stays_as_it_was(  # noqa: PLR0913
    connection: sqlite3.Connection, capsys: pytest.CaptureFixture[str], query: str, error: str
) -> None:
    before = state(connection)
    assert refusal(capsys, "sql", "--readonly", query).startswith(f"yesmerge: the query failed: {error}")
    assert state(connection) == before


@pytest.mark.parametrize("statement", ["VACUUM INTO '{file}'", "ATTACH '{file}' AS other"], ids=["vacuum", "attach"])
@pytest.mark.usefixtures("connection")
def test_sql_refuses_a_statement_that_opens_another_file_and_creates_no_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], statement: str
) -> None:
    other = tmp_path / "other.db"
    error = refusal(capsys, "sql", "--readonly", statement.format(file=other))
    assert error.startswith("yesmerge: the query failed: too many attached databases - max 0")
    assert not other.exists()


@pytest.mark.parametrize(
    ("query", "error"),
    [
        ("SELECT count(*) FROM review_runs", "not authorized"),
        ("SELECT id FROM REVIEW_RUNS", "access to review_runs.id is prohibited"),
        ("SELECT id FROM work_items WHERE EXISTS (SELECT 1 FROM review_runs)", "not authorized"),
    ],
    ids=["count", "other-case", "subquery"],
)
@pytest.mark.usefixtures("connection")
def test_sql_refuses_a_read_of_a_hidden_table_and_reads_every_other_table(  # noqa: PLR0913 -- two fixtures and the two values of a case, which a model of the case would only rename
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], query: str, error: str
) -> None:
    monkeypatch.setenv(HIDDEN_TABLES_VARIABLE, "challenges,review_runs")
    assert refusal(capsys, "sql", "--readonly", query) == f"yesmerge: the query failed: {error}\n"
    assert run(capsys, "sql", "--readonly", "SELECT branch FROM work_items") == ["branch", "parent"]


def test_sql_without_readonly_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["sql", "SELECT 1"])
    assert "the following arguments are required: --readonly" in capsys.readouterr().err


@pytest.mark.parametrize("arguments", [["backup"], ["sql", "--readonly", "SELECT 1"]], ids=["backup", "sql"])
def test_a_missing_database_is_refused_and_not_created(
    temporary_state: Path, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    assert refusal(capsys, *arguments) == f"yesmerge: no database at {temporary_state}\n"
    assert not temporary_state.exists()
