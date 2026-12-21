"""The run of `claude setup-token` in the human's own terminal, which creates the long-lived sign-in
token of Claude Code and prints it. On POSIX the run takes a pseudo-terminal that copies the output to
the human's terminal and keeps a copy for the caller. Python's `pty` exists only on POSIX, so on
Windows the run writes straight to the human's terminal, and the caller gets no output."""

import os
import shutil
import subprocess

from yesmerge.platform import current_platform

SETUP_TOKEN_ACTION = "setup-token"
#: The width of the pseudo-terminal, wider than the token, so that the CLI breaks no line inside the
#: token.
_PSEUDO_TERMINAL_COLUMNS = 1000
#: The most bytes that one read of the pseudo-terminal takes.
_READ_BYTES = 1024


def setup_token_run(program: str) -> tuple[int, str]:
    """Run `claude setup-token` with `program`, the path of `claude`, in the human's terminal. Return
    its exit status and its whole output, or an empty output on Windows."""
    if current_platform() == "windows":
        return subprocess.run([program, SETUP_TOKEN_ACTION], check=False).returncode, ""
    import pty  # noqa: PLC0415 - the module exists only on POSIX

    output = bytearray()

    def read_and_keep(descriptor: int) -> bytes:
        data = os.read(descriptor, _READ_BYTES)
        output.extend(data)
        return data

    rows = shutil.get_terminal_size().lines
    sized = f'stty cols {_PSEUDO_TERMINAL_COLUMNS} rows {rows} && exec "$0" {SETUP_TOKEN_ACTION}'
    status = pty.spawn(["sh", "-c", sized, program], read_and_keep)
    return os.waitstatus_to_exitcode(status), output.decode("utf-8", errors="replace")
