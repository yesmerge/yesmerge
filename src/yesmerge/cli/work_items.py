"""How a command finds its work item. A command that finds none refuses and names the command that
creates the work item."""

import functools
import sys
from collections.abc import Callable
from datetime import UTC, datetime

from yesmerge.config import load_machine_config
from yesmerge.domain.human_list import EffectiveList, effective_list
from yesmerge.domain.intake import first_line, intake_of_line
from yesmerge.domain.tiers import labelled_tiers, tier_label, tier_labels_text
from yesmerge.models import Project, YesMergeError
from yesmerge.models.github import PullRequest
from yesmerge.models.tier_changes import NewTierChange
from yesmerge.models.work import WorkItem
from yesmerge.origins import github
from yesmerge.project import ProjectConfig, load_project_config
from yesmerge.store.connection import Connection
from yesmerge.store.tier_changes import add_first_tier_change, tiers_of
from yesmerge.store.work import find_open_work_item, find_work_item_of_pr, set_pr_number

#: What creates the work item of a branch that a command finds without one.
_MISSING_WORK_ITEM = (
    "`yesmerge work start` creates the work item of a branch, and the sweep, `yesmerge lease sweep`, creates the "
    "work item of each open PR that has none"
)
#: What gives a work item to a PR that a command finds without one.
_MISSING_WORK_ITEM_OF_PR = "the sweep, `yesmerge lease sweep`, writes the PR number onto the work item of an open PR"


def work_item_of_branch(connection: Connection, project: Project, branch: str) -> WorkItem:
    """The open work item of the branch, for a command that names no PR."""
    item = find_open_work_item(connection, project.id, branch)
    if item is None:
        raise YesMergeError(f"{branch} has no open work item; {_MISSING_WORK_ITEM}")
    return item


def numbered_work_item_of_pr(connection: Connection, project: Project, pr: int) -> WorkItem:
    """The work item that carries the PR number, for a command that makes no GitHub call."""
    item = find_work_item_of_pr(connection, project.id, pr)
    if item is None:
        raise YesMergeError(f"no work item carries PR #{pr}; {_MISSING_WORK_ITEM_OF_PR}")
    return item


def work_item_of_pr(connection: Connection, project: Project, pr: int, timeout: float) -> WorkItem:  # noqa: PLR0913
    """The work item of `work_item_of_pr_or_branch`, with the PR's head branch read live from GitHub.
    A work item found by the branch then gets the PR number, and an untiered work item its first tier
    row, on every call that finds one. The call reads the PR from GitHub at most once."""
    pull_request = functools.cache(lambda: github.pull_request(project.repo, pr, timeout))
    item = work_item_of_pr_or_branch(connection, project, pr, lambda: pull_request().head_branch)
    if item.pr_number != pr:
        set_pr_number(connection, item, pr)
        item = item.model_copy(update={"pr_number": pr})
    if item.closed_at is None and not tiers_of(connection, item.id):
        human_list = project_human_list(load_project_config(project.primary_checkout))
        written = record_the_intake_of_the_pull_request(connection, item, pull_request(), human_list)
        if written is not None:
            # Standard error, so that the line stays out of a command's JSON.
            print(written, file=sys.stderr)
    return item


def project_human_list(config: ProjectConfig) -> EffectiveList:
    """The effective tier-human list of the project whose `yesmerge.toml` gives `config`, with the
    switches and the own items of the machine config. Each call reads the machine config again."""
    return effective_list(load_machine_config().tiers.human, config.tiers)


def record_the_intake_of_the_pull_request(  # noqa: PLR0913 -- one model of the four would serve only this function
    connection: Connection, item: WorkItem, pull_request: PullRequest, human_list: EffectiveList
) -> str | None:
    """Write the first tier row of the work item from the intake line of its PR, as the caller read
    the PR from GitHub, and return the line that says so. A work item that has a tier row keeps its
    rows, and the call returns None. Refuses a PR whose body starts with no intake line or quotes no
    item of the effective list `human_list` at tier human, a PR with no tier label or two, and a tier
    label that differs from the tier of the intake line."""
    pr = pull_request.number
    try:
        intake = intake_of_line(first_line(pull_request.body), human_list)
    except YesMergeError as error:
        raise YesMergeError(f"PR #{pr} gives its work item no tier: {error}; edit the PR body") from error
    if labelled_tiers(pull_request.labels) != {intake.tier}:
        raise YesMergeError(
            f"PR #{pr} gives its work item no tier: its tier line says tier {intake.tier}, and the PR carries "
            f"{tier_labels_text(pull_request.labels)}; label the PR {tier_label(intake.tier)} alone, or edit the "
            "tier line"
        )
    change = NewTierChange(
        work_item_id=item.id,
        tier=intake.tier,
        cause=intake.criterion,
        reason=f"the tier line of PR {pr}",
        at=datetime.now(UTC),
    )
    if not add_first_tier_change(connection, change):
        return None
    criterion = f", {intake.criterion}" if intake.criterion else ""
    return f"PR #{pr}: first tier row written, tier {intake.tier}{criterion}"


def work_item_of_pr_or_branch(  # noqa: PLR0913
    connection: Connection, project: Project, pr: int, head_branch: Callable[[], str]
) -> WorkItem:
    """The work item that carries the PR number. Without one, the open work item of the PR's head
    branch, which `head_branch` reads only then. Writes nothing."""
    item = find_work_item_of_pr(connection, project.id, pr)
    if item is not None:
        return item
    branch = head_branch()
    item = find_open_work_item(connection, project.id, branch)
    if item is None:
        raise YesMergeError(
            f"no work item carries PR #{pr}, and its branch {branch} has no open one; {_MISSING_WORK_ITEM}"
        )
    return item
