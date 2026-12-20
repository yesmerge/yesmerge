"""The session in which the human takes a step that only the human can do. Claude reads the issue in a
first turn in the background, and the Claude desktop app then opens the session, without its question
whether the human trusts the folder."""

import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE
from yesmerge.cli.comments import text_with_comments
from yesmerge.cli.worker_start import machine_worker_environment
from yesmerge.config import load_machine_config
from yesmerge.models import YesMergeError
from yesmerge.models.github import IssueReference
from yesmerge.origins import claude, desktop
from yesmerge.prompts import filled_prompt

_LOG = logging.getLogger(__name__)
#: The longest time from the click to the open session, the human's decision in #132.
OPEN_LIMIT_SECONDS = 10.0
#: The part of the limit that the app needs to open the session. It took 0.3 to 0.5 s in the trial of #132.
_APP_OPEN_SECONDS = 0.5

#: `started` for a session that waits for the human's answer to its first turn, and `unsent` for a
#: session that waits for the human to confirm the folder and to send the prompt.
OpenedAs = Literal["started", "unsent"]


def open_session(step: IssueReference, folder: Path) -> OpenedAs:
    """Open a new session on the issue `step` in the Claude desktop app, in `folder`. The session opens
    after its first turn. When the first turn fails or cannot end within `OPEN_LIMIT_SECONDS`, the app
    opens a session with the prompt in its message box. A failed open raises `YesMergeError`."""
    deadline = time.monotonic() + OPEN_LIMIT_SECONDS - _APP_OPEN_SECONDS
    prompt = filled_prompt("step/human_step.md", issue=step.number, repo=step.repo)
    timeout = load_machine_config().call_timeout_seconds
    try:
        session_id = _session_after_first_turn(step, prompt, folder, deadline)
    except YesMergeError as error:
        _LOG.warning("the session on %s has no first turn, so the human sends the prompt: %s", step, error)
        desktop.open_new_session(prompt, folder, timeout)
        return "unsent"
    desktop.open_in_app(session_id, timeout)
    return "started"


def _session_after_first_turn(step: IssueReference, prompt: str, folder: Path, deadline: float) -> str:  # noqa: PLR0913 -- a model of the four would serve only the one caller
    """The id of a new session whose first turn on `prompt` ended before the monotonic clock passed
    `deadline`. The turn has no tools, so the prompt holds the text of the issue. A failure raises
    `YesMergeError`."""
    issue_text = _issue_text(step, deadline)
    # The Claude app and `transcripts` look for the session in `~/.claude` alone.
    environment = {
        name: value for name, value in machine_worker_environment().items() if name != CLAUDE_CONFIG_VARIABLE
    }
    turn = claude.FirstTurn(
        session_id=str(uuid.uuid4()),
        prompt=f"{prompt}\n{filled_prompt('step/first_turn.md', issue_text=issue_text)}",
        folder=folder,
        environment=environment,
    )
    claude.run_first_turn(turn, deadline - time.monotonic())
    return turn.session_id


def _issue_text(step: IssueReference, deadline: float) -> str:
    """The text of the issue and its comments. The read runs in a thread of its own, because it asks GitHub
    more than once, and each call has a timeout and retries of its own. A read that lasts until the
    monotonic clock passes `deadline` raises `YesMergeError`, and its thread ends by itself."""
    seconds = deadline - time.monotonic()
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(text_with_comments, step, seconds).result(timeout=seconds)
    except TimeoutError as error:
        raise YesMergeError(f"the read of {step} did not finish within {seconds:.1f} s") from error
    finally:
        pool.shutdown(wait=False)
