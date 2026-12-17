"""`yesmerge hook session-end`, the SessionEnd hook. It reads the hook input that Claude Code writes
to standard input, and ends the ending session's open lease with `end_open_lease`. The Stop hook
calls `end_open_lease` too, and `logged_failure` for each of its steps. The run of the plugin's hook
exits 0 at once while the session's user settings file holds the `SessionEnd` entry, as
`yesmerge.domain.session_hooks` says.

The SessionEnd hook never holds up a session. `logged_failure` appends the error of a failed step to
the month's hook log, and `yesmerge hook session-end` still exits 0. `SessionEnd` cannot block the end
of a session with any exit code."""

import sys
import traceback
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime

from pydantic import BaseModel

from yesmerge.domain.leases import SESSION_END
from yesmerge.domain.session_hooks import user_entry_runs
from yesmerge.models import YesMergeError
from yesmerge.origins.command import CommandTimedOutError
from yesmerge.store.connection import open_database
from yesmerge.store.logs import LogLevel, append_log_line, log_line_text
from yesmerge.store.work import end_lease, open_lease_of_session

#: The log a failed hook writes to, `hooks-<year>-<month>.jsonl`.
HOOK_LOG = "hooks"


class _HookInput(BaseModel):
    """The field that every hook input carries, and all that `SessionEnd` reads. Pydantic ignores
    every field this model leaves out."""

    session_id: str


class _HookFailure(BaseModel):
    hook: str
    #: The error with its traceback.
    error: str


def session_end(*, plugin: bool) -> int:
    """End the ending session's open lease with `session-end`, and return 0 whatever happened.
    Pydantic reads the bytes of standard input as UTF-8 JSON whatever the locale says. The run of the
    plugin's hook, `plugin`, does nothing while the user settings file runs the hook."""
    with logged_failure("session-end"):
        if plugin and user_entry_runs("SessionEnd"):
            return 0
        session_id = _HookInput.model_validate_json(sys.stdin.buffer.read()).session_id
        end_open_lease(session_id, SESSION_END)
    return 0


def end_open_lease(session_id: str, reason: str) -> None:
    """End the session's open lease. A session without one changes nothing."""
    with open_database() as connection:
        lease = open_lease_of_session(connection, session_id)
        if lease is not None:
            end_lease(connection, lease, reason, datetime.now(UTC))


@contextmanager
def logged_failure(hook: str, timeout_level: LogLevel = "ERROR") -> Generator[None]:
    """Log a failure of the block to the hook log, and go on after the block. A command of the block
    that timed out logs at `timeout_level`, and every other error logs at ERROR. Pass WARNING only
    for a block whose lost result the next run of the hook gives again."""
    try:
        yield
    except Exception as error:  # noqa: BLE001 - a failed hook step never holds up the session; the log keeps the error
        _log_failure(hook, error, timeout_level if isinstance(error, CommandTimedOutError) else "ERROR")


def _log_failure(hook: str, error: Exception, level: LogLevel) -> None:
    """Append the hook and the error to the month's hook log at `level`. When the log cannot be
    written, print the line to standard error instead, which Claude Code keeps in its debug log."""
    at = datetime.now(UTC)
    failure = _HookFailure(hook=hook, error="".join(traceback.format_exception(error)))
    try:
        append_log_line(HOOK_LOG, at, level, failure)
    except (YesMergeError, OSError) as log_error:
        print(f"{log_line_text(at, level, failure)}\nthe hook log could not be written: {log_error}", file=sys.stderr)
