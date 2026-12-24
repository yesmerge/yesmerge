"""The weekly backlog issue of a step of the runner pass, such as the issue of the week's vendor check,
which the vendor step files. A pass step of an add-on can file its own weekly issue too. From
Sunday 06:00, a step files the week's issue once. A row of `health_cursors` holds the first day of
the newest week whose issue the step filed or found, so that an empty answer of GitHub's list of the
label's issues files no second issue of the week. The step builds the week's issue from the label's
issues, open and closed. A step lists and files in the issue repository of its project, which
`[health] issue_repos` of the machine config names. A GitHub call that fails is printed, and the next
pass tries again. A dry run prints the issue that the step would file, and writes nothing. The module
also holds the check that a filing in an issue repository other than the project's own goes to a
private repository, which the health step makes too, and the place of a moved issue and of its project,
with the sentences of a moved weekly issue that name that place."""

import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from yesmerge.cli.backlog import BacklogItem, file_issue
from yesmerge.cli.gate import GateRun
from yesmerge.config import issue_repository
from yesmerge.domain.display import pass_line
from yesmerge.domain.health import MovedIssue, ReportWeek
from yesmerge.models import YesMergeError
from yesmerge.models.github import IssueReference, ListedIssue, same_repository
from yesmerge.models.health import SourceCursor
from yesmerge.origins import github
from yesmerge.prompts import filled_prompt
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


def file_weekly_issue(run: GateRun, weekly: WeeklyIssue, *, dry_run: bool) -> IssueReference | None:
    """File the week's issue, unless the step's cursor holds the week, or an issue with the step's
    label carries the week's title already. Return the filed issue, or None when the pass filed
    nothing. The step asks GitHub again after an empty list before it files, for a week
    that the cursor has not reached yet."""
    repo = issue_repository(run.project)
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
        filed = file_issue(checked_issue_repository(run, repo), run.timeout, item)
    except YesMergeError as error:
        pass_line(weekly.step, f"could not file {weekly.subject} in {repo}, the next pass tries again: {error}")
        return None
    put_cursor_week(run, weekly.cursor, weekly.week)
    pass_line(weekly.step, f"filed {repo}#{filed.number}: {item.title}")
    return IssueReference(repo=repo, number=filed.number)


def checked_issue_repository(run: GateRun, repo: str) -> str:
    """`repo`, the issue repository of the run's project, for a filing. Raises when `repo` differs
    from the project's own repository and is public, because its issues describe the machine. Raises
    also when GitHub cannot say whether `repo` is private."""
    if same_repository(repo, run.project.repo) or github.repository_is_private(repo, run.timeout):
        return repo
    raise YesMergeError(f"the issue repository {repo} is public, so the step files nothing")


def moved_issue(run: GateRun, repo: str) -> MovedIssue | None:
    """Where an issue of the run's project in the issue repository `repo` and the project stand, or None
    when `repo` is the project's own repository."""
    if same_repository(repo, run.project.repo):
        return None
    return MovedIssue(issue_repo=repo, repo=run.project.repo, checkout=run.project.primary_checkout)


def moved_issue_text(moved: MovedIssue | None) -> str:
    """The sentences of the prompt `vendors/moved_issue.md` for the issue `moved`, after one space, which
    close the first paragraph of a weekly issue's body. An issue in its project's own repository gets
    nothing."""
    if moved is None:
        return ""
    text = filled_prompt(
        "vendors/moved_issue.md",
        repo=moved.repo,
        issue_repo=moved.issue_repo,
        checkout=shlex.quote(str(moved.checkout)),
    )
    return f" {text.strip()}"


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
