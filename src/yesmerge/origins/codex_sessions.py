"""The Codex limits in the rollouts, the fallback of the read of `codex_app_server`. Each Codex
turn writes a `token_count` line into its rollout, and the line carries the limits that the ChatGPT
usage page shows. The reader makes no network call and reads no token. Also the check of the limits
and their sample, for the session files and for `codex app-server`, which spell the same fields in
two ways."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Self

from pydantic import (
    AliasChoices,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    model_validator,
)

from yesmerge.models.usage import FailedRow, Percent, Sample
from yesmerge.origins.codex import SESSIONS_ROOT, RolloutLine, all_rollouts
from yesmerge.origins.jsonl import read_records

#: The limit that the reader reads.
CODEX_LIMIT_ID = "codex"
#: The limit of the lines that the reader skips.
PREMIUM_LIMIT_ID = "premium"
#: The minutes of the two windows of the limit `codex`.
FIVE_HOUR_MINUTES = 300
WEEK_MINUTES = 10080
#: How far back the reader looks while no Codex row exists.
FIRST_LOOK_BACK = timedelta(hours=24)


class _Window(BaseModel):
    """One window of the limits, by the names of the session files or of `codex app-server`."""

    model_config = ConfigDict(val_temporal_unit="seconds")

    used_percent: Percent = Field(validation_alias=AliasChoices("used_percent", "usedPercent"))
    window_minutes: int = Field(validation_alias=AliasChoices("window_minutes", "windowDurationMins"))
    resets_at: AwareDatetime = Field(validation_alias=AliasChoices("resets_at", "resetsAt"))


class _Limits(BaseModel):
    """The `rate_limits` of a line, or the `rateLimits` of an answer of `codex app-server`, that give
    a sample."""

    limit_id: str = Field(validation_alias=AliasChoices("limit_id", "limitId"))
    primary: _Window
    secondary: _Window

    @model_validator(mode="after")
    def _is_the_codex_week(self) -> Self:
        if self.limit_id != CODEX_LIMIT_ID:
            raise ValueError(f"the limit {self.limit_id} is not the limit {CODEX_LIMIT_ID}")
        if (self.primary.window_minutes, self.secondary.window_minutes) != (FIVE_HOUR_MINUTES, WEEK_MINUTES):
            raise ValueError("the windows are not five hours and one week")
        return self


def newest_reading(
    newest_row_at: datetime | None, now: datetime, sessions_root: Path = SESSIONS_ROOT
) -> Sample | FailedRow | None:
    """The newest reading of the rollouts modified at or after `newest_row_at`, the time of the newest
    Codex row, or in the day before `now` while no Codex row exists. None when those rollouts hold no
    `token_count` line of a limit other than `premium`."""
    since = (now - FIRST_LOOK_BACK if newest_row_at is None else newest_row_at).timestamp()
    rollouts = [path for path in all_rollouts(sessions_root) if path.stat().st_mtime >= since]
    lines = [line for rollout in rollouts for line in _limit_lines(rollout)]
    if not lines:
        return None
    at, rate_limits = max(lines, key=lambda line: line[0])
    return limits_reading(at, rate_limits)


def _limit_lines(rollout: Path) -> Iterator[tuple[datetime, JsonValue]]:
    """The time and the `rate_limits` of each `token_count` line of the rollout whose limit is not
    `premium`."""
    for line in read_records(rollout, RolloutLine.model_validate_json):
        payload = line.payload
        if payload.type != "token_count":
            continue
        limits = payload.rate_limits
        if isinstance(limits, dict) and limits.get("limit_id") == PREMIUM_LIMIT_ID:
            continue
        yield line.timestamp, limits


def limits_reading(at: datetime, rate_limits: JsonValue) -> Sample | FailedRow:
    """The sample of the limits `rate_limits`, taken at `at`, or a failed row of kind
    `invalid_answer` when the limits are not the Codex five hours and week or lack a field."""
    try:
        limits = _Limits.model_validate(rate_limits)
        week = limits.secondary
        return Sample(
            at=at,
            seven_day_percent=week.used_percent,
            seven_day_resets_at=week.resets_at,
            window_started_at=week.resets_at - timedelta(minutes=week.window_minutes),
            five_hour_percent=limits.primary.used_percent,
            five_hour_resets_at=limits.primary.resets_at,
            fable_percent=None,
        )
    except ValidationError:
        return FailedRow(at=at, kind="invalid_answer")
