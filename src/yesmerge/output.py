"""The standard output and the standard error of a command whose reader may stop early, such as `head`
in `yesmerge complete <pr> --observed "..." | head -5`. The command then finishes its work, and the
rest of its output goes to the null device."""

import errno
import os
import sys
from io import TextIOWrapper
from typing import BinaryIO, cast

from yesmerge.platform import current_platform


class _OutputOfAnyReader(TextIOWrapper):
    """A standard stream that writes to the null device once its reader has closed the pipe. The stream
    moves its file descriptor there, so the bytes that its buffer still holds go there too. Every other
    failure of a write, such as a full disk, still raises."""

    def write(self, text: str, /) -> int:
        try:
            return super().write(text)
        except OSError as error:
            if not _is_closed_by_the_reader(error):
                raise
            self._move_to_the_null_device()
            return len(text)

    def flush(self) -> None:
        try:
            super().flush()
        except OSError as error:
            if not _is_closed_by_the_reader(error):
                raise
            self._move_to_the_null_device()
            super().flush()

    def _move_to_the_null_device(self) -> None:
        null_device = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(null_device, self.fileno())
        finally:
            os.close(null_device)


def keep_running_without_a_reader() -> None:
    """Replace the standard output and the standard error of this process, so that a reader that closes
    one of them never stops the command. A stream that the caller put in place of the process's own
    stays, such as the log file of a scheduled job on Windows, because no reader closes it. A stream
    that the process started without, such as after `>&-` in a shell, is None and stays None."""
    if sys.__stdout__ is not None and sys.stdout is sys.__stdout__:
        sys.stdout = _of_any_reader(sys.stdout)
    if sys.__stderr__ is not None and sys.stderr is sys.__stderr__:
        sys.stderr = _of_any_reader(sys.stderr)


def _of_any_reader(stream: object) -> _OutputOfAnyReader:
    """A stream with the settings of `stream` over its buffer. `sys.__stdout__` and `sys.__stderr__`
    keep `stream` itself, whose end would close the buffer."""
    own = cast("TextIOWrapper[BinaryIO]", stream)
    return _OutputOfAnyReader(
        own.buffer,
        encoding=own.encoding,
        errors=own.errors,
        line_buffering=own.line_buffering,
        write_through=own.write_through,
    )


def _is_closed_by_the_reader(error: OSError) -> bool:
    """Whether a write failed because the reader closed the pipe. Windows gives such a write the error
    `EINVAL`."""
    return isinstance(error, BrokenPipeError) or (error.errno == errno.EINVAL and current_platform() == "windows")
