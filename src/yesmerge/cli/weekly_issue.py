"""The weekly backlog issue of a step of the runner pass, such as the issue of the week's vendor check,
which the vendor step files. A pass step of an add-on can file its own weekly issue too. From
Sunday 06:00, a step files the week's issue once. A row of `health_cursors` holds the first day of
the newest week whose issue the step filed or found, so that an empty answer of GitHub's list of the
label's issues files no second issue of the week. The step builds the week's issue from the label's
issues, open and closed. A GitHub call that fails is printed, and the next pass tries again. A dry
run prints the issue that the step would file, and writes nothing."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from yesmerge.cli.backlog import BacklogItem, file_issue
from yesmerge.cli.gate import GateRun
from yesmerge.domain.display import pass_line
from yesmerge.domain.health import ReportWeek
from yesmerge.models import YesMergeError
from yesmerge.models.github import ListedIssue
from yesmerge.models.health import SourceCursor
from yesmerge.origins import github
from yesmerge.store.health import put_cursor, source_cursor
from yesmerge.store.transaction import write_transaction


@dataclass(frozen=True)
class WeeklyIssue:
    """The issue of one week of one step, and where the step keeps the week that it reached."""

    #: The step's name, which starts each line that the filing prints.
    step: str
    #: What the issue asks for, in the line of a failed filing, such as "the weekly health report".
    subject: str
    #: The row of `health_cursors`. A space keeps the name apart from every source's name.
    cursor: str
    #: The label that every issue of the step carries, beside the label `backlog`.
    label: str
    week: ReportWeek
    #: The week's issue, built from every issue of the label, open and closed.
    item: Callable[[Sequence[ListedIssue]], BacklogItem]


def file_weekly_issue(run: GateRun, weekly: WeeklyIssue, *, dry_run: bool) -> int | None:
    """File the week's issue, unless the step's cursor holds the week, or an issue with the step's
    label carries the week's title already. Return the number of the filed issue, or None when the
    pass filed nothing. The step asks GitHub again after an empty list before it files, for a week
    that the cursor has not reached yet."""
    repo = run.project.repo
    if cursor_week(run, weekly.cursor) >= weekly.week.first:
        return None
    try:
        listed = github.issues_with_label(repo, weekly.label, "all", run.timeout)
        item = weekly.item(listed)
        if any(issue.title == item.title for issue in listed):
            if not dry_run:
                put_cursor_week(run, weekly.cursor, weekly.week)
            return None
        if dry_run:
            pass_line(weekly.step, f"would file in {repo}: {item.title}")
            return None
        filed = file_issue(repo, run.timeout, item)
    except YesMergeError as error:
        pass_line(weekly.step, f"could not file {weekly.subject}, the next pass tries again: {error}")
        return None
    put_cursor_week(run, weekly.cursor, weekly.week)
    pass_line(weekly.step, f"filed {repo}#{filed.number}: {item.title}")
    return filed.number


def cursor_week(run: GateRun, cursor_name: str) -> date:
    """The week that the row `cursor_name` of `health_cursors` holds, such as the first day of the newest
    week whose issue the step filed or found, or `date.min` before the row's first write. A row without
    a week raises, since every step that writes such a row writes the week."""
    cursor = source_cursor(run.connection, run.project.id, cursor_name)
    if cursor is None:
        return date.min
    if cursor.cursor is None:
        raise YesMergeError(f"the row {cursor_name!r} of health_cursors holds no week")
    return date.fromisoformat(cursor.cursor)


def put_cursor_week(run: GateRun, cursor_name: str, week: ReportWeek) -> None:
    """Write the first day of `week` into the row `cursor_name` of `health_cursors`."""
    cursor = SourceCursor(project_id=run.project.id, source=cursor_name, cursor=week.first.isoformat())
    with write_transaction(run.connection):
        put_cursor(run.connection, cursor)
