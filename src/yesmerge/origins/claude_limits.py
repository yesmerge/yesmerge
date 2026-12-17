"""The limits of the Claude subscription, from the `rate_limit_event` line that one turn of
`claude -p` prints with `--output-format stream-json`. YesMerge reads no token here: the Claude CLI
signs in with the environment that the caller gives the turn."""

import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.usage import FailedRow, Sample, invalid_answer_row, percent_of_share
from yesmerge.origins import claude
from yesmerge.origins.command import run_to_its_end

#: The prompt of the turn, which asks for one word.
PROMPT = "Reply with the one word ok"
#: The type of the line that carries the limits.
EVENT_TYPE = "rate_limit_event"
#: The top-level `status` of the event while the subscription refuses requests. The Agent SDK
#: documents the values `allowed`, `allowed_warning` and `rejected`.
REJECTED_STATUS = "rejected"
#: The type of the line that carries one answer of the model, or the error that replaced it.
ASSISTANT_TYPE = "assistant"
#: The `error` of an assistant line whose request the API refused with a rate limit.
RATE_LIMIT_ERROR = "rate_limit"
WEEK = timedelta(weeks=1)


class LimitsTurn(FrozenModel):
    """The turn to start: its model, its time limit in seconds, and the environment of the Claude
    CLI, which holds the sign-in of the workers."""

    model: str
    timeout: float
    environment: dict[str, str]


class _Window(BaseModel):
    """One window of the event. A utilization is a share, from 0 to 1. A reset is a Unix time in
    seconds."""

    utilization: float
    resets_at: AwareDatetime = Field(alias="resetsAt")


class _Windows(BaseModel):
    """The windows of the event. On 2026-12-09 the event carried no five-hour window while the five
    hours were unused."""

    seven_day: _Window
    five_hour: _Window | None = None


class _Info(BaseModel):
    windows: _Windows = Field(alias="unifiedWindows")


class _AssistantError(BaseModel):
    """The kind of the API error that replaced the model's answer in an assistant line."""

    error: str | None = None


class _Event(BaseModel):
    rate_limit_info: _Info


class _Status(BaseModel):
    status: str | None = None


class _StatusEvent(BaseModel):
    """The top-level status of the event, which the reader reads before the windows, because the
    event of a refused request may lack them."""

    rate_limit_info: _Status


def limits_command(model: str) -> list[str]:
    """The command line of the turn on `model`. The turn gets no tool, loads no settings file, so no
    hook and no output style runs, and saves no session. On 2026-12-09, with Claude Code 2.1.340, the
    turn on claude-haiku-5-5 took 2 seconds and cost 0.00065 dollars of list price."""
    return [
        "claude",
        "-p",
        PROMPT,
        "--model",
        model,
        *claude.STREAM_OPTIONS,
        "--tools",
        "",
        "--setting-sources",
        "",
        "--no-session-persistence",
    ]


def read_limits(turn: LimitsTurn, at: datetime) -> Sample | FailedRow | None:
    """The row of the newest `rate_limit_event` line of one turn started at `at`. The turn runs in
    the temporary folder, so that no project's `CLAUDE.md` joins it. A turn without the event whose
    assistant line carries the error `rate_limit` gives a failed row of kind `rate_limited`, because
    the subscription refused the request. A turn that cannot start, runs past its time limit or
    exits with another error before the event gives a failed row of kind `network`, because a later
    turn repairs such a failure. A turn that ends well without the event gives None: the event is
    documented only for a change of the limits' status."""
    command = limits_command(turn.model)
    try:
        completed = run_to_its_end(command, turn.timeout, Path(tempfile.gettempdir()), environment=turn.environment)
    except YesMergeError:
        return FailedRow(at=at, kind="network")
    row = limits_of_printed(completed.stdout, at)
    return FailedRow(at=at, kind="network") if row is None and completed.returncode != 0 else row


def limits_of_printed(printed: str, at: datetime) -> Sample | FailedRow | None:
    """The row of the newest `rate_limit_event` line of `printed`, the output of a `claude -p` run
    with `claude.STREAM_OPTIONS`, as `row_of_event` reads it at `at`. Without such a line, a failed
    row of kind `rate_limited` when an assistant line carries the error `rate_limit`, and None
    otherwise. A system line of a retry also carries that error, but does not count, because a
    retry can still pass."""
    events = claude.lines_of_type(printed, EVENT_TYPE)
    if events:
        return row_of_event(events[-1], at)
    return FailedRow(at=at, kind="rate_limited") if _has_rate_limit_error(printed) else None


def _has_rate_limit_error(printed: str) -> bool:
    """Whether an assistant line of `printed` carries the error `RATE_LIMIT_ERROR`."""
    answers = (_parsed(_AssistantError, line) for line in claude.lines_of_type(printed, ASSISTANT_TYPE))
    return any(answer is not None and answer.error == RATE_LIMIT_ERROR for answer in answers)


def _parsed[Model: BaseModel](model: type[Model], line: str) -> Model | None:
    """`line` read as `model`, or None when `line` is no JSON object that `model` accepts."""
    try:
        return model.model_validate_json(line)
    except ValidationError:
        return None


def row_of_event(line: str, at: datetime) -> Sample | FailedRow:
    """The row of one `rate_limit_event` line. An event whose top-level status is `rejected` gives a
    failed row of kind `rate_limited`, because the subscription refuses requests. Any other event
    gives its sample, or a failed row of kind `invalid_answer` when the line lacks the weekly window
    or holds a value that a sample refuses. The week starts one week before its reset. The event
    carries no Fable percentage that the reader can tell apart."""
    status = _parsed(_StatusEvent, line)
    if status is not None and status.rate_limit_info.status == REJECTED_STATUS:
        return FailedRow(at=at, kind="rate_limited")
    try:
        windows = _Event.model_validate_json(line).rate_limit_info.windows
        five_hour = windows.five_hour
        return Sample(
            at=at,
            seven_day_percent=percent_of_share(windows.seven_day.utilization),
            seven_day_resets_at=windows.seven_day.resets_at,
            window_started_at=windows.seven_day.resets_at - WEEK,
            five_hour_percent=None if five_hour is None else percent_of_share(five_hour.utilization),
            five_hour_resets_at=None if five_hour is None else five_hour.resets_at,
            fable_percent=None,
        )
    except ValidationError as error:
        return invalid_answer_row(error, at)
