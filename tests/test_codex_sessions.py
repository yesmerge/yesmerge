"""The fallback of the Codex reader: the rollouts it reads, the line it takes, the check of the
line, the rows a pass writes after a failed read of `codex app-server`, the runner error of a failed
row, and the contract test against this machine's rollouts."""

import json
import os
import re
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from runner_error_lines import runner_errors

from yesmerge.cli.usage import SHORTEST_GAP, read_codex
from yesmerge.config import MachineConfig
from yesmerge.domain.runner import PASS_INTERVAL
from yesmerge.models import YesMergeError
from yesmerge.models.usage import FailedRow, Sample
from yesmerge.origins import codex, codex_sessions
from yesmerge.store.rows import utc_text
from yesmerge.store.usage import add_usage_row

NOW = datetime(2026, 10, 1, 11, 0, tzinfo=UTC)
MACHINE = MachineConfig()
#: How far back the contract test reads the rollouts. Codex may not run on a given day. On such a day,
#: `codex_sessions.FIRST_LOOK_BACK`, the reader's one-day look-back, would fail the test.
CONTRACT_LOOK_BACK = timedelta(days=7)
#: The `rate_limits` of a `token_count` line of a rollout recorded on this machine on 2026-10-01 with
#: Codex 0.146.0, trimmed.
RATE_LIMITS: dict[str, object] = {
    "limit_id": "codex",
    "limit_name": None,
    "primary": {"used_percent": 36.0, "window_minutes": 300, "resets_at": 1790864752},
    "secondary": {"used_percent": 92.0, "window_minutes": 10080, "resets_at": 1791056590},
    "plan_type": "plus",
}
RECORDED_AT = datetime(2026, 10, 1, 10, 56, 23, 389000, tzinfo=UTC)
RECORDED_SAMPLE = Sample(
    at=RECORDED_AT,
    seven_day_percent=92.0,
    seven_day_resets_at=datetime.fromtimestamp(1791056590, UTC),
    window_started_at=datetime.fromtimestamp(1791056590, UTC) - timedelta(days=7),
    five_hour_percent=36.0,
    five_hour_resets_at=datetime.fromtimestamp(1790864752, UTC),
    fable_percent=None,
)
MESSAGE: Mapping[str, object] = {
    "timestamp": "2026-10-01T10:57:00.000Z",
    "type": "response_item",
    "payload": {"type": "message"},
}


def count_line(at: datetime, **changes: object) -> Mapping[str, object]:
    """The `token_count` line at `at` whose `rate_limits` are the recorded ones with `changes`."""
    payload = {"type": "token_count", "info": None, "rate_limits": RATE_LIMITS | changes}
    return {"timestamp": at.isoformat(), "type": "event_msg", "payload": payload}


RECORDED = count_line(RECORDED_AT)


def write_rollout(root: Path, name: str, lines: Sequence[Mapping[str, object]], modified: datetime = NOW) -> Path:  # noqa: PLR0913
    """A rollout under `root` holding `lines`, last modified at `modified`."""
    path = root / "2026" / "10" / "01" / f"rollout-2026-10-01T10-00-00-{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    os.utime(path, (modified.timestamp(), modified.timestamp()))
    return path


def test_the_newest_line_gives_the_sample_of_its_limits(codex_sessions_root: Path) -> None:
    older = count_line(RECORDED_AT - timedelta(minutes=3), limit_name="older")
    write_rollout(codex_sessions_root, "one", [older, RECORDED, MESSAGE])
    assert codex_sessions.newest_reading(None, NOW) == RECORDED_SAMPLE


def test_the_newest_line_may_sit_in_a_rollout_that_is_not_the_newest_modified(codex_sessions_root: Path) -> None:
    write_rollout(codex_sessions_root, "long", [RECORDED], modified=NOW - timedelta(minutes=2))
    write_rollout(codex_sessions_root, "short", [count_line(RECORDED_AT - timedelta(minutes=5))], modified=NOW)
    assert codex_sessions.newest_reading(None, NOW) == RECORDED_SAMPLE


def test_a_premium_line_is_skipped(codex_sessions_root: Path) -> None:
    premium = count_line(RECORDED_AT + timedelta(minutes=1), limit_id="premium", primary=None, secondary=None)
    write_rollout(codex_sessions_root, "one", [RECORDED, premium])
    assert codex_sessions.newest_reading(None, NOW) == RECORDED_SAMPLE


@pytest.mark.parametrize(
    "limits",
    [
        {"limit_id": "codex_other"},
        {"limit_id": None},
        {"primary": {"used_percent": 36.0, "window_minutes": 60, "resets_at": 1790864752}},
        {"secondary": {"used_percent": 92.0, "window_minutes": 1440, "resets_at": 1791056590}},
        {"secondary": {"used_percent": 92.0, "window_minutes": 10080}},
        {"primary": None},
        {"secondary": {"used_percent": -1.0, "window_minutes": 10080, "resets_at": 1791056590}},
    ],
    ids=[
        "unknown-limit",
        "no-limit",
        "primary-not-five-hours",
        "secondary-not-a-week",
        "no-reset",
        "no-primary",
        "negative",
    ],
)
def test_a_newest_line_that_fails_the_check_gives_a_failed_row_even_after_a_good_line(
    codex_sessions_root: Path, limits: dict[str, object]
) -> None:
    newer = RECORDED_AT + timedelta(minutes=1)
    write_rollout(codex_sessions_root, "one", [RECORDED, count_line(newer, **limits)])
    assert codex_sessions.newest_reading(None, NOW) == FailedRow(at=newer, kind="invalid_answer")


@pytest.mark.parametrize(
    "payload", [{}, {"rate_limits": ["codex"]}, {"rate_limits": "codex"}], ids=["none", "list", "text"]
)
def test_a_line_without_an_object_of_limits_gives_a_failed_row(
    codex_sessions_root: Path, payload: dict[str, object]
) -> None:
    line = {"timestamp": RECORDED_AT.isoformat(), "type": "event_msg", "payload": {"type": "token_count", **payload}}
    write_rollout(codex_sessions_root, "one", [line])
    assert codex_sessions.newest_reading(None, NOW) == FailedRow(at=RECORDED_AT, kind="invalid_answer")


@pytest.mark.parametrize(
    ("newest_row_at", "modified", "read"),
    [
        (None, NOW - timedelta(hours=24), True),
        (None, NOW - timedelta(hours=24, seconds=1), False),
        (RECORDED_AT, RECORDED_AT, True),
        (RECORDED_AT, RECORDED_AT - timedelta(seconds=1), False),
    ],
    ids=["first-day", "before-the-first-day", "at-the-newest-row", "before-the-newest-row"],
)
def test_the_reader_reads_the_rollouts_modified_since_the_newest_row_or_the_last_day(  # noqa: PLR0913
    codex_sessions_root: Path, newest_row_at: datetime | None, modified: datetime, read: bool
) -> None:
    write_rollout(codex_sessions_root, "one", [RECORDED], modified=modified)
    assert codex_sessions.newest_reading(newest_row_at, NOW) == (RECORDED_SAMPLE if read else None)


def test_rollouts_without_a_count_line_give_no_reading(codex_sessions_root: Path) -> None:
    assert codex_sessions.newest_reading(None, NOW) is None
    write_rollout(codex_sessions_root, "one", [MESSAGE])
    assert codex_sessions.newest_reading(None, NOW) is None


def codex_rows(connection: sqlite3.Connection) -> list[tuple[object, ...]]:
    return connection.execute(
        "SELECT at, failed, kind, seven_day_percent, fable_percent FROM usage_samples WHERE vendor = 'codex' ORDER BY at"
    ).fetchall()


#: The wait of the reader after one failed read of `codex app-server`, and after two in a row.
FIRST_WAIT = PASS_INTERVAL + SHORTEST_GAP
SECOND_WAIT = 2 * PASS_INTERVAL + SHORTEST_GAP


@pytest.mark.usefixtures("jerusalem_time")
def test_after_a_failed_server_read_the_reader_writes_a_rollout_reading_newer_than_the_newest_codex_row(
    connection: sqlite3.Connection, codex_sessions_root: Path
) -> None:
    write_rollout(codex_sessions_root, "one", [RECORDED])
    failed, fallback = read_codex(connection, MACHINE, NOW).splitlines()
    assert failed == "failed row: command_failed at 2026-10-01 14:00"
    assert fallback.startswith("the session files: sample: at 2026-10-01 13:56, week 92%, resets ")
    assert codex_rows(connection) == [
        (utc_text(RECORDED_AT), 0, None, 92.0, None),
        (utc_text(NOW), 1, "command_failed", None, None),
    ]
    second = NOW + FIRST_WAIT
    assert read_codex(connection, MACHINE, second).splitlines()[1] == (
        "the session files: no newer Codex reading than the row of 2026-10-01 14:00"
    )
    assert runner_errors() == []
    failed_at = second + timedelta(minutes=1)
    write_rollout(codex_sessions_root, "one", [RECORDED, count_line(failed_at, limit_id="other")], failed_at)
    lines = read_codex(connection, MACHINE, second + SECOND_WAIT).splitlines()
    assert lines[1] == "the session files: failed row: invalid_answer at 2026-10-01 14:10"
    assert (utc_text(failed_at), 1, "invalid_answer", None, None) in codex_rows(connection)
    assert runner_errors() == [(None, "the Codex reader: failed row: invalid_answer at 2026-10-01 14:10", "ERROR")]


def test_a_claude_row_is_no_codex_row_for_the_reader(connection: sqlite3.Connection, codex_sessions_root: Path) -> None:
    add_usage_row(connection, "claude", RECORDED_SAMPLE.model_copy(update={"at": NOW}))
    write_rollout(codex_sessions_root, "one", [RECORDED])
    read_codex(connection, MACHINE, NOW)
    assert codex_rows(connection)[0] == (utc_text(RECORDED_AT), 0, None, 92.0, None)


def test_rollouts_without_a_count_line_leave_the_failed_row_alone(
    connection: sqlite3.Connection, codex_sessions_root: Path
) -> None:
    assert read_codex(connection, MACHINE, NOW).splitlines()[1] == "the session files: no Codex reading in the rollouts"
    assert codex_rows(connection) == [(utc_text(NOW), 1, "command_failed", None, None)]


@pytest.mark.contract
def test_the_rollouts_of_the_last_week_give_a_codex_sample() -> None:
    now = datetime.now(UTC)
    reading = codex_sessions.newest_reading(now - CONTRACT_LOOK_BACK, now, sessions_root=codex.SESSIONS_ROOT)
    assert isinstance(reading, Sample)


def test_a_line_without_a_timestamp_raises_an_error_that_names_the_rollout_and_the_line(
    codex_sessions_root: Path,
) -> None:
    line = {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": RATE_LIMITS}}
    rollout = write_rollout(codex_sessions_root, "one", [line])
    with pytest.raises(YesMergeError, match=f"{re.escape(str(rollout))}, line 1: a record this YesMerge cannot read"):
        codex_sessions.newest_reading(None, NOW)
