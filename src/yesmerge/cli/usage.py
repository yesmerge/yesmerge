"""`yesmerge usage sample` and `yesmerge usage show`, and `yesmerge usage allowance`, and
`yesmerge usage attribute`. A headless Claude run stores its limits through `store_run_limits`. A
pass takes its sample through `take_sample` too, reads the Codex limits through `read_codex`, reads the Gemini limits through `read_gemini`, and runs the tailer
through `attribute_transcripts`. A launch reads the pacing rule through `pacing_now`. The role rule
and the work-item rule read their facts through `attribution_now`, and the phase rule through
`phases_now`."""

import sys
from collections.abc import Callable, Sequence, Set
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

from yesmerge.cli.runner_lock import runner_lock
from yesmerge.cli.worker_start import machine_worker_environment
from yesmerge.config import MachineConfig, UsageSettings, load_machine_config
from yesmerge.domain.attribution import HEADLESS_ENTRYPOINT, Attribution, Phases, SessionLinks, is_design_change
from yesmerge.domain.display import local_time, nearest_minute
from yesmerge.domain.model_roles import MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.domain.pacing import PacingInput, PacingResult, SampleReading, pacing_rule
from yesmerge.domain.runner import PASS_INTERVAL
from yesmerge.domain.turn_end import turn_end_line
from yesmerge.models import Project, YesMergeError
from yesmerge.models.github import ChangedFile
from yesmerge.models.usage import SAMPLED_VENDORS, FailedRow, Sample, SampledVendor, TranscriptRead
from yesmerge.models.work import Lease, WorkItem
from yesmerge.origins import antigravity, claude, claude_limits, codex_app_server, codex_sessions, transcripts
from yesmerge.origins.jsonl import starts_line
from yesmerge.project import ProjectSection, load_project_config
from yesmerge.store.challenges import challenge_sessions
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.projects import list_projects
from yesmerge.store.reviews import claude_reviewed_items
from yesmerge.store.runner_errors import log_runner_error
from yesmerge.store.usage import (
    add_usage_row,
    add_usage_rows,
    bash_spans,
    cursor_offsets,
    described_cursors,
    failures_after,
    first_inputs,
    newest_failure_after,
    newest_reading,
    newest_row_at,
    newest_sample,
    prune,
    store_transcript_read,
    streak,
)
from yesmerge.store.work import every_item_times, every_work_item, work_items_with_pr_numbers

#: The sampler makes no call while the newest row is younger.
SHORTEST_GAP = timedelta(seconds=240)
#: The wait of a streak of one, two, and three or more failed calls, in pass intervals.
_WAIT_INTERVALS = (1, 2, 4)
#: The vendors that `yesmerge usage show` prints, in order.
VENDORS = SAMPLED_VENDORS
#: The work-item rule reads the Bash spans of the calls from this long before the rows it judges, so
#: that a call that started earlier still covers them. On 2026-12-16 the longest of 59,408 stored
#: spans ran 15.6 hours.
LONGEST_BASH_SPAN = timedelta(hours=24)


def sample() -> int:
    """Take one sample under the runner's lock, and print the row written or the wait kept."""
    machine = load_machine_config()
    # A pass takes its sample under the runner's lock, so the two callers never both call. A pass that
    # starts while this command holds the lock skips every step until the next pass.
    with runner_lock(wait=True), open_database() as connection:
        print(take_sample(connection, machine, datetime.now(UTC)))
    return 0


def show() -> int:
    """Print, for each vendor, the newest sample, its week and its age, and the newest failed row
    after the sample."""
    now = datetime.now(UTC)
    with open_database() as connection:
        for vendor in VENDORS:
            print(f"{vendor}:")
            for line in _vendor_lines(connection, vendor, now):
                print(f"  {line}")
    return 0


def _vendor_lines(connection: Connection, vendor: SampledVendor, now: datetime) -> list[str]:
    """The lines of `vendor`: the samples of its newest reading, one per group of models, each with
    its week and its age, and the newest failed row after the reading."""
    reading = newest_reading(connection, vendor)
    newest = reading[0] if reading else None
    failure = newest_failure_after(connection, vendor, None if newest is None else newest.at)
    lines = ["no sample yet"] if newest is None else []
    for sample in reading:
        minutes = int((now - sample.at).total_seconds() // 60)
        group = f"{sample.model_group}: " if sample.model_group else ""
        lines += [
            f"{group}newest sample: {_sample_text(sample, vendor)}, {minutes} minutes old",
            f"{group}the week: from {local_time(nearest_minute(sample.window_started_at))} "
            f"to {local_time(nearest_minute(sample.seven_day_resets_at))}",
        ]
    after = "" if newest is None else " after it"
    return [
        *lines,
        f"no failed row{after}" if failure is None else f"newest failed row{after}: {_failure_text(failure)}",
    ]


def allowance(model: str | None) -> int:
    """Print the pacing rule's answer for a launch on `model`, by default the workers' default model,
    as JSON. Writes nothing."""
    machine = load_machine_config()
    with open_database() as connection:
        result = pacing_now(connection, machine.usage, model or MODEL_OF_ROLE[WORKER_ROLE], datetime.now(UTC))
    print(result.model_dump_json(indent=2))
    return 0


def pacing_now(connection: Connection, settings: UsageSettings, model: str, now: datetime) -> PacingResult:  # noqa: PLR0913
    """The pacing rule for a launch on `model` at `now`, from the newest Claude sample and the newest
    failed row after it."""
    return pacing_rule(PacingInput(**dict(sample_reading(connection, settings, now)), model=model))


def sample_reading(connection: Connection, settings: UsageSettings, now: datetime) -> SampleReading:
    """The newest Claude sample, the newest failed row after it, and the newest failed row of the
    kind `rate_limited` after it, at `now`."""
    sample = newest_sample(connection, "claude")
    failures = failures_after(connection, "claude", None if sample is None else sample.at)
    rate_limited = [failure for failure in failures if failure.kind == "rate_limited"]
    return SampleReading(
        sample=sample,
        failure=failures[-1] if failures else None,
        rate_limited=rate_limited[-1] if rate_limited else None,
        settings=settings,
        now=now,
    )


def attribution_now(connection: Connection, leases: Sequence[Lease], since: datetime) -> Attribution:
    """What the role rule and the work-item rule read, from every project and from `leases`, for the
    rows at or after `since`. The Bash spans start `LONGEST_BASH_SPAN` before `since`."""
    sections = _project_sections(connection)
    return Attribution.of(
        claude_reviewed_items(connection),
        leases,
        every_work_item(connection),
        {project.id: section.worktrees_folder(project.primary_checkout) for project, section in sections},
        _session_links(connection, sections, since - LONGEST_BASH_SPAN),
    )


def _session_links(
    connection: Connection, sections: Sequence[tuple[Project, ProjectSection]], spans_since: datetime
) -> SessionLinks:
    """What the work-item rule reads after the folder of a row, from every project, with the Bash
    spans of the calls at or after `spans_since`. A session whose transcript has copies in two
    project folders keeps a title of either copy."""
    cursors = [
        (session, cursor)
        for cursor in described_cursors(connection)
        if (session := transcripts.session_of(Path(cursor.path))) is not None
    ]
    headless = {session for session, cursor in cursors if cursor.entrypoint == HEADLESS_ENTRYPOINT}
    return SessionLinks(
        jobs_root=claude.JOBS_ROOT,
        challenge_items=challenge_sessions(connection),
        titles={session: cursor.title for session, cursor in cursors if cursor.title is not None},
        headless_starts=first_inputs(connection, headless),
        bash_spans=bash_spans(connection, spans_since),
        checkouts={project.id: project.primary_checkout for project, _ in sections},
    )


def phases_now(
    connection: Connection, item_ids: Set[int], files_of: Callable[[WorkItem], Sequence[ChangedFile]]
) -> Phases:
    """What the phase rule reads, from every project: the times of each work item, and the items of
    `item_ids` whose pull request changes a design spec. `files_of` gives the
    files of a work item's pull request."""
    design_items = {
        item.id
        for project, section in _project_sections(connection)
        for item in work_items_with_pr_numbers(connection, project.id)
        if item.id in item_ids and is_design_change(files_of(item), (section.specs_dir,))
    }
    return Phases(
        times={times.work_item_id: times for times in every_item_times(connection)}, design_items=design_items
    )


def _project_sections(connection: Connection) -> list[tuple[Project, ProjectSection]]:
    """The `[project]` table of each project. A checkout whose `yesmerge.toml` cannot be read gets
    the defaults, so that one broken project stops no launch. Its error goes to stderr."""
    sections: list[tuple[Project, ProjectSection]] = []
    for project in list_projects(connection):
        try:
            section = load_project_config(project.primary_checkout).project
        except YesMergeError as error:
            print(f"yesmerge: {project.repo}: {error}; the usage rules read the default folders", file=sys.stderr)
            section = ProjectSection()
        sections.append((project, section))
    return sections


def attribute() -> int:
    """Run the tailer over every transcript that grew, and print what it read."""
    with open_database() as connection:
        print(attribute_transcripts(connection))
    return 0


def attribute_transcripts(connection: Connection) -> str:
    """Store the tokens of the responses in the new lines of each transcript that grew since its
    last read, each transcript in its own transaction. Return the lines that say what was read, and
    each transcript that could not be read, which goes to the runner's error log too. A transcript
    that vanished after the listing is a normal outcome, and goes to no log. Reads nothing while no
    Claude sample names the start of the week."""
    sample = newest_sample(connection, "claude")
    if sample is None:
        return "no transcript read: no sample names the start of the week yet"
    week_start = sample.window_started_at
    offsets = cursor_offsets(connection)
    transcripts_read = records = 0
    unread: list[str] = []
    for path in transcripts.every_transcript():
        try:
            if _needs_read(path, offsets.get(path), week_start):
                records += store_transcript_read(connection, path, partial(_read, path, week_start))
                transcripts_read += 1
        except FileNotFoundError:
            # A transcript can vanish between the listing and the read, when the CLI clears old
            # sessions or a worktree's folder is removed.
            unread.append(f"vanished before the read: {path}")
        except (YesMergeError, OSError) as error:
            unread.append(f"not read: {error}")
            log_runner_error(None, f"the tailer could not read a transcript: {error}")
    return "\n".join([f"transcripts read: {transcripts_read}, response records: {records}", *unread])


def _needs_read(path: Path, offset: int | None, week_start: datetime) -> bool:
    """Whether the tailer reads the transcript: a size other than its cursor's offset, or without a
    cursor, a change at or after the start of the week."""
    if offset is None:
        return path.stat().st_mtime >= week_start.timestamp()
    return path.stat().st_size != offset


def _read(path: Path, week_start: datetime, offset: int | None) -> TranscriptRead:
    """The read of the transcript from its cursor's `offset`. The first read starts at byte 0 and
    leaves out the records older than the week. A transcript whose offset no longer starts a line,
    such as one smaller than its offset, was written again, so the read starts at byte 0."""
    start = 0 if offset is None or not starts_line(path, offset) else offset
    return transcripts.read_responses(path, start, week_start if offset is None else None, turn_end_line)


def take_sample(connection: Connection, machine: MachineConfig, now: datetime) -> str:
    """Start one turn of `claude -p` on `[usage] limits_turn_model` unless the shortest gap or the
    wait holds, write the row of its limits, and prune the usage tables. The turn runs with the
    environment of a worker. Return the line of the row written, as `_store_claude_row` writes it, of
    the wait kept, or that the turn printed no limits."""
    held = _held(newest_row_at(connection, "claude"), streak(connection, "claude"), now)
    if held is not None:
        return held
    turn = claude_limits.LimitsTurn(
        model=machine.usage.limits_turn_model,
        timeout=machine.call_timeout_seconds,
        environment=machine_worker_environment(),
    )
    row = claude_limits.read_limits(turn, now)
    if row is None:
        return f"no row: the turn printed no {claude_limits.EVENT_TYPE} line"
    return _store_claude_row(connection, machine, row)


def store_run_limits(printed: str, started_at: datetime) -> None:
    """Write the Claude limits of the newest `rate_limit_event` line that a headless `claude -p` run
    printed, such as a reviewer run, as `take_sample` writes the limits of its own turn. The row takes
    the start of the run as its time, because the run printed the line at an API call after its start.
    A run without the line writes nothing. A line that the reader cannot read writes nothing too, so
    that a new shape of the line joins no wait of the sampler and gets its one error line from the
    sampler's own turn."""
    row = claude_limits.limits_of_printed(printed, started_at)
    if not isinstance(row, Sample):
        return
    with open_database() as connection:
        _store_claude_row(connection, load_machine_config(), row)


def _store_claude_row(connection: Connection, machine: MachineConfig, row: Sample | FailedRow) -> str:
    """Write the Claude `row`, prune the usage tables, and return the line of the row. An event that
    the sampler cannot read goes to the runner's error log too, with the location of each failed
    field."""
    add_usage_row(connection, "claude", row)
    prune(connection, machine.usage.weeks_kept)
    text = _row_text(row, "claude")
    if isinstance(row, FailedRow) and row.kind == "invalid_answer":
        fields = f", failed fields {', '.join(row.fields)}" if row.fields else ""
        log_runner_error(None, f"the sampler: {text}{fields}")
    return text


def read_codex(connection: Connection, machine: MachineConfig, now: datetime) -> str:
    """Ask `codex app-server` for the Codex limits unless the shortest gap or the wait holds, as
    `take_sample` does for the Claude limits, and write the sample. On a failed read, write the
    failed row, and then the newest reading of the session files when it is newer than the newest
    Codex row before the read. Return the lines of the rows written, or of the wait kept. A failed
    row of kind `invalid_answer` goes to the runner's error log too."""
    newest_row = newest_row_at(connection, "codex")
    held = _held(newest_row, streak(connection, "codex"), now)
    if held is not None:
        return held
    reading = codex_app_server.read_limits(now, machine.call_timeout_seconds)
    text = _written_codex_row(connection, reading)
    if isinstance(reading, Sample):
        return text
    return f"{text}\nthe session files: {_read_codex_sessions(connection, newest_row, now)}"


def _read_codex_sessions(connection: Connection, newest_row: datetime | None, now: datetime) -> str:
    """Write the newest reading of the session files when it is newer than `newest_row`. Return the
    line of the row written, or why the reader wrote none."""
    reading = codex_sessions.newest_reading(newest_row, now)
    if reading is None:
        return "no Codex reading in the rollouts"
    if newest_row is not None and reading.at <= newest_row:
        return f"no newer Codex reading than the row of {local_time(newest_row)}"
    return _written_codex_row(connection, reading)


def _written_codex_row(connection: Connection, row: Sample | FailedRow) -> str:
    """Write the Codex row, and return its line. A failed row of kind `invalid_answer` goes to the
    runner's error log too."""
    add_usage_row(connection, "codex", row)
    text = _row_text(row, "codex")
    if isinstance(row, FailedRow) and row.kind == "invalid_answer":
        log_runner_error(None, f"the Codex reader: {text}")
    return text


def read_gemini(connection: Connection, machine: MachineConfig, now: datetime) -> str:
    """Run `agy` for the limits of the Google plan unless the shortest gap or the wait holds, as
    `take_sample` does for the Claude limits, and write the sample of each group of models or the
    failed row. Return the lines of the rows written, of the wait kept, or that no group of models
    has a started week. A failed row of kind
    `invalid_answer` goes to the runner's error log too, with the location of each failed field."""
    held = _held(newest_row_at(connection, "gemini"), streak(connection, "gemini"), now)
    if held is not None:
        return held
    reading = antigravity.read_usage(now, machine.call_timeout_seconds)
    if isinstance(reading, FailedRow):
        add_usage_row(connection, "gemini", reading)
        text = _row_text(reading, "gemini")
        if reading.kind == "invalid_answer":
            fields = f", failed fields {', '.join(reading.fields)}" if reading.fields else ""
            log_runner_error(None, f"the Gemini reader: {text}{fields}")
        return text
    if not reading:
        return "no Gemini sample: no group of models has a started week"
    add_usage_rows(connection, "gemini", reading)
    return "\n".join(f"{sample.model_group}: {_row_text(sample, 'gemini')}" for sample in reading)


def _held(newest_row: datetime | None, failures: Sequence[FailedRow], now: datetime) -> str | None:
    """Why the sampler makes no call at `now`, or None when it calls. The streak `failures` is
    oldest first."""
    if newest_row is not None and now - newest_row < SHORTEST_GAP:
        seconds = int((now - newest_row).total_seconds())
        return f"no call: the newest row is {seconds} s old, under the shortest gap of {int(SHORTEST_GAP.total_seconds())} s"
    if not failures:
        return None
    wait = PASS_INTERVAL * _WAIT_INTERVALS[min(len(failures), len(_WAIT_INTERVALS)) - 1]
    until = failures[-1].at + wait + SHORTEST_GAP
    if now >= until:
        return None
    return (
        f"no call: {len(failures)} failed calls in a row, the newest {_failure_text(failures[-1])}, "
        f"so the sampler waits until {local_time(until)}"
    )


def _row_text(row: Sample | FailedRow, vendor: SampledVendor) -> str:
    return f"failed row: {_failure_text(row)}" if isinstance(row, FailedRow) else f"sample: {_sample_text(row, vendor)}"


def _sample_text(sample: Sample, vendor: SampledVendor) -> str:
    five_hour = "no five-hour usage" if sample.five_hour_percent is None else f"five-hour {sample.five_hour_percent:g}%"
    if sample.five_hour_resets_at is not None:
        five_hour += f", resets {local_time(nearest_minute(sample.five_hour_resets_at))}"
    week = f"week {sample.seven_day_percent:g}%, resets {local_time(nearest_minute(sample.seven_day_resets_at))}"
    text = f"at {local_time(sample.at)}, {week}; {five_hour}"
    if vendor != "claude":
        return text
    fable = "no Fable limit" if sample.fable_percent is None else f"Fable {sample.fable_percent:g}%"
    return f"{text}; {fable}"


def _failure_text(failure: FailedRow) -> str:
    return f"{failure.kind} at {local_time(failure.at)}"
