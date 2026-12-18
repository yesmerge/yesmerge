"""The readers of the health monitor's sources: one reader per kind behind `read`, which
returns the records since the source's cursor and the new cursor. A reader raises
`SourceReadError` with the cause, and never returns a partial cursor. A source with no
cursor is new. Its first read reads the lines after the time `previous_read`, which the health
monitor keeps per project. So a source that one release adds and writes counts the lines before its first read. A
first read with no previous read starts at the time of the read, and reads nothing older. So does
each first read of a `text` source, whose lines carry no time."""

import hashlib
import json
import os
import re
import shlex
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO, cast

from pydantic import AwareDatetime, ValidationError

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.health import WHERE_CONDITION, HealthSource, Record
from yesmerge.origins import command
from yesmerge.origins.jsonl import read_records_from, starts_line

#: The level of every error whose line carries no level: each error of a `text` source, and each
#: line of a `jsonl` source that is not a JSON object.
TEXT_LEVEL = "ERROR"
#: How long a `command` source may run. The health step of a pass runs within the 5 minutes of
#: `PASS_TAIL` of `yesmerge.domain.runner`, with the other steps after the launches, so keep this
#: timeout at or below half of `PASS_TAIL`.
COMMAND_TIMEOUT_SECONDS = 120
#: How long one page of a `loki` source may take.
LOKI_TIMEOUT_SECONDS = 30
#: The entries of one page of a `loki` source, and the most pages of one read.
LOKI_PAGE_LIMIT = 5000
LOKI_PAGES_PER_READ = 10
_NANOSECONDS = 1_000_000_000
_NANOSECONDS_PER_MICROSECOND = 1000
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
#: The bytes before a `text` source's offset whose hash the cursor keeps, and the hex digits of the
#: hash it keeps. A file truncated in place and grown past the offset again holds other bytes there.
FINGERPRINT_BYTES = 256
FINGERPRINT_DIGITS = 16
#: The character between the offset and the fingerprint of a `text` source's cursor.
CURSOR_SEPARATOR = ":"
#: A traceback of a text log, up to its exception line. Each line of a log of Windows ends with `\r\n`.
_TRACEBACK = r"Traceback \(most recent call last\):\r?\n(?:[ \t].*\n|\r?\n)*(?P<exception>\S.*?)"
#: A traceback at the end of the read text that its program has not finished writing.
_UNFINISHED_TRACEBACK = re.compile(r"^Traceback \(most recent call last\):\r?\n(?:[ \t].*\n|\r?\n)*\Z", re.MULTILINE)
#: The end of a line of a text log: before the `\r` of a line of Windows, or before the `\n`.
_LINE_END = r"(?=\r?$)"


class SourceReadError(YesMergeError):
    """A source that could not be read, with the cause."""


#: A Loki entry: its nanosecond, its line and its stream's labels.
type _LokiEntry = tuple[int, str, dict[str, str]]


class Reading(FrozenModel):
    """The records that a read found, in the order the source holds them, and the source's new cursor."""

    records: tuple[Record, ...]
    cursor: str


def read(  # noqa: PLR0913 -- one model of the two times would change every call of `read` for one optional time
    source: HealthSource, cursor: str | None, now: datetime, checkout: Path, previous_read: datetime | None = None
) -> Reading:
    """The records of the source since `cursor`, and the new cursor. A relative file path and a command
    of the source are taken in the project's primary checkout, `checkout`. A first read, with the
    cursor None, reads the lines after `previous_read`, which the health monitor keeps per project. A
    first read with `previous_read` None reads nothing. A later read of a `jsonl` file that a writer
    wrote again keeps the lines after `previous_read` too."""
    try:
        return _READERS[source.kind](source, cursor, now, checkout, previous_read)
    except (OSError, YesMergeError, ValueError) as error:
        raise SourceReadError(str(error)) from error


def _read_jsonl(  # noqa: PLR0913 -- one model of the two times would change the call of every reader
    source: HealthSource, cursor: str | None, now: datetime, checkout: Path, previous_read: datetime | None
) -> Reading:
    """Each file of the glob, in name order, from its stored offset. A file that the cursor does not
    name is new, and is read from its start. When a file's offset no longer starts a line, a writer
    wrote the file again, such as by a truncation or by a rewrite in place. The reader then reads the
    file from its start, and keeps the records after `previous_read`, so that it counts no line twice.
    A first read reads each file from its start, and keeps the records after `previous_read`. A line
    without its own time takes `previous_read` there, so the first read leaves it out. A first read
    without `previous_read` stores each file's end. A line that is not blank and is not a JSON object
    is an error of the source, whatever the `where` conditions say."""
    assert source.glob is not None, "validation requires a glob of a jsonl source"
    pattern = checkout / Path(source.glob).expanduser()
    root = Path(pattern.anchor)
    paths = sorted(root.glob(str(pattern.relative_to(root))))
    if cursor is None and previous_read is None:
        return Reading(records=(), cursor=_offsets_text({path: path.stat().st_size for path in paths}))
    offsets: Mapping[str, int] = {} if cursor is None else json.loads(cursor)
    untimed_line_time = previous_read if cursor is None and previous_read is not None else now
    records: list[Record] = []
    ends: dict[Path, int] = {}
    for path in paths:
        stored = offsets.get(str(path), 0)
        start = stored if starts_line(path, stored) else 0
        ends[path] = start
        file_records: list[Record] = []
        for line, end in read_records_from(path, start, _decoded):
            ends[path] = end
            fields = _json_object(line)
            if fields is None and line.strip():
                file_records.append(_not_an_object(source, line, untimed_line_time))
            elif fields is not None and _meets_every_condition(fields, source.where):
                file_records.append(_record(source, line, fields, {}, untimed_line_time))
        file_records = [record.model_copy(update={"file": path.name}) for record in file_records]
        if previous_read is not None and (cursor is None or start < stored):
            file_records = [record for record in file_records if record.at > previous_read]
        records += file_records
    return Reading(records=tuple(records), cursor=_offsets_text(ends))


def _not_an_object(source: HealthSource, line: str, at: datetime) -> Record:
    """The error record of a line of a `jsonl` source that is not a JSON object, which a writer bug
    leaves. The record takes the time `at`, which each line without its own time takes. Every such
    line of one source shares one message, so the monitor files one signature for them."""
    return Record(
        source=source.name,
        at=at,
        level=TEXT_LEVEL,
        message=f"a line of {source.name} is not a JSON object",
        service=None,
        text=line.rstrip("\r\n"),
    )


def _decoded(line: bytes) -> str:
    """The line as text, with a replacement character for each byte that is not UTF-8, as the `text`
    reader decodes, so that one such byte never holds the cursor back."""
    return line.decode(errors="replace")


def _offsets_text(offsets: Mapping[Path, int]) -> str:
    return json.dumps({str(path): offset for path, offset in offsets.items()})


def _read_text(  # noqa: PLR0913 -- one model of the two times would change the call of every reader
    source: HealthSource, cursor: str | None, now: datetime, checkout: Path, _previous_read: datetime | None
) -> Reading:
    """The whole lines of the file from the stored offset, as errors at the time of the read: each
    traceback and each line that `error_pattern` matches. A traceback still without its exception
    line at the end of the file stays after the new cursor, so the next read reads it whole. The
    lines carry no time, so a first read stores the file's end."""
    assert source.path is not None, "validation requires a path of a text source"
    path = checkout / source.path
    if cursor is None:
        return Reading(records=(), cursor=_text_cursor(path, path.stat().st_size if path.exists() else 0))
    text, offset = whole_lines_since(path, cursor)
    if (unfinished := _UNFINISHED_TRACEBACK.search(text)) is not None:
        offset -= len(text[unfinished.start() :].encode())
        text = text[: unfinished.start()]
    records = tuple(
        Record(
            source=source.name,
            at=now,
            level=TEXT_LEVEL,
            message=message,
            service=path.name,
            text=full_text,
            file=path.name,
        )
        for message, full_text in text_errors(text, source.error_pattern)
    )
    # An offset inside `<name>.1` puts the cursor at the start of the file.
    return Reading(records=records, cursor=_text_cursor(path, max(0, offset)))


def text_errors(text: str, error_pattern: str | None) -> list[tuple[str, str]]:
    """The errors of the whole lines of a text log, each as its message and its full text: each
    traceback, whose message is its exception line, and each line in which `error_pattern` finds a
    match. The full text of a traceback holds `\n` at the end of each line, also in a log of Windows."""
    line = "" if error_pattern is None else f"|.*?(?:{error_pattern}).*?"
    errors = re.compile(rf"^(?:{_TRACEBACK}{line}){_LINE_END}", re.MULTILINE)
    return [(found["exception"] or found[0], found[0].replace("\r\n", "\n")) for found in errors.finditer(text)]


def whole_lines_since(path: Path, cursor: str) -> tuple[str, int]:
    """The whole lines of the file after the offset of `cursor`, and the offset in the file after
    them. A file shorter than the offset, or whose bytes before the offset no longer match the
    cursor's fingerprint, was truncated or replaced, and is read from its start. When `<name>.1`
    holds the bytes that the cursor read, as the trim of `yesmerge backup` leaves it, the bytes of
    `<name>.1` after the offset come first, and the returned offset is negative when the whole lines
    end inside `<name>.1`. A cursor without a fingerprint checks only the length. A missing file
    holds no lines."""
    if not path.exists():
        return "", 0
    offset_text, _, fingerprint = cursor.partition(CURSOR_SEPARATOR)
    offset = int(offset_text)
    if (content := _bytes_after(path, offset, fingerprint)) is not None:
        text, whole = _whole_lines(content)
        return text, offset + whole
    moved = _bytes_after(path.with_name(f"{path.name}.1"), offset, fingerprint) or b""
    text, whole = _whole_lines(moved + path.read_bytes())
    return text, whole - len(moved)


def _bytes_after(path: Path, offset: int, fingerprint: str) -> bytes | None:
    """The bytes of the file after `offset`. None when the file is missing, is shorter than `offset`,
    or holds bytes before `offset` that do not match `fingerprint`."""
    if not path.exists():
        return None
    with path.open("rb") as file:
        if file.seek(0, os.SEEK_END) < offset or fingerprint not in ("", _fingerprint(file, offset)):
            return None
        file.seek(offset)
        return file.read()


def _whole_lines(content: bytes) -> tuple[str, int]:
    """The whole lines of `content` as text, and their length in bytes."""
    whole = content.rfind(b"\n") + 1
    return content[:whole].decode(errors="replace"), whole


def _text_cursor(path: Path, offset: int) -> str:
    """The cursor of a `text` source: the offset, and the fingerprint of the bytes before the offset.
    The cursor of a missing file holds the offset 0 alone."""
    if not path.exists():
        return "0"
    with path.open("rb") as file:
        return f"{offset}{CURSOR_SEPARATOR}{_fingerprint(file, offset)}"


def _fingerprint(file: BinaryIO, offset: int) -> str:
    """The hash of the `FINGERPRINT_BYTES` bytes before `offset`, or of all the bytes before a smaller
    `offset`."""
    start = max(0, offset - FINGERPRINT_BYTES)
    file.seek(start)
    return hashlib.sha256(file.read(offset - start)).hexdigest()[:FINGERPRINT_DIGITS]


def _read_loki(  # noqa: PLR0913 -- one model of the two times would change the call of every reader
    source: HealthSource, cursor: str | None, now: datetime, _checkout: Path, previous_read: datetime | None
) -> Reading:
    """The entries of the selector after the cursor's nanosecond, oldest first, at most ten pages. The
    new cursor is the time of the last entry read, so a read that stops at ten pages goes on at the
    next read. A first read reads the entries after `previous_read`. A first read without
    `previous_read` stores the time of the read, and asks Loki nothing."""
    end = int(now.timestamp() * _NANOSECONDS)
    if cursor is not None:
        last = int(cursor)
    elif previous_read is not None:
        # Whole microseconds, because a float of the nanoseconds since 1970 is off by up to 256 ns.
        last = (previous_read - _EPOCH) // timedelta(microseconds=1) * _NANOSECONDS_PER_MICROSECOND
    else:
        return Reading(records=(), cursor=str(end))
    records: list[Record] = []
    for _page in range(LOKI_PAGES_PER_READ):
        entries = _loki_page(source, last + 1, end)
        if full := len(entries) == LOKI_PAGE_LIMIT:
            entries = _without_the_last_nanosecond(entries)
        for nanoseconds, line, labels in entries:
            last = nanoseconds
            fields = _json_object(line) or {}
            if _meets_every_condition(fields, source.where):
                entry_time = datetime.fromtimestamp(nanoseconds / _NANOSECONDS, UTC)
                records.append(_record(source, line, fields, labels, entry_time))
        if not full:
            break
    return Reading(records=tuple(records), cursor=str(last))


def _without_the_last_nanosecond(entries: list[_LokiEntry]) -> list[_LokiEntry]:
    """A full page without the entries of its last nanosecond, because the page may end inside that
    nanosecond's group and the next page reads the group whole. A page of one nanosecond stays whole."""
    return [entry for entry in entries if entry[0] != entries[-1][0]] or entries


def _loki_page(source: HealthSource, start: int, end: int) -> list[_LokiEntry]:
    """One page of `query_range`, each entry as its nanosecond, its line and its stream's labels,
    oldest first."""
    assert source.url is not None and source.selector is not None, "validation requires both of a loki source"
    query = {
        "query": source.selector,
        "start": str(start),
        "end": str(end),
        "direction": "forward",
        "limit": str(LOKI_PAGE_LIMIT),
    }
    url = f"{source.url.rstrip('/')}/loki/api/v1/query_range?{urllib.parse.urlencode(query)}"
    with urllib.request.urlopen(url, timeout=LOKI_TIMEOUT_SECONDS) as response:
        answer = json.load(response)
    entries = [
        (int(nanoseconds), line, stream["stream"])
        for stream in answer["data"]["result"]
        for nanoseconds, line in stream["values"]
    ]
    return sorted(entries, key=lambda entry: entry[0])


class CommandLine(FrozenModel):
    """One line that a `command` source prints."""

    at: AwareDatetime
    level: str
    message: str
    service: str | None
    text: str


def _read_command(  # noqa: PLR0913 -- one model of the two times would change the call of every reader
    source: HealthSource, cursor: str | None, now: datetime, checkout: Path, previous_read: datetime | None
) -> Reading:
    """The JSON lines that the command prints when given `--since <cursor>`, run in the primary
    checkout. A first read gives `previous_read` in place of the cursor, or the time of the read
    without it. The new cursor is the last line's `at`. A line that is not such an object is an error
    of the source."""
    assert source.run is not None, "validation requires a run of a command source"
    since = cursor or (previous_read or now).isoformat()
    printed = command.run(
        [*shlex.split(source.run), "--since", since], COMMAND_TIMEOUT_SECONDS, folder=checkout
    ).splitlines()
    try:
        lines = [CommandLine.model_validate_json(line) for line in printed if line.strip()]
    except ValidationError as error:
        raise SourceReadError(f"`{source.run}` printed a line that is not an error line: {error}") from error
    records = tuple(
        Record(
            source=source.name,
            at=line.at,
            level=line.level.upper(),
            message=line.message,
            service=line.service,
            text=line.text,
        )
        for line in lines
    )
    return Reading(records=records, cursor=lines[-1].at.isoformat() if lines else since)


_READERS: dict[str, Callable[[HealthSource, str | None, datetime, Path, datetime | None], Reading]] = {
    "jsonl": _read_jsonl,
    "text": _read_text,
    "loki": _read_loki,
    "command": _read_command,
}


def _json_object(line: str) -> dict[str, object] | None:
    """The line's JSON object, or None for a line that is not one."""
    try:
        value: object = json.loads(line)
    except json.JSONDecodeError:
        return None
    return cast("dict[str, object]", value) if isinstance(value, dict) else None


def _meets_every_condition(fields: Mapping[str, object], conditions: list[str]) -> bool:
    """Whether the line meets each `key=value` and `key!=value` condition. A missing key equals no
    value."""
    for condition in conditions:
        found = WHERE_CONDITION.fullmatch(condition)
        assert found is not None, "validation refuses a condition of another form"
        value = fields.get(found["key"])
        equal = value is not None and _text(value) == found["value"]
        if equal != (found["operator"] == "="):
            return False
    return True


def _record(  # noqa: PLR0913
    source: HealthSource, line: str, fields: Mapping[str, object], labels: Mapping[str, str], at: datetime
) -> Record:
    """The record of a line of a `jsonl` or a `loki` source, each value taken by its field reference. A
    line without a readable time takes `at`, which is the time of the read or of the Loki entry. A
    line without a message takes its raw text."""
    references = _References(fields, labels, at)
    time = references.value(source.time)
    service = references.value(source.service) if source.service else _default_service(source)
    return Record(
        source=source.name,
        at=at if time is None else _parsed_time(time, at),
        level=(references.value(source.level) or "").upper(),
        message=references.value(source.message) or line.strip(),
        service=service,
        text=line.rstrip("\r\n"),
    )


def _default_service(source: HealthSource) -> str | None:
    """A `loki` source without a service reference takes its own name as the service."""
    return source.name if source.kind == "loki" else None


class _References:
    """The values that the field references of one line read."""

    def __init__(self, fields: Mapping[str, object], labels: Mapping[str, str], entry_time: datetime) -> None:
        self._fields = fields
        self._labels = labels
        self._entry_time = entry_time

    def value(self, reference: str | None) -> str | None:
        """The text that the reference reads, or None when the line holds none."""
        if reference is None:
            return None
        form, _, key = reference.partition(":")
        if form == "json":
            found = self._fields.get(key)
            return None if found is None else _text(found)
        if form == "label":
            return self._labels.get(key)
        if form == "entry":
            return self._entry_time.isoformat()
        return key


def _text(value: object) -> str:
    """A JSON value as a condition and a record compare it: a string as it is, any other value as JSON."""
    return value if isinstance(value, str) else json.dumps(value)


def _parsed_time(text: str, fallback: datetime) -> datetime:
    """An ISO time, a naive one in UTC. A time of another form takes `fallback`."""
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return fallback
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
