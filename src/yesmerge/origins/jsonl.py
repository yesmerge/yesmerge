"""The one reader of the files the Claude CLI and Codex append to, one JSON record per line."""

from collections.abc import Callable, Iterator
from pathlib import Path

from pydantic import ValidationError

from yesmerge.models import YesMergeError


def read_records[Record](path: Path, parse: Callable[[bytes], Record]) -> Iterator[Record]:
    """`parse` applied to each line of `path`, in order. A last line without its newline is one the
    program is still writing, so it is left out. A line `parse` cannot read raises an error that
    names the file and the line."""
    for record, _end in read_records_from(path, 0, parse):
        yield record


def starts_line(path: Path, offset: int) -> bool:
    """Whether the byte `offset` of `path` starts a line: the start of the file, or the byte after a
    newline. An offset past the end of the file starts no line."""
    if offset == 0:
        return True
    with path.open("rb") as lines:
        lines.seek(offset - 1)
        return lines.read(1) == b"\n"


def read_records_from[Record](path: Path, start: int, parse: Callable[[bytes], Record]) -> Iterator[tuple[Record, int]]:
    """`parse` applied to each complete line of `path` from the byte `start`, in order, each with the
    byte after its line. `start` is the start of a line. The lines are as `read_records` reads them,
    and an error names the line by its number from `start`."""
    with path.open("rb") as lines:
        lines.seek(start)
        end = start
        for number, line in enumerate(lines, start=1):
            if not line.endswith(b"\n"):
                return
            end += len(line)
            try:
                record = parse(line)
            except ValidationError as error:
                place = f"line {number}" if start == 0 else f"line {number} after byte {start}"
                raise YesMergeError(f"{path}, {place}: a record this YesMerge cannot read: {error}") from error
            yield record, end
