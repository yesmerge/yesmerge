"""The sweep's share of the tier rules: it adopts each open PR that has no work item, and with
`--tiers` it repairs each tier label that shows less attention than the tier of the PR's work item.
The sweep also writes the first tier row of an untiered work item whose PR is open."""

import functools
import sys
from datetime import UTC, datetime

from yesmerge.cli.tier import write_tier_label
from yesmerge.cli.work_items import project_human_list, record_the_intake_of_the_pull_request
from yesmerge.domain.tiers import (
    UntieredError,
    intake_of_labels,
    labels_show,
    tier_label,
    tier_labels_text,
    tier_states,
)
from yesmerge.models import YesMergeError
from yesmerge.models.github import OpenPullRequests
from yesmerge.models.tier_changes import Tier
from yesmerge.models.work import NewWorkItem
from yesmerge.origins import github
from yesmerge.project import load_project_config
from yesmerge.services.github_cache import LIVE, PULL_REQUEST, GithubCache, cached
from yesmerge.store.runner_errors import log_runner_error
from yesmerge.store.tier_changes import tier_changes_of_open_work_items, tiers_of
from yesmerge.store.work import add_work_item, find_open_work_item, find_work_item_of_pr


def adopt_open_pull_requests(cache: GithubCache, open_prs: OpenPullRequests) -> None:
    """Create the work item of each open PR that no work item carries and whose branch has no open
    work item, with the intake that the PR's one tier label gives. A PR with no tier label or with
    two is printed and left alone."""
    connection, project_id = cache.connection, cache.project.id
    at = datetime.now(UTC)
    for pull_request in open_prs.pull_requests:
        branch = pull_request.head_branch
        if (
            branch == open_prs.default_branch
            or find_work_item_of_pr(connection, project_id, pull_request.number) is not None
            or find_open_work_item(connection, project_id, branch) is not None
        ):
            continue
        try:
            intake = intake_of_labels(pull_request.labels, f"PR #{pull_request.number}")
        except UntieredError as untiered:
            print(f"not adopted: {branch}: {untiered}")
            continue
        if add_work_item(connection, NewWorkItem(project_id=project_id, branch=branch, intake=intake, at=at)):
            print(f"adopted PR #{pull_request.number}: created the work item of {branch}, tier {intake.tier}")


def record_the_intakes(cache: GithubCache, open_prs: OpenPullRequests) -> None:
    """Write the first tier row of each untiered open work item that carries the number of an open
    PR, from the PR as a live read gives it. The sweep wrote the PR number of each open work item
    before. A refusal of the PR is printed, and the sweep goes on. A read that fails raises."""
    connection = cache.connection
    human_list = functools.cache(lambda: project_human_list(load_project_config(cache.project.primary_checkout)))
    for pull_request in open_prs.pull_requests:
        item = find_open_work_item(connection, cache.project.id, pull_request.head_branch)
        if item is None or item.pr_number != pull_request.number or tiers_of(connection, item.id):
            continue
        read = cached(cache, PULL_REQUEST, str(pull_request.number), LIVE).answer
        try:
            written = record_the_intake_of_the_pull_request(connection, item, read, human_list())
        except YesMergeError as refusal:
            print(f"no first tier row: {refusal}")
            continue
        if written is not None:
            print(written)


def repair_tier_labels(cache: GithubCache, open_prs: OpenPullRequests) -> bool:
    """Make the labels of each open work item's open PR show the work item's tier, when the cached
    labels show less attention. Labels that show more attention are printed and left alone. A failed
    repair is printed and logged. Returns whether every repair that was due succeeded."""
    labels_of = {pull_request.number: pull_request.labels for pull_request in open_prs.pull_requests}
    succeeded = True
    for state in tier_states(tier_changes_of_open_work_items(cache.connection, cache.project.id)):
        pr = state.pr
        if pr is None or pr not in labels_of:
            continue
        match labels_show(labels_of[pr], state.tier):
            case "more attention":
                print(f"PR #{pr} shows {tier_labels_text(labels_of[pr])}, above its tier {state.tier}; left as it is")
            case "less attention":
                try:
                    _repair(cache, pr, state.tier)
                except YesMergeError as error:
                    failure = f"a GitHub write of the label repair of PR #{pr} failed: {error}"
                    print(failure, file=sys.stderr)
                    log_runner_error(cache.project.repo, failure)
                    succeeded = False
            case "the tier":
                pass
    return succeeded


def _repair(cache: GithubCache, pr: int, tier: Tier) -> None:
    """Read the PR live and, when its labels still show less attention than `tier`, make them show
    `tier` and post the comment that names `yesmerge tier set`."""
    labels = cached(cache, PULL_REQUEST, str(pr), LIVE).answer.labels
    if labels_show(labels, tier) != "less attention":
        return
    repo, timeout = cache.project.repo, cache.timeout
    write_tier_label(repo, pr, labels, tier, timeout)
    comment = (
        f"The labels of this PR showed {tier_labels_text(labels)}, and its tier in the YesMerge database is "
        f"{tier_label(tier)}. YesMerge set the label to {tier_label(tier)}, because the label only shows the tier. "
        f"The human moves a tier with `yesmerge tier set {pr} --to <tier> --reason <why>`."
    )
    github.add_comment(repo, pr, comment, timeout)
    print(f"repaired the tier label of PR #{pr}: {tier_labels_text(labels)} -> {tier_label(tier)}")
