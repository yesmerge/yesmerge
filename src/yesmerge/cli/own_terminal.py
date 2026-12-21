"""The refusal of a command that shows or reads a secret, such as the token of the workers, when the
command runs inside a Claude session or without a terminal. In both cases the secret could reach a
chat or a log."""

import os

from yesmerge.cli.lease import SESSION_MARKER_VARIABLE
from yesmerge.models import YesMergeError

#: The file descriptors of the standard input and the standard output, which must both be a terminal.
STANDARD_INPUT = 0
STANDARD_OUTPUT = 1


def refuse_outside_a_terminal(command: str) -> None:
    """Refuse `command`, such as `yesmerge config notices`, inside a Claude session, or without a
    terminal on the standard input and the standard output."""
    in_a_terminal = os.isatty(STANDARD_INPUT) and os.isatty(STANDARD_OUTPUT)
    if os.environ.get(SESSION_MARKER_VARIABLE) or not in_a_terminal:
        raise YesMergeError(
            f"run `{command}` in a terminal of your own, outside Claude Code, so that the secret stays out of the chat"
        )
