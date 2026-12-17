"""`yesmerge links check <the message file>`: each markdown link of a message that leads nowhere in the
Claude app. The command resolves a link to a file as the app does, against the primary checkout of
the current folder's repository."""

from pathlib import Path

from yesmerge.config import load_machine_config
from yesmerge.domain.message_links import dead_links
from yesmerge.models import YesMergeError
from yesmerge.origins import git

#: The exit code when the message holds a link that leads nowhere, as a failed check exits.
DEAD_LINK_EXIT_CODE = 1


def check(message_file: Path) -> int:
    """Print one line for each link of the message in `message_file` that leads nowhere in the app,
    with the line of the message and the reason, and exit with `DEAD_LINK_EXIT_CODE`. A message whose
    every link opens prints one line that says so, and exits with 0. A missing file raises."""
    if not message_file.is_file():
        raise YesMergeError(f"{message_file} is no file; write the message into a file first")
    session_folder = git.primary_checkout(Path.cwd(), load_machine_config().call_timeout_seconds)
    found = dead_links(message_file.read_text(encoding="utf-8"), session_folder)
    for dead in found:
        print(f"{message_file}:{dead.text()}")
    if found:
        return DEAD_LINK_EXIT_CODE
    print(f"every link of {message_file} opens in the Claude app")
    return 0
