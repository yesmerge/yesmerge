"""The writer of the runner's error log, `runner-errors-<year>-<month>.jsonl`, which the health monitor
reads. `yesmerge.cli.error_log` says which failures go to the log and at which level. This module
stands below the commands, so that the reader of `yesmerge.toml` can log to the log too."""

import sys
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel

from yesmerge.models import YesMergeError
from yesmerge.store.logs import LogLevel, append_log_line

RUNNER_ERRORS_LOG = "runner-errors"

#: The levels that a caller of `log_runner_error` may give a line. WARNING marks a state to watch, such
#: as a pass that launches on a stale usage sample.
ErrorLevel = Literal["CRITICAL", "ERROR", "WARNING"]


class RunnerErrorLine(BaseModel):
    #: The repository of the project whose step failed, or None for a failure of no one project.
    project: str | None
    error: str


def log_runner_error(project: str | None, error: str, level: ErrorLevel = "ERROR") -> None:
    """Append the failure, or at WARNING the state to watch, to the error log. A log that cannot be written is printed to standard
    error, and the caller goes on."""
    append_runner_error_line(RunnerErrorLine(project=project, error=error), level)


def append_runner_error_line(line: RunnerErrorLine, level: LogLevel) -> None:
    """Append `line` to the error log. A log that cannot be written is printed to standard error, and
    the caller goes on."""
    try:
        append_log_line(RUNNER_ERRORS_LOG, datetime.now(UTC), level, line)
    except (OSError, YesMergeError) as log_error:
        print(f"yesmerge: the runner's error log could not be written: {log_error}", file=sys.stderr)
