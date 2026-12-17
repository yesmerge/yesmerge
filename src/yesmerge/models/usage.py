"""The tokens a session used, by model and by the kinds that `yesmerge.domain.model_prices`
prices, and the price of each kind. The models of the rows that the code reads from three of the
four usage tables, the facts of a response that the usage import reads, the Bash spans that the
work-item rule reads from them, and the readings of the limits that the sampler stores."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, NonNegativeInt, ValidationError

from yesmerge.models import FrozenModel

Price = Annotated[float, Field(ge=0, allow_inf_nan=False)]
#: A share of a limit of the subscription, in percent, from 0 up.
Percent = Annotated[float, Field(ge=0, allow_inf_nan=False)]
#: The vendors whose subscription limits YesMerge samples into `usage_samples`.
SampledVendor = Literal["claude", "codex", "gemini"]
SAMPLED_VENDORS: tuple[SampledVendor, ...] = ("claude", "codex", "gemini")
#: The vendors whose subscription has one week. A reading of `gemini` gives a week to each group of
#: models, and each sample of `gemini` names its group.
ONE_WEEK_VENDORS: tuple[SampledVendor, ...] = ("claude", "codex")
#: A limit gives its use as a share with two decimals, so its percent has no more.
PERCENT_DECIMALS = 2
#: Why a reading of the limits gave no sample. The kinds `keychain` and `token_expired` name failures
#: of the usage endpoint, which the sampler called until December 2026, and stay for its stored rows.
FailureKind = Literal["keychain", "token_expired", "rate_limited", "network", "invalid_answer", "command_failed"]
#: Why the launch function refused a launch: the machine check, the relaunch limit, a stale sample
#: and the five checks of the pacing rule, and a worker that failed on its sign-in token. The cause
#: `offline` marks a Mac without the internet, whose pass skips its network steps.
LaunchCause = Literal[
    "worker_cap",
    "memory",
    "relaunch_cap",
    "stale",
    "rate_limited",
    "room",
    "pace",
    "five_hour",
    "fable",
    "sign_in",
    "offline",
]
#: The causes whose block names a project and a branch. Every other cause holds for the machine.
BRANCH_CAUSES: frozenset[LaunchCause] = frozenset({"relaunch_cap", "fable"})


class TokenCounts(FrozenModel):
    """The tokens of one model. `output` holds the thinking and reasoning tokens too, as the
    Claude CLI and Codex both count them."""

    input: int = 0
    output: int = 0
    cache_write: int = 0
    cache_read: int = 0

    @property
    def total(self) -> int:
        return self.input + self.output + self.cache_write + self.cache_read

    def __add__(self, other: TokenCounts) -> TokenCounts:
        return TokenCounts(
            input=self.input + other.input,
            output=self.output + other.output,
            cache_write=self.cache_write + other.cache_write,
            cache_read=self.cache_read + other.cache_read,
        )

    def __sub__(self, other: TokenCounts) -> TokenCounts:
        return TokenCounts(
            input=self.input - other.input,
            output=self.output - other.output,
            cache_write=self.cache_write - other.cache_write,
            cache_read=self.cache_read - other.cache_read,
        )


class TokenPrices(FrozenModel):
    """The list price of one model, in US dollars per million tokens of each kind."""

    input: Price
    output: Price
    cache_write: Price
    cache_read: Price


UsageByModel = dict[str, TokenCounts]
"""Token counts by the model id the transcript or rollout records, the key of the price table."""


class Sample(FrozenModel):
    """One reading of the limits of a vendor: the `rate_limit_event` line of a turn of `claude -p`, a Codex
    `token_count` line, or one group of models of an `agy` reading. The week runs from
    `window_started_at` to `seven_day_resets_at`. The two five-hour fields are None when the
    five-hour window holds no usage or the group has no five-hour limit, and `fable_percent` is None
    when the reading carries no Fable limit. `model_group` names the group of a Gemini sample, such
    as "Gemini 4 Argon", and is empty for every other vendor."""

    at: AwareDatetime
    seven_day_percent: Percent
    seven_day_resets_at: AwareDatetime
    window_started_at: AwareDatetime
    five_hour_percent: Percent | None
    five_hour_resets_at: AwareDatetime | None
    fable_percent: Percent | None
    model_group: str = ""


class FailedRow(FrozenModel):
    """A row of `usage_samples` that holds no sample: a turn of `claude -p`, a Codex line, or a run
    of `agy`, that gave none. `fields` names the location of each field that refused an invalid
    answer: a field of the answer, or a field of the sample, such as `seven_day_percent`, that
    refused a value of the answer. The table stores no location."""

    at: AwareDatetime
    kind: FailureKind
    fields: tuple[str, ...] = ()


def invalid_answer_row(error: ValidationError, at: datetime) -> FailedRow:
    """The failed row of an answer that `error` refuses, with the location of each failed field of
    the answer's model or of the sample. The row holds no input value, so no secret reaches a log.
    An error of the whole answer, such as a body that is not JSON, names no field."""
    fields = tuple(".".join(map(str, detail["loc"])) for detail in error.errors(include_input=False) if detail["loc"])
    return FailedRow(at=at, kind="invalid_answer", fields=fields)


def percent_of_share(share: float) -> float:
    """The percent of `share`, a share from 0 to 1, with `PERCENT_DECIMALS` decimals."""
    return round(share * 100, PERCENT_DECIMALS)


#: What an input record of a transcript is: a tool result, a task notification or any other message.
InputKind = Literal["result", "notification", "message"]


class AnsweredInput(FrozenModel):
    """One input record that a response answers. `call_id` names the tool call that a result or a
    notification answers, and is None for a message. `label` holds a notification's summary, and is
    empty for every other kind."""

    kind: InputKind
    at: AwareDatetime
    label: str
    call_id: str | None


#: What stands between the tool's name and its hint in the label of a tool call, such as
#: `Bash: run the tests`.
TOOL_LABEL_SEPARATOR = ": "
#: The name of the tool that runs a shell command.
BASH_TOOL = "Bash"


class ToolCall(FrozenModel):
    """One tool call of a response: its id, the line that names the tool and its file or command,
    and whether the call runs in the background. `command` holds the start of a Bash call's command.
    `command` is None for every other tool, and for a Bash call that YesMerge read before it stored
    commands."""

    id: str
    label: str
    background: bool
    command: str | None = None


class UsageAttribution(FrozenModel):
    """The row of `usage_attributions`: the tokens of one response of a transcript, and the facts
    that the strips of the Usage tab read. A row that a version before migration `0033` wrote holds
    None in `answered` and `called`. `agent_id` names the subagent that wrote the response, and
    `turn_end` holds the response's turn-end line."""

    message_id: str
    session_id: str
    file_created_at: AwareDatetime
    at: AwareDatetime
    model: str
    cwd: str
    input: NonNegativeInt
    output: NonNegativeInt
    cache_write: NonNegativeInt
    cache_read: NonNegativeInt
    answered: tuple[AnsweredInput, ...] | None = None
    called: tuple[ToolCall, ...] | None = None
    agent_id: str | None = None
    turn_end: str | None = None

    @property
    def counts(self) -> TokenCounts:
        return TokenCounts.model_validate(self.model_dump(include=set(TokenCounts.model_fields)))


class BashSpan(FrozenModel):
    """The time from a response that calls Bash to the input record that answers the call by its id:
    the call's result, or the notification that names a call in the background. The session and the
    folder are the calling response's. The label, the background flag and the start of the command
    are the call's."""

    session_id: str
    cwd: str
    started_at: AwareDatetime
    ended_at: AwareDatetime
    label: str
    background: bool
    command: str | None = None


class ItemTimes(FrozenModel):
    """The times of one work item that `item_phase` of `yesmerge.domain.attribution` reads to give
    a row its phase, each from the item's own rows. None where the item has no such row yet."""

    work_item_id: int
    first_lease_at: AwareDatetime | None
    first_tests_passed_at: AwareDatetime | None
    first_review_at: AwareDatetime | None
    #: The `merged_at` and the `closed_at` of the item's merged delivery.
    merged_at: AwareDatetime | None
    delivery_closed_at: AwareDatetime | None


class TranscriptRead(FrozenModel):
    """What one read of a transcript took: the tokens of each record of a response, and the byte
    where the next read starts. A response written as several records has several rows. `title` is
    the newest title of the session that the read found, and `entrypoint` the first entry point."""

    responses: list[UsageAttribution]
    offset: NonNegativeInt
    title: str | None = None
    entrypoint: str | None = None


class UsageCursor(FrozenModel):
    """The row of `usage_cursors`: where the next read of a transcript starts, and the session's
    title and entry point, as `TranscriptRead` names them."""

    path: str
    offset: NonNegativeInt
    title: str | None
    entrypoint: str | None


class LaunchBlockScope(FrozenModel):
    """The cause and the scope of a launch block. A machine cause names no project and no branch."""

    cause: LaunchCause
    project_id: int | None
    branch: str | None


class LaunchBlock(FrozenModel):
    """The row of `launch_blocks`: one stretch of time during which `cause` refused launches,
    or, for `stale`, during which the launches went on unpaced. A machine cause names no project and no branch. `ended_at` is None while the block is open."""

    id: int
    cause: LaunchCause
    project_id: int | None
    branch: str | None
    reason: str
    started_at: AwareDatetime
    ended_at: AwareDatetime | None

    @property
    def scope(self) -> LaunchBlockScope:
        return LaunchBlockScope(cause=self.cause, project_id=self.project_id, branch=self.branch)
