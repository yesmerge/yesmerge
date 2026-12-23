"""The complexity summary comment of a PR on GitHub, which `yesmerge complexity summary`, each
feature or review_round checkpoint of a work item with a PR, and each demotion bring up to date.
The module also holds the readers of the summary's inputs, the stored records of a PR's work item
and the project's `[complexity]` section, which the other complexity commands share."""

from collections.abc import Sequence
from pathlib import Path

from yesmerge.cli.work_items import work_item_of_pr
from yesmerge.config import load_machine_config
from yesmerge.domain.complexity import Ladder, alarms, budget_warning, current_tier
from yesmerge.domain.complexity_comments import SUMMARY_MARKER, CommentFacts, summary_body
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.complexity import ComplexityCheckpoint
from yesmerge.models.tier_changes import Tier
from yesmerge.origins import git, github
from yesmerge.project import (
    ComplexitySection,
    ProjectConfig,
    TiersSection,
    load_project_config,
    project_config_path,
)
from yesmerge.store.complexity import checkpoints_of
from yesmerge.store.connection import open_database
from yesmerge.store.projects import registered_project
from yesmerge.store.tier_changes import tiers_of


class Refreshed(FrozenModel):
    """What a refresh of a PR's complexity summary gives back."""

    #: The body of the summary comment, without its marker.
    summary: str
    #: The line that says which comment changed.
    changes: str


class CommentTarget(FrozenModel):
    """The PR whose summary comment a command brings up to date, and the configuration it reads."""

    repo: str
    pr: int
    complexity: ComplexitySection
    #: The patterns of `[project] test_paths`, which tell a test file from a source file.
    test_paths: tuple[str, ...]
    tiers: TiersSection
    timeout: float


class StoredRecords(FrozenModel):
    """What a command that names a PR reads: the project's primary checkout and repository, the
    checkpoints of the PR's work item, oldest first, its tiers, the intake first, and the project's
    `yesmerge.toml`."""

    checkout: Path
    repo: str
    timeout: float
    rows: list[ComplexityCheckpoint]
    tiers: list[Tier]
    config: ProjectConfig


def refresh_complexity_summary(pr: int) -> Refreshed:
    """Bring the PR's summary comment up to date from the stored rows of its work item."""
    records = records_of_pr(pr)
    config = records.config
    target = CommentTarget(
        repo=records.repo,
        pr=pr,
        complexity=complexity_section(config, records.checkout),
        test_paths=tuple(config.test_paths),
        tiers=config.tiers,
        timeout=records.timeout,
    )
    return refresh_summary(target, records.rows, records.tiers)


def records_of_pr(pr: int) -> StoredRecords:
    """The stored records of the PR's work item, in the project of the current folder."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = git.primary_checkout(Path.cwd(), timeout)
    with open_database() as connection:
        project = registered_project(connection, checkout)
        item = work_item_of_pr(connection, project, pr, timeout)
        rows = checkpoints_of(connection, item.id)
        tiers = tiers_of(connection, item.id)
    config = load_project_config(checkout)
    return StoredRecords(checkout=checkout, repo=project.repo, timeout=timeout, rows=rows, tiers=tiers, config=config)


def complexity_section(config: ProjectConfig, checkout: Path) -> ComplexitySection:
    """The project's `[complexity]` section. A project without the section raises."""
    if config.complexity is None:
        raise YesMergeError(f"{project_config_path(checkout)} has no [complexity] section")
    return config.complexity


def refresh_summary(target: CommentTarget, rows: Sequence[ComplexityCheckpoint], tiers: Sequence[Tier]) -> Refreshed:
    """Bring the summary comment up to date."""
    try:
        ladder = Ladder.of(rows, target.test_paths)
    except YesMergeError as error:
        raise YesMergeError(f"#{target.pr}: {error}") from error
    pull_request = github.pull_request(target.repo, target.pr, target.timeout)
    tier = current_tier(tiers)
    warning = budget_warning(ladder, tier, target.tiers.auto_max_cognitive_delta)
    facts = CommentFacts(
        ladder=ladder,
        tiers=tuple(tiers),
        pr_head=pull_request.head_sha,
        auto_budget=target.tiers.auto_max_cognitive_delta,
        warnings=(*([] if warning is None else [warning]), *alarms(ladder, tier, target.complexity)),
        test_paths=target.test_paths,
    )
    body = summary_body(facts)
    _put_summary(target, body)
    return Refreshed(summary=body, changes=f"refreshed the complexity summary of #{target.pr}")


def _put_summary(target: CommentTarget, body: str) -> None:
    """Edit the marked summary comment in place, or add it. Two refreshes at one moment can each add
    one, so every later marked comment goes."""
    marked = github.comments_by_marker(target.repo, target.pr, SUMMARY_MARKER, target.timeout)
    text = f"{SUMMARY_MARKER}\n{body}"
    if not marked:
        github.add_comment(target.repo, target.pr, text, target.timeout)
        return
    github.edit_comment(target.repo, marked[0].id, text, target.timeout)
    for duplicate in marked[1:]:
        github.delete_comment(target.repo, duplicate.id, target.timeout)
