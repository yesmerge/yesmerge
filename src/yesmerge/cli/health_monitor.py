"""The health step of the runner pass. For every project, the step first logs at WARNING each Slack
channel and the ntfy topic that the project's notices find no URL for. The rest of the step runs
for a project whose `yesmerge.toml` holds a `[health]` section. It first reads the state of each
row's issue: an issue closed as completed ends its row, and one closed as not planned leaves its row
only counting. An urgent line more than `DROP_TERM` of `store/health.py` after the close as not planned
ends that row and starts a new one. A moved health review closes, with its rows, once every public task that it names has
closed.
The step then reads each source since its cursor and stores its records with the new cursor in one
transaction, each record in the row that its time belongs to. The row `previous read` of
`health_cursors` keeps the time of the newest pass after which every source held a cursor. The
first read of a new source reads the lines after that time. Once a waiting row is urgent or an
earlier pass started it, the step files one issue for all the rows that wait for one, so that the
lines of one burst that reach the log across two passes share one issue. The step files in the issue
repository of the project, which `[health] issue_repos` of the machine config names, and reads,
labels and comments on each row's issue in the repository of the row's filing. Rows whose sources give
their issue other labels, by the source key `labels`, file their own issue. The step then posts the
urgent notice of each row that an urgent record named, once per row, and comments once a day on an issue
whose signatures repeat: an open issue, or a closed one whose signatures returned within
`CLOSE_GRACE` of `store/health.py` after its close. From Sunday 06:00, the step opens the direction
checks of the signal `repeated-problems` of the week before, once. A source that fails to read
keeps its cursor and sends a notice, once until the source reads again. A failed read of the issue states ends the step for the
pass, before any source is read. The health log, `health-<year>-<month>.jsonl`, gets one line per
filing, per source failure and per pass whose project misses a notice URL. A pass step of an add-on
can log its own events there too, such as the filing of a weekly report. A dry run reads the sources,
prints what the step would do, and writes nothing."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

from yesmerge.cli.backlog import BacklogItem, Sighting, file_issue, recurrence_recorded
from yesmerge.cli.direction import open_check, repeated_problems_firings
from yesmerge.cli.gate import GateRun
from yesmerge.cli.weekly_issue import checked_issue_repository, cursor_week, moved_issue, put_cursor_week
from yesmerge.config import issue_repository
from yesmerge.config.private_text import public_text
from yesmerge.domain.backlog import URGENT_LABEL
from yesmerge.domain.display import local_day, local_time, pass_line
from yesmerge.domain.health import (
    LOG_ERROR_LABEL,
    PassSignature,
    TasksClosing,
    UrgentLine,
    closing_of_public_tasks,
    evidence_of_row,
    pass_title,
    pass_why,
    public_task_numbers,
    report_week,
    signature_hash,
    signature_text,
    times_text,
    urgent_notice_text,
)
from yesmerge.models import YesMergeError
from yesmerge.models.github import Issue, IssueCloseReason, IssueReference, ListedIssue, same_repository
from yesmerge.models.health import HealthSource, LevelClass, Record, SignatureRow, SignedRecord, SourceCursor
from yesmerge.models.notices import Notice, NoticeClass
from yesmerge.notices import missing_notice_variables, notice_files, send_notice
from yesmerge.origins import github, log_sources
from yesmerge.origins.log_sources import Reading, SourceReadError
from yesmerge.project import HealthSection
from yesmerge.store.connection import DatabaseError
from yesmerge.store.health import (
    add_record,
    close_row,
    ignore_row,
    mark_filing,
    mark_issued,
    mark_reported,
    mark_urgent,
    newest_closed_row,
    open_row,
    put_cursor,
    returns_after_its_drop,
    row_of_id,
    signature_rows,
    source_cursor,
)
from yesmerge.store.logs import LogLevel, append_log_line
from yesmerge.store.notice_clocks import delete_notice_clock
from yesmerge.store.transaction import write_transaction

#: The health log, `health-<year>-<month>.jsonl`.
HEALTH_LOG = "health"
#: The source that the step's issues and recurrence comments name.
HEALTH_MONITOR = "the health monitor"
_STEP = "health"
#: The row of `health_cursors` that holds the first day of the newest week whose direction checks of
#: the signal `repeated-problems` the step opened.
REPEATED_PROBLEMS_CURSOR = "repeated problems"
#: The row of `health_cursors` that holds the first day of the newest week whose report issue a pass
#: step filed or found.
REPORT_CURSOR = "weekly report"
#: The row of `health_cursors` that holds the time after which the first read of a new source reads,
#: as the module docstring says. A space keeps the name apart from every source's name.
PREVIOUS_READ_CURSOR = "previous read"
#: What a line of the health log records.
HealthEvent = Literal["issue filed", "source failure", "report filed", "notice unrouted"]
#: The level of each event. A source failure sends its own notice, and is often a network that
#: comes back, so the step only counts it. A notice without a Slack channel or an ntfy topic still
#: shows its banner, so the step logs it and blocks nothing.
_EVENT_LEVELS: dict[HealthEvent, LogLevel] = {
    "issue filed": "INFO",
    "source failure": "WARNING",
    "report filed": "INFO",
    "notice unrouted": "WARNING",
}


class _HealthLogLine(BaseModel):
    project: str
    event: HealthEvent
    detail: str


def _merged(earlier: _Urgent | None, found: _Urgent) -> _Urgent:
    """The urgent entry of a row that two sources named in one pass: the newer record, and either
    source's start of the row and need of the label."""
    if earlier is None:
        return found
    newer = found.record if found.record.at >= earlier.record.at else earlier.record
    return replace(found, record=newer, new=earlier.new or found.new, label=earlier.label or found.label)


@dataclass(frozen=True)
class _Urgent:
    """The last urgent record read of a row in this pass, whether this pass started the row, and
    whether the row's issue, filed before this pass, needs the urgent label now."""

    row_id: int
    record: Record
    new: bool
    label: bool


def monitor(run: GateRun, *, dry_run: bool) -> None:
    """Log the variables that the project's notices miss, then run the health step that the module
    docstring describes over the project's `[health]` section. A project without the section gets
    only the log line."""
    if not dry_run:
        _log_the_missing_notice_variables(run)
    section = run.config.health
    if section is None:
        return
    _read_the_issue_states(run, dry_run=dry_run)
    ids_waiting_before_the_read = {row.id for row in signature_rows(run.connection, run.project.id, "waiting")}
    urgent = _read_the_sources(run, section, dry_run=dry_run)
    if not dry_run:
        waiting = signature_rows(run.connection, run.project.id, "waiting")
        for labels, rows in _rows_by_labels(section, waiting).items():
            if any(row.id in ids_waiting_before_the_read or row.urgent for row in rows):
                _file(run, sorted(rows, key=lambda row: not row.urgent), labels)
        for found in urgent.values():
            _post_the_urgent_notice(run, found)
    _record_the_recurrences(run, dry_run=dry_run)
    _open_the_direction_checks(run, dry_run=dry_run)


def _log_the_missing_notice_variables(run: GateRun) -> None:
    """Log at WARNING each variable of a Slack channel or of the ntfy topic that the project's
    notices find no URL in, such as a project whose weekly report reaches only the banner."""
    files = notice_files(run.project.primary_checkout, run.config.attention)
    if missing := missing_notice_variables(files):
        log_health_event(run, "notice unrouted", f"no URL in {', '.join(missing)}")


def _rows_by_labels(section: HealthSection, rows: Sequence[SignatureRow]) -> dict[tuple[str, ...], list[SignatureRow]]:
    """The rows grouped by the labels that their source gives their issue. A row whose source left
    the section gets no label of a source."""
    labels_of_source = {source.name: source.labels for source in section.sources}
    grouped: dict[tuple[str, ...], list[SignatureRow]] = {}
    for row in rows:
        grouped.setdefault(labels_of_source.get(row.source, ()), []).append(row)
    return grouped


def _read_the_sources(run: GateRun, section: HealthSection, *, dry_run: bool) -> dict[int, _Urgent]:
    """Read every source, and return the urgent entry of each row that an urgent record named. Store
    the time of the read once every source holds a cursor. A new source whose first read failed
    keeps the stored time, so that its next first read loses no line."""
    urgent: dict[int, _Urgent] = {}
    for source in section.sources:
        for row_id, found in _read_the_source(run, section, source, dry_run=dry_run).items():
            urgent[row_id] = _merged(urgent.get(row_id), found)
    if not dry_run and all(_cursor_text(run, source.name) is not None for source in section.sources):
        cursor = SourceCursor(project_id=run.project.id, source=PREVIOUS_READ_CURSOR, cursor=run.now.isoformat())
        with write_transaction(run.connection):
            put_cursor(run.connection, cursor)
    return urgent


def _previous_read(run: GateRun) -> datetime | None:
    """The time of the row `previous read`, or None before the row's first write."""
    stored = _cursor_text(run, PREVIOUS_READ_CURSOR)
    return None if stored is None else datetime.fromisoformat(stored)


def _cursor_text(run: GateRun, name: str) -> str | None:
    """The cursor of the row `name` of `health_cursors`, or None before its first successful write."""
    stored = source_cursor(run.connection, run.project.id, name)
    return None if stored is None else stored.cursor


def _record_the_recurrences(run: GateRun, *, dry_run: bool) -> None:
    """Comment on each open issue whose signatures gained lines since their last report, and on each
    closed issue whose signatures returned after its close. A closed row whose lines all came before
    the close gets no comment, and neither does a closed row whose issue closed as not planned."""
    grown: dict[IssueReference, list[SignatureRow]] = {}
    closed = signature_rows(run.connection, run.project.id, "closed")
    completed = [row for row in closed if row.ignored_at is None]
    returned = [row for row in completed if row.closed_at is not None and row.last_at > row.closed_at]
    for row in [*signature_rows(run.connection, run.project.id, "issued"), *returned]:
        if row.count > row.reported_count:
            grown.setdefault(_issue_of(run, row), []).append(row)
    for issue, rows in grown.items():
        if dry_run:
            signatures = ", ".join(f"`{row.signature}`" for row in rows)
            pass_line(_STEP, f"would record a recurrence on {issue.name_in(run.project.repo)}: {signatures}")
        else:
            _record_the_recurrence(run, issue, rows)


def _read_the_issue_states(run: GateRun, *, dry_run: bool) -> None:
    """End each `issued` row whose issue closed as completed, leave counting each one whose issue
    closed as not planned, and give the urgent label to the open issue of each urgent row that lacks
    it. The public tasks of a moved review decide its rows as `_acted_on_the_public_tasks` says, so that
    a close of the review by hand starts no grace before the fix. Each row's issue lies in the row's repository, so the step lists
    the label `log-error` once per repository that the rows name. A GitHub read that fails raises, so
    that the pass reads no source with stale row states."""
    issued = signature_rows(run.connection, run.project.id, "issued")
    listed: dict[IssueReference, ListedIssue | Issue] = {}
    for repo in dict.fromkeys(_row_repository(run, row) for row in issued):
        for found in github.issues_with_label(repo, LOG_ERROR_LABEL, "all", run.timeout):
            listed[IssueReference(repo=repo, number=found.number)] = found
    rows_of_issue: dict[IssueReference, list[SignatureRow]] = {}
    for row in issued:
        rows_of_issue.setdefault(_issue_of(run, row), []).append(row)
    for issue, rows in rows_of_issue.items():
        state = listed.get(issue)
        if state is None:
            try:
                state = github.issue(issue.repo, issue.number, run.timeout)
            except github.IssueGoneError:
                for row in rows:
                    _ignore_the_row_of_a_gone_issue(run, row, dry_run=dry_run)
                continue
        review = _Review(issue, state, rows, _public_tasks(run, issue))
        if _acted_on_the_public_tasks(run, review, dry_run=dry_run):
            continue
        for row in rows:
            _act_on_the_issue_state(run, row, state, dry_run=dry_run)


def _public_tasks(run: GateRun, review: IssueReference) -> dict[IssueReference, Issue | None]:
    """Each public task that the comments of a moved review name, with its state, or None for a task
    that GitHub no longer holds. A review of the project's own repository names no task."""
    if same_repository(review.repo, run.project.repo):
        return {}
    comments = github.conversation_comments(review.repo, review.number, run.timeout)
    numbers = public_task_numbers("\n".join(comment.body for comment in comments), run.project.repo)
    tasks = [IssueReference(repo=run.project.repo, number=number) for number in numbers]
    return {task: github.named_item(task.repo, task.number, run.timeout) for task in tasks}


@dataclass(frozen=True)
class _Review:
    """The issue of `issued` rows, its state as GitHub gave it, its rows, and the public tasks that it
    names, with their states. Only a moved review names a task."""

    issue: IssueReference
    state: ListedIssue | Issue
    rows: Sequence[SignatureRow]
    tasks: Mapping[IssueReference, Issue | None]


def _acted_on_the_public_tasks(run: GateRun, review: _Review, *, dry_run: bool) -> bool:
    """Whether the review's public tasks decide its rows in this pass. Once every task has closed, close
    the open review as the tasks closed, with a comment, then close its rows with the newest close time
    of the tasks, or leave them only counting when a task closed as not planned. A review that is closed
    already only closes its rows, because GitHub can apply a close whose answer fails. While a task is
    open, a closed review leaves its rows as they are. A close that fails is printed, and the next pass
    tries again. A comment that fails after the close is printed, and the rows close all the same."""
    tasks_closing = closing_of_public_tasks(list(review.tasks.values()))
    if tasks_closing is None:
        return bool(review.tasks) and review.state.closing is not None
    name = review.issue.name_in(run.project.repo)
    if dry_run:
        pass_line(_STEP, f"would mark {name} and its rows {tasks_closing.closing}, since its public tasks closed")
        return True
    if review.state.closing is None:
        reason: IssueCloseReason = "completed" if tasks_closing.closing == "closed as completed" else "not_planned"
        tasks = ", ".join(task.name_in(review.issue.repo) for task in review.tasks)
        text = f"Every public task of this review has closed, {tasks}, so the health monitor marks it {tasks_closing.closing}."
        try:
            github.close_issue(review.issue.repo, review.issue.number, reason, run.timeout)
        except YesMergeError as error:
            pass_line(_STEP, f"could not close {name}, the next pass tries again: {error}")
            return True
        try:
            github.add_comment(review.issue.repo, review.issue.number, text, run.timeout)
        except YesMergeError as error:
            pass_line(_STEP, f"closed {name}, but could not comment on it: {error}")
    _mark_the_closed_rows(run, review.rows, tasks_closing)
    pass_line(_STEP, f"marked {name} and its rows {tasks_closing.closing}, since its public tasks closed")
    return True


def _row_repository(run: GateRun, row: SignatureRow) -> str:
    """The repository of the row's filing and issue. A row from before the column `issue_repo` holds
    no repository, and its issue lies in the project's own repository."""
    return row.issue_repo or run.project.repo


def _issue_of(run: GateRun, row: SignatureRow) -> IssueReference:
    """The issue of a row in `issued`, `ignored` or `closed`, each of which carries its issue's number."""
    assert row.issue_number is not None, f"the row of `{row.signature}` in {row.state} carries its issue's number"
    return IssueReference(repo=_row_repository(run, row), number=row.issue_number)


def _ignore_the_row_of_a_gone_issue(run: GateRun, row: SignatureRow, *, dry_run: bool) -> None:
    """A deleted issue reads as one the human closed as not planned: its row only counts from now on."""
    issue = _issue_of(run, row).name_in(run.project.repo)
    pass_line(_STEP, f"{issue} is gone, so the row of `{row.signature}` only counts from now on")
    if not dry_run:
        with write_transaction(run.connection):
            ignore_row(run.connection, row.id, run.now)


def _act_on_the_issue_state(run: GateRun, row: SignatureRow, state: ListedIssue | Issue, *, dry_run: bool) -> None:  # noqa: PLR0913
    issue = _issue_of(run, row)
    if state.closing is None:
        if row.urgent and URGENT_LABEL not in state.labels:
            if dry_run:
                pass_line(_STEP, f"would label {issue.name_in(run.project.repo)} urgent")
            else:
                _label_urgent(run, issue)
        return
    if dry_run:
        pass_line(_STEP, f"would mark the row of {issue.name_in(run.project.repo)} {state.closing}")
        return
    _mark_the_closed_rows(run, [row], state)


def _mark_the_closed_rows(
    run: GateRun, rows: Sequence[SignatureRow], closed: ListedIssue | Issue | TasksClosing
) -> None:
    """End the rows at the close time when their issue, or the public tasks of their review, closed as
    completed, and leave them only counting when it closed as not planned. Any other close raises."""
    with write_transaction(run.connection):
        for row in rows:
            if closed.closing == "closed as not planned":
                ignore_row(run.connection, row.id, closed.closed_at or run.now)
            elif closed.closing == "closed as completed" and closed.closed_at is not None:
                close_row(run.connection, row.id, closed.closed_at)
            else:
                raise YesMergeError(
                    f"{_issue_of(run, row)} reads {closed.closing} with the close time {closed.closed_at}"
                )


def _label_urgent(run: GateRun, issue: IssueReference) -> None:
    """Give the issue the urgent label. A write that fails is printed, and the next pass's read of the
    issue states tries again."""
    try:
        github.add_label(issue.repo, issue.number, URGENT_LABEL, run.timeout)
    except YesMergeError as error:
        name = issue.name_in(run.project.repo)
        pass_line(_STEP, f"could not label {name} urgent, the next pass tries again: {error}")


def _read_the_source(  # noqa: PLR0913
    run: GateRun, section: HealthSection, source: HealthSource, *, dry_run: bool
) -> dict[int, _Urgent]:
    """Read the source since its cursor, and store its records of the error and warning levels and
    its new cursor in one transaction. Return the newest urgent record of each row. A read or a store
    that fails keeps the cursor and sends the notice of the source."""
    project = run.project
    cursor = _cursor_text(run, source.name)
    previous_read = _previous_read(run)
    levels = {*section.error_levels, *section.warning_levels}
    try:
        reading = log_sources.read(source, cursor, run.now, project.primary_checkout, previous_read)
        kept = [record for record in reading.records if record.level in levels]
        if dry_run:
            _print_the_dry_read(run, section, source, kept)
            return {}
        return _store(run, section, source, reading, kept)
    except (SourceReadError, DatabaseError) as error:
        _note_the_failure(run, source, str(error), dry_run=dry_run)
        return {}


def _level_class(section: HealthSection, record: Record) -> LevelClass:
    return "issue" if record.level in section.error_levels else "count"


def _store(  # noqa: PLR0913
    run: GateRun, section: HealthSection, source: HealthSource, reading: Reading, records: Sequence[Record]
) -> dict[int, _Urgent]:
    """Store the records and the new cursor in one transaction, and return the newest urgent record of
    each row that an urgent record named."""
    project = run.project
    urgent: dict[int, _Urgent] = {}
    created: set[int] = set()
    with write_transaction(run.connection):
        for record in records:
            text = signature_text(record, source.message_pattern)
            signed = SignedRecord(
                project_id=project.id,
                hash=signature_hash(text),
                signature=text,
                source=source.name,
                level_class=_level_class(section, record),
                sample=record.sample(),
                urgent=record.level in section.urgent_levels,
                day=local_day(record.at),
            )
            row = add_record(run.connection, signed)
            if row.count == 1:
                created.add(row.id)
            if signed.urgent:
                earlier = urgent.get(row.id)
                label = (not row.urgent and row.state == "issued") or (earlier is not None and earlier.label)
                if not row.urgent:
                    mark_urgent(run.connection, row.id)
                urgent[row.id] = _Urgent(row.id, record, row.id in created, label)
        put_cursor(
            run.connection,
            SourceCursor(project_id=project.id, source=source.name, cursor=reading.cursor),
        )
        delete_notice_clock(run.connection, project.id, _source_notice_key(source))
    return urgent


def _print_the_dry_read(run: GateRun, section: HealthSection, source: HealthSource, records: Sequence[Record]) -> None:  # noqa: PLR0913
    """Print how many lines the source holds, and each new signature that a pass would list in a new issue and each
    signature whose urgent notice a pass would post. The dry run reads the rows as they stood before
    step 1, so a line logged after its issue closed reads as known."""
    pass_line(_STEP, f"{source.name}: read {len(records)} lines at the error and warning levels")
    errors = [record for record in records if record.level in section.error_levels]
    listed: dict[str, None] = {}
    for record in errors:
        text = signature_text(record, source.message_pattern)
        row = open_row(run.connection, run.project.id, signature_hash(text), "issue")
        if row is None or returns_after_its_drop(row, record.at, urgent=record.level in section.urgent_levels):
            listed[text] = None
    for text in listed:
        pass_line(_STEP, f"would list in a new issue in {issue_repository(run.project)}: `{text}`")
    urgent = [
        signature_text(record, source.message_pattern) for record in errors if record.level in section.urgent_levels
    ]
    for text in dict.fromkeys(urgent):
        pass_line(_STEP, f"would post the urgent notice of `{text}`")


def _note_the_failure(run: GateRun, source: HealthSource, cause: str, *, dry_run: bool) -> None:  # noqa: PLR0913
    """Log the failure and send the notice of the source, once until the source reads again. The
    cursor stays."""
    if dry_run:
        pass_line(_STEP, f"{source.name}: the source failed to read: {cause}")
        return
    project = run.project
    log_health_event(run, "source failure", f"{source.name}: {cause}")
    text = f"health: {project.repo}: the source {source.name} failed to read: {cause}"
    notice = Notice(item_key=_source_notice_key(source), text=text, notice_class=NoticeClass.WATCH)
    send_notice(run.connection, project, notice, run.timeout)


def _source_notice_key(source: HealthSource) -> str:
    """The key of the notice that the source failed to read. A stored read deletes the notice's
    row, so that the next failure sends a new notice."""
    return f"health:source:{source.name}"


def _file(run: GateRun, rows: Sequence[SignatureRow], labels: tuple[str, ...]) -> None:
    """Give the rows of a failed filing the issue that the filing may have made, and file one issue
    with the sources' `labels` for the other rows. A GitHub call that fails leaves the rows waiting
    for the next pass."""
    try:
        rest = _take_the_issues_of_failed_filings(run, rows)
        if rest:
            _file_an_issue(run, rest, labels)
    except YesMergeError as error:
        pass_line(_STEP, f"could not file the issue of {len(rows)} signatures, the next pass tries again: {error}")


def _file_an_issue(run: GateRun, rows: Sequence[SignatureRow], source_labels: tuple[str, ...]) -> None:
    """File one issue for the rows in the issue repository of the project, with the label `log-error`,
    the sources' labels, and `urgent` when a row is urgent. The issue lists each row's signature, and
    names the signature's earlier issue when it has one. The rows keep the issue's title and
    repository from before the filing until they take the issue."""
    repo = checked_issue_repository(run, issue_repository(run.project))
    urgent = (URGENT_LABEL,) if any(row.urgent for row in rows) else ()
    labels = (LOG_ERROR_LABEL, *source_labels, *urgent)
    sources = list(dict.fromkeys(row.source for row in rows))
    item = BacklogItem(
        title=pass_title([row.signature for row in rows]),
        why=pass_why([_pass_signature(run, row, repo) for row in rows], moved_issue(run, repo)),
        where=f"the source{'s' if len(sources) > 1 else ''} {', '.join(sources)} of [health] in yesmerge.toml",
        source=HEALTH_MONITOR,
        labels=labels,
        after=(),
        from_pr=None,
    )
    with write_transaction(run.connection):
        for row in rows:
            mark_filing(run.connection, row.id, item.title, repo)
    filed = file_issue(repo, run.timeout, item)
    _issue_the_rows(run, IssueReference(repo=repo, number=filed.number), rows, "")
    pass_line(_STEP, f"filed {repo}#{filed.number}: {item.title}")


def _take_the_issues_of_failed_filings(run: GateRun, rows: Sequence[SignatureRow]) -> list[SignatureRow]:
    """Give the rows of each failed filing the issue that the filing may have made, in the repository
    of the filing. Return the rows that no such issue took, in their order."""
    taken: list[SignatureRow] = []
    for repo in dict.fromkeys(_row_repository(run, row) for row in rows if row.filing_title is not None):
        filed_there = [row for row in rows if _row_repository(run, row) == repo]
        taken += _take_the_issue_of_a_failed_filing(run, repo, filed_there)
    return [row for row in rows if row not in taken]


def _take_the_issue_of_a_failed_filing(run: GateRun, repo: str, rows: Sequence[SignatureRow]) -> list[SignatureRow]:
    """Give the rows of a failed filing in `repo` the open log-error issue of `repo` that carries the
    filing's title, since GitHub may make the issue of a filing whose answer fails. The title counts
    also in the form that a public repository holds, with its private text masked. Return the rows
    that the issue took."""
    titles = {title for row in rows for title in _filing_titles(row)}
    listed = github.issues_with_label(repo, LOG_ERROR_LABEL, "open", run.timeout)
    taken = next((issue for issue in listed if issue.title in titles), None)
    if taken is None:
        return []
    issue = IssueReference(repo=repo, number=taken.number)
    took = [row for row in rows if taken.title in _filing_titles(row)]
    _issue_the_rows(run, issue, took, ", taken after a failed filing")
    if any(row.urgent for row in took) and URGENT_LABEL not in taken.labels:
        _label_urgent(run, issue)
    pass_line(_STEP, f"took {issue}, which a failed filing made: {taken.title}")
    return took


def _filing_titles(row: SignatureRow) -> set[str]:
    """The title of the row's filing, as a private and as a public repository holds it, or no title."""
    if row.filing_title is None:
        return set()
    return {row.filing_title, public_text(row.filing_title)}


def _issue_the_rows(run: GateRun, issue: IssueReference, rows: Sequence[SignatureRow], how: str) -> None:  # noqa: PLR0913 -- a model of the issue, the rows and the way of the filing would serve this call alone
    """Move the rows to `issued` with the issue's repository and number, and log the filing."""
    with write_transaction(run.connection):
        for row in rows:
            mark_issued(run.connection, row.id, issue, row.count)
    hashes = ", ".join(row.hash for row in rows)
    name = issue.name_in(run.project.repo)
    log_health_event(run, "issue filed", f"{name}{how}, signature{'s' if len(rows) > 1 else ''} {hashes}")


def _pass_signature(run: GateRun, row: SignatureRow, repo: str) -> PassSignature:
    """The row's signature in the issue of its pass, which `repo` holds: its evidence, and its earlier
    issue when it has one."""
    earlier = newest_closed_row(run.connection, row.project_id, row.hash, row.level_class)
    line = None
    if earlier is not None and earlier.closed_at is not None:
        name = _issue_of(run, earlier).name_in(repo)
        line = f"An earlier issue of this signature: {name}, closed "
        if earlier.ignored_at is None:
            line += f"as completed on {local_day(earlier.closed_at)}."
        else:
            line += "as not planned or deleted. The error can have another cause this time."
    return PassSignature(signature_text=row.signature, evidence=evidence_of_row(row), earlier=line)


def _post_the_urgent_notice(run: GateRun, found: _Urgent) -> None:
    """Post the notice of the row's urgent record with the row's state after the filing, once per
    row. A return of the signature after its row closed starts a new row, which sends a new notice.
    An issue filed before this pass marked its row urgent gets the urgent label now."""
    row = row_of_id(run.connection, found.row_id)
    issue = None if row.issue_number is None else _issue_of(run, row)
    if found.label and issue is not None:
        _label_urgent(run, issue)
    line = UrgentLine(
        repo=run.project.repo,
        record=found.record,
        local_time=local_time(found.record.at),
        count=row.count,
        new=found.new and newest_closed_row(run.connection, row.project_id, row.hash, row.level_class) is None,
        # A return can end a dropped row in the pass that also reads the row's first urgent line.
        state="ignored" if row.ignored_at is not None else row.state,
        issue=issue,
    )
    notice = Notice(item_key=f"health:urgent:{row.id}", text=urgent_notice_text(line), notice_class=NoticeClass.URGENT)
    send_notice(run.connection, run.project, notice, run.timeout)


def _record_the_recurrence(run: GateRun, issue: IssueReference, rows: Sequence[SignatureRow]) -> None:
    """Comment on the rows' issue, at most once a local day, and take each row's count as reported when
    the comment went out. The comment of several rows gives each row's signature its own line."""
    if len(rows) == 1:
        detail = _recurrence_text(rows[0])
    else:
        detail = "".join(f"\n- `{row.signature}`: {_recurrence_text(row)}" for row in rows)
    if not recurrence_recorded(issue.repo, run.timeout, issue.number, Sighting(source=HEALTH_MONITOR, detail=detail)):
        return
    with write_transaction(run.connection):
        for row in rows:
            mark_reported(run.connection, row.id, row.count)
    signatures = ", ".join(f"`{row.signature}`" for row in rows)
    pass_line(_STEP, f"recorded a recurrence on {issue.name_in(run.project.repo)}: {signatures}")


def _recurrence_text(row: SignatureRow) -> str:
    return f"{times_text(row.count - row.reported_count)} since the last report, {times_text(row.count)} in all"


def _open_the_direction_checks(run: GateRun, *, dry_run: bool) -> None:
    """Open the direction check of each firing of the signal `repeated-problems` in the report's week,
    once per week, and print what each opening did. The row `repeated problems` of `health_cursors`
    holds the newest week whose checks the step opened. A failed opening leaves the row, so the next
    pass opens again. A dry run prints the firings and opens nothing."""
    week = report_week(run.now)
    if _opened_week(run) >= week.first:
        return
    try:
        for firing in repeated_problems_firings(run, week):
            if dry_run:
                text = f"would open a direction check: signal {firing.signal} fired on {firing.path}: {firing.line}"
            else:
                text = open_check(run.project.repo, firing, run.timeout).replace("\n", ", ")
            pass_line(_STEP, text)
    except YesMergeError as error:
        pass_line(_STEP, f"could not open the direction checks of the week, the next pass tries again: {error}")
        return
    if not dry_run:
        put_cursor_week(run, REPEATED_PROBLEMS_CURSOR, week)


def _opened_week(run: GateRun) -> date:
    """The newest week whose direction checks the step opened. Before the row `repeated problems` has a
    week, the row `weekly report` gives it, because the step of an earlier release opened the checks when
    it filed the week's report issue."""
    if source_cursor(run.connection, run.project.id, REPEATED_PROBLEMS_CURSOR) is None:
        return cursor_week(run, REPORT_CURSOR)
    return cursor_week(run, REPEATED_PROBLEMS_CURSOR)


def log_health_event(run: GateRun, event: HealthEvent, detail: str) -> None:
    """Append one line of `event` to the health log."""
    line = _HealthLogLine(project=run.project.repo, event=event, detail=detail)
    append_log_line(HEALTH_LOG, run.now, _EVENT_LEVELS[event], line)
