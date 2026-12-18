"""The Antigravity origin: the command line of a headless `agy` run, the JSON answer that the run
prints, and the tokens of a run from the answer that YesMerge keeps. `agy` keeps each conversation in
a database of its own format. No `agy` command prints the tokens of an ended conversation, so
YesMerge keeps the answer of each run in `<ANSWERS_ROOT>/<conversation id>.json`. Also the reading
of the limits of the Google plan, one sample per group of models."""

import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Self

from pydantic import AwareDatetime, BaseModel, Field, JsonValue, NonNegativeInt, ValidationError, model_validator

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.usage import FailedRow, Sample, TokenCounts, UsageByModel, invalid_answer_row, percent_of_share
from yesmerge.names import TOOL_NAME
from yesmerge.origins.command import run

#: The folder of the answers that YesMerge keeps, beside the database of YesMerge.
ANSWERS_ROOT = Path.home() / ".local" / "state" / TOOL_NAME / "antigravity"
#: The tools that the settings of every run deny: each file write, each command, and each read of a
#: web page. The test of 2026-11-14 showed that the default headless run writes files, runs
#: commands and fetches web pages, and that the flag `--sandbox` stops none of the three. A deny
#: rule named `search_web(*)` had no effect on that day, so the web search stays open.
DENIED_TOOLS = ("write_file(*)", "command(*)", "read_url(*)", "execute_url(*)", "download_url(*)")
#: The settings of every run, which hold for the run alone and save nothing.
RUN_SETTINGS = json.dumps({"permissions": {"deny": list(DENIED_TOOLS)}})
#: The status of the answer of a run that finished its turn.
SUCCESS = "SUCCESS"
#: The start of the error of the answer of a run that stopped at the usage limit of its group of models. A run
#: of `agy` 1.5.9 on 2026-11-16 on the empty Argon week exited 3 with the error "Individual quota reached.
#: Please upgrade your subscription to increase your limits. Resets in 119h5m6s."
USAGE_LIMIT_ERROR = "Individual quota reached"
#: The part of the error of the answer of a run whose model's servers had no capacity. A review run of
#: `agy` on 2026-12-08 retried for nine minutes and then exited 3 with the error "Our servers are
#: experiencing high traffic right now, please try again in a minute. (UNAVAILABLE (code 503): No
#: capacity available for model gemini-4-hydrogen-high on the server)".
SERVERS_UNAVAILABLE_ERROR = "UNAVAILABLE (code 503)"
#: The command that prints the limits of the Google plan, the documented form since `agy` 1.5.22.
#: On 2026-12-09, with `agy` 1.5.27, the command started no conversation and spent no token.
USAGE_COMMAND = ("agy", "usage", "--json")
#: The window of the bucket of a group's week, and of the bucket of its five hours.
WEEK_WINDOW = "weekly"
FIVE_HOUR_WINDOW = "5h"
WEEK = timedelta(weeks=1)


class PrintRun(FrozenModel):
    """An `agy --print` run to start: its model, its effort, None for the CLI's default, and the JSON
    schema of its answer. `agy` refuses a schema with a list at its root."""

    model: str
    effort: str | None
    answer_schema: str


def print_command(run: PrintRun, prompt: str) -> list[str]:
    """The command line that starts the run on `prompt`. The run prints its answer as one JSON object,
    and its settings deny the tools of `DENIED_TOOLS`. A run whose settings denied a call still exits 0."""
    effort = [] if run.effort is None else ["--effort", run.effort]
    return [
        "agy",
        "--print",
        prompt,
        "--model",
        run.model,
        *effort,
        "--output-format",
        "json",
        "--json-schema",
        run.answer_schema,
        "--settings",
        RUN_SETTINGS,
    ]


class AnswerUsage(BaseModel):
    """The tokens of a run. `input_tokens` leaves out the tokens read from the cache: the test of
    2026-11-14 on a review counted 329,276 input tokens and 2,439,410 cache reads. `output_tokens`
    holds the thinking tokens, because `total_tokens` is the sum of the input and the output."""

    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    cache_read_tokens: NonNegativeInt = 0


class Answer(BaseModel):
    """What this module reads from the answer of a run. Pydantic ignores every other field.
    `structured_output` is the answer by the run's schema, and None in the answer of a failed run."""

    conversation_id: str
    status: str
    structured_output: JsonValue = None
    #: Why the run failed, such as a quota that ran out, and None in the answer of a finished run.
    error: str | None = None
    usage: AnswerUsage


def answer_of_log(log: str) -> Answer | None:
    """The answer in the text of a run's log, the last line that parses as an answer, or None when the
    run printed none, such as a run that failed at its start."""
    for line in reversed(log.splitlines()):
        if line.startswith("{"):
            try:
                return Answer.model_validate_json(line)
            except ValidationError:
                continue
    return None


def at_usage_limit(log: str) -> bool:
    """Whether the answer in the text of a run's log says that the run stopped at the usage limit of
    its group of models, by the start of the answer's error. A log without an answer says no such
    thing."""
    return _failed_answer_error(log).startswith(USAGE_LIMIT_ERROR)


def servers_unavailable(log: str) -> bool:
    """Whether the answer in the text of a run's log says that the servers of the run's model were
    unavailable, by `SERVERS_UNAVAILABLE_ERROR` in the answer's error. A log without an answer says no
    such thing."""
    return SERVERS_UNAVAILABLE_ERROR in _failed_answer_error(log)


def _failed_answer_error(log: str) -> str:
    """The error of the answer in the text of a run's log, or the empty string for a log without an
    answer and for the answer of a finished run."""
    answer = answer_of_log(log)
    return "" if answer is None or answer.status == SUCCESS else answer.error or ""


def answer_file(conversation_id: str) -> Path:
    """The file under `ANSWERS_ROOT` that keeps the answer of the conversation `conversation_id`."""
    return ANSWERS_ROOT / f"{conversation_id}.json"


def keep(answer: Answer) -> Path:
    """Write `answer` to its file under `ANSWERS_ROOT`, and return the file."""
    path = answer_file(answer.conversation_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(answer.model_dump_json(), encoding="utf-8")
    return path


def usage_by_model(conversation_id: str, model: str) -> UsageByModel:
    """The tokens of the conversation, all on `model`, the model of its run, because an answer names
    no model. Raises when YesMerge kept no answer of the conversation."""
    path = answer_file(conversation_id)
    if not path.is_file():
        raise YesMergeError(f"yesmerge kept no Antigravity answer of the conversation {conversation_id} at {path}")
    usage = Answer.model_validate_json(path.read_text(encoding="utf-8")).usage
    counts = TokenCounts(input=usage.input_tokens, output=usage.output_tokens, cache_read=usage.cache_read_tokens)
    return {model: counts}


class _Bucket(BaseModel):
    """One limit of a group of models. The reader reads no bucket of another window than the week and
    the five hours, but Pydantic still validates each bucket. A bucket whose window has not started
    has no reset time: on 2026-12-09, `agy` gave the unused group "Claude and GPT models" two such
    buckets, each with the whole share remaining. A disabled five-hour bucket is a limit that does
    not apply now, and it can have a used share and no reset time: on 2026-12-18, `agy` 1.6.0 gave
    the group "Gemini Models", whose week was spent, such a bucket. No answer of `agy` has shown a
    disabled week, so the reader refuses a used week without a reset time."""

    window: str
    remaining_fraction: float = Field(ge=0, le=1, allow_inf_nan=False)
    reset_time: AwareDatetime | None = None
    disabled: bool = False

    @model_validator(mode="after")
    def _used_bucket_has_a_reset_time(self) -> Self:
        five_hours_off = self.disabled and self.window == FIVE_HOUR_WINDOW
        if self.reset_time is None and self.remaining_fraction != 1 and not five_hours_off:
            raise ValueError(f"the {self.window} bucket has a used share and no reset time")
        return self


class _Group(BaseModel):
    """One group of models, such as "Gemini 4 Argon", whose models share one week and one five-hour
    limit. A group without a five-hour bucket has no five-hour limit."""

    name: str = Field(min_length=1)
    buckets: list[_Bucket]

    @model_validator(mode="after")
    def _has_one_week_and_at_most_one_five_hour(self) -> Self:
        windows = Counter(bucket.window for bucket in self.buckets)
        if windows[WEEK_WINDOW] != 1 or windows[FIVE_HOUR_WINDOW] > 1:
            raise ValueError(f"the group {self.name} has no single week or more than one five-hour limit")
        return self

    @property
    def week(self) -> _Bucket:
        """The bucket of the week, which the validator found once."""
        return next(bucket for bucket in self.buckets if bucket.window == WEEK_WINDOW)

    @property
    def five_hour(self) -> _Bucket | None:
        return next((bucket for bucket in self.buckets if bucket.window == FIVE_HOUR_WINDOW), None)


class _UsageData(BaseModel):
    groups: list[_Group] = Field(min_length=1)

    @model_validator(mode="after")
    def _names_differ(self) -> Self:
        if len({group.name for group in self.groups}) != len(self.groups):
            raise ValueError("two groups share a name")
        return self


class _UsageCommand(BaseModel):
    data: _UsageData


class _UsageStatus(BaseModel):
    """The status of the answer of `USAGE_COMMAND`, which the answer of a failed run holds without
    the groups."""

    status: str


class _UsageAnswer(BaseModel):
    """The groups of the answer of `USAGE_COMMAND`. Pydantic ignores every other field."""

    command: _UsageCommand


def read_usage(at: datetime, timeout: float) -> list[Sample] | FailedRow:
    """Run `USAGE_COMMAND`, and return the sample of each group of models of its answer, taken at
    `at`. A run that cannot start, that times out, that exits with an error, or whose answer has a
    status other than `SUCCESS` gives a failed row of kind `command_failed`. An answer that the
    reader cannot read gives a failed row of kind `invalid_answer`. A group whose week has not
    started gives no sample."""
    try:
        output = run(USAGE_COMMAND, timeout)
    except YesMergeError:
        return FailedRow(at=at, kind="command_failed")
    return usage_samples(output, at)


def usage_samples(output: str, at: datetime) -> list[Sample] | FailedRow:
    """The sample of each group of models of the answer `output`, taken at `at`, as `read_usage` says.
    A group's week starts one week before its reset. The used share is the share that remains,
    taken from the whole."""
    try:
        if _UsageStatus.model_validate_json(output).status != SUCCESS:
            return FailedRow(at=at, kind="command_failed")
        answer = _UsageAnswer.model_validate_json(output)
        samples = (_group_sample(group, at) for group in answer.command.data.groups)
        return [sample for sample in samples if sample is not None]
    except ValidationError as error:
        return invalid_answer_row(error, at)


def _group_sample(group: _Group, at: datetime) -> Sample | None:
    """The sample of `group`, or None while the group's week has not started. The five-hour fields
    are None also while the group's five hours have not started or are disabled."""
    week, five_hour = group.week, group.five_hour
    if week.reset_time is None:
        return None
    if five_hour is not None and (five_hour.reset_time is None or five_hour.disabled):
        five_hour = None
    return Sample(
        at=at,
        seven_day_percent=percent_of_share(1 - week.remaining_fraction),
        seven_day_resets_at=week.reset_time,
        window_started_at=week.reset_time - WEEK,
        five_hour_percent=None if five_hour is None else percent_of_share(1 - five_hour.remaining_fraction),
        five_hour_resets_at=None if five_hour is None else five_hour.reset_time,
        fable_percent=None,
        model_group=group.name,
    )
