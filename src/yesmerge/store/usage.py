"""The sample store: the rows of `usage_samples`, which hold the samples and the failed rows of
each vendor, the launch blocks, and the prune of the four usage tables. Every read and every write
of `usage_samples` but the prune names its vendor, so a Codex row never stands in for a Claude
sample. Also the attribution rows and the cursor rows of the tailer, and the Bash spans."""

import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path

from yesmerge.models.usage import (
    BASH_TOOL,
    TOOL_LABEL_SEPARATOR,
    BashSpan,
    FailedRow,
    FailureKind,
    LaunchBlock,
    LaunchBlockScope,
    Sample,
    SampledVendor,
    TokenCounts,
    TranscriptRead,
    UsageAttribution,
    UsageByModel,
    UsageCursor,
)
from yesmerge.store.rows import fetch_all, fetch_one, utc_text
from yesmerge.store.transaction import write_transaction

#: The kinds of failed row that join the streak of the wait.
STREAK_KINDS: frozenset[FailureKind] = frozenset({"rate_limited", "network", "token_expired", "command_failed"})
#: The samples, the failed rows and the attributions also keep the day before the kept period.
DAY_BEFORE_THE_KEPT_PERIOD = timedelta(hours=24)
# SQLite computes every expression of the update from the row as it was before the update. The
# first record of a message that the import writes gives `answered`. `called` gains each call of a
# later record by its id, in the order of the records.
_UPSERT_ATTRIBUTION = """
INSERT INTO usage_attributions
    (message_id, session_id, file_created_at, "at", model, cwd, input, output, cache_write, cache_read,
     answered, called, agent_id, turn_end)
VALUES
    (:message_id, :session_id, :file_created_at, :at, :model, :cwd, :input, :output, :cache_write, :cache_read,
     :answered, :called, :agent_id, :turn_end)
ON CONFLICT (message_id) DO UPDATE SET
    answered = coalesce(answered, excluded.answered),
    called = iif(called IS NULL, excluded.called, (
        SELECT json_group_array(json(calls.value)) FROM (
            SELECT 0 AS part, key, value FROM json_each(usage_attributions.called)
            UNION ALL
            SELECT 1, key, value FROM json_each(excluded.called)
            WHERE value ->> 'id' NOT IN (SELECT value ->> 'id' FROM json_each(usage_attributions.called))
            ORDER BY part, key
        ) AS calls
    )),
    agent_id = coalesce(agent_id, excluded.agent_id),
    turn_end = coalesce(excluded.turn_end, turn_end),
    "at" = max("at", excluded."at"),
    input = iif(excluded."at" > "at", excluded.input, input),
    output = iif(excluded."at" > "at", excluded.output, output),
    cache_write = iif(excluded."at" > "at", excluded.cache_write, cache_write),
    cache_read = iif(excluded."at" > "at", excluded.cache_read, cache_read),
    file_created_at = min(file_created_at, excluded.file_created_at),
    session_id = iif(excluded.file_created_at < file_created_at, excluded.session_id, session_id),
    cwd = iif(excluded.file_created_at < file_created_at, excluded.cwd, cwd)
"""
# A call's label is the name of its tool, or the name, the separator and a hint. The placeholders
# are the name of the Bash tool, the separator and the earliest time of a call's response. The
# answer of a call in the background is the notification that names it, because its result only says
# that the call started. An answer comes after its call, so the answers read from the same time.
# Both parts are MATERIALIZED, so that SQLite parses the JSON of each row once and joins the parts by
# an index. Without it, SQLite parsed the calls of each response again for each answer of its session,
# which took a minute on 100,000 rows.
_BASH_SPANS = """
WITH calls AS MATERIALIZED (
    SELECT response.session_id, response.cwd, response."at" AS started_at, call.value ->> 'id' AS call_id,
        call.value ->> 'label' AS label, coalesce(call.value ->> 'background', 0) AS background,
        call.value ->> 'command' AS command,
        iif(call.value ->> 'background', 'notification', 'result') AS answer_kind
    FROM usage_attributions AS response, json_each(response.called) AS call
    WHERE response."at" >= ?3 AND (call.value ->> 'label' = ?1 OR call.value ->> 'label' GLOB ?1 || ?2 || '*')
),
answers AS MATERIALIZED (
    SELECT later.session_id, answer.value ->> 'call_id' AS call_id, answer.value ->> 'kind' AS kind,
        answer.value ->> 'at' AS ended_at
    FROM usage_attributions AS later, json_each(later.answered) AS answer
    WHERE later."at" >= ?3 AND answer.value ->> 'call_id' IS NOT NULL
)
SELECT calls.session_id, calls.cwd, calls.started_at, min(answers.ended_at) AS ended_at, calls.label,
    calls.background, calls.command
FROM calls JOIN answers ON answers.session_id = calls.session_id AND answers.call_id = calls.call_id
    AND answers.kind = calls.answer_kind
GROUP BY calls.session_id, calls.call_id
"""
_SAMPLE_COLUMNS = (
    "at, seven_day_percent, seven_day_resets_at, window_started_at, five_hour_percent, five_hour_resets_at, "
    "fable_percent, model_group"
)
#: The clause of an insert into `usage_samples` that keeps the stored row of the same vendor, group and time.
_KEEP_THE_STORED_ROW = 'ON CONFLICT (vendor, model_group, "at") DO NOTHING'
#: The samples of the vendor of the one placeholder, without the failed rows.
_SAMPLES = f"SELECT {_SAMPLE_COLUMNS} FROM usage_samples WHERE vendor = ? AND failed = 0"


def add_usage_row(connection: sqlite3.Connection, vendor: SampledVendor, row: Sample | FailedRow) -> None:
    """Write the sample, or the failed row, of `vendor`, as `add_usage_rows` says."""
    add_usage_rows(connection, vendor, (row,))


def add_usage_rows(connection: sqlite3.Connection, vendor: SampledVendor, rows: Sequence[Sample | FailedRow]) -> None:
    """Write the samples and the failed rows of `vendor` in one transaction, such as the sample of
    each group of one Gemini reading. A row whose group and time a stored row of `vendor` already
    holds writes nothing, and the stored row stays. Two Claude runs that start in one microsecond,
    such as the two Claude reviewer runs of a round, store their limits at one time, so the run that
    ends second writes no row."""
    with write_transaction(connection):
        for row in rows:
            connection.execute(*_insert_of(vendor, row))


def _insert_of(vendor: SampledVendor, row: Sample | FailedRow) -> tuple[str, tuple[object, ...]]:
    """The statement and the values that write `row` of `vendor`."""
    if isinstance(row, FailedRow):
        sql = f"INSERT INTO usage_samples (vendor, at, failed, kind) VALUES (?, ?, 1, ?) {_KEEP_THE_STORED_ROW}"
        return sql, (vendor, row.at, row.kind)
    sql = (
        f"INSERT INTO usage_samples (vendor, {_SAMPLE_COLUMNS}, failed) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0) "
        f"{_KEEP_THE_STORED_ROW}"
    )
    return sql, (
        vendor,
        row.at,
        row.seven_day_percent,
        row.seven_day_resets_at,
        row.window_started_at,
        row.five_hour_percent,
        row.five_hour_resets_at,
        row.fable_percent,
        row.model_group,
    )


def newest_row_at(connection: sqlite3.Connection, vendor: SampledVendor) -> datetime | None:
    """The time of the newest row of `vendor`, a sample or a failed row. None while it has none."""
    (newest,) = connection.execute("SELECT max(at) FROM usage_samples WHERE vendor = ?", (vendor,)).fetchone()
    return None if newest is None else datetime.fromisoformat(str(newest))


def newest_sample(
    connection: sqlite3.Connection, vendor: SampledVendor, model_group: str | None = None
) -> Sample | None:
    """The newest row of `vendor` that is not a failed row, of the group of models `model_group`, such
    as "Gemini 4 Argon", or of any group when `model_group` is None. None while no such sample
    exists."""
    if model_group is None:
        return fetch_one(connection, Sample, f"{_SAMPLES} ORDER BY at DESC LIMIT 1", (vendor,))
    return fetch_one(
        connection, Sample, f"{_SAMPLES} AND model_group = ? ORDER BY at DESC LIMIT 1", (vendor, model_group)
    )


def newest_reading(connection: sqlite3.Connection, vendor: SampledVendor) -> list[Sample]:
    """The samples of the newest reading of `vendor`, one per group of models, by the name of the
    group. Empty while no sample of `vendor` exists."""
    return fetch_all(
        connection,
        Sample,
        f"{_SAMPLES} AND at = (SELECT max(at) FROM usage_samples WHERE vendor = ? AND failed = 0) ORDER BY model_group",
        (vendor, vendor),
    )


def newest_group_sample(connection: sqlite3.Connection, model_group: str) -> Sample | None:
    """The sample of the group of models `model_group` in the newest Gemini reading. None when no
    reading exists, when a failed row is newer than the newest reading, and when the newest reading
    holds no sample of the group."""
    reading = newest_reading(connection, "gemini")
    if not reading or newest_failure_after(connection, "gemini", reading[0].at) is not None:
        return None
    return next((sample for sample in reading if sample.model_group == model_group), None)


def failures_after(connection: sqlite3.Connection, vendor: SampledVendor, after: datetime | None) -> list[FailedRow]:
    """The failed rows of `vendor` newer than `after`, or every one when `after` is None, the oldest
    first."""
    return fetch_all(
        connection,
        FailedRow,
        "SELECT at, kind FROM usage_samples WHERE vendor = ? AND failed = 1 AND at > ? ORDER BY at",
        (vendor, _text_or_empty(after)),
    )


def newest_failure_after(
    connection: sqlite3.Connection, vendor: SampledVendor, after: datetime | None
) -> FailedRow | None:
    """The newest failed row of `vendor` newer than `after`. None when no such failed row is newer."""
    return fetch_one(
        connection,
        FailedRow,
        "SELECT at, kind FROM usage_samples WHERE vendor = ? AND failed = 1 AND at > ? ORDER BY at DESC LIMIT 1",
        (vendor, _text_or_empty(after)),
    )


def streak(connection: sqlite3.Connection, vendor: SampledVendor) -> list[FailedRow]:
    """The failed rows of `vendor` of a kind of `STREAK_KINDS` newer than its newest sample, the
    oldest first. A sample ends the streak."""
    sample = newest_sample(connection, vendor)
    failures = failures_after(connection, vendor, None if sample is None else sample.at)
    return [failure for failure in failures if failure.kind in STREAK_KINDS]


def samples_between(  # noqa: PLR0913
    connection: sqlite3.Connection, vendor: SampledVendor, start: datetime, end: datetime
) -> list[Sample]:
    """The samples of `vendor` taken at or after `start` and before `end`, the oldest first."""
    return fetch_all(connection, Sample, f"{_SAMPLES} AND at >= ? AND at < ? ORDER BY at", (vendor, start, end))


def samples_of(connection: sqlite3.Connection, vendor: SampledVendor) -> list[Sample]:
    """Every stored sample of `vendor`, the oldest first."""
    return fetch_all(connection, Sample, f"{_SAMPLES} ORDER BY at", (vendor,))


def prune(connection: sqlite3.Connection, weeks_kept: int) -> None:
    """Remove the rows older than the current week and the `weeks_kept` minus one weeks before it,
    and the cursor rows of the transcripts that no longer exist. The current week is the week of the
    newest Claude sample. The samples and the failed rows of every vendor and the attributions also
    keep the day before that period. A launch block goes when it ended before the period. Nothing
    goes while no Claude sample exists."""
    sample = newest_sample(connection, "claude")
    if sample is None:
        return
    kept_from = sample.window_started_at - timedelta(weeks=weeks_kept - 1)
    day_before = kept_from - DAY_BEFORE_THE_KEPT_PERIOD
    gone = [(str(path),) for path in cursor_offsets(connection) if not path.exists()]
    with write_transaction(connection):
        connection.execute("DELETE FROM launch_blocks WHERE ended_at < ?", (kept_from,))
        connection.execute("DELETE FROM usage_samples WHERE at < ?", (day_before,))
        connection.execute("DELETE FROM usage_attributions WHERE at < ?", (day_before,))
        connection.executemany("DELETE FROM usage_cursors WHERE path = ?", gone)


def cursor_offsets(connection: sqlite3.Connection) -> dict[Path, int]:
    """The offset of each transcript that has a cursor row."""
    return {
        Path(str(path)): int(offset) for path, offset in connection.execute('SELECT path, "offset" FROM usage_cursors')
    }


def store_transcript_read(
    connection: sqlite3.Connection, path: Path, read: Callable[[int | None], TranscriptRead]
) -> int:
    """In one transaction: read the cursor row of the transcript `path`, call `read` with its offset,
    or None without a cursor row, and write the records read and the new offset. A response keeps
    one row, with the counts and the time of its newest record, and the session, the folder and the
    creation time of the oldest file. The cursor row keeps the newest title that a read found, and
    the first entry point. Return the number of records read."""
    with write_transaction(connection):
        found = fetch_one(connection, UsageCursor, "SELECT * FROM usage_cursors WHERE path = ?", (str(path),))
        taken = read(None if found is None else found.offset)
        connection.executemany(_UPSERT_ATTRIBUTION, [_attribution_values(response) for response in taken.responses])
        connection.execute(
            'INSERT INTO usage_cursors (path, "offset", title, entrypoint) VALUES (?, ?, ?, ?) '
            'ON CONFLICT (path) DO UPDATE SET "offset" = excluded."offset", '
            "title = coalesce(excluded.title, title), entrypoint = coalesce(entrypoint, excluded.entrypoint)",
            (str(path), taken.offset, taken.title, taken.entrypoint),
        )
    return len(taken.responses)


def _attribution_values(response: UsageAttribution) -> Mapping[str, object]:
    """The values of the upsert of one response record, with `answered` and `called` as JSON text."""
    facts = response.model_dump(mode="json", include={"answered", "called"})
    return response.model_dump() | {
        column: None if value is None else json.dumps(value) for column, value in facts.items()
    }


def usage_by_hour(connection: sqlite3.Connection) -> dict[datetime, UsageByModel]:
    """The tokens of the attribution rows of each UTC hour, by the hour's start and by model."""
    usage: defaultdict[datetime, UsageByModel] = defaultdict(dict)
    for hour, model, *counts in connection.execute(
        'SELECT substr("at", 1, 13), model, sum(input), sum(output), sum(cache_write), sum(cache_read) '
        "FROM usage_attributions GROUP BY 1, 2"
    ):
        usage[datetime.fromisoformat(f"{hour}:00+00:00")][str(model)] = TokenCounts(
            **dict(zip(TokenCounts.model_fields, counts, strict=True))
        )
    return dict(usage)


def attributions_of_sessions(
    connection: sqlite3.Connection, session_ids: Collection[str], since: datetime
) -> list[UsageAttribution]:
    """The attribution rows of the sessions `session_ids` at or after `since`."""
    return fetch_all(
        connection,
        UsageAttribution,
        'SELECT * FROM usage_attributions WHERE "at" >= ? AND session_id IN (SELECT value FROM json_each(?))',
        (since, json.dumps(sorted(session_ids))),
    )


def attributions_between(connection: sqlite3.Connection, start: datetime, end: datetime) -> list[UsageAttribution]:
    """The attribution rows whose time is at or after `start` and before `end`."""
    return fetch_all(
        connection,
        UsageAttribution,
        'SELECT * FROM usage_attributions WHERE "at" >= ? AND "at" < ?',
        (start, end),
    )


def described_cursors(connection: sqlite3.Connection) -> list[UsageCursor]:
    """The cursor rows that hold a title or an entry point."""
    return fetch_all(
        connection, UsageCursor, "SELECT * FROM usage_cursors WHERE title IS NOT NULL OR entrypoint IS NOT NULL"
    )


def first_inputs(connection: sqlite3.Connection, session_ids: Collection[str]) -> dict[str, datetime]:
    """The time of the first input record of each session of `session_ids` that has a row: the
    oldest input record that the session's oldest row answers. The row's own time stands in when the
    row answers none, such as a row that a version before migration `0033` wrote."""
    # SQLite takes the other columns of a query with one `min` from the row that holds the minimum.
    rows: list[tuple[str, str, str]] = connection.execute(
        'SELECT session_id, coalesce(answered ->> \'$[0].at\', "at"), min("at") FROM usage_attributions '
        "WHERE session_id IN (SELECT value FROM json_each(?)) GROUP BY session_id",
        (json.dumps(sorted(session_ids)),),
    ).fetchall()
    return {session: datetime.fromisoformat(at) for session, at, _ in rows}


def bash_spans(connection: sqlite3.Connection, since: datetime) -> tuple[BashSpan, ...]:
    """The Bash span of each Bash call of a response at or after `since` that an input record
    answers. A call without its answer yet has no span."""
    return tuple(fetch_all(connection, BashSpan, _BASH_SPANS, (BASH_TOOL, TOOL_LABEL_SEPARATOR, since)))


def oldest_attribution_at(connection: sqlite3.Connection) -> datetime | None:
    """The time of the oldest attribution row that the prune kept, or None while the table is empty."""
    row: tuple[str | None] = connection.execute('SELECT min("at") FROM usage_attributions').fetchone()
    return None if row[0] is None else datetime.fromisoformat(row[0])


def open_launch_block(connection: sqlite3.Connection, scope: LaunchBlockScope, reason: str, at: datetime) -> bool:  # noqa: PLR0913
    """Open a block of `scope` that starts at `at` with `reason`, unless a block of `scope` is open.
    Return whether the call opened the block."""
    with write_transaction(connection):
        cursor = connection.execute(
            "INSERT INTO launch_blocks (cause, project_id, branch, reason, started_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT DO NOTHING",
            (scope.cause, scope.project_id, scope.branch, reason, at),
        )
    return cursor.rowcount == 1


def open_launch_blocks(connection: sqlite3.Connection) -> list[LaunchBlock]:
    """Every open launch block, the oldest first."""
    return fetch_all(
        connection, LaunchBlock, "SELECT * FROM launch_blocks WHERE ended_at IS NULL ORDER BY started_at, id"
    )


def newest_launch_block(connection: sqlite3.Connection, scope: LaunchBlockScope) -> LaunchBlock | None:
    """The newest block of `scope`, open or ended, or None when the table holds no block of `scope`."""
    rows = fetch_all(
        connection,
        LaunchBlock,
        "SELECT * FROM launch_blocks WHERE cause = ? AND project_id IS ? AND branch IS ? "
        "ORDER BY started_at DESC, id DESC LIMIT 1",
        (scope.cause, scope.project_id, scope.branch),
    )
    return rows[0] if rows else None


def end_launch_block(connection: sqlite3.Connection, scope: LaunchBlockScope, at: datetime) -> None:
    """End the open block of `scope` at `at`. A scope without an open block changes nothing."""
    with write_transaction(connection):
        connection.execute(
            "UPDATE launch_blocks SET ended_at = ? WHERE cause = ? AND project_id IS ? AND branch IS ? "
            "AND ended_at IS NULL",
            (at, scope.cause, scope.project_id, scope.branch),
        )


def launch_blocks_between(connection: sqlite3.Connection, start: datetime, end: datetime) -> list[LaunchBlock]:
    """Every launch block that was open at some time at or after `start` and before `end`, the oldest
    first."""
    return fetch_all(
        connection,
        LaunchBlock,
        "SELECT * FROM launch_blocks WHERE started_at < ? AND (ended_at IS NULL OR ended_at > ?) "
        "ORDER BY started_at, id",
        (end, start),
    )


def close_launch_blocks(
    connection: sqlite3.Connection, still_refusing: Collection[LaunchBlockScope], at: datetime
) -> None:
    """End at `at` every open block whose scope is not in `still_refusing`."""
    ended = [(at, block.id) for block in open_launch_blocks(connection) if block.scope not in still_refusing]
    with write_transaction(connection):
        connection.executemany("UPDATE launch_blocks SET ended_at = ? WHERE id = ?", ended)


def _text_or_empty(moment: datetime | None) -> str:
    """The stored text of `moment`, or the empty text, which every stored time sorts after."""
    return "" if moment is None else utc_text(moment)
