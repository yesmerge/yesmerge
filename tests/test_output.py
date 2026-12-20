"""The output of a command whose reader closed the pipe, such as `head` in `yesmerge comments 41 | head`."""

import errno
import io
import os
import subprocess
import sys
from pathlib import Path
from typing import Literal

import pytest
from conftest import CALL_TIMEOUT

from yesmerge.output import keep_running_without_a_reader

#: A program that prints as a command does, and then finishes its work: it writes the file that its argument names.
PROGRAM = """
import sys
from pathlib import Path
from yesmerge.output import keep_running_without_a_reader
keep_running_without_a_reader()
{prints}
Path(sys.argv[1]).write_text("finished")
"""


def run_with_a_closed_reader(stream: Literal["stdout", "stderr"], arguments: list[str]) -> tuple[int, bytes]:
    """The exit status of a Python process whose `stream` is a pipe without a reader, and what the
    process wrote to its other stream."""
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        streams = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE} | {stream: write_end}
        ended = subprocess.run(
            [sys.executable, *arguments],
            stdout=streams["stdout"],
            stderr=streams["stderr"],
            timeout=CALL_TIMEOUT,
            check=False,
        )
    finally:
        os.close(write_end)
    return ended.returncode, ended.stderr if stream == "stdout" else ended.stdout


@pytest.mark.parametrize("options", [[], ["-u"]], ids=["buffered", "unbuffered"])
@pytest.mark.parametrize(
    ("stream", "prints"),
    [
        ("stdout", "print('a line', flush=True); print('a second line', flush=True)"),
        ("stdout", "print('a long line ' * 10_000); print('a second line')"),
        ("stdout", "print('a line that only the exit flushes')"),
        ("stderr", "print('an error', file=sys.stderr); print('a second error', file=sys.stderr)"),
    ],
    ids=["flushed-lines", "more-than-the-buffer", "flushed-at-the-exit", "errors"],
)
def test_a_command_whose_reader_closed_the_pipe_finishes_without_an_error(  # noqa: PLR0913 -- a case object with `stream` and `prints` would only wrap the two columns
    tmp_path: Path, stream: Literal["stdout", "stderr"], prints: str, options: list[str]
) -> None:
    work = tmp_path / "work"
    program = PROGRAM.format(prints=prints)
    assert run_with_a_closed_reader(stream, [*options, "-c", program, str(work)]) == (0, b"")
    assert work.read_text() == "finished"


class FullDisk(io.BytesIO):
    """A file on a disk without free space."""

    def write(self, data: object, /) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("write_through", [True, False], ids=["the-write-fails", "the-flush-fails"])
def test_another_failure_of_a_write_still_raises(monkeypatch: pytest.MonkeyPatch, write_through: bool) -> None:
    full = io.TextIOWrapper(FullDisk(), encoding="utf-8", write_through=write_through)
    monkeypatch.setattr(sys, "stdout", full)
    monkeypatch.setattr(sys, "__stdout__", full)
    keep_running_without_a_reader()
    assert sys.stdout is not full
    with pytest.raises(OSError, match="No space left on device"):
        print("a line", flush=True)


def test_a_process_that_started_without_its_streams_keeps_none(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("stdout", "__stdout__", "stderr", "__stderr__"):
        monkeypatch.setattr(sys, name, None)
    keep_running_without_a_reader()
    assert (sys.stdout, sys.stderr) == (None, None)
