"""The attribution tailer: the read of a transcript from an
offset, the store of its rows and its cursor in one transaction, `yesmerge usage attribute` and its
run in a pass. Also the role rule and the work-item rule: which role a
session plays, and which work item spent a row's tokens."""

import json
import os
import re
import sqlite3
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import response_line
from runner_error_lines import runner_errors
from sample_rows import T0, T1, insert

from yesmerge.cli import main
from yesmerge.cli.usage import LONGEST_BASH_SPAN, attribute_transcripts, attribution_now
from yesmerge.domain.attribution import HEADLESS_ENTRYPOINT, Attribution, SessionLinks
from yesmerge.domain.turn_end import turn_end_line
from yesmerge.models import YesMergeError
from yesmerge.models.usage import (
    AnsweredInput,
    BashSpan,
    FailedRow,
    InputKind,
    Sample,
    TokenCounts,
    ToolCall,
    TranscriptRead,
    UsageAttribution,
    UsageCursor,
)
from yesmerge.models.work import AcquiredBy, Lease, WorkItem
from yesmerge.origins import claude, transcripts
from yesmerge.origins.jsonl import starts_line
from yesmerge.store.rows import fetch_all
from yesmerge.store.usage import (
    add_usage_row,
    bash_spans,
    cursor_offsets,
    store_transcript_read,
)
from yesmerge.store.work import every_lease

WEEK_START = datetime(2026, 9, 24, 1, 0, tzinfo=UTC)
NOW = WEEK_START + timedelta(days=2)
OPUS = "claude-opus-5-5"
WORKTREES = Path("/src/widget-worktrees")
#: The creation time of every transcript of a test, unless the test sets its own.
CREATED = WEEK_START - timedelta(days=1)


def counts(output: int) -> TokenCounts:
    return TokenCounts(input=1, output=output, cache_write=10, cache_read=100)


def line(message_id: str, at: datetime, output: int = 5, session: str = "s-1", model: str = OPUS) -> str:  # noqa: PLR0913
    """One response record, as the CLI writes it, in the session `session`."""
    return json.dumps(json.loads(response_line(message_id, model, at, counts(output))) | {"sessionId": session})


def write(path: Path, lines: Sequence[str], tail: str = "") -> Path:
    """Append `lines`, each ending its line, and then `tail`, a line the CLI has only partly written. Each
    line ends with `\n` alone, as the CLI writes it on every platform."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as transcript:
        transcript.write("".join(f"{text}\n" for text in lines) + tail)
    return path


def row(message_id: str, at: datetime, output: int = 5, **fields: object) -> UsageAttribution:
    values: dict[str, object] = {
        "message_id": message_id,
        "session_id": "s-1",
        "file_created_at": CREATED,
        "at": at,
        "model": OPUS,
        "cwd": "/src/widget",
        "input": 1,
        "output": output,
        "cache_write": 10,
        "cache_read": 100,
        "answered": (),
        "called": (),
    }
    return UsageAttribution.model_validate(values | fields)


def stored(connection: sqlite3.Connection) -> list[UsageAttribution]:
    return fetch_all(connection, UsageAttribution, "SELECT * FROM usage_attributions ORDER BY message_id")


@pytest.fixture
def created(claude_home: Path, monkeypatch: pytest.MonkeyPatch) -> dict[Path, datetime]:
    """The creation time of each transcript, `CREATED` unless a test names another. The creation
    time of a file cannot be set, and Linux does not report one. The fixture depends on
    `claude_home`, so its replacement of `created_at` comes after the replacement there."""
    times: dict[Path, datetime] = {}

    def created_at(path: Path) -> datetime:
        return times.get(path, CREATED)

    monkeypatch.setattr(transcripts, "created_at", created_at)
    return times


@pytest.fixture
def projects(claude_home: Path) -> Path:
    return claude_home / "projects"


@pytest.fixture
def week(connection: sqlite3.Connection) -> None:
    """A Claude sample of the week that starts at `WEEK_START`."""
    sample = Sample(
        at=NOW,
        seven_day_percent=40,
        seven_day_resets_at=WEEK_START + timedelta(weeks=1),
        window_started_at=WEEK_START,
        five_hour_percent=None,
        five_hour_resets_at=None,
        fable_percent=None,
    )
    add_usage_row(connection, "claude", sample)


@pytest.mark.usefixtures("created")
def test_a_read_keeps_a_row_for_each_record_of_a_response(tmp_path: Path) -> None:
    lines = [
        json.dumps({"type": "user", "uuid": "u-1", "timestamp": NOW.isoformat(), "message": {"content": "go"}}),
        line("msg-A", NOW, output=2),
        line("msg-A", NOW + timedelta(seconds=3), output=180),
        line("msg-B", NOW + timedelta(seconds=9)),
        line("msg-A", NOW + timedelta(seconds=1), output=90),
        line("api-error", NOW, model=transcripts.SYNTHETIC_MODEL),
        json.dumps({"type": "assistant", "sessionId": "s-1"}),
    ]
    path = write(tmp_path / "s-1.jsonl", lines, tail=line("msg-C", NOW)[:40])
    read = transcripts.read_responses(path, 0, None, turn_end_line)
    assert read == TranscriptRead(
        responses=[
            row("msg-A", NOW, output=2, answered=[{"kind": "message", "at": NOW, "label": "", "call_id": None}]),
            row("msg-A", NOW + timedelta(seconds=3), output=180),
            row("msg-B", NOW + timedelta(seconds=9)),
            row("msg-A", NOW + timedelta(seconds=1), output=90),
        ],
        offset=path.stat().st_size - 40,
    )


@pytest.mark.usefixtures("created")
def test_a_read_starts_at_its_offset_and_leaves_out_the_records_before_since(tmp_path: Path) -> None:
    path = write(tmp_path / "s-1.jsonl", [line("msg-A", NOW)])
    start = path.stat().st_size
    write(path, [line("msg-B", WEEK_START - timedelta(seconds=1)), line("msg-C", WEEK_START)])
    assert transcripts.read_responses(path, start, WEEK_START, turn_end_line).responses == [row("msg-C", WEEK_START)]
    assert transcripts.read_responses(path, path.stat().st_size, None, turn_end_line) == TranscriptRead(
        responses=[], offset=path.stat().st_size
    )


@pytest.mark.usefixtures("created")
def test_a_read_never_starts_the_next_read_at_a_response_older_than_since(tmp_path: Path) -> None:
    typed = json.dumps({"type": "user", "uuid": "u-1", "timestamp": NOW.isoformat(), "message": {"content": "go"}})
    path = write(tmp_path / "s-1.jsonl", [line("msg-A", WEEK_START - timedelta(seconds=1))])
    input_start = path.stat().st_size
    write(path, [typed])
    assert transcripts.read_responses(path, 0, WEEK_START, turn_end_line) == TranscriptRead(
        responses=[], offset=input_start
    )


@pytest.mark.usefixtures("created")
def test_a_result_between_two_records_older_than_since_is_read_once(tmp_path: Path) -> None:
    old = WEEK_START - timedelta(seconds=2)
    result = {
        "type": "user",
        "uuid": "u-1",
        "timestamp": old.isoformat(),
        "message": {"content": [{"type": "tool_result", "tool_use_id": "t-1"}]},
    }
    path = write(tmp_path / "s-1.jsonl", [line("msg-A", old), json.dumps(result), line("msg-A", old)])
    assert transcripts.read_responses(path, 0, WEEK_START, turn_end_line) == TranscriptRead(
        responses=[], offset=path.stat().st_size
    )


@pytest.mark.parametrize(("offset", "starts"), [(0, True), (4, True), (2, False), (6, False), (9, False)])
def test_an_offset_starts_a_line_at_the_start_of_the_file_and_after_a_newline(
    tmp_path: Path, offset: int, starts: bool
) -> None:
    assert starts_line(write(tmp_path / "s-1.jsonl", ["abc", "de"]), offset) is starts


@pytest.mark.usefixtures("created")
def test_an_unreadable_line_after_an_offset_names_the_file_and_the_line(tmp_path: Path) -> None:
    path = write(tmp_path / "s-1.jsonl", [line("msg-A", NOW)])
    start = path.stat().st_size
    write(path, [line("msg-B", NOW), "not json"])
    with pytest.raises(YesMergeError, match=f"{re.escape(str(path))}, line 2 after byte {start}: "):
        transcripts.read_responses(path, start, None, turn_end_line)


@pytest.mark.skipif(not hasattr(os.stat_result, "st_birthtime"), reason="this system reports no creation time")
def test_the_creation_time_of_a_file_is_when_it_was_written_first(tmp_path: Path) -> None:
    before = datetime.now(UTC) - timedelta(seconds=1)
    path = write(tmp_path / "s-1.jsonl", [])
    assert before <= transcripts.created_at(path) <= datetime.now(UTC)


MODIFIED = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
TITLE_LINE = json.dumps({"type": "custom-title", "customTitle": "Fix the gate"})


def status_without_a_creation_time(path: Path) -> SimpleNamespace:
    """The status of a file on a file system that records no creation time, as on Linux."""
    return SimpleNamespace(st_mtime=MODIFIED.timestamp())


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (
            [
                TITLE_LINE,
                json.dumps({"timestamp": "2026-12-01T10:00:00Z", "cwd": "/src"}),
                json.dumps({"timestamp": "2026-12-01T11:00:00Z"}),
            ],
            datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
        ),
        ([TITLE_LINE], MODIFIED),
    ],
    ids=["the-first-timed-line", "no-timed-line"],
)
def test_without_a_creation_time_a_transcript_was_created_at_its_first_timed_line(  # noqa: PLR0913 -- two fixtures and the two values of a case, which a model of the case would only rename
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: list[str], expected: datetime
) -> None:
    path = write(tmp_path / "s-1.jsonl", lines)
    monkeypatch.setattr(Path, "stat", status_without_a_creation_time)
    assert transcripts.created_at(path) == expected


def test_a_record_with_a_later_time_replaces_the_counts_and_an_older_file_replaces_the_session(
    connection: sqlite3.Connection, tmp_path: Path
) -> None:
    path = tmp_path / "s-2.jsonl"
    first = row("msg-A", NOW, output=2, session_id="s-2", cwd="/src/moved", file_created_at=CREATED)
    store_transcript_read(connection, path, lambda offset: TranscriptRead(responses=[first], offset=100))
    older_file = row("msg-A", NOW - timedelta(seconds=1), output=1, file_created_at=CREATED - timedelta(hours=1))
    later_record = row("msg-A", NOW + timedelta(seconds=2), output=180, session_id="s-3", cwd="/src/third")
    offsets: list[int | None] = []

    def read(offset: int | None) -> TranscriptRead:
        offsets.append(offset)
        return TranscriptRead(responses=[older_file, later_record], offset=250)

    assert store_transcript_read(connection, path, read) == 2
    assert offsets == [100]
    expected = row("msg-A", NOW + timedelta(seconds=2), output=180, file_created_at=CREATED - timedelta(hours=1))
    assert stored(connection) == [expected]
    store_transcript_read(connection, path, read)
    assert stored(connection) == [expected]
    assert cursor_offsets(connection) == {path: 250}


def test_the_upsert_keeps_the_first_answered_merges_the_calls_and_keeps_a_turn_end_line(
    connection: sqlite3.Connection, tmp_path: Path
) -> None:
    path = tmp_path / "s-1.jsonl"
    typed = {"kind": "message", "at": NOW, "label": "", "call_id": None}
    result = {"kind": "result", "at": NOW + timedelta(seconds=2), "label": "", "call_id": "toolu_A"}
    first = row("msg-A", NOW, answered=[typed], called=[{"id": "toolu_A", "label": "Bash", "background": False}])
    second = row(
        "msg-A",
        NOW + timedelta(seconds=3),
        answered=[result],
        called=[{"id": "toolu_B", "label": "Read", "background": True}],
        turn_end="GATE: done",
    )
    reads = [
        TranscriptRead(responses=[first], offset=100, title="first", entrypoint="sdk-cli"),
        TranscriptRead(responses=[first, second], offset=250, entrypoint="claude-desktop"),
        TranscriptRead(responses=[second, first], offset=250, title="backlog/1979"),
    ]
    for read in reads[:2]:
        store_transcript_read(connection, path, lambda offset, read=read: read)
    expected = second.model_copy(
        update={"answered": first.answered, "called": (*(first.called or ()), *(second.called or ()))}
    )
    assert stored(connection) == [expected]
    store_transcript_read(connection, path, lambda offset: reads[2])
    assert stored(connection) == [expected]
    assert fetch_all(connection, UsageCursor, "SELECT * FROM usage_cursors") == [
        UsageCursor(path=str(path), offset=250, title="backlog/1979", entrypoint="sdk-cli")
    ]


def test_a_read_that_fails_writes_no_row_and_no_offset(connection: sqlite3.Connection, tmp_path: Path) -> None:
    path = tmp_path / "s-1.jsonl"
    store_transcript_read(connection, path, lambda offset: TranscriptRead(responses=[row("msg-A", NOW)], offset=100))

    def fail(offset: int | None) -> TranscriptRead:
        connection.execute('UPDATE usage_cursors SET "offset" = 0')
        raise YesMergeError("a record this YesMerge cannot read")

    with pytest.raises(YesMergeError):
        store_transcript_read(connection, path, fail)
    assert cursor_offsets(connection) == {path: 100}
    assert stored(connection) == [row("msg-A", NOW)]


def test_the_tailer_reads_nothing_while_no_claude_sample_exists(connection: sqlite3.Connection, projects: Path) -> None:
    write(projects / "-src-widget" / "s-1.jsonl", [line("msg-A", NOW)])
    add_usage_row(connection, "claude", FailedRow(at=NOW, kind="network"))
    assert attribute_transcripts(connection) == "no transcript read: no sample names the start of the week yet"
    assert stored(connection) == []


@pytest.mark.usefixtures("week")
def test_the_tailer_reads_the_new_lines_of_each_transcript_that_grew(
    connection: sqlite3.Connection, projects: Path, created: dict[Path, datetime]
) -> None:
    session = write(projects / "-src-widget" / "s-1.jsonl", [line("old", WEEK_START - timedelta(hours=1))])
    subagent = write(projects / "-src-widget" / "s-1" / "subagents" / "agent-a.jsonl", [line("msg-A", NOW)])
    untouched = write(projects / "-src-widget" / "s-0.jsonl", [line("before", WEEK_START - timedelta(days=2))])
    week_start = WEEK_START.timestamp()
    os.utime(untouched, (week_start - 1, week_start - 1))
    assert attribute_transcripts(connection) == "transcripts read: 2, response records: 1"
    assert set(cursor_offsets(connection)) == {session, subagent}

    write(session, [line("msg-B", WEEK_START - timedelta(minutes=1))], tail=line("msg-C", NOW)[:30])
    resumed = projects / "-src-moved" / "s-2.jsonl"
    created[resumed] = CREATED + timedelta(hours=1)
    write(resumed, [line("msg-A", NOW, session="s-2"), line("msg-D", NOW, session="s-2")])
    assert attribute_transcripts(connection) == "transcripts read: 2, response records: 3"
    assert [found.message_id for found in stored(connection)] == ["msg-A", "msg-B", "msg-D"]
    assert {found.message_id: found.session_id for found in stored(connection)}["msg-A"] == "s-1"
    assert cursor_offsets(connection)[session] == session.stat().st_size - 30
    assert attribute_transcripts(connection) == "transcripts read: 1, response records: 0"


@pytest.mark.usefixtures("week", "created")
def test_a_transcript_written_again_is_read_from_its_start_and_an_unreadable_one_stops_no_other(
    connection: sqlite3.Connection, projects: Path
) -> None:
    rewritten = write(projects / "-src-widget" / "s-1.jsonl", [line("msg-A", NOW), line("msg-B", NOW)])
    attribute_transcripts(connection)
    rewritten.write_text(f"{line('msg-C', WEEK_START - timedelta(hours=1))}\n", encoding="utf-8")
    broken = write(projects / "-src-widget" / "s-2.jsonl", ["not json"])
    lines = attribute_transcripts(connection).splitlines()
    assert lines[0] == "transcripts read: 1, response records: 1"
    assert lines[1].startswith(f"not read: {broken}, line 1: ")
    assert [found.message_id for found in stored(connection)] == ["msg-A", "msg-B", "msg-C"]
    [(project, error, level)] = runner_errors()
    assert (project, level) == (None, "ERROR")
    assert error.startswith(f"the tailer could not read a transcript: {broken}, line 1: ")
    assert set(cursor_offsets(connection)) == {rewritten}


@pytest.mark.usefixtures("week", "created")
def test_a_transcript_written_again_whose_offset_falls_inside_a_line_is_read_from_its_start(
    connection: sqlite3.Connection, projects: Path
) -> None:
    rewritten = write(projects / "-src-widget" / "s-1.jsonl", [line("msg-A", NOW)])
    attribute_transcripts(connection)
    rewritten.write_text(f"{line('msg-A', NOW, output=50)}\n{line('msg-B', NOW)}\n", encoding="utf-8")
    assert attribute_transcripts(connection) == "transcripts read: 1, response records: 2"
    assert [found.message_id for found in stored(connection)] == ["msg-A", "msg-B"]
    assert cursor_offsets(connection)[rewritten] == rewritten.stat().st_size


@pytest.mark.usefixtures("week", "created")
def test_a_transcript_that_vanished_after_the_listing_stops_no_other_and_logs_no_error(
    connection: sqlite3.Connection, projects: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vanished = projects / "-src-widget" / "s-0.jsonl"
    kept = write(projects / "-src-widget" / "s-1.jsonl", [line("msg-A", NOW)])
    monkeypatch.setattr(transcripts, "every_transcript", lambda: [vanished, kept])
    lines = attribute_transcripts(connection).splitlines()
    assert lines[0] == "transcripts read: 1, response records: 1"
    assert lines[1] == f"vanished before the read: {vanished}"
    assert set(cursor_offsets(connection)) == {kept}
    assert runner_errors() == []


@pytest.mark.usefixtures("week", "created")
def test_yesmerge_usage_attribute_prints_what_it_read(
    connection: sqlite3.Connection, projects: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(projects / "-src-widget" / "s-1.jsonl", [line("msg-A", NOW)])
    assert main(["usage", "attribute"]) == 0
    assert capsys.readouterr().out == "transcripts read: 1, response records: 1\n"


def lease(session: str, item: int, acquired_by: AcquiredBy, start: datetime, end: datetime | None) -> Lease:  # noqa: PLR0913
    return Lease(
        id=item * 10,
        work_item_id=item,
        session_id=session,
        acquired_by=acquired_by,
        started_at=start,
        ended_at=end,
        end_reason=None,
    )


def item(item_id: int, branch: str, start: datetime, end: datetime | None) -> WorkItem:  # noqa: PLR0913
    outcome = None if end is None else "completed"
    return WorkItem(
        id=item_id,
        project_id=1,
        branch=branch,
        pr_number=None,
        started_at=start,
        closed_at=end,
        outcome=outcome,
        usage=None,
    )


HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)
JOBS = Path("/jobs")
CHECKOUT = Path("/src/widget")
#: The worker's Bash call from 50 to 40 minutes before `NOW`, and the desk session's call from 45
#: to 30 minutes before.
SPANS = (
    BashSpan(
        session_id="worker",
        cwd="/elsewhere",
        started_at=NOW - 50 * MINUTE,
        ended_at=NOW - 40 * MINUTE,
        label="Bash: run the tests",
        background=False,
    ),
    BashSpan(
        session_id="desk",
        cwd="/elsewhere",
        started_at=NOW - 45 * MINUTE,
        ended_at=NOW - 30 * MINUTE,
        label="Bash",
        background=True,
    ),
)
ATTRIBUTION = Attribution.of(
    reviewed_items={"reviewer": 7},
    leases=[
        lease("reviewer", 3, "human", NOW - HOUR, None),
        lease("worker", 1, "runner", NOW - HOUR, NOW),
        lease("worker", 2, "resume", NOW, None),
        lease("resumed", 2, "resume", NOW - HOUR, None),
        lease("desk", 3, "human", NOW - HOUR, NOW),
        Lease(
            id=99, work_item_id=1, session_id=None, acquired_by="runner", started_at=NOW, ended_at=None, end_reason=None
        ),
    ],
    work_items=[
        item(4, "plan/T1", NOW - 3 * HOUR, NOW - HOUR),
        item(5, "plan/T1", NOW - HOUR, None),
        item(6, "plan", NOW - 3 * HOUR, None),
        item(8, "backlog/9", NOW - 3 * HOUR, NOW - 2 * HOUR),
        item(9, "backlog/9", NOW - HOUR, None),
    ],
    worktrees_folders={1: WORKTREES},
    links=SessionLinks(
        jobs_root=JOBS,
        challenge_items={"challenger": 6},
        titles={"named": "backlog/9", "plain-named": "plan"},
        headless_starts={
            "test-run": NOW - 2 * HOUR,
            "spanned": NOW - 50 * MINUTE,
            "doubly-spanned": NOW - 42 * MINUTE,
            "late": NOW - 40 * MINUTE,
            "unspanned": NOW - 10 * MINUTE,
        },
        bash_spans=SPANS,
        checkouts={1: CHECKOUT},
    ),
)


@pytest.mark.parametrize(
    ("session", "role"),
    [
        ("reviewer", "review"),
        ("worker", "worker"),
        ("resumed", "worker"),
        ("desk", "human"),
        ("unknown", "human"),
        ("challenger", "human"),
        ("spanned", "human"),
    ],
)
def test_the_role_of_a_session_is_the_first_rule_that_matches(session: str, role: str) -> None:
    assert ATTRIBUTION.role(session) == role


@pytest.mark.parametrize(
    ("session", "at", "cwd", "work_item"),
    [
        ("reviewer", NOW + 5 * HOUR, "/elsewhere", 7),
        ("worker", NOW - HOUR, "/elsewhere", 1),
        ("worker", NOW, f"{WORKTREES}/plan", 2),
        ("desk", NOW, "/elsewhere", None),
        ("unknown", NOW - 2 * HOUR, f"{WORKTREES}/plan/T1/src", 4),
        ("unknown", NOW - HOUR, f"{WORKTREES}/plan/T1", 5),
        ("unknown", NOW, f"{WORKTREES}/plan/docs", 6),
        ("unknown", NOW - 4 * HOUR, f"{WORKTREES}/plan/T1", None),
        ("unknown", NOW, str(WORKTREES), None),
        ("challenger", NOW, "/elsewhere", 6),
        ("named", NOW, f"{CHECKOUT}/src", 9),
        ("named", NOW - 90 * MINUTE, str(CHECKOUT), 8),
        ("named", NOW - 4 * HOUR, str(CHECKOUT), None),
        ("named", NOW, "/elsewhere", None),
        ("plain-named", NOW, str(CHECKOUT), None),
        ("test-run", NOW - 30 * MINUTE, f"{JOBS}/worker/tmp", 1),
        ("test-run", NOW + HOUR, f"{JOBS}/worker/tmp", 2),
        ("test-run", NOW, f"{JOBS}/stranger/tmp", None),
        ("test-run", NOW, str(JOBS), None),
        ("unknown", NOW - 30 * MINUTE, f"{JOBS}/worker/tmp", None),
        ("spanned", NOW + 5 * HOUR, "/elsewhere", 1),
        ("doubly-spanned", NOW, "/elsewhere", None),
        ("late", NOW, "/elsewhere", 3),
        ("unspanned", NOW, "/elsewhere", None),
    ],
    ids=[
        "review-run",
        "lease-start",
        "lease-end-is-the-next-lease",
        "outside",
        "folder-below-the-worktree",
        "folder-at-the-close-is-the-next-item",
        "shorter-branch",
        "no-item-open",
        "worktrees-folder-itself",
        "run-of-the-direction-check",
        "title-in-the-primary-checkout",
        "title-before-the-newer-item",
        "title-before-every-item",
        "title-outside-every-project",
        "title-of-no-backlog-branch",
        "job-folder-of-a-worker",
        "job-folder-at-the-next-lease",
        "job-folder-of-no-known-session",
        "the-folder-of-the-job-folders",
        "job-folder-of-a-session-that-is-not-headless",
        "first-input-in-the-bash-call-of-one-item",
        "first-input-in-the-bash-calls-of-two-items",
        "a-bash-call-leaves-out-its-end",
        "first-input-in-no-bash-call",
    ],
)
def test_the_work_item_of_a_row_is_the_first_rule_that_matches(  # noqa: PLR0913
    session: str, at: datetime, cwd: str, work_item: int | None
) -> None:
    assert ATTRIBUTION.work_item(row("msg-A", at, session_id=session, cwd=cwd)) == work_item


@pytest.mark.parametrize(
    ("path", "session"),
    [("/p/-src-widget/s-1.jsonl", "s-1"), ("/p/-src-widget/s-1/subagents/agent-a1.jsonl", None)],
    ids=["own-transcript", "subagent-transcript"],
)
def test_the_session_of_a_transcript_is_its_file_name_unless_a_subagent_wrote_it(
    path: str, session: str | None
) -> None:
    assert transcripts.session_of(Path(path)) == session


def test_the_rules_read_the_runs_the_cursors_and_the_bash_spans_of_the_database(
    connection: sqlite3.Connection,
) -> None:
    start = datetime.fromisoformat(T0)
    for table, values in (
        (
            "work_items",
            {
                "id": 2,
                "project_id": 1,
                "branch": "backlog/9",
                "started_at": T0,
                "closed_at": T1,
                "outcome": "completed",
            },
        ),
        ("work_items", {"id": 3, "project_id": 1, "branch": "backlog/9", "started_at": T1}),
        ("leases", {"id": 1, "work_item_id": 1, "session_id": "worker-a1", "acquired_by": "runner", "started_at": T0}),
        ("challenges", challenge_run("challenger", kind="file", issue=9, answer="keep", report="a report")),
        ("challenges", challenge_run(None, kind="file", issue=9, answer="keep", report="a report")),
        ("challenges", challenge_run("orphan-challenger", kind="file", issue=77, answer="keep", report="a report")),
        (
            "failed_challenge_runs",
            challenge_run("failed-challenger", kind="pr", work_item_id=1, signal="failed-fixes", failure="timeout"),
        ),
    ):
        insert(connection, table, values)
    later = start + 2 * HOUR
    background_call = ToolCall(id="call-2", label="Bash: run the suite", background=True)
    for session, entrypoint, title, responses in (
        (
            "worker-a1",
            "cli",
            None,
            [
                row("w-1", later, called=(ToolCall(id="call-1", label="Bash: run the tests", background=False),)),
                row("w-2", later + 10 * MINUTE, answered=(answer("result", later + 10 * MINUTE, "call-1"),)),
                row("w-3", later + HOUR, called=(background_call,)),
                row("w-4", later + HOUR + MINUTE, answered=(answer("result", later + HOUR, "call-2"),)),
                row(
                    "w-5",
                    later + HOUR + 20 * MINUTE,
                    answered=(answer("notification", later + HOUR + 20 * MINUTE, "call-2"),),
                ),
            ],
        ),
        (
            "spanned",
            HEADLESS_ENTRYPOINT,
            None,
            [row("h-1", later + 11 * MINUTE, answered=(answer("message", later + 5 * MINUTE, None),))],
        ),
        ("spanned-in-background", HEADLESS_ENTRYPOINT, None, [row("h-2", later + HOUR + 15 * MINUTE)]),
        ("in-job", HEADLESS_ENTRYPOINT, None, [row("h-3", later, cwd=str(claude.JOBS_ROOT / "worker-a" / "tmp"))]),
        ("challenger", HEADLESS_ENTRYPOINT, None, [row("c-1", later)]),
        ("failed-challenger", HEADLESS_ENTRYPOINT, None, [row("c-2", later)]),
        ("orphan-challenger", "cli", None, [row("c-3", later)]),
        ("named", "cli", "backlog/9", [row("n-1", later)]),
    ):
        read = TranscriptRead(
            responses=[response.model_copy(update={"session_id": session}) for response in responses],
            offset=0,
            title=title,
            entrypoint=entrypoint,
        )
        store_transcript_read(connection, Path(f"/p/-src-widget/{session}.jsonl"), taken(read))
    attribution = attribution_now(connection, every_lease(connection), start)
    assert {response.session_id: attribution.work_item(response) for response in stored(connection)} == {
        "worker-a1": 1,
        "spanned": 1,
        "spanned-in-background": 1,
        "in-job": 1,
        "challenger": 3,
        "failed-challenger": 1,
        "orphan-challenger": None,
        "named": 3,
    }
    spans = sorted(
        (span.label, span.background, span.ended_at - span.started_at) for span in attribution.links.bash_spans
    )
    assert spans == [("Bash: run the suite", True, 20 * MINUTE), ("Bash: run the tests", False, 10 * MINUTE)]


def challenge_run(session: str | None, **fields: object) -> dict[str, object]:
    """A row of `challenges` or `failed_challenge_runs` of project 1 by `session`."""
    times = {"started_at": T0, "ended_at": T1, "recorded_at": T1}
    return {"project_id": 1, "model": OPUS, "session_id": session} | times | fields


def answer(kind: InputKind, at: datetime, call_id: str | None) -> AnsweredInput:
    return AnsweredInput(kind=kind, at=at, label="", call_id=call_id)


def taken(read: TranscriptRead) -> Callable[[int | None], TranscriptRead]:
    """A read of a transcript that takes `read` from any offset."""
    return lambda _: read


SPANNED_AT = datetime.fromisoformat(T0)
#: The two Bash calls of the span tests, each with its call row and its answer row.
FIRST_CALL = (
    row("w-1", SPANNED_AT, called=(ToolCall(id="call-1", label="Bash: run the tests", background=False),)),
    row("w-2", SPANNED_AT + MINUTE, answered=(answer("result", SPANNED_AT + MINUTE, "call-1"),)),
)
SECOND_CALL = (
    row("w-3", SPANNED_AT + HOUR, called=(ToolCall(id="call-2", label="Bash: run the suite", background=False),)),
    row("w-4", SPANNED_AT + 2 * HOUR, answered=(answer("result", SPANNED_AT + 2 * HOUR, "call-2"),)),
)


def store_responses(connection: sqlite3.Connection, responses: Sequence[UsageAttribution]) -> None:
    read = TranscriptRead(responses=list(responses), offset=0)
    store_transcript_read(connection, Path("/p/-src-widget/s-1.jsonl"), taken(read))


def span_folders(spans: Sequence[BashSpan]) -> list[tuple[str, str]]:
    return sorted((span.label, span.cwd) for span in spans)


@pytest.mark.parametrize(
    ("since", "folders"),
    [
        (SPANNED_AT, [("Bash: run the suite", "/src/widget"), ("Bash: run the tests", "/src/widget")]),
        (SPANNED_AT + MINUTE, [("Bash: run the suite", "/src/widget")]),
        (SPANNED_AT + 2 * HOUR, []),
    ],
    ids=["both-calls", "the-later-call", "no-call"],
)
def test_the_bash_spans_are_those_of_the_calls_at_or_after_the_start(
    connection: sqlite3.Connection, since: datetime, folders: list[tuple[str, str]]
) -> None:
    store_responses(connection, (*FIRST_CALL, *SECOND_CALL))
    assert span_folders(bash_spans(connection, since)) == folders


@pytest.mark.parametrize(
    ("since", "labels"),
    [(SPANNED_AT + LONGEST_BASH_SPAN, ["Bash: run the tests"]), (SPANNED_AT + LONGEST_BASH_SPAN + MINUTE, [])],
    ids=["a-call-a-day-before", "a-call-over-a-day-before"],
)
def test_the_work_item_rule_reads_the_bash_spans_of_the_day_before_its_rows(
    connection: sqlite3.Connection, since: datetime, labels: list[str]
) -> None:
    store_responses(connection, FIRST_CALL)
    assert [span.label for span in attribution_now(connection, [], since).links.bash_spans] == labels
