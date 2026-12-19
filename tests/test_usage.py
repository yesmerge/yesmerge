"""The sample store, the sampler's shortest gap and wait, the Gemini reader, the prune, and
`yesmerge usage sample` and `yesmerge usage show`. A fake turn of `claude -p` and a fake `agy`
reading stand in for the origin modules, so no test starts a turn or runs `agy`."""

import json
import re
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from runner_error_lines import runner_errors
from sample_rows import insert

from yesmerge.cli import main
from yesmerge.cli.usage import read_gemini, store_run_limits, take_sample
from yesmerge.config import MachineConfig
from yesmerge.models.usage import FailedRow, FailureKind, Sample
from yesmerge.origins import antigravity, claude_limits
from yesmerge.store.rows import utc_text
from yesmerge.store.usage import (
    add_usage_row,
    add_usage_rows,
    newest_failure_after,
    newest_group_sample,
    newest_reading,
    newest_sample,
    oldest_attribution_at,
    prune,
    samples_between,
    streak,
)

NOW = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
WEEK_START = datetime(2026, 9, 23, 22, 0, tzinfo=UTC)
MACHINE = MachineConfig()
SETTINGS = MACHINE.usage


def a_sample(at: datetime, percent: float = 50.0, group: str = "") -> Sample:
    return Sample(
        at=at,
        seven_day_percent=percent,
        seven_day_resets_at=WEEK_START + timedelta(weeks=1),
        window_started_at=WEEK_START,
        five_hour_percent=None,
        five_hour_resets_at=None,
        fable_percent=None,
        model_group=group,
    )


class FakeTurn:
    """The origin module's turn, which returns a sample with the time of the turn, a failed row of
    `kind`, or None when `prints_no_event` holds."""

    def __init__(self) -> None:
        self.turns: list[claude_limits.LimitsTurn] = []
        self.calls: list[datetime] = []
        self.kind: FailureKind | None = None
        self.fields: tuple[str, ...] = ()
        self.prints_no_event = False

    def read_limits(self, turn: claude_limits.LimitsTurn, at: datetime) -> Sample | FailedRow | None:
        self.turns.append(turn)
        self.calls.append(at)
        if self.prints_no_event:
            return None
        if self.kind is None:
            return a_sample(at)
        return FailedRow(at=at, kind=self.kind, fields=self.fields)


@pytest.fixture
def turn(monkeypatch: pytest.MonkeyPatch) -> FakeTurn:
    fake = FakeTurn()
    monkeypatch.setattr(claude_limits, "read_limits", fake.read_limits)
    return fake


class FakeAgy:
    """The origin module's reading of `agy`, which returns `reading` with the time of the run: a
    sample per group of `groups`, or a failed row of `kind`."""

    def __init__(self) -> None:
        self.runs: list[datetime] = []
        self.groups: dict[str, float] = {"Gemini 4 Argon": 100.0, "Gemini Models": 2.0}
        self.kind: FailureKind | None = None
        self.fields: tuple[str, ...] = ()

    def read_usage(self, at: datetime, timeout: float) -> list[Sample] | FailedRow:
        self.runs.append(at)
        if self.kind is not None:
            return FailedRow(at=at, kind=self.kind, fields=self.fields)
        return [a_sample(at, percent, group) for group, percent in self.groups.items()]


@pytest.fixture
def agy(monkeypatch: pytest.MonkeyPatch) -> FakeAgy:
    fake = FakeAgy()
    monkeypatch.setattr(antigravity, "read_usage", fake.read_usage)
    return fake


def rows(connection: sqlite3.Connection) -> list[tuple[object, ...]]:
    return connection.execute("SELECT at, failed, kind FROM usage_samples ORDER BY at").fetchall()


def fail(connection: sqlite3.Connection, kinds: Sequence[FailureKind], last_at: datetime) -> None:
    """Store failed rows of `kinds`, one pass interval apart, the last at `last_at`."""
    for back, kind in enumerate(reversed(kinds)):
        add_usage_row(connection, "claude", FailedRow(at=last_at - timedelta(minutes=5 * back), kind=kind))


@pytest.mark.parametrize(
    ("kinds", "wait_seconds"),
    [
        (["rate_limited"], 540),
        (["rate_limited", "network"], 840),
        (["rate_limited", "network", "rate_limited"], 1440),
        (["network", "rate_limited", "rate_limited", "rate_limited"], 1440),
        (["token_expired"], 540),
        (["rate_limited", "keychain", "rate_limited"], 840),
        (["rate_limited", "invalid_answer", "rate_limited"], 840),
    ],
    ids=["one", "two", "three", "four", "token-expired", "keychain-between", "invalid-answer-between"],
)
def test_the_streak_holds_the_call_until_the_wait_and_the_shortest_gap_pass(  # noqa: PLR0913 -- the fixtures and the case
    connection: sqlite3.Connection, turn: FakeTurn, kinds: list[FailureKind], wait_seconds: int
) -> None:
    fail(connection, kinds, NOW)
    held = take_sample(connection, MACHINE, NOW + timedelta(seconds=wait_seconds - 1))
    assert held.startswith("no call: ")
    assert turn.calls == []
    assert take_sample(connection, MACHINE, NOW + timedelta(seconds=wait_seconds)).startswith("sample: ")
    assert turn.calls == [NOW + timedelta(seconds=wait_seconds)]


def test_a_sample_ends_the_streak(connection: sqlite3.Connection, turn: FakeTurn) -> None:
    fail(connection, ["rate_limited", "rate_limited"], NOW - timedelta(minutes=10))
    add_usage_row(connection, "claude", a_sample(NOW - timedelta(minutes=5)))
    assert streak(connection, "claude") == []
    add_usage_row(connection, "claude", FailedRow(at=NOW, kind="network"))
    assert streak(connection, "claude") == [FailedRow(at=NOW, kind="network")]
    assert take_sample(connection, MACHINE, NOW + timedelta(seconds=540)).startswith("sample: ")


def test_a_call_within_the_shortest_gap_of_the_newest_row_writes_no_row(
    connection: sqlite3.Connection, turn: FakeTurn
) -> None:
    add_usage_row(connection, "claude", FailedRow(at=NOW, kind="keychain"))
    line = take_sample(connection, MACHINE, NOW + timedelta(seconds=239))
    assert line == "no call: the newest row is 239 s old, under the shortest gap of 240 s"
    assert rows(connection) == [(utc_text(NOW), 1, "keychain")]
    assert turn.calls == []


@pytest.mark.parametrize(
    ("kind", "fields", "logged"),
    [
        ("network", (), None),
        ("invalid_answer", (), ""),
        (
            "invalid_answer",
            ("rate_limit_info.unifiedWindows.seven_day", "rate_limit_info.unifiedWindows.five_hour.resetsAt"),
            ", failed fields rate_limit_info.unifiedWindows.seven_day, "
            "rate_limit_info.unifiedWindows.five_hour.resetsAt",
        ),
    ],
    ids=["network", "no-field", "two-fields"],
)
def test_a_failed_call_is_stored_with_its_kind_and_an_unreadable_answer_is_logged_with_its_detail(  # noqa: PLR0913 -- the fixtures and the case
    connection: sqlite3.Connection,
    turn: FakeTurn,
    kind: FailureKind,
    fields: tuple[str, ...],
    logged: str | None,
) -> None:
    """`logged` is the text that the log line adds to the sampler's line, or None when no line is logged."""
    turn.kind = kind
    turn.fields = fields
    line = take_sample(connection, MACHINE, NOW)
    assert line.startswith(f"failed row: {kind} at ")
    assert rows(connection) == [(utc_text(NOW), 1, kind)]
    assert runner_errors() == ([] if logged is None else [(None, f"the sampler: {line}{logged}", "ERROR")])


def test_a_turn_without_the_event_writes_no_row_and_logs_nothing(
    connection: sqlite3.Connection, turn: FakeTurn
) -> None:
    turn.prints_no_event = True
    assert take_sample(connection, MACHINE, NOW) == "no row: the turn printed no rate_limit_event line"
    assert rows(connection) == []
    assert runner_errors() == []
    assert [(started.model, started.timeout) for started in turn.turns] == [("claude-haiku-5-5", 30.0)]


@pytest.mark.parametrize(
    ("windows", "stored"),
    [
        (None, []),
        ({"seven_day": {"utilization": 0.5, "resetsAt": 1790000000}}, [(utc_text(NOW), 0, None)]),
        ({"five_hour": {"utilization": 0.5, "resetsAt": 1790000000}}, []),
    ],
    ids=["no-event", "event", "unreadable-event"],
)
def test_a_headless_run_stores_only_the_sample_of_its_event_at_its_start(
    connection: sqlite3.Connection, windows: dict[str, object] | None, stored: list[tuple[object, ...]]
) -> None:
    """An unreadable event writes no failed row and no error line: the sampler's own turn reports it."""
    event = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": windows}}
    events = [] if windows is None else [json.dumps(event)]
    store_run_limits("\n".join(['{"type": "system"}', *events, '{"type": "result", "result": "ok"}']), NOW)
    assert rows(connection) == stored
    assert runner_errors() == []


@pytest.mark.parametrize(
    "later",
    [a_sample(NOW, percent=51.0), FailedRow(at=NOW, kind="rate_limited")],
    ids=["sample", "failed-row"],
)
def test_a_row_at_the_time_of_a_stored_row_keeps_the_stored_row(
    connection: sqlite3.Connection, later: Sample | FailedRow
) -> None:
    """Two Claude runs that started in one microsecond store their limits at one time."""
    stored = a_sample(NOW, percent=40.0)
    add_usage_row(connection, "claude", stored)
    add_usage_row(connection, "claude", later)
    add_usage_row(connection, "codex", a_sample(NOW, percent=87.0))
    assert newest_sample(connection, "claude") == stored
    assert rows(connection) == [(utc_text(NOW), 0, None)] * 2


def test_a_codex_row_holds_no_gap_joins_no_streak_and_is_never_the_claude_sample(
    connection: sqlite3.Connection, turn: FakeTurn
) -> None:
    claude = a_sample(NOW - timedelta(minutes=10))
    add_usage_row(connection, "claude", claude)
    add_usage_row(connection, "codex", a_sample(NOW, percent=87.0))
    add_usage_row(connection, "codex", FailedRow(at=NOW + timedelta(seconds=1), kind="invalid_answer"))
    assert newest_sample(connection, "claude") == claude
    assert streak(connection, "claude") == []
    assert take_sample(connection, MACHINE, NOW + timedelta(seconds=2)).startswith("sample: ")
    assert turn.calls == [NOW + timedelta(seconds=2)]


@pytest.mark.usefixtures("jerusalem_time")
def test_the_gemini_reader_writes_a_sample_per_group_and_keeps_the_shortest_gap(
    connection: sqlite3.Connection, agy: FakeAgy
) -> None:
    lines = read_gemini(connection, MACHINE, NOW).splitlines()
    assert [line.split(": sample: ")[0] for line in lines] == ["Gemini 4 Argon", "Gemini Models"]
    assert "week 100%, resets 2026-10-01 01:00; no five-hour usage" in lines[0]
    assert newest_sample(connection, "gemini", "Gemini 4 Argon") == a_sample(NOW, 100.0, "Gemini 4 Argon")
    assert newest_sample(connection, "gemini", "Gemini Models") == a_sample(NOW, 2.0, "Gemini Models")
    assert newest_sample(connection, "gemini", "Claude and GPT models") is None
    assert newest_sample(connection, "claude") is None
    held = read_gemini(connection, MACHINE, NOW + timedelta(seconds=239))
    assert held == "no call: the newest row is 239 s old, under the shortest gap of 240 s"
    assert agy.runs == [NOW]


#: The answer of `agy` 1.5.27 to its usage command on 2026-12-09, without the descriptions: the group
#: "Claude and GPT models" has not started, and its buckets hold no reset time.
AGY_ANSWER_OF_AN_UNSTARTED_GROUP = (
    '{"conversation_id":"","status":"SUCCESS","usage":{"input_tokens":0,"output_tokens":0},'
    '"command":{"name":"usage","data":{"groups":['
    '{"name":"Gemini Models","buckets":['
    '{"window":"weekly","remaining_fraction":0.7226992249488831,"reset_time":"2026-12-13T03:22:33Z"},'
    '{"window":"5h","remaining_fraction":0.9983813762664795,"reset_time":"2026-12-09T03:56:24Z"}]},'
    '{"name":"Claude and GPT models","buckets":['
    '{"window":"weekly","remaining_fraction":1},{"window":"5h","remaining_fraction":1}]}]}}}'
)


def test_the_gemini_reader_stores_the_started_group_of_an_answer_with_an_unstarted_group(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(command: tuple[str, ...], timeout: float) -> str:
        return AGY_ANSWER_OF_AN_UNSTARTED_GROUP

    monkeypatch.setattr(antigravity, "run", run)
    assert read_gemini(connection, MACHINE, NOW).startswith("Gemini Models: sample: ")
    assert rows(connection) == [(utc_text(NOW), 0, None)]
    stored = newest_sample(connection, "gemini", "Gemini Models")
    assert stored is not None
    assert (stored.seven_day_percent, stored.five_hour_percent) == (27.73, 0.16)
    assert runner_errors() == []


def test_a_gemini_reading_without_a_sample_writes_no_row(connection: sqlite3.Connection, agy: FakeAgy) -> None:
    agy.groups = {}
    assert read_gemini(connection, MACHINE, NOW) == "no Gemini sample: no group of models has a started week"
    assert rows(connection) == []


def test_the_newest_reading_of_a_group_is_its_own_newest_sample(connection: sqlite3.Connection) -> None:
    older = a_sample(NOW - timedelta(minutes=5), 90.0, "Gemini 4 Argon")
    newer = [a_sample(NOW, 3.0, "Gemini Models"), a_sample(NOW, 1.0, "Claude and GPT models")]
    add_usage_row(connection, "gemini", older)
    add_usage_rows(connection, "gemini", newer)
    assert newest_sample(connection, "gemini", "Gemini 4 Argon") == older
    assert newest_reading(connection, "gemini") == sorted(newer, key=lambda sample: sample.model_group)
    assert newest_reading(connection, "codex") == []


def test_a_group_has_a_sample_only_in_the_newest_reading_while_no_failed_row_is_newer(
    connection: sqlite3.Connection,
) -> None:
    argon = a_sample(NOW - timedelta(minutes=5), 90.0, "Gemini 4 Argon")
    assert newest_group_sample(connection, "Gemini 4 Argon") is None
    add_usage_row(connection, "gemini", argon)
    assert newest_group_sample(connection, "Gemini 4 Argon") == argon
    add_usage_row(connection, "gemini", FailedRow(at=NOW - timedelta(minutes=1), kind="command_failed"))
    assert newest_group_sample(connection, "Gemini 4 Argon") is None
    add_usage_row(connection, "gemini", a_sample(NOW, 3.0, "Gemini Models"))
    assert newest_group_sample(connection, "Gemini Models") == a_sample(NOW, 3.0, "Gemini Models")
    assert newest_group_sample(connection, "Gemini 4 Argon") is None


@pytest.mark.parametrize(
    ("kind", "fields", "logged"),
    [
        ("command_failed", (), None),
        ("invalid_answer", ("command.data.groups",), ", failed fields command.data.groups"),
    ],
    ids=["command-failed", "invalid-answer"],
)
def test_a_failed_agy_run_is_stored_and_an_unreadable_answer_is_logged(  # noqa: PLR0913 -- the fixtures and the case
    connection: sqlite3.Connection, agy: FakeAgy, kind: FailureKind, fields: tuple[str, ...], logged: str | None
) -> None:
    """`logged` is the text that the log line adds to the reader's line, or None when no line is logged."""
    agy.kind = kind
    agy.fields = fields
    line = read_gemini(connection, MACHINE, NOW)
    assert line.startswith(f"failed row: {kind} at ")
    assert rows(connection) == [(utc_text(NOW), 1, kind)]
    assert runner_errors() == ([] if logged is None else [(None, f"the Gemini reader: {line}{logged}", "ERROR")])


def test_a_failed_agy_run_starts_the_wait_and_a_claude_row_holds_no_gemini_gap(
    connection: sqlite3.Connection, agy: FakeAgy
) -> None:
    add_usage_row(connection, "gemini", FailedRow(at=NOW, kind="command_failed"))
    add_usage_row(connection, "claude", a_sample(NOW + timedelta(seconds=530)))
    assert streak(connection, "gemini") == [FailedRow(at=NOW, kind="command_failed")]
    assert read_gemini(connection, MACHINE, NOW + timedelta(seconds=539)).startswith("no call: 1 failed calls in a row")
    assert read_gemini(connection, MACHINE, NOW + timedelta(seconds=540)).startswith("Gemini 4 Argon: sample: ")
    assert streak(connection, "gemini") == []


def test_the_newest_sample_is_never_a_failed_row(connection: sqlite3.Connection) -> None:
    older = a_sample(NOW - timedelta(minutes=10))
    add_usage_row(connection, "claude", older)
    add_usage_row(connection, "claude", FailedRow(at=NOW, kind="network"))
    assert newest_sample(connection, "claude") == older
    assert newest_failure_after(connection, "claude", older.at) == FailedRow(at=NOW, kind="network")
    assert newest_failure_after(connection, "claude", NOW) is None


def test_the_samples_of_a_window_leave_out_the_failed_rows_and_the_end(connection: sqlite3.Connection) -> None:
    samples = [a_sample(NOW + timedelta(minutes=5 * step), percent=step) for step in range(3)]
    for sample in samples:
        add_usage_row(connection, "claude", sample)
    add_usage_row(connection, "claude", FailedRow(at=NOW + timedelta(minutes=1), kind="network"))
    assert samples_between(connection, "claude", NOW, NOW + timedelta(minutes=10)) == samples[:2]


def test_a_sample_keeps_its_null_fields(connection: sqlite3.Connection) -> None:
    sample = a_sample(NOW).model_copy(update={"five_hour_percent": 0.0, "fable_percent": 33.0})
    add_usage_row(connection, "claude", sample)
    assert newest_sample(connection, "claude") == sample


def test_the_prune_keeps_the_kept_period_and_the_day_before(connection: sqlite3.Connection, tmp_path: Path) -> None:
    kept_from = WEEK_START - timedelta(weeks=4)
    day_before = kept_from - timedelta(hours=24)
    add_usage_row(connection, "claude", a_sample(NOW))
    for at in (day_before - timedelta(seconds=1), day_before):
        add_usage_row(connection, "claude", a_sample(at))
        add_usage_row(connection, "claude", FailedRow(at=at + timedelta(microseconds=1), kind="network"))
        add_usage_row(connection, "codex", a_sample(at + timedelta(microseconds=2)))
        insert(connection, "usage_attributions", attribution(f"msg-{at.isoformat()}", at))
    for ended_at in (kept_from - timedelta(seconds=1), kept_from, None):
        insert(connection, "launch_blocks", block(day_before, ended_at))
    transcript = tmp_path / "kept.jsonl"
    transcript.write_text("")
    for path in (transcript, tmp_path / "gone.jsonl"):
        insert(connection, "usage_cursors", {"path": str(path), "offset": 0})
    prune(connection, SETTINGS.weeks_kept)
    kept_rows = [
        (utc_text(day_before), 0, None),
        (utc_text(day_before + timedelta(microseconds=1)), 1, "network"),
        (utc_text(day_before + timedelta(microseconds=2)), 0, None),
    ]
    assert rows(connection) == [*kept_rows, (utc_text(NOW), 0, None)]
    assert connection.execute("SELECT at FROM usage_attributions").fetchall() == [(utc_text(day_before),)]
    assert oldest_attribution_at(connection) == day_before
    ended = connection.execute("SELECT ended_at FROM launch_blocks ORDER BY id").fetchall()
    assert ended == [(utc_text(kept_from),), (None,)]
    assert connection.execute("SELECT path FROM usage_cursors").fetchall() == [(str(transcript),)]


def test_an_empty_table_of_attribution_rows_has_no_oldest_row(connection: sqlite3.Connection) -> None:
    assert oldest_attribution_at(connection) is None


def test_a_cause_holds_one_open_block_for_each_scope(connection: sqlite3.Connection) -> None:
    insert(connection, "launch_blocks", block(NOW, None))
    insert(connection, "launch_blocks", block(NOW - timedelta(hours=1), NOW - timedelta(minutes=30)))
    with pytest.raises(sqlite3.IntegrityError):
        insert(connection, "launch_blocks", block(NOW + timedelta(minutes=5), None))


def test_the_prune_removes_nothing_while_no_sample_exists(connection: sqlite3.Connection) -> None:
    old = NOW - timedelta(weeks=20)
    add_usage_row(connection, "claude", FailedRow(at=old, kind="network"))
    insert(connection, "usage_attributions", attribution("msg-old", old))
    prune(connection, SETTINGS.weeks_kept)
    assert rows(connection) == [(utc_text(old), 1, "network")]
    assert connection.execute("SELECT count(*) FROM usage_attributions").fetchone() == (1,)


def attribution(message_id: str, at: datetime) -> dict[str, object]:
    return {
        "message_id": message_id,
        "session_id": "session-1",
        "file_created_at": utc_text(at),
        "at": utc_text(at),
        "model": "claude-opus-5-5",
        "cwd": "/src/widget",
        "input": 1,
        "output": 1,
        "cache_write": 0,
        "cache_read": 0,
    }


def block(started_at: datetime, ended_at: datetime | None) -> dict[str, object]:
    """A block of the machine cause `pace`, open while `ended_at` is None."""
    return {
        "cause": "pace",
        "reason": "pace: 1% > 0.7%",
        "started_at": utc_text(started_at),
        "ended_at": None if ended_at is None else utc_text(ended_at),
    }


@pytest.mark.usefixtures("jerusalem_time")
def test_the_sample_command_prints_the_row_and_then_the_gap(turn: FakeTurn, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["usage", "sample"]) == 0
    first = capsys.readouterr().out
    assert first.startswith("sample: at ")
    assert "week 50%, resets 2026-10-01 01:00; no five-hour usage; no Fable limit" in first
    assert main(["usage", "sample"]) == 0
    # Each call reads the wall clock, so a loaded run can put whole seconds between the two calls.
    # test_a_call_within_the_shortest_gap_of_the_newest_row_writes_no_row checks the seconds on a fixed time.
    second = capsys.readouterr().out
    assert re.fullmatch(r"no call: the newest row is \d+ s old, under the shortest gap of 240 s\n", second)
    assert len(turn.calls) == 1


@pytest.mark.usefixtures("jerusalem_time")
def test_the_show_command_prints_each_vendor_s_sample_its_week_and_the_failed_row_after_it(
    connection: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["usage", "show"]) == 0
    empty = ["  no sample yet", "  no failed row"]
    assert capsys.readouterr().out.splitlines() == ["claude:", *empty, "codex:", *empty, "gemini:", *empty]
    now = datetime.now(UTC)
    sample = a_sample(now - timedelta(minutes=12)).model_copy(
        update={"five_hour_percent": 2.0, "five_hour_resets_at": WEEK_START, "fable_percent": 33.0}
    )
    add_usage_row(connection, "claude", sample)
    add_usage_row(connection, "claude", FailedRow(at=now - timedelta(minutes=2), kind="rate_limited"))
    add_usage_row(connection, "codex", a_sample(now - timedelta(minutes=30), percent=87.0))
    gemini_at = now - timedelta(minutes=5)
    add_usage_row(connection, "gemini", a_sample(gemini_at - timedelta(minutes=5), percent=99.0, group="Gemini Models"))
    add_usage_rows(
        connection,
        "gemini",
        [
            a_sample(gemini_at, percent=4.0, group="Gemini Models"),
            a_sample(gemini_at, percent=100.0, group="Gemini 4 Argon"),
        ],
    )
    assert main(["usage", "show"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "claude:"
    assert lines[1].startswith("  newest sample: at ")
    assert lines[1].endswith(
        "week 50%, resets 2026-10-01 01:00; five-hour 2%, resets 2026-09-24 01:00; Fable 33%, 12 minutes old"
    )
    assert lines[2] == "  the week: from 2026-09-24 01:00 to 2026-10-01 01:00"
    assert lines[3].startswith("  newest failed row after it: rate_limited at ")
    assert lines[4] == "codex:"
    assert lines[5].endswith("week 87%, resets 2026-10-01 01:00; no five-hour usage, 30 minutes old")
    assert lines[6:8] == ["  the week: from 2026-09-24 01:00 to 2026-10-01 01:00", "  no failed row after it"]
    assert lines[8] == "gemini:"
    assert lines[9].startswith("  Gemini 4 Argon: newest sample: at ")
    assert lines[9].endswith("week 100%, resets 2026-10-01 01:00; no five-hour usage, 5 minutes old")
    assert lines[10] == "  Gemini 4 Argon: the week: from 2026-09-24 01:00 to 2026-10-01 01:00"
    assert lines[11].endswith("week 4%, resets 2026-10-01 01:00; no five-hour usage, 5 minutes old")
    assert lines[12:] == [
        "  Gemini Models: the week: from 2026-09-24 01:00 to 2026-10-01 01:00",
        "  no failed row after it",
    ]


@pytest.mark.usefixtures("jerusalem_time")
@pytest.mark.parametrize("jitter", [-0.6, 0.4], ids=["before-the-minute", "after-the-minute"])
def test_the_show_command_prints_the_window_starts_and_resets_at_the_nearest_minute(
    connection: sqlite3.Connection, capsys: pytest.CaptureFixture[str], jitter: float
) -> None:
    moved = timedelta(seconds=jitter)
    sample = a_sample(datetime.now(UTC)).model_copy(
        update={
            "window_started_at": WEEK_START + moved,
            "seven_day_resets_at": WEEK_START + timedelta(weeks=1) + moved,
            "five_hour_percent": 2.0,
            "five_hour_resets_at": WEEK_START + timedelta(hours=5) + moved,
        }
    )
    add_usage_row(connection, "claude", sample)
    assert main(["usage", "show"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "week 50%, resets 2026-10-01 01:00; five-hour 2%, resets 2026-09-24 06:00" in lines[1]
    assert lines[2] == "  the week: from 2026-09-24 01:00 to 2026-10-01 01:00"
