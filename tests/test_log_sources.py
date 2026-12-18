"""The readers of the health monitor's sources: a `jsonl` glob
with a `where` condition, a `text` file with a traceback, a `loki` server on 127.0.0.1 that answers
two pages, and a `command` that prints two lines or exits 1."""

import json
import os
import shlex
import threading
import urllib.parse
from collections.abc import Generator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from programs import python_command, write_program

from yesmerge.models.health import HealthSource
from yesmerge.origins import log_sources
from yesmerge.origins.log_sources import CURSOR_SEPARATOR, SourceReadError, read

NOW = datetime(2026, 10, 16, 12, 0, tzinfo=UTC)
#: The Python source of a `command` source that writes its arguments into `since.txt`.
WRITE_SINCE = "import sys\nwith open('since.txt', 'w', encoding='utf-8') as file:\n    file.write(' '.join(sys.argv[1:]) + '\\n')\n"
TRACEBACK = "Traceback (most recent call last):\n  File \"app.py\", line 3, in <module>\nKeyError: 'user'\n"


def jsonl_source(**keys: object) -> HealthSource:
    return HealthSource.model_validate(
        {"name": "app", "kind": "jsonl", "glob": "logs/app-*.jsonl", "time": "json:at", "level": "json:level"}
        | {"message": "json:error", "service": "json:service"}
        | keys
    )


def write_lines(path: Path, *lines: dict[str, object] | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        for line in lines:
            file.write(f"{line if isinstance(line, str) else json.dumps(line)}\n")


def test_a_first_jsonl_read_stores_each_file_s_end_and_reads_nothing_older(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "app-2026-10.jsonl"
    write_lines(path, {"at": "2026-10-16T11:00:00+00:00", "level": "error"})
    reading = read(jsonl_source(), None, NOW, tmp_path)
    assert (reading.records, json.loads(reading.cursor)) == ((), {str(path): path.stat().st_size})


def test_a_first_jsonl_read_after_a_previous_read_takes_the_lines_after_it(tmp_path: Path) -> None:
    """The 26 lines that `quarantine-flags` wrote before its first read counted nowhere."""
    previous_read = datetime(2026, 10, 16, 11, 0, tzinfo=UTC)
    old, new = tmp_path / "logs" / "app-2026-09.jsonl", tmp_path / "logs" / "app-2026-10.jsonl"
    write_lines(old, {"at": "2026-09-30T23:00:00+00:00", "level": "error", "error": "old history"})
    write_lines(
        new,
        {"at": "2026-10-16T11:00:00+00:00", "level": "error", "error": "at the previous read"},
        {"at": "2026-10-16T11:30:00+00:00", "level": "warning", "error": "removed a flag"},
        {"at": "yesterday", "level": "error", "error": "no time of its own"},
        "a line that is not JSON",
    )
    reading = read(jsonl_source(), None, NOW, tmp_path, previous_read)
    assert [(record.at, record.message) for record in reading.records] == [
        (datetime(2026, 10, 16, 11, 30, tzinfo=UTC), "removed a flag")
    ]
    assert json.loads(reading.cursor) == {str(old): old.stat().st_size, str(new): new.stat().st_size}


def test_a_jsonl_read_takes_the_lines_after_the_stored_offset_that_meet_every_condition(tmp_path: Path) -> None:
    old, new = tmp_path / "logs" / "app-2026-09.jsonl", tmp_path / "logs" / "app-2026-10.jsonl"
    write_lines(old, {"at": "2026-09-30T23:00:00+00:00", "level": "error", "error": "read before"})
    offset = old.stat().st_size
    write_lines(
        old,
        {"at": "2026-10-01T00:00:00+00:00", "level": "error", "error": "boom 1", "service": "api", "kind": "job"},
        {"at": "2026-10-01T00:01:00+00:00", "level": "error", "error": "skipped", "kind": "health"},
    )
    write_lines(new, {"at": "yesterday", "level": "warning", "error": "slow"})
    reading = read(jsonl_source(where=["kind!=health"]), json.dumps({str(old): offset}), NOW, tmp_path)
    assert [(record.at, record.level, record.message, record.service, record.file) for record in reading.records] == [
        (datetime(2026, 10, 1, tzinfo=UTC), "ERROR", "boom 1", "api", "app-2026-09.jsonl"),
        (NOW, "WARNING", "slow", None, "app-2026-10.jsonl"),
    ]
    assert json.loads(reading.cursor) == {str(old): old.stat().st_size, str(new): new.stat().st_size}


@pytest.mark.parametrize("line", ["not json", "[1, 2]", "42", '{"at": "2026-10-02'])
def test_a_jsonl_line_that_is_not_a_json_object_is_an_error_of_the_source(tmp_path: Path, line: str) -> None:
    path = tmp_path / "logs" / "app-2026-10.jsonl"
    write_lines(path, line, "", {"at": "2026-10-16T11:00:00+00:00", "level": "info", "kind": "health"})
    reading = read(jsonl_source(where=["kind!=health"]), json.dumps({str(path): 0}), NOW, tmp_path)
    assert [(record.at, record.level, record.message, record.service, record.text) for record in reading.records] == [
        (NOW, "ERROR", "a line of app is not a JSON object", None, line)
    ]


def test_a_jsonl_line_with_a_byte_that_is_not_utf_8_is_read_past(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "app-2026-10.jsonl"
    path.parent.mkdir()
    path.write_bytes(b'{"at": "2026-10-16T11:00:00", "level": "ERROR", "error": "caf\xe9"}\n')
    reading = read(jsonl_source(), json.dumps({str(path): 0}), NOW, tmp_path)
    assert ([record.message for record in reading.records], reading.cursor) == (
        ["caf\ufffd"],
        json.dumps({str(path): path.stat().st_size}),
    )


@pytest.mark.parametrize("offset", [10_000, 20], ids=["shorter than the offset", "offset inside a line"])
def test_a_jsonl_file_whose_offset_starts_no_line_is_read_from_its_start(tmp_path: Path, offset: int) -> None:
    """A session rewrote the guard's log in place, and the stored offset fell inside a
    line. The read took the tail of that line for a line that is not a JSON object."""
    path = tmp_path / "logs" / "app-2026-10.jsonl"
    write_lines(
        path,
        {"at": "2026-10-16T10:00:00", "level": "ERROR", "error": "counted by the previous read"},
        {"at": "2026-10-16T11:00:00", "level": "ERROR", "error": "after the rewrite"},
    )
    previous_read = datetime(2026, 10, 16, 10, 30, tzinfo=UTC)
    reading = read(jsonl_source(), json.dumps({str(path): offset}), NOW, tmp_path, previous_read)
    assert [(record.message, record.at) for record in reading.records] == [
        ("after the rewrite", datetime(2026, 10, 16, 11, tzinfo=UTC))
    ]


def test_a_text_read_finds_each_traceback_and_each_line_the_pattern_matches(tmp_path: Path) -> None:
    path = tmp_path / "app.err.log"
    path.write_text("an old line\n", encoding="utf-8")
    source = HealthSource(name="stderr", kind="text", path=Path("app.err.log"), error_pattern="^fatal: ")
    first = read(source, None, NOW, tmp_path)
    with path.open("a", encoding="utf-8") as file:
        file.write(f"starting\n{TRACEBACK}fatal: the disk is full\nnot fatal: fine\nhalf a line")
    reading = read(source, first.cursor, NOW, tmp_path)
    assert [(record.message, record.level, record.service, record.at, record.file) for record in reading.records] == [
        ("KeyError: 'user'", "ERROR", "app.err.log", NOW, "app.err.log"),
        ("fatal: the disk is full", "ERROR", "app.err.log", NOW, "app.err.log"),
    ]
    assert reading.records[0].text == TRACEBACK.rstrip("\n")
    assert offset_of(reading.cursor) == path.stat().st_size - len("half a line")


def offset_of(cursor: str) -> int:
    """The offset of a `text` source's cursor, without its fingerprint."""
    return int(cursor.partition(CURSOR_SEPARATOR)[0])


def test_a_text_read_leaves_a_traceback_without_its_exception_line_to_the_next_read(tmp_path: Path) -> None:
    path = tmp_path / "app.err.log"
    path.write_text("", encoding="utf-8")
    source = HealthSource(name="stderr", kind="text", path=Path("app.err.log"))
    head, exception_line = TRACEBACK.rsplit("KeyError", 1)
    path.write_text(f"starting\n{head}", encoding="utf-8")
    first = read(source, "0", NOW, tmp_path)
    # A Python program on Windows writes each line of a text file with `\r\n`.
    assert (first.records, offset_of(first.cursor)) == ((), len(f"starting{os.linesep}"))
    with path.open("a", encoding="utf-8") as file:
        file.write(f"KeyError{exception_line}")
    assert [record.message for record in read(source, first.cursor, NOW, tmp_path).records] == ["KeyError: 'user'"]


def test_a_text_read_of_a_log_of_windows_ends_each_message_before_the_carriage_return(tmp_path: Path) -> None:
    path = tmp_path / "app.err.log"
    path.write_bytes(f"{TRACEBACK}fatal: the disk is full\n".replace("\n", "\r\n").encode())
    source = HealthSource(name="stderr", kind="text", path=Path("app.err.log"), error_pattern="^fatal: ")
    reading = read(source, "0", NOW, tmp_path)
    assert [(record.message, record.text) for record in reading.records] == [
        ("KeyError: 'user'", TRACEBACK.rstrip("\n")),
        ("fatal: the disk is full", "fatal: the disk is full"),
    ]


def test_a_jsonl_line_of_a_log_of_windows_keeps_no_carriage_return_in_its_text(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "app-2026-10.jsonl"
    path.parent.mkdir()
    path.write_bytes(b"not json\r\n")
    reading = read(jsonl_source(), json.dumps({str(path): 0}), NOW, tmp_path)
    assert [record.text for record in reading.records] == ["not json"]


@pytest.mark.parametrize(
    ("rewrite", "fingerprint", "messages"),
    [
        ("fatal: old one\nfatal: new one\n", True, ["fatal: new one"]),
        ("fatal: after a trim\n", True, ["fatal: after a trim"]),
        (
            "fatal: after a trim, and more lines than before\n",
            True,
            ["fatal: after a trim, and more lines than before"],
        ),
        ("fatal: after a trim, and more lines than before\n", False, []),
    ],
    ids=["appended", "truncated", "truncated-and-grown", "truncated-and-grown-without-fingerprint"],
)
def test_a_text_read_starts_again_from_the_start_of_a_file_truncated_in_place(  # noqa: PLR0913
    tmp_path: Path, rewrite: str, fingerprint: bool, messages: list[str]
) -> None:
    path = tmp_path / "app.err.log"
    path.write_text("fatal: old one\n", encoding="utf-8")
    source = HealthSource(name="stderr", kind="text", path=Path("app.err.log"), error_pattern="^fatal: ")
    cursor = read(source, None, NOW, tmp_path).cursor
    with path.open("r+", encoding="utf-8") as file:
        file.truncate(0)
        file.write(rewrite)
    cursor = cursor if fingerprint else str(offset_of(cursor))
    reading = read(source, cursor, NOW, tmp_path)
    assert [record.message for record in reading.records] == messages
    assert offset_of(reading.cursor) == path.stat().st_size


def test_a_text_read_after_the_backup_moved_the_file_reads_each_unread_line_once(tmp_path: Path) -> None:
    path = tmp_path / "app.err.log"
    path.write_text("fatal: read before the move\n", encoding="utf-8")
    source = HealthSource(name="stderr", kind="text", path=Path("app.err.log"), error_pattern="^fatal: ")
    cursor = read(source, None, NOW, tmp_path).cursor
    with path.open("a", encoding="utf-8") as file:
        file.write("fatal: written after the read\nfatal: split by the ")
    path.with_name("app.err.log.1").write_bytes(path.read_bytes())
    path.write_text("move\nfatal: written after the move\n", encoding="utf-8")
    reading = read(source, cursor, NOW, tmp_path)
    assert [record.message for record in reading.records] == [
        "fatal: written after the read",
        "fatal: split by the move",
        "fatal: written after the move",
    ]
    assert read(source, reading.cursor, NOW, tmp_path).records == ()


def test_a_text_read_whose_whole_lines_end_inside_the_moved_file_starts_the_file_again(tmp_path: Path) -> None:
    path = tmp_path / "app.err.log"
    path.write_text("read\n", encoding="utf-8")
    source = HealthSource(name="stderr", kind="text", path=Path("app.err.log"), error_pattern="^fatal: ")
    cursor = read(source, None, NOW, tmp_path).cursor
    path.with_name("app.err.log.1").write_text("read\nfatal: one\nfatal: half", encoding="utf-8")
    path.write_text(" a line", encoding="utf-8")
    reading = read(source, cursor, NOW, tmp_path)
    assert ([record.message for record in reading.records], offset_of(reading.cursor)) == (["fatal: one"], 0)


def test_a_first_text_read_after_a_previous_read_still_starts_at_the_end_of_the_file(tmp_path: Path) -> None:
    (tmp_path / "app.err.log").write_text(TRACEBACK, encoding="utf-8")
    source = HealthSource(name="stderr", kind="text", path=Path("app.err.log"))
    assert read(source, None, NOW, tmp_path, NOW).records == ()


def test_a_text_read_of_a_missing_file_finds_nothing(tmp_path: Path) -> None:
    source = HealthSource(name="stderr", kind="text", path=Path("app.err.log"))
    assert read(source, None, NOW, tmp_path).cursor == "0"
    reading = read(source, "120:0123456789abcdef", NOW, tmp_path)
    assert (reading.records, reading.cursor) == ((), "0")


class FakeLoki:
    """A Loki server on 127.0.0.1 that answers `query_range` from its entries after `start`, at most
    `limit` of them, and records each query."""

    def __init__(self) -> None:
        self.entries: list[tuple[int, str, dict[str, str]]] = []
        self.queries: list[dict[str, str]] = []
        self.url = ""


@pytest.fixture
def fake_loki() -> Generator[FakeLoki]:
    fake = FakeLoki()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            fake.queries.append(query)
            found = [entry for entry in fake.entries if int(query["start"]) <= entry[0] <= int(query["end"])]
            page = found[: int(query["limit"])]
            result = [{"stream": labels, "values": [[str(at), line]]} for at, line, labels in page]
            body = json.dumps({"status": "success", "data": {"resultType": "streams", "result": result}}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_port}"
    yield fake
    server.shutdown()
    server.server_close()


def test_a_loki_read_follows_the_pages_and_stores_the_last_entry_s_time(
    fake_loki: FakeLoki, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(log_sources, "LOKI_PAGE_LIMIT", 2)
    start = int(NOW.timestamp() * 1e9) - 1000
    lines = [json.dumps({"msg": f"boom {number}", "service": "api"}) for number in range(2)]
    fake_loki.entries = [
        (start + 1, lines[0], {"level": "error"}),
        (start + 2, "a line that is not JSON", {"level": "critical"}),
        (start + 3, lines[1], {"level": "error"}),
        (start + 4, json.dumps({"msg": "a health check", "path": "/health"}), {"level": "error"}),
    ]
    source = HealthSource(
        name="production",
        kind="loki",
        url=fake_loki.url,
        selector='{env="production"}',
        time="entry",
        level="label:level",
        message="json:msg",
        where=["path!=/health"],
    )
    reading = read(source, str(start), NOW, tmp_path)
    assert [(record.level, record.message, record.service) for record in reading.records] == [
        ("ERROR", "boom 0", "production"),
        ("CRITICAL", "a line that is not JSON", "production"),
        ("ERROR", "boom 1", "production"),
    ]
    assert reading.records[0].at == datetime.fromtimestamp((start + 1) / 1e9, UTC)
    assert (reading.cursor, [query["start"] for query in fake_loki.queries]) == (
        str(start + 4),
        [str(start + 1), str(start + 2), str(start + 3), str(start + 4)],
    )
    assert fake_loki.queries[0]["direction"] == "forward"


def test_a_loki_page_that_ends_inside_one_nanosecond_reads_that_nanosecond_again(
    fake_loki: FakeLoki, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(log_sources, "LOKI_PAGE_LIMIT", 3)
    start = int(NOW.timestamp() * 1e9) - 1000
    fake_loki.entries = [(start + 1, "a", {}), (start + 2, "b", {"pod": "1"}), (start + 2, "c", {"pod": "2"})]
    fake_loki.entries += [(start + 2, "d", {"pod": "3"})]
    source = HealthSource(
        name="production", kind="loki", url=fake_loki.url, selector="{}", time="entry", level="json:l", message="json:m"
    )
    reading = read(source, str(start), NOW, tmp_path)
    assert ([record.message for record in reading.records], reading.cursor) == (["a", "b", "c", "d"], str(start + 2))


def test_a_loki_server_that_cannot_be_reached_is_a_source_read_error(tmp_path: Path) -> None:
    source = HealthSource(
        name="production",
        kind="loki",
        url="http://127.0.0.1:9",
        selector="{}",
        time="entry",
        level="json:level",
        message="json:msg",
    )
    with pytest.raises(SourceReadError):
        read(source, "1", NOW, tmp_path)


def test_a_command_read_takes_the_lines_it_prints_and_stores_the_last_time(tmp_path: Path) -> None:
    lines = [
        {"at": "2026-10-16T11:00:00+00:00", "level": "error", "message": "boom", "service": "jobs", "text": "boom!"},
        {"at": "2026-10-16T11:05:00+00:00", "level": "CRITICAL", "message": "down", "service": None, "text": "down"},
    ]
    script = write_program(tmp_path, "errors", f"{WRITE_SINCE}print({'\n'.join(map(json.dumps, lines))!r})\n")
    source = HealthSource(name="jobs", kind="command", run=script.as_posix())
    reading = read(source, "2026-10-16T10:00:00+00:00", NOW, tmp_path)
    assert [(record.level, record.message, record.service) for record in reading.records] == [
        ("ERROR", "boom", "jobs"),
        ("CRITICAL", "down", None),
    ]
    assert reading.cursor == "2026-10-16T11:05:00+00:00"
    assert (tmp_path / "since.txt").read_text(encoding="utf-8") == "--since 2026-10-16T10:00:00+00:00\n"


def test_a_command_that_exits_1_is_a_source_read_error(tmp_path: Path) -> None:
    source = HealthSource(name="jobs", kind="command", run=shlex.join(python_command("raise SystemExit('no logs')")))
    with pytest.raises(SourceReadError, match="exited 1: no logs"):
        read(source, None, NOW, tmp_path)


def test_a_first_loki_read_stores_the_time_of_the_read_and_asks_loki_nothing(
    fake_loki: FakeLoki, tmp_path: Path
) -> None:
    source = HealthSource(
        name="production",
        kind="loki",
        url=fake_loki.url,
        selector="{}",
        time="entry",
        level="json:level",
        message="json:msg",
    )
    assert read(source, None, NOW, tmp_path).cursor == str(int(NOW.timestamp() * 1e9))
    assert fake_loki.queries == []


def test_a_first_loki_read_after_a_previous_read_asks_for_the_entries_after_it(
    fake_loki: FakeLoki, tmp_path: Path
) -> None:
    previous_read = datetime(2026, 10, 16, 11, 59, 59, 999_999, tzinfo=UTC)
    nanoseconds = int(NOW.timestamp()) * 1_000_000_000 - 1000
    fake_loki.entries = [(nanoseconds, "before", {}), (nanoseconds + 1, "after", {})]
    source = HealthSource(
        name="production", kind="loki", url=fake_loki.url, selector="{}", time="entry", level="json:l", message="json:m"
    )
    reading = read(source, None, NOW, tmp_path, previous_read)
    assert ([record.message for record in reading.records], reading.cursor) == (["after"], str(nanoseconds + 1))


def test_a_first_command_read_after_a_previous_read_asks_for_the_lines_since_it(tmp_path: Path) -> None:
    script = write_program(tmp_path, "errors", WRITE_SINCE)
    source = HealthSource(name="jobs", kind="command", run=script.as_posix())
    previous_read = datetime(2026, 10, 16, 11, 0, tzinfo=UTC)
    assert read(source, None, NOW, tmp_path, previous_read).cursor == previous_read.isoformat()
    assert (tmp_path / "since.txt").read_text(encoding="utf-8") == f"--since {previous_read.isoformat()}\n"
