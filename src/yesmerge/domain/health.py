"""The rules of the health monitor of the health monitor spec: the signature of a message and of a
record, the title and the body of the issue filed for the signatures of a pass, the close of a moved
issue by its public tasks, the urgent notice of a record, and the week of the weekly health report
with the counts of each week."""

import hashlib
import re
import shlex
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

from yesmerge.domain.display import cut_text
from yesmerge.models.github import Issue, IssueReference, same_repository
from yesmerge.models.health import Record, Sample, SignatureRow, SignatureState

#: The label of every issue that the health monitor files for a signature.
LOG_ERROR_LABEL = "log-error"
_TITLE_PREFIX = "Health review: "
_TITLE_LENGTH = 100
_SIGNATURE_HASH_LENGTH = 16
_EXAMPLES_KEPT = 3
#: GitHub refuses an issue body over 65,536 characters. The texts of an issue's signatures share this
#: many.
_BODY_TEXT_LENGTH = 15_000
#: The longest Why of the issue of a pass, which leaves room for the body's other lines.
_BODY_LENGTH = 60_000
#: The characters of the short line of a signature beside its text: the count, the hash and the marks.
_SHORT_LINE_FRAME = 50
#: The step of the worker of a log-error issue that checks the level of each signature's line.
_LEVEL_STEP = "Check the level of each signature's line against *Log levels* of the coding standard."
#: The outcome of a log-error issue whose lines need no fix.
_NOTHING_TO_FIX_STEP = (
    "When each level is right and nothing needs a fix, drop the issue with `yesmerge backlog drop` and the reason."
)
#: The prefix of the line with which the worker of a moved review names each public task that it filed.
PUBLIC_TASK_PREFIX = "Public task: "
#: The line of a public task, with the task's repository and its number.
_PUBLIC_TASK = re.compile(rf"{re.escape(PUBLIC_TASK_PREFIX)}([\w.-]+/[\w.-]+)#(\d+)")

#: A URL: a scheme such as `https` and `://` at the start of a word, up to the next whitespace or quote.
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"`]*")
#: A word that starts with `/` or `~/`, after the start, a whitespace or a quote, up to the next
#: whitespace or quote.
_PATH = re.compile(r"(?<![^\s'\"`])~?/[^\s'\"`]*")
_HEX_RUN = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{7,}(?![0-9a-fA-F])")
_DIGITS = re.compile(r"\d+")
_WHITESPACE = re.compile(r"\s+")
#: A date and time that the signature's numbers became, such as `<n>-<n>-<n>T<n>:<n>:<n>.<n>Z` or
#: `<n>-<n>-<n> <n>:<n>:<n>,<n>`, with whitespace or an end of the text on each side.
_PLACEHOLDER_TIME = re.compile(r"(?<!\S)<n>-<n>-<n>[T ]<n>:<n>(?::<n>)?(?:[.,]<n>)?(?:Z|[+-]<n>(?::<n>)?)?(?!\S)")

#: How much of a record's cause and of its raw text each line of an urgent notice carries.
_URGENT_TEXT_LENGTH = 300
#: The local hour of Sunday from which the week before is due: its report and its direction checks.
_REPORT_HOUR = 6
#: The number of Sunday in `date.weekday`.
SUNDAY = 6
#: The weeks before the report's week that the report compares it with.
_EARLIER_WEEKS = 4


def signature(message: str) -> str:
    """The message with each URL, each path, each hexadecimal id and each number replaced, and its runs
    of whitespace collapsed, in that order."""
    without_paths = _PATH.sub("<path>", _URL.sub("<url>", message))
    without_ids = _HEX_RUN.sub(lambda run: "<id>" if _is_an_id(run.group()) else run.group(), without_paths)
    return _WHITESPACE.sub(" ", _DIGITS.sub("<n>", without_ids)).strip()


def _is_an_id(run: str) -> bool:
    return any(character.isdigit() for character in run) and any(character in "abcdef" for character in run)


def signature_hash(signature_text: str) -> str:
    """The first 16 hexadecimal characters of the sha256 of the signature."""
    return hashlib.sha256(signature_text.encode()).hexdigest()[:_SIGNATURE_HASH_LENGTH]


def issue_title(signature_text: str) -> str:
    """`Health review: ` and the signature without its dates and times, cut at 100 characters with `…`
    as the last one when cut. A cut drops the whitespace before the `…`."""
    return cut_text(f"{_TITLE_PREFIX}{_without_times(signature_text)}", _TITLE_LENGTH)


def pass_title(signature_texts: Sequence[str]) -> str:
    """The title of the issue of one pass: the title of its signature, or the count of its signatures and
    the first one, without its dates and times and cut as `issue_title` cuts."""
    first = signature_texts[0]
    if len(signature_texts) == 1:
        return issue_title(first)
    return cut_text(f"{_TITLE_PREFIX}{len(signature_texts)} signatures, first {_without_times(first)}", _TITLE_LENGTH)


def _without_times(signature_text: str) -> str:
    """The signature without each date and time, with its runs of whitespace collapsed. The
    signature stays whole when it holds nothing else."""
    remaining = _WHITESPACE.sub(" ", _PLACEHOLDER_TIME.sub("", signature_text)).strip()
    return remaining or signature_text


@dataclass(frozen=True)
class PassSignature:
    """One signature of the issue of a pass: its text, its evidence, and the line that names its earlier
    issue, or None."""

    signature_text: str
    evidence: Evidence
    earlier: str | None


@dataclass(frozen=True)
class MovedIssue:
    """Where a moved issue and its project stand: the issue repository that holds the issue, and the
    project's public repository with its primary checkout, which holds the code."""

    issue_repo: str
    repo: str
    checkout: Path


def pass_why(signatures: Sequence[PassSignature], moved: MovedIssue | None) -> str:
    """The Why of the issue of one pass: the section of its signature and the worker's steps, or a line
    that gives the worker's steps, then each signature's section under its number. The steps check the
    level of each line, then fix the cause, correct a wrong level, or both, or drop the issue when
    nothing needs a fix. For several signatures, they also file each other cause apart. In a moved
    issue, the worker files each fix as a task of the public repository in place of a PR, as
    `_public_task_steps` says. When those sections pass `_BODY_LENGTH`, each signature gets one short
    line instead: its count, its hash and its text cut at its share, so that the issue names every
    signature. Only a pass of over a thousand signatures loses the end of that list."""
    count = len(signatures)
    if count == 1:
        fix = "Then fix the cause of the error, correct a wrong level, or both, in one PR."
        fix = fix if moved is None else _public_task_steps(moved)
        return f"{_signature_section(signatures[0], count)}\n\n{_LEVEL_STEP} {fix} {_NOTHING_TO_FIX_STEP}"
    fix = (
        "Fix their shared cause, correct each wrong level, or both, in one PR, and file a backlog issue with "
        "`yesmerge backlog file` for each signature of another cause."
    )
    fix = fix if moved is None else _public_task_steps(moved)
    header = f"the health monitor read {count} new error signatures. {_LEVEL_STEP} {fix} {_NOTHING_TO_FIX_STEP}"
    sections = [
        f"### Signature {number}\n\n{_signature_section(signature, count)}"
        for number, signature in enumerate(signatures, start=1)
    ]
    body = "\n\n".join([header, *sections])
    if len(body) <= _BODY_LENGTH:
        return body
    share = max(1, (_BODY_LENGTH - len(header)) // count - _SHORT_LINE_FRAME)
    lines = [
        f"- {times_text(signature.evidence.count)}, signature {signature_hash(signature.signature_text)}: "
        f"`{cut_text(signature.signature_text, share)}`"
        for signature in signatures
    ]
    return cut_text("\n\n".join([header, "\n".join(lines)]), _BODY_LENGTH)


def _public_task_steps(moved: MovedIssue) -> str:
    """The steps of the worker of a moved review, which runs in the checkout of the issue repository: file
    each fix as a task of the public repository from the public checkout, name each task on the review,
    take the review off the backlog, and leave it open for the health step to close."""
    return (
        f"This issue lives in {moved.issue_repo}, and the code of the project lives in the public repository "
        f"{moved.repo}, in the checkout `{moved.checkout}`. Follow the steps of this issue in place of the "
        "development cycle, and open no PR. Run each read and each search of the code in that checkout. Run each "
        f"command that acts on this issue, such as `yesmerge backlog drop`, in your own worktree, whose repository "
        f"is {moved.issue_repo}. File each fix "
        f"of a cause or of a level as a backlog issue of {moved.repo}, one per cause, with "
        f"`cd {shlex.quote(str(moved.checkout))} && yesmerge backlog file --label escape`. Write each such issue without a name of "
        f"this machine, such as a folder or another project. Then post on this issue one line "
        f"`{PUBLIC_TASK_PREFIX}{moved.repo}#<m>` per filed issue. Remove the label `backlog` from this issue with "
        f"`gh issue edit <this issue's number> --repo {moved.issue_repo} --remove-label backlog`. Leave this issue "
        "open, because the health step closes it when every public task has closed. Close YesMerge's record of your "
        "work with `yesmerge work close backlog/<this issue's number> --outcome resolved`."
    )


def public_task_numbers(text: str, repo: str) -> list[int]:
    """The numbers of the issues of `repo` that the lines `Public task: <owner>/<name>#<m>` of `text`
    name, each once, in their order. A line that names another repository counts nowhere."""
    numbers = (int(found[2]) for found in _PUBLIC_TASK.finditer(text) if same_repository(found[1], repo))
    return list(dict.fromkeys(numbers))


@dataclass(frozen=True)
class TasksClosing:
    """How a moved review closes after its public tasks closed, and the newest close time of the tasks,
    or None when a task is gone, because GitHub gives no time of its deletion."""

    closing: Literal["closed as completed", "closed as not planned"]
    closed_at: datetime | None


def closing_of_public_tasks(tasks: Sequence[Issue | None]) -> TasksClosing | None:
    """How a moved review closes once every public task that it names has closed: as completed when every
    task closed as completed, and as not planned otherwise. None while a task is open, or before the
    review names a task. A task that GitHub no longer holds, None, counts as closed as not planned."""
    if not tasks or any(task is not None and task.closing is None for task in tasks):
        return None
    completed = all(task is not None and task.closing == "closed as completed" for task in tasks)
    newest = max((task.closed_at for task in tasks if task is not None and task.closed_at), default=None)
    closed_at = None if None in tasks else newest
    return TasksClosing(closing="closed as completed" if completed else "closed as not planned", closed_at=closed_at)


def _signature_section(signature: PassSignature, signature_count: int) -> str:
    """The signature's evidence in an issue of `signature_count` signatures, and its earlier issue."""
    section = issue_why(signature.signature_text, signature.evidence, signature_count)
    return section if signature.earlier is None else f"{section}\n\n{signature.earlier}"


@dataclass(frozen=True)
class Evidence:
    """What the issue of a signature reports: how many times the health monitor read the error, the
    first and the last time, the newest samples first, and the source that read them."""

    count: int
    first_at: datetime
    last_at: datetime
    samples: tuple[Sample, ...]
    source: str


def issue_why(signature_text: str, evidence: Evidence, signature_count: int = 1) -> str:
    """The Why of the issue of a signature: the count, the first and the last time, the `Signature:`
    line, the signature, and the time and the log file of up to three examples. The issue leaves out
    the raw text of each example, which can name the machine's folders and projects, and the worker
    reads the line in its log file. The signature is cut at a length that keeps the body within
    GitHub's limit."""
    lines = [
        f"the health monitor read this error {times_text(evidence.count)} from {evidence.first_at:%Y-%m-%d %H:%M} UTC "
        f"to {evidence.last_at:%Y-%m-%d %H:%M} UTC.",
        "",
        f"Signature: {signature_hash(signature_text)}",
        "",
        f"`{cut_text(signature_text, _BODY_TEXT_LENGTH // signature_count)}`",
        "",
        "The newest lines of the signature:",
        "",
        *(_sample_line(sample, evidence.source) for sample in evidence.samples[:_EXAMPLES_KEPT]),
    ]
    return "\n".join(lines)


def _sample_line(sample: Sample, source: str) -> str:
    """The time of the sample in UTC, and its log file, or its source when the sample names no file."""
    place = f"the source {source}" if sample.file is None else f"`{sample.file}`"
    return f"- {sample.at.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC, {place}"


def times_text(count: int) -> str:
    """`1 time`, or the count and `times`."""
    return "1 time" if count == 1 else f"{count} times"


def signature_text(record: Record, message_pattern: str | None) -> str:
    """The record's service, a colon and a space, and its message, normalised by `signature`. The one
    group of `message_pattern` replaces the message where the pattern finds a match. A record without
    a service has the message alone."""
    found = None if message_pattern is None else re.search(message_pattern, record.message)
    message = record.message if found is None else found.group(1)
    return signature(message if record.service is None else f"{record.service}: {message}")


def evidence_of_row(row: SignatureRow) -> Evidence:
    """The evidence of a signature row that the health monitor files, with its newest samples first."""
    return Evidence(
        count=row.count,
        first_at=row.first_at,
        last_at=row.last_at,
        samples=tuple(reversed(row.samples)),
        source=row.source,
    )


@dataclass(frozen=True)
class UrgentLine:
    """What the urgent notice of a record says: the project, the record, the local time of the record,
    its signature row's count, whether the signature is new, and the state of the row with its issue."""

    repo: str
    record: Record
    local_time: str
    count: int
    new: bool
    state: SignatureState
    issue: IssueReference | None


def urgent_notice_text(line: UrgentLine) -> str:
    """The five lines of the urgent notice. The first line names the cause, because ntfy shows only
    the first line of a notice."""
    lines = "1 line" if line.count == 1 else f"{line.count} lines"
    return "\n".join(
        [
            f"🔴 {cut_text(_cause(line.record), _URGENT_TEXT_LENGTH)}",
            f"{line.repo}, {line.record.level} at {line.local_time}",
            cut_text(line.record.text, _URGENT_TEXT_LENGTH),
            f"{lines}, signature {'new' if line.new else 'known'}.",
            _urgent_state_line(line.state, None if line.issue is None else line.issue.name_in(line.repo)),
        ]
    )


def _cause(record: Record) -> str:
    """The record's service, a colon and a space, and its message, on one line. A record without a
    service has the message alone."""
    message = _WHITESPACE.sub(" ", record.message).strip()
    return message if record.service is None else f"{record.service}: {message}"


def _urgent_state_line(state: SignatureState, issue: str | None) -> str:
    """Where the signature row stands once the pass has filed what it could. `issue` names the row's
    issue as a text of the project's repository names it, such as `#7`."""
    match state:
        case "waiting":
            return "Its issue is filed once GitHub answers."
        case "issued":
            return f"Its urgent issue is {issue}, and a worker starts on it now."
        case "closed":
            return f"Its issue {issue} closed as completed."
        case "ignored":
            return f"Its issue {issue} was closed as not planned."
        case "counting":
            raise ValueError("a row of warnings has no urgent line, because no urgent level is a warning level")


@dataclass(frozen=True)
class ReportWeek:
    """The week of a weekly health report, from its Sunday, `first`, to its Saturday, `last`."""

    first: date
    last: date

    @property
    def report_day(self) -> date:
        """The Sunday after the week, from whose 06:00 the report is due."""
        return self.last + timedelta(days=1)


def report_week(now: datetime) -> ReportWeek:
    """The week that the newest Sunday 06:00 local time at or before `now` reports: the seven days
    before that Sunday."""
    shifted = now.astimezone() - timedelta(hours=_REPORT_HOUR)
    sunday = shifted.date() - timedelta(days=(shifted.weekday() - SUNDAY) % 7)
    return week_from(sunday - timedelta(days=7))


def week_from(sunday: date) -> ReportWeek:
    """The week from `sunday` to the Saturday after it."""
    if sunday.weekday() != SUNDAY:
        raise ValueError(f"{sunday} is no Sunday")
    return ReportWeek(first=sunday, last=sunday + timedelta(days=6))


def report_weeks(week: ReportWeek) -> list[ReportWeek]:
    """The four weeks before `week`, then `week`: the oldest first."""
    return [week_from(week.first - timedelta(weeks=n)) for n in range(_EARLIER_WEEKS, -1, -1)]


def week_index(weeks: Sequence[ReportWeek], day: date) -> int | None:
    """The index of the week that holds `day`, or None outside the weeks."""
    return next((index for index, week in enumerate(weeks) if week.first <= day <= week.last), None)


def week_sums(weeks: Sequence[ReportWeek], dated: Iterable[tuple[date, int]]) -> list[int]:
    """The sum of the amounts of each week, by the day of each amount."""
    sums = [0] * len(weeks)
    for day, amount in dated:
        index = week_index(weeks, day)
        if index is not None:
            sums[index] += amount
    return sums


def week_counts(weeks: Sequence[ReportWeek], moments: Iterable[datetime | None]) -> list[int]:
    """How many of `moments` fall on a local day of each week. A missing moment counts nowhere."""
    return week_sums(weeks, ((moment.astimezone().date(), 1) for moment in moments if moment is not None))


def started_rows(weeks: Sequence[ReportWeek], rows: Sequence[SignatureRow]) -> tuple[list[int], list[int]]:
    """For each week, how many rows started in it as a new signature, and how many as a signature
    that came back. A row came back when an earlier row of its hash and level class exists, which
    can only be a closed row, since a signature has at most one open row per level class."""
    new, returned = [0] * len(weeks), [0] * len(weeks)
    for row in rows:
        index = week_index(weeks, row.first_at.astimezone().date())
        if index is None:
            continue
        earlier = any(
            other.hash == row.hash and other.level_class == row.level_class and other.first_at < row.first_at
            for other in rows
        )
        (returned if earlier else new)[index] += 1
    return new, returned
