"""The Codex limits from `codex app-server`, the program that the Codex documentation describes at
https://learn.chatgpt.com/docs/app-server. The server answers the request `account/rateLimits/read`
with the limits that the ChatGPT usage page shows. On 2026-12-09, with codex-cli 0.174.0, the
request started no turn and the answer came in about two seconds."""

import json
from datetime import datetime

from pydantic import BaseModel, Field, JsonValue, ValidationError

from yesmerge.models import YesMergeError
from yesmerge.models.usage import FailedRow, Sample
from yesmerge.origins.codex_sessions import limits_reading
from yesmerge.origins.command import answer_line

#: The command that starts the server, which reads requests on its standard input and writes one
#: JSON line per answer or notice.
SERVER_COMMAND = ("codex", "app-server")
#: The id of the request `account/rateLimits/read`.
RATE_LIMITS_ID = 1
#: The handshake that the protocol asks for before any request, then the request of the limits.
REQUESTS = "".join(
    json.dumps(message) + "\n"
    for message in (
        {"method": "initialize", "id": 0, "params": {"clientInfo": {"name": "yesmerge", "version": "0"}}},
        {"method": "initialized"},
        {"method": "account/rateLimits/read", "id": RATE_LIMITS_ID},
    )
)


class _Message(BaseModel):
    """The id of a line of the server, None for a notice. Pydantic ignores every other field."""

    id: int | str | None = None


class _RateLimitsResult(BaseModel):
    """The result of the request. Pydantic ignores every other field, such as the limits by id."""

    rate_limits: JsonValue = Field(alias="rateLimits")


class _RateLimitsAnswer(BaseModel):
    """The answer to the request. The answer of a failed request, such as one of an account that is
    not signed in, holds an error in place of the result."""

    result: _RateLimitsResult | None = None


def read_limits(at: datetime, timeout: float) -> Sample | FailedRow:
    """Ask the server for the limits, and return their sample, taken at `at`. A server that cannot
    start, that exits or times out before the answer, or whose answer is an error gives a failed row
    of kind `command_failed`. An answer that the reader cannot read gives a failed row of kind
    `invalid_answer`."""
    try:
        line = answer_line(SERVER_COMMAND, REQUESTS, timeout, _is_the_rate_limits_answer)
        answer = _RateLimitsAnswer.model_validate_json(line)
    except YesMergeError:
        return FailedRow(at=at, kind="command_failed")
    except ValidationError:
        return FailedRow(at=at, kind="invalid_answer")
    if answer.result is None:
        return FailedRow(at=at, kind="command_failed")
    return limits_reading(at, answer.result.rate_limits)


def _is_the_rate_limits_answer(line: str) -> bool:
    return _Message.model_validate_json(line).id == RATE_LIMITS_ID
