"""The reads of the YesMerge mechanisms that the core and the weekly report share: the escapes whose
repair merged in a period and the files of their merges, which the signal `repeated-problems` of the
health step measures, the tokens of stage E of each merged PR, and the runs of the inventors, which the
Reviews tab of the dashboard shows."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime

from yesmerge.cli.usage import attribution_now, phases_now
from yesmerge.config import load_machine_config
from yesmerge.domain.attribution import Phase
from yesmerge.domain.inventor_numbers import InventorFacts
from yesmerge.domain.pricing import summed_usage
from yesmerge.models import Project, YesMergeError
from yesmerge.models.escapes import ListedEscape, MergedPr
from yesmerge.models.process_counts import ProjectPeriod
from yesmerge.models.usage import UsageByModel
from yesmerge.origins import git
from yesmerge.project import ProjectConfig, default_branch_of
from yesmerge.store.challenges import (
    design_reports,
    failed_design_runs,
    judged_report_facts,
    ranked_choices_of_project,
)
from yesmerge.store.connection import Connection
from yesmerge.store.escapes import escapes_since
from yesmerge.store.usage import attributions_between, attributions_of_sessions, oldest_attribution_at
from yesmerge.store.work import every_lease

#: The phases of the attribution rows that make up stage E.
_STAGE_E_PHASES: frozenset[Phase] = frozenset({"review", "design review", "fixes", "design fixes"})


def read_inventor_facts(connection: Connection, period: ProjectPeriod, config: ProjectConfig) -> InventorFacts:
    """Every run of the project's inventors and of their judges that ended before the end of the
    period. The tokens of a report come from its row, or else from the usage records of its Claude
    session."""
    reports = design_reports(connection, period.project_id, period.until)
    usage = {report.id: report.usage for report in reports if report.usage is not None}
    # A session id of None maps to the text `None`, which names no session of the usage records.
    claude = {str(report.session_id): report.id for report in reports if report.usage is None}
    by_report: defaultdict[int, list[UsageByModel]] = defaultdict(list)
    since = oldest_attribution_at(connection) or period.until
    for row in attributions_of_sessions(connection, claude.keys(), since):
        by_report[claude[str(row.session_id)]].append({row.model: row.counts})
    usage |= {report: summed_usage(usages) for report, usages in by_report.items()}
    return InventorFacts(
        reports=reports,
        judged=judged_report_facts(connection, period.project_id, period.until),
        choices=ranked_choices_of_project(connection, period.project_id, period.until),
        failed=failed_design_runs(connection, period.project_id, period.until),
        usage=usage,
        configs={period.project_id: config},
    )


def repaired_in(connection: Connection, period: ProjectPeriod) -> list[ListedEscape]:
    """The escapes of the project whose repair merged in the period."""
    escapes = escapes_since(connection, period.project_id, period.since)
    return [escape for escape in escapes if escape.merged_at < period.until]


def repair_files(  # noqa: PLR0913 -- a bundle of the project and its config would serve this call and `files_of_merges` alone
    project: Project, config: ProjectConfig, escapes: Sequence[ListedEscape], merged: Sequence[MergedPr]
) -> dict[int, list[str]]:
    """The files of the merge of each repair of the `escapes`, by the repair PR's number, as
    `_repair_merges` picks the repairs from the `merged` PRs."""
    repairs = _repair_merges(escapes, merged)
    files = files_of_merges(project, config, list(repairs.values()), load_machine_config().call_timeout_seconds)
    return {repair: files[merge] for repair, merge in repairs.items()}


def _repair_merges(escapes: Sequence[ListedEscape], merged: Sequence[MergedPr]) -> dict[int, str]:
    """The merge commit of each repair of an escape with a cause, by the repair PR's number. A repair
    whose delivery holds no merge commit is left out."""
    merge_of = {pr.work_item_id: pr.merge_sha for pr in merged if pr.merge_sha is not None}
    return {
        escape.repair_pr: merge_of[escape.work_item_id]
        for escape in escapes
        if escape.cause is not None and escape.work_item_id in merge_of
    }


def files_of_merges(  # noqa: PLR0913 -- a bundle of the project and its config would serve these two calls alone
    project: Project, config: ProjectConfig, commits: Sequence[str], timeout: float
) -> dict[str, list[str]]:
    """The files that each merge commit brought, by the commit, from the project's primary checkout.
    The checkout lacks the merge of a project's newest delivery until a later fetch, because
    `yesmerge deliver` fetches the default branch before its merge. So a read that misses a commit
    fetches the default branch and reads again. A commit that the checkout still lacks raises."""
    checkout = project.primary_checkout
    files = git.files_of_commits(checkout, commits, timeout)
    if len(files) < len(set(commits)):
        git.fetch(checkout, default_branch_of(config.project, checkout, timeout), timeout)
        files = git.files_of_commits(checkout, commits, timeout)
    if len(files) < len(set(commits)):
        missing = len(set(commits)) - len(files)
        raise YesMergeError(
            f"after a fetch, the primary checkout still lacks {missing} of the {len(set(commits))} merge commits of the weeks"
        )
    return files


def stage_e_usage(connection: Connection, merged: Sequence[MergedPr]) -> dict[int, UsageByModel]:
    """The tokens of the attribution rows of stage E of each merged PR, by its work item's id. A PR
    whose first review is older than the oldest row that the prune kept is left out, since its rows
    are gone. The PRs can belong to more than one project, as on the Reviews tab of the dashboard,
    which reads the rows once for every project."""
    merged_ids = {pr.work_item_id for pr in merged}
    # Stage E holds the review and the fixes of a design spec too, so the rule needs no PR's files to
    # tell a design item from another.
    phases = phases_now(connection, merged_ids, lambda _item: ())
    end = max((pr.merged_at for pr in merged), default=datetime.now(UTC))
    kept_since = oldest_attribution_at(connection) or end
    first_reviews = {item: phases.times[item].first_review_at for item in merged_ids}
    usages: dict[int, list[UsageByModel]] = {
        item: [] for item, first in first_reviews.items() if first is None or first >= kept_since
    }
    start = min((first for first in first_reviews.values() if first is not None), default=end)
    attribution = attribution_now(connection, every_lease(connection), start)
    for row in attributions_between(connection, start, end):
        item = attribution.work_item(row)
        if item in usages and phases.phase(attribution, row) in _STAGE_E_PHASES:
            usages[item].append({row.model: row.counts})
    return {item: summed_usage(item_usages) for item, item_usages in usages.items()}
