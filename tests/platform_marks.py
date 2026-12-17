"""The marks of a test whose subject exists only on some platforms, such as `sample` of macOS or
`os.killpg` of POSIX, and the values of POSIX that a test names on every platform. The suite runs on
macOS, Linux and Windows, and each mark skips the test on the other platforms."""

import sys

import pytest

only_on_macos = pytest.mark.skipif(sys.platform != "darwin", reason="the subject of the test exists only on macOS")
only_on_posix = pytest.mark.skipif(sys.platform == "win32", reason="the subject of the test exists only on POSIX")
#: The exit status that `subprocess` gives a process that SIGKILL ended on POSIX, `-signal.SIGKILL`.
#: Windows has no SIGKILL, so a test names the number.
SIGKILL_EXIT_STATUS = -9
