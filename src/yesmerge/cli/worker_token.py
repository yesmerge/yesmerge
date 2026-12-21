"""`yesmerge config worker-token`: run `claude setup-token` in the human's terminal, and write the
token that it prints into the worker environment file, the file of the machine config's
`[usage] worker_environment_file`. The command keeps every other line of the file, and gives the file
the mode 600, which lets only the human read it on POSIX. So the token passes through no chat.

On macOS, Linux and WSL2, the command runs `claude setup-token` in a pseudo-terminal, shows its output
to the human, and reads the token from that output, so the token passes through no clipboard. On
Windows, and when the output holds no token, the command asks for the token in a hidden prompt. The
command refuses to run inside a Claude session or without a terminal, because the output of
`claude setup-token` would then reach the chat."""

import re
from getpass import getpass

from yesmerge.cli.own_terminal import refuse_outside_a_terminal
from yesmerge.config import CLAUDE_TOKEN_VARIABLE, load_machine_config
from yesmerge.config.files import dotenv_text_or_empty, dotenv_text_with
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
#: How long a second run waits before it looks again at the lock of the first run.
_LOCK_WAIT_SECONDS = 0.1


def write_worker_token() -> int:
    """Run `claude setup-token`, and write its token into the worker environment file. A file that
    cannot be read refuses before `claude setup-token` creates a token. A lock file beside the file
    makes a second run wait until the first run wrote the file."""
    refuse_outside_a_terminal("yesmerge config worker-token")
    claude = program_on_path("claude")
    if claude is None:
        raise YesMergeError("no program claude is on the PATH; install Claude Code first")
    path = load_machine_config().usage.worker_environment_file
    with held_lock([path.with_name(f"{path.name}.lock")], _LOCK_WAIT_SECONDS):
        old_text = dotenv_text_or_empty(path)
        token = _token_of_setup_token(claude)
        write_private(path, dotenv_text_with(old_text, {CLAUDE_TOKEN_VARIABLE: token}).encode())
    print(f"wrote {CLAUDE_TOKEN_VARIABLE} into {path}; check it with `yesmerge doctor`")
    return 0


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
