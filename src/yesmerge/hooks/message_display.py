"""`yesmerge hook message-display`, the `MessageDisplay` hook. It puts the local time, in `HH:MM:SS`
form, on its own line above every assistant message that the human sees, so each reply on screen
carries the moment it was written. The time sits on its own line, so a message whose first line opens
a markdown heading, a bullet, a block quote or a code fence still renders as one.

The event fires once per streamed batch of one message, called the delta. The field `index` counts
the batches of one message from 0, and only the batch at `index` 0 gets the time. A later batch gets
no output, which Claude Code's documentation says shows the original delta.

The hook cannot block a message, and a failed hook shows the original delta. So an input without a
number `index` and a text `delta` exits 1 with the reason on standard error, and costs the human only
the time of one message.

The hook runs on every batch under a timeout of ten seconds, so it imports only the standard library,
and `yesmerge.entry` runs it before any command module loads."""

import json
import os
import sys
import time
from pathlib import Path

from yesmerge.claude_config import session_user_settings

#: The file name of the script `message_display_hook.sh`, whose entry `yesmerge standards install`
#: writes into the user settings file.
HOOK_SCRIPT_NAME = "message_display_hook.sh"
_EVENT = "MessageDisplay"
#: The start of the entrypoint of every headless run: `sdk-cli` for `claude -p`, and `sdk-ts` and
#: `sdk-py` for the Agent SDKs. Such a run prints the stamped text as its reply, so it gets no time.
_HEADLESS_ENTRYPOINT = "sdk-"
_TIME_FORMAT = "%H:%M:%S"


def headless_session() -> bool:
    """Whether the session of the hook is a headless run, such as a worker, and not a session of the
    human."""
    return os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith(_HEADLESS_ENTRYPOINT)


def message_display(*, plugin: bool) -> int:
    """Print the hook's output for the batch on standard input, which Claude Code writes as UTF-8 JSON
    on every platform. The run of the plugin's hook,
    `plugin`, prints nothing while the user settings file of the session holds the entry of the
    script, so that each message carries one time."""
    hook_input = sys.stdin.buffer.read()
    if plugin and _user_entry_stamps():
        return 0
    if headless_session():
        return 0
    try:
        batch = json.loads(hook_input)
        index, delta = batch["index"], batch["delta"]
    except (ValueError, LookupError, TypeError) as error:
        print(f"yesmerge hook message-display: unreadable input: {error!r}", file=sys.stderr)
        return 1
    if type(index) is not int or not isinstance(delta, str):
        print("yesmerge hook message-display: the input holds no number index or no text delta", file=sys.stderr)
        return 1
    if index == 0:
        stamped = f"{time.strftime(_TIME_FORMAT)}\n{delta}"
        print(json.dumps({"hookSpecificOutput": {"hookEventName": _EVENT, "displayContent": stamped}}))
    return 0


def _user_entry_stamps() -> bool:
    """Whether the user settings file of the session holds a `MessageDisplay` hook whose command runs
    the script. A file that cannot be read as JSON settings holds no such hook."""
    settings_path = session_user_settings(Path.home() / ".claude" / "settings.json")
    try:
        entries = json.loads(settings_path.read_bytes())["hooks"][_EVENT]
        commands = [str(hook.get("command", "")) for entry in entries for hook in entry["hooks"]]
    except OSError, ValueError, LookupError, TypeError, AttributeError:
        return False
    return any(HOOK_SCRIPT_NAME in command for command in commands)
