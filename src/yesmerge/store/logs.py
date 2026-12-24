"""The log files: one JSON object per line, one file per month, in the `logs` folder beside the
database file, so that `YESMERGE_DB` moves the logs with the database. Each line carries its level,
as the section *Log levels* of the coding standard defines it. The health monitor reads the logs
through the `[health]` section of YesMerge's own `yesmerge.toml`, and files an issue for each new
signature at an error level. The runner reads the log of cleared notes to count the launches of a
branch since the human last cleared its note. The inbox and the dashboard read the guard's log to
show its failures. The Usage tab reads the log of tool runs, and names each line that does not
parse. Each text of a line holds `~` in place of the home folder, so that a reader, such as an issue
of the health monitor, finds no home folder to mask. Only the field `original_lines` keeps its text."""

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO, Literal

from pydantic import AwareDatetime, BaseModel, JsonValue, ValidationError

from yesmerge.models import YesMergeError
from yesmerge.store.connection import database_path, take_lock
from yesmerge.store.rows import utc_text

_DECEMBER = 12
#: The text that a log line holds in place of the home folder, so that each path below it still names
#: its place.
HOME_MARK = "~"
#: The field of a log line that keeps the home folder: the lines of a leaked text as they stood. No
#: message holds the field, so the health monitor leaves it out of its issues.
VERBATIM_FIELD = "original_lines"

#: The levels of a log line, as the section *Log levels* of the coding standard defines them.
LogLevel = Literal["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"]
#: The log of the hooks and of the upgrade steps, `hooks-<year>-<month>.jsonl`.
HOOK_LOG = "hooks"


def append_log_line(log_name: str, at: datetime, level: LogLevel, fields: BaseModel) -> None:  # noqa: PLR0913
    """Append the line of `fields` at `at` and `level` to the log's file for the month of `at` in UTC,
    `<log_name>-<year>-<month>.jsonl`."""
    text = log_line_text(at, level, fields)
    path = log_folder() / f"{log_name}-{at.astimezone(UTC):%Y-%m}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as file:
        take_lock(file, None)
        _cut_torn_last_line(file)
        file.write(f"{text}\n".encode())


def _cut_torn_last_line(file: BinaryIO) -> None:
    """Cut `file` back to its last newline when its last line lacks its newline, the line that a process
    killed inside a write leaves. Without the cut, the next line joins the torn line."""
    file.seek(max(file.seek(0, os.SEEK_END) - 1, 0))
    if file.read(1) in {b"", b"\n"}:
        return
    file.seek(0)
    file.truncate(file.read().rfind(b"\n") + 1)


class LoggedLine(BaseModel):
    """A line of a log as a reader reads it: its time, and the fields that the reader's subclass names.
    The reader ignores every other field."""

    at: AwareDatetime


def logged_between[Line: LoggedLine](log_name: str, model: type[Line], since: datetime, until: datetime) -> list[Line]:  # noqa: PLR0913
    """Each line of the log from `since` to `until`, as `model`, in the order of the files and their
    lines. Raises when a line does not parse, as `parsed_between` names it."""
    lines, unparsed = parsed_between(log_name, model, since, until)
    if unparsed:
        raise YesMergeError(f"the log {log_name} holds lines that do not parse: {'; '.join(unparsed)}")
    return lines


def parsed_between[Line: LoggedLine](  # noqa: PLR0913 -- one model of the log, the model and the span would serve only these two readers
    log_name: str, model: type[Line], since: datetime, until: datetime
) -> tuple[list[Line], list[str]]:
    """Each line of the log from `since` to `until` that parses as `model`, in the order of the files
    and their lines, and a text for each other line, which names its file and its line number. A
    process killed inside a write leaves a last line without its newline, so such a line that is no
    JSON gets no text. A line that is JSON and fails `model` gets a text."""
    lines: list[Line] = []
    unparsed: list[str] = []
    for path in _month_files(log_name, since, until):
        content = path.read_text(encoding="utf-8")
        texts = content.splitlines()
        #: The number of a last line without its newline, or 0 when the file ends with a newline.
        torn = 0 if content.endswith("\n") else len(texts)
        parsed = [(number, text, _parsed(model, text)) for number, text in enumerate(texts, start=1) if text]
        lines += [line for _, _, line in parsed if line is not None]
        unparsed += [
            f"line {number} of {path.name} does not parse"
            for number, text, line in parsed
            if line is None and (number != torn or _is_json(text))
        ]
    return [line for line in lines if since <= line.at <= until], unparsed


def _is_json(text: str) -> bool:
    try:
        json.loads(text)
    except json.JSONDecodeError:
        return False
    return True


def _parsed[Line: LoggedLine](model: type[Line], text: str) -> Line | None:
    """The line `text` as `model`, or None when it does not parse, a normal outcome of a log that a
    reader names."""
    try:
        return model.model_validate_json(text)
    except ValidationError:
        return None


def _month_files(log_name: str, since: datetime, until: datetime) -> list[Path]:
    """The file of the log of each month from the month of `since` to the month of `until` that exists."""
    paths = (log_folder() / f"{log_name}-{month}.jsonl" for month in _months(since, until))
    return [path for path in paths if path.exists()]


def _months(start: datetime, end: datetime) -> list[str]:
    """Each month from the month of `start` to the month of `end` in UTC, as `<year>-<month>`."""
    year, month = start.astimezone(UTC).year, start.astimezone(UTC).month
    last = end.astimezone(UTC)
    months: list[str] = []
    while (year, month) <= (last.year, last.month):
        months.append(f"{year:04}-{month:02}")
        year, month = (year + 1, 1) if month == _DECEMBER else (year, month + 1)
    return months


def log_folder() -> Path:
    """The `logs` folder beside the database file."""
    return database_path().parent / "logs"


def log_line_text(at: datetime, level: LogLevel, fields: BaseModel) -> str:
    """One log line as JSON: `at`, the time in UTC, then `level`, then the fields, each text with `~` in
    place of the home folder except in `VERBATIM_FIELD`."""
    values = {
        key: value if key == VERBATIM_FIELD else _home_shortened(value)
        for key, value in fields.model_dump(mode="json").items()
    }
    return json.dumps({"at": utc_text(at), "level": level} | values)


def _home_shortened(value: JsonValue) -> JsonValue:
    """`value` with `~` in place of the home folder in each text that it holds, at any depth of its
    lists and objects."""
    if isinstance(value, str):
        return home_shortened(value)
    if isinstance(value, dict):
        return {key: _home_shortened(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_home_shortened(item) for item in value]
    return value


def home_shortened(text: str) -> str:
    """`text` with `HOME_MARK` in place of the home folder, in any case, where the folder's name ends.
    So `/Users/al/x` and the `/Users/al` of a sentence's end become `~`, and `/Users/alex` and
    `/Users/al.old` stay. On Windows, the home folder counts with each kind of slash."""
    home = Path.home()
    forms = "|".join(re.escape(form) for form in dict.fromkeys((str(home), home.as_posix())))
    return re.sub(rf"(?:{forms})(?![\w-]|\.\w)", HOME_MARK, text, flags=re.IGNORECASE)
