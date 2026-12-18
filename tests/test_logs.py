"""The log files: one JSON object per line, one file per month in UTC."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import BaseModel

from yesmerge.models import YesMergeError
from yesmerge.store.logs import (
    LoggedLine,
    append_log_line,
    home_shortened,
    log_folder,
    log_line_text,
    logged_between,
)


class Event(BaseModel):
    name: str


def test_each_month_in_utc_has_its_own_file_and_each_line_its_level(temporary_state: Path) -> None:
    append_log_line("sample", datetime(2026, 9, 30, 23, 59, tzinfo=UTC), "INFO", Event(name="first"))
    # 01:30 in Jerusalem on October 1 is still September 30 in UTC.
    jerusalem = datetime(2026, 10, 1, 1, 30, tzinfo=ZoneInfo("Asia/Jerusalem"))
    append_log_line("sample", jerusalem, "WARNING", Event(name="second"))
    append_log_line("sample", datetime(2026, 10, 1, tzinfo=UTC), "ERROR", Event(name="third"))
    logs = temporary_state.parent / "logs"
    assert {path.name: path.read_text().splitlines() for path in logs.iterdir()} == {
        "sample-2026-09.jsonl": [
            '{"at": "2026-09-30T23:59:00.000000+00:00", "level": "INFO", "name": "first"}',
            '{"at": "2026-09-30T22:30:00.000000+00:00", "level": "WARNING", "name": "second"}',
        ],
        "sample-2026-10.jsonl": ['{"at": "2026-10-01T00:00:00.000000+00:00", "level": "ERROR", "name": "third"}'],
    }


class Launch(BaseModel):
    error: str
    folders: list[str]
    settings: dict[str, str]
    exit_status: int


def test_each_text_of_a_line_holds_a_tilde_in_place_of_the_home_folder(
    temporary_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: Path("/Users/al"))
    launch = Launch(
        error="claude --settings /Users/al/.local/share/settings.json exited 1",
        folders=["/Users/al/dev/app", "/Users/alex/dev/app"],
        settings={"path": "/Users/al"},
        exit_status=1,
    )
    append_log_line("sample", _AT, "ERROR", launch)
    assert (log_folder() / "sample-2026-10.jsonl").read_text() == (
        '{"at": "2026-10-05T00:00:00.000000+00:00", "level": "ERROR", '
        '"error": "claude --settings ~/.local/share/settings.json exited 1", '
        '"folders": ["~/dev/app", "/Users/alex/dev/app"], "settings": {"path": "~"}, "exit_status": 1}\n'
    )


class LoggedEvent(LoggedLine):
    name: str


def test_a_reader_takes_the_lines_between_two_moments_from_each_month_and_ignores_other_fields(
    temporary_state: Path,
) -> None:
    since, until = datetime(2026, 8, 20, tzinfo=UTC), datetime(2026, 10, 5, tzinfo=UTC)
    for at, name in (
        (since - timedelta(minutes=1), "too old"),
        (since, "first"),
        (until, "second"),
        (until + timedelta(minutes=1), "too new"),
    ):
        append_log_line("sample", at, "INFO", Event(name=name))
    append_log_line("other", until, "INFO", Event(name="another log"))
    assert [line.name for line in logged_between("sample", LoggedEvent, since, until)] == ["first", "second"]
    assert logged_between("absent", LoggedEvent, since, until) == []


_AT = datetime(2026, 10, 5, tzinfo=UTC)
_GOOD_LINE = log_line_text(_AT, "INFO", Event(name="whole"))


def _write_october(content: str) -> None:
    """Write `content` as the October file of the log `sample`."""
    log_folder().mkdir(parents=True)
    (log_folder() / "sample-2026-10.jsonl").write_text(content)


@pytest.mark.parametrize(
    ("content", "names"),
    [
        (f'{_GOOD_LINE}\n{{"at": "2026-10-05T00:', ["whole"]),
        (f"{_GOOD_LINE}\n{_GOOD_LINE}", ["whole", "whole"]),
        ('{"at": "2026-10', []),
    ],
    ids=["torn last line", "last line without newline that parses", "torn only line"],
)
def test_a_reader_skips_a_last_line_without_its_newline_only_when_the_line_fails_to_parse(
    temporary_state: Path, content: str, names: list[str]
) -> None:
    _write_october(content)
    assert [line.name for line in logged_between("sample", LoggedEvent, _AT, _AT)] == names


def test_an_append_after_a_torn_last_line_cuts_the_torn_line(temporary_state: Path) -> None:
    _write_october(f'{_GOOD_LINE}\n{{"at": "2026-10-05T00:')
    append_log_line("sample", _AT, "INFO", Event(name="after"))
    assert [line.name for line in logged_between("sample", LoggedEvent, _AT, _AT)] == ["whole", "after"]


@pytest.mark.parametrize(
    "content",
    [
        f'{{"at": "2026-10\n{_GOOD_LINE}\n',
        f'{_GOOD_LINE}\n{{"at": "2026-10\n',
        f'{_GOOD_LINE}\n{{"at": "2026-10-05T00:00:00.000000+00:00", "level": "INFO"}}',
    ],
    ids=["bad first line", "bad last line with its newline", "last line without newline that lacks a field"],
)
def test_a_reader_raises_on_a_bad_line_that_ends_in_a_newline(temporary_state: Path, content: str) -> None:
    _write_october(content)
    with pytest.raises(YesMergeError, match=r"the log sample holds lines that do not parse: line \d of sample-2026-10"):
        logged_between("sample", LoggedEvent, _AT, _AT)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Run claude in /Users/al/dev/app once", "Run claude in ~/dev/app once"),
        ("cd /USERS/AL", "cd ~"),
        ("a file of /Users/al.", "a file of ~."),
        ("/Users/alex/dev, /Users/al-old and /Users/al.old", "/Users/alex/dev, /Users/al-old and /Users/al.old"),
    ],
    ids=["a-path-below-home", "home-in-capitals", "home-before-a-full-stop", "another-folder-that-starts-alike"],
)
def test_the_home_folder_becomes_a_tilde_where_its_name_ends(
    monkeypatch: pytest.MonkeyPatch, text: str, expected: str
) -> None:
    monkeypatch.setattr(Path, "home", lambda: Path("/Users/al"))

    assert home_shortened(text) == expected
