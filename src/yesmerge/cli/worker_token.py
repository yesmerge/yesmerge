"""`yesmerge config worker-token`: run `claude setup-token` in the human's terminal, and write the
token that it prints into the worker environment file, the file of the machine config's
`[usage] worker_environment_file`. The command keeps every other line of the file, and gives the file
the mode 600, which lets only the human read it on POSIX. So the token passes through no chat.

On macOS, Linux and WSL2, the command runs `claude setup-token` in a pseudo-terminal, shows its output
to the human, and reads the token from that output, so the token passes through no clipboard. On
Windows, and when the output holds no token, the command asks for the token in a hidden prompt. The
command refuses to run inside a Claude session or without a terminal, because the output of
`claude setup-token` would then reach the chat."""

import os
import re
from getpass import getpass
from pathlib import Path

from yesmerge.cli.lease import SESSION_MARKER_VARIABLE
from yesmerge.config import CLAUDE_TOKEN_VARIABLE, load_machine_config
from yesmerge.config.files import dotenv_name, dotenv_text
from yesmerge.config.github_apps import write_private
from yesmerge.models import YesMergeError
from yesmerge.origins.claude_setup_token import SETUP_TOKEN_ACTION, setup_token_run
from yesmerge.platform import program_on_path
from yesmerge.store.slot_locks import held_lock

#: The token that `claude setup-token` prints, such as `sk-ant-oat01-` and its secret part.
TOKEN_PATTERN = re.compile(r"sk-ant-oat\d+-[A-Za-z0-9_-]+")
#: A control sequence of a terminal, such as a color or a cursor move, which the output of
#: `claude setup-token` holds between its words.
_TERMINAL_SEQUENCE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]")
#: The file descriptors of the standard input and the standard output, which must both be a terminal.
STANDARD_INPUT = 0
STANDARD_OUTPUT = 1
#: How long a second run waits before it looks again at the lock of the first run.
_LOCK_WAIT_SECONDS = 0.1


def write_worker_token() -> int:
    """Run `claude setup-token`, and write its token into the worker environment file. A file that
    cannot be read refuses before `claude setup-token` creates a token. The write keeps the lines of
    the file as it stands after the sign-in, so that a line that the human saves in an editor during
    the sign-in stays. A lock file beside the file makes a second run wait until the first run wrote
    the file."""
    _refuse_outside_a_terminal()
    claude = program_on_path("claude")
    if claude is None:
        raise YesMergeError("no program claude is on the PATH; install Claude Code first")
    path = load_machine_config().usage.worker_environment_file
    with held_lock([path.with_name(f"{path.name}.lock")], _LOCK_WAIT_SECONDS):
        _old_text(path)  # refuses a file that cannot be read, before `claude setup-token` creates a token
        token = _token_of_setup_token(claude)
        write_private(path, text_with_token(_old_text(path), token).encode())
    print(f"wrote {CLAUDE_TOKEN_VARIABLE} into {path}; check it with `yesmerge doctor`")
    return 0


def _refuse_outside_a_terminal() -> None:
    """Refuse a run inside a Claude session, or without a terminal on the standard input and the
    standard output. In both cases the output of `claude setup-token`, with the token, could reach a
    chat or a log."""
    in_a_terminal = os.isatty(STANDARD_INPUT) and os.isatty(STANDARD_OUTPUT)
    if os.environ.get(SESSION_MARKER_VARIABLE) or not in_a_terminal:
        raise YesMergeError(
            "run `yesmerge config worker-token` in a terminal of your own, outside Claude Code, so that the "
            "token stays out of the chat"
        )


def _token_of_setup_token(claude: str) -> str:
    """The token of one run of `claude setup-token`: the token that its output holds, or else the token
    that the human types into a hidden prompt. A run that exits non-zero refuses."""
    status, output = setup_token_run(claude)
    if status != 0:
        raise YesMergeError(f"`claude setup-token` exited {status}; the worker environment file stays as it was")
    return token_of_output(output) or _typed_token()


def token_of_output(output: str) -> str | None:
    """The last token that `output` holds, or None when the output holds no token. A space replaces each
    terminal control sequence, so that no text that a sequence moved next to the token joins the token."""
    tokens = TOKEN_PATTERN.findall(_TERMINAL_SEQUENCE.sub(" ", output))
    return tokens[-1] if tokens else None


def _typed_token() -> str:
    """The token that the human types into a hidden prompt. A text that is no token refuses."""
    typed = getpass(f"Paste the token that `claude {SETUP_TOKEN_ACTION}` printed; the prompt hides it: ").strip()
    if TOKEN_PATTERN.fullmatch(typed) is None:
        raise YesMergeError("the text is no token of `claude setup-token`; the worker environment file stays as it was")
    return typed


def _old_text(path: Path) -> str:
    """The text of the worker environment file, or an empty text when the file does not exist."""
    return dotenv_text(path) if path.exists() else ""


def text_with_token(text: str, token: str) -> str:
    """`text`, the text of a dotenv file, without each line that sets `CLAUDE_TOKEN_VARIABLE`, and with
    one line that sets it to `token` at the end."""
    kept = [line for line in text.splitlines() if dotenv_name(line) != CLAUDE_TOKEN_VARIABLE]
    return "\n".join([*kept, f"{CLAUDE_TOKEN_VARIABLE}={token}"]) + "\n"
