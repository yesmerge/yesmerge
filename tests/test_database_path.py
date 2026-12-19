import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from yesmerge.cli import main
from yesmerge.models import YesMergeError
from yesmerge.store.connection import (
    creation_time,
    database_path,
    installed_from_index,
    installed_repository,
    is_editable_record,
    live_database_chosen,
    open_read_only,
    revision_of_record,
)

#: A schema version below every migration, so a migration of the file would change it.
_UNMIGRATED_VERSION = 0


@pytest.fixture
def default_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A file in the place of the real database, with one row, and `YESMERGE_DB` unset."""
    path = tmp_path / "default" / "yesmerge.db"
    path.parent.mkdir()
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE marker (text TEXT)")
        connection.execute("INSERT INTO marker VALUES ('kept')")
    connection.close()
    monkeypatch.setattr("yesmerge.store.connection.DEFAULT_DATABASE_PATH", path)
    monkeypatch.delenv("YESMERGE_DB")
    return path


@pytest.mark.parametrize("spelling", ["unset", "same text", "through a symbolic link"])
def test_an_editable_install_may_not_use_the_default_database_path(  # noqa: PLR0913
    default_database: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    # The test run itself is the editable install `uv sync` makes of this clone.
    if spelling == "same text":
        monkeypatch.setenv("YESMERGE_DB", str(default_database))
    elif spelling == "through a symbolic link":
        link = tmp_path / "link"
        link.symlink_to(default_database.parent)
        monkeypatch.setenv("YESMERGE_DB", str(link / default_database.name))
    with pytest.raises(YesMergeError, match="set YESMERGE_DB"):
        database_path()


@pytest.mark.parametrize("spelling", ["unset", "through a symbolic link", "another file"])
def test_only_the_default_database_path_is_the_live_database(
    default_database: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    if spelling == "through a symbolic link":
        link = default_database.parent.parent / "link"
        link.symlink_to(default_database.parent)
        monkeypatch.setenv("YESMERGE_DB", str(link / default_database.name))
    elif spelling == "another file":
        monkeypatch.setenv("YESMERGE_DB", str(default_database.parent / "copy.db"))
    assert live_database_chosen() is (spelling != "another file")


def test_the_creation_time_of_a_file_is_the_moment_the_file_system_made_it(tmp_path: Path) -> None:
    made = tmp_path / "copy.db"
    made.touch()
    # A later write, such as a read of GitHub that the dashboard keeps, moves the time of the last change
    # and leaves the time of the creation.
    later = datetime.now(UTC) + timedelta(days=1)
    os.utime(made, (later.timestamp(), later.timestamp()))
    created = creation_time(made)
    if created is not None:  # Linux keeps no creation time.
        assert created < later
    assert creation_time(tmp_path / "missing.db") is None


def test_an_editable_install_reads_the_default_database_without_migrating_it(
    default_database: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with open_read_only() as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (_UNMIGRATED_VERSION,)
    assert main(["sql", "--readonly", "SELECT text FROM marker"]) == 0
    assert capsys.readouterr().out == "text\nkept\n"


@pytest.mark.parametrize(
    ("record", "editable"),
    [
        ('{"url": "file:///src/yesmerge", "dir_info": {"editable": true}}', True),
        ('{"url": "https://github.com/msoikis/devcycle", "vcs_info": {"vcs": "git", "commit_id": "abc"}}', False),
        ('{"url": "file:///src/yesmerge", "dir_info": {}}', False),
        (None, False),
    ],
)
def test_only_an_editable_record_counts_as_editable(record: str | None, editable: bool) -> None:
    assert is_editable_record(record) is editable


@pytest.mark.parametrize(
    ("record", "revision"),
    [
        (
            '{"url": "https://github.com/msoikis/devcycle", '
            '"vcs_info": {"vcs": "git", "commit_id": "abc", "requested_revision": "main"}}',
            "abc",
        ),
        (
            '{"url": "https://github.com/msoikis/devcycle", "vcs_info": {"vcs": "git", "requested_revision": "v1"}}',
            "v1",
        ),
        ('{"url": "file:///src/yesmerge", "dir_info": {"editable": true}}', ""),
        (None, ""),
    ],
)
def test_the_revision_of_a_record_is_the_commit_else_the_requested_revision(record: str | None, revision: str) -> None:
    assert revision_of_record(record) == revision


@pytest.mark.parametrize(
    ("record", "from_index"),
    [(None, True), ('{"url": "https://github.com/acme/merger", "vcs_info": {"commit_id": "abc"}}', False)],
)
def test_only_an_install_without_a_record_came_from_an_index(
    record: str | None, from_index: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("yesmerge.store.connection._installed_record", lambda: record)
    assert installed_from_index.__wrapped__() is from_index


def test_the_installed_repository_is_the_url_the_install_recorded() -> None:
    # The test run itself is the editable install `uv sync` makes of this clone.
    assert installed_repository() == Path(__file__).parent.parent.resolve().as_uri()
