"""The signals on a file and the direction issue.
`yesmerge backlog file` files through `file_and_measure`, which measures the signal `sequence` on the files of
the issue it filed, up to the first file where the signal fired, and `yesmerge challenge pr` measures the signal `same-cause` on the file of the cause outside
its pull request. The health step measures the signal `repeated-problems` on the files of the week's
problems once a week. A signal that fired opens a direction
check: one backlog issue with the label `direction` that names the file.
The counts start at the close of the file's newest closed direction issue, which GitHub holds."""

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from yesmerge.cli.backlog import BacklogItem, drop_issue, file_item
from yesmerge.cli.gate import GateRun
from yesmerge.cli.health_process import repair_files, repaired_in
from yesmerge.cli.note import project_database
from yesmerge.config import load_machine_config
from yesmerge.domain.backlog import ItemText, item_body, parse_body, where_paths
from yesmerge.domain.clock import local_midnight
from yesmerge.domain.direction import (
    DATED_DOCUMENT_FOLDERS,
    DIRECTION_LABEL,
    FileFiring,
    SequenceLink,
    counted_since,
    installed_cause,
    open_checks,
    same_cause_firing,
    sequence_firing,
)
from yesmerge.domain.file_category import file_category
from yesmerge.domain.guard.paths import has_path_prefix
from yesmerge.domain.health import ReportWeek
from yesmerge.domain.kinds import backlog_issue
from yesmerge.domain.repeated_problems import MEASURED_CATEGORIES, file_problems, repeated_problems_firing
from yesmerge.models import Project, YesMergeError
from yesmerge.models.challenges import Challenge
from yesmerge.models.github import BACKLOG_LABEL, ListedIssue, NewIssue
from yesmerge.models.process_counts import ProjectPeriod
from yesmerge.origins import github
from yesmerge.project import DirectionSection, load_project_config
from yesmerge.store.challenges import challenges_of_outside_paths, challenges_of_path
from yesmerge.store.connection import Connection
from yesmerge.store.escapes import merged_prs_in
from yesmerge.store.process_counts import findings_in
from yesmerge.store.projects import project_of_repo

#: The start of the counts of a file that no direction issue has checked yet.
_NEVER_CLOSED = datetime.min.replace(tzinfo=UTC)


def file_and_measure(item: BacklogItem, as_json: bool) -> int:
    """`yesmerge backlog file`: file the item, then print what the measure of the signal `sequence` did,
    to the error output after the JSON of `as_json`."""
    filed = file_item(item, as_json)
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (_, project):
        config = load_project_config(project.primary_checkout).direction
    said = measure_filed_issue(_Repository(project.repo, timeout), filed, config)
    if said is not None:
        print(said, file=sys.stderr if as_json else sys.stdout)
    return 0


def measure_filed_issue(repository: _Repository, filed: ListedIssue, config: DirectionSection) -> str | None:
    """Measure the signal `sequence` on the files of the issue just filed, in the order of its Where line.
    Open a direction check on the first file where the signal fired, so that the measure opens at most
    one direction check for each issue, and return what the measure did. Return None when the signal
    fired on no file. A direction issue fires nothing."""
    paths = parse_body(filed.body).paths
    if not paths or DIRECTION_LABEL in filed.labels:
        return None
    repo, timeout = repository.repo, repository.timeout
    closed = _closed_checks(repo, timeout)
    for path in paths:
        since = _closed_at(closed, path) or _NEVER_CLOSED
        firing = _sequence(repository, path, filed, since, config)
        if firing is not None:
            return open_check(repo, firing, timeout)
    return None


def measure_same_cause(connection: Connection, project: Project, path: str, timeout: float) -> str | None:  # noqa: PLR0913
    """Measure the signal `same-cause` on `path` after an answer named it as the cause, open a direction check when
    the signal fired, and return what the measure did. An installed file counts as its source in YesMerge's
    own project, with the answers of every project, since the challenger of any project reads
    the installed standards and YesMerge's repository holds their source. The measure leaves out a dated document."""
    if has_path_prefix(path, DATED_DOCUMENT_FOLDERS):
        return f"signal same-cause is not measured: {path} is a dated document"
    cause = installed_cause(path)
    if cause is None:
        if where_paths(path) != (path,):
            return f"signal same-cause is not measured: no Where line reads {path} as a file path"
        return _measure(_Cause(project, path), challenges_of_path(connection, project.id, path, ()), timeout)
    home_repository = load_machine_config().supervisor.home_repository
    try:
        home = project_of_repo(connection, home_repository)
    except YesMergeError:
        return f"signal same-cause is not measured: no project is registered for {home_repository}"
    if not (home.primary_checkout / cause.source).is_file():
        return f"signal same-cause is not measured: {home.repo} holds no {cause.source}"
    rows = challenges_of_outside_paths(connection, (cause.source, cause.installed))
    return _measure(_Cause(home, cause.source), rows, timeout)


@dataclass(frozen=True)
class _Cause:
    """The file that the signal `same-cause` measures, and the project that holds the file."""

    project: Project
    path: str


def _measure(cause: _Cause, rows: Sequence[Challenge], timeout: float) -> str | None:
    """Count `rows` for the signal `same-cause` on the cause, and open a direction check in the cause's
    project when the signal fired."""
    repo, path = cause.project.repo, cause.path
    config = load_project_config(cause.project.primary_checkout).direction
    closed_at = _closed_at(_closed_checks(repo, timeout), path)
    since = counted_since(datetime.now(UTC), timedelta(days=config.same_cause_days), closed_at)
    firing = same_cause_firing(path, rows, since, config.same_cause_answers)
    return None if firing is None else open_check(repo, firing, timeout)


def repeated_problems_firings(run: GateRun, week: ReportWeek) -> list[FileFiring]:
    """The signal `repeated-problems` on each file with problems in the report's `week`, from its local
    midnight to the local midnight that ends it. A file outside `MEASURED_CATEGORIES` or in
    `ignored_paths` fires nothing."""
    period = ProjectPeriod(
        project_id=run.project.id, since=local_midnight(week.first), until=local_midnight(week.report_day)
    )
    escapes = repaired_in(run.connection, period)
    files = repair_files(run.project, run.config, escapes, merged_prs_in(run.connection, period))
    problems = file_problems(escapes, files, findings_in(run.connection, period))
    direction = run.config.direction
    paths = sorted(
        {
            problem.path
            for problem in problems
            if problem.path not in direction.ignored_paths
            and file_category(problem.path, run.config) in MEASURED_CATEGORIES
        }
    )
    if not paths:
        return []
    closed = _closed_checks(run.project.repo, run.timeout)
    firings = (
        repeated_problems_firing(
            path,
            problems,
            counted_since(period.until, period.until - period.since, _closed_at(closed, path)),
            direction.repeated_problems,
        )
        for path in paths
    )
    return [firing for firing in firings if firing is not None]


def open_check(repo: str, firing: FileFiring, timeout: float) -> str:
    """File the direction issue of the firing, unless an open direction issue names its file. After
    the filing, drop the new issue when an open direction issue with a lower number names the file,
    because two commands may file at the same moment."""
    path = firing.path
    holder = open_check_of(repo, path, timeout)
    if holder is not None:
        return f"signal {firing.signal} fired on {path}, and direction issue #{holder} checks it already"
    body = item_body(ItemText(why=firing.line, where=path, source=firing.signal))
    labels = (DIRECTION_LABEL, BACKLOG_LABEL)
    number = github.create_issue(
        repo, NewIssue(title=f"Check the direction of {path}", body=body, labels=labels), timeout
    ).number
    holder = open_check_of(repo, path, timeout)
    if holder is not None and holder < number:
        return drop_issue(repo, timeout, number, f"direction issue #{holder} checks {path} already")
    return f"signal {firing.signal} fired on {path}: {firing.line}\nfiled direction issue {repo}#{number}"


def _closed_checks(repo: str, timeout: float) -> list[ListedIssue]:
    """Every closed direction issue of the repository."""
    return github.issues_with_label(repo, DIRECTION_LABEL, "closed", timeout)


def _closed_at(closed: Sequence[ListedIssue], path: str) -> datetime | None:
    """When the newest of the `closed` direction issues of `path` closed, or None when none did."""
    return max(
        (issue.closed_at for issue in closed if issue.closed_at is not None and path in parse_body(issue.body).paths),
        default=None,
    )


def open_check_of(repo: str, path: str, timeout: float) -> int | None:
    """The lowest open direction issue of `path`, or None."""
    return open_checks(github.issues_with_label(repo, DIRECTION_LABEL, "open", timeout)).get(path)


@dataclass(frozen=True)
class _Repository:
    """The repository that a measure reads, and the time limit of each call."""

    repo: str
    timeout: float


def _sequence(  # noqa: PLR0913
    repository: _Repository, path: str, filed: ListedIssue, since: datetime, config: DirectionSection
) -> FileFiring | None:
    """The signal `sequence` on `path`: walk back from the issue just filed, through the pull request that filed
    each issue, to the agent-filed issue that the pull request worked on, `sequence_issues` times.
    Each pull request changed the file, each new issue names it, and each issue was created at
    `since` or later. A file of `ignored_paths` fires nothing."""
    if path in config.ignored_paths:
        return None
    repo, timeout = repository.repo, repository.timeout
    number, body = filed.number, parse_body(filed.body)
    links: list[SequenceLink] = []
    for _ in range(config.sequence_issues):
        if body.from_pr is None or path not in body.paths:
            return None
        worked_on = backlog_issue(github.pull_request(repo, body.from_pr, timeout).head_branch)
        if worked_on is None or path not in {changed.path for changed in github.files(repo, body.from_pr, timeout)}:
            return None
        earlier = github.issue(repo, worked_on, timeout)
        earlier_body = parse_body(earlier.body)
        if earlier_body.from_pr is None or earlier.created_at < since:
            return None
        links.append(SequenceLink(worked_on=worked_on, pull_request=body.from_pr, filed=number))
        number, body = worked_on, earlier_body
    assert body.from_pr is not None, "the loop leaves only an agent-filed issue"
    return sequence_firing(path, body.from_pr, links)
