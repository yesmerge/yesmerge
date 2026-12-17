"""The tier check of a feature or review_round checkpoint, which compares a PR's tier with what the
PR's diff changes. The check demotes a tier-auto PR with a protected change that no small change
covers, and prints the tier check of a tier-human PR."""

from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path

from yesmerge.cli import tier
from yesmerge.cli.direction_events import PullRequestRecords
from yesmerge.cli.work_items import project_human_list
from yesmerge.domain.complexity import current_tier
from yesmerge.domain.gate import carried_migrations, protected_paths
from yesmerge.domain.human_list import EffectiveList
from yesmerge.domain.intake import first_line
from yesmerge.domain.protected_paths import (
    FileTexts,
    OwnPaths,
    ProtectedChanges,
    ProtectedPathFacts,
    protected_changes,
)
from yesmerge.domain.tiers import (
    CHECKPOINT_REASON_PREFIX,
    DiffOnTheHumanList,
    TierReason,
    promotion_refusal,
    tier_check,
    tier_reason,
)
from yesmerge.models import FrozenModel
from yesmerge.models.github import ChangedFile, PullRequest
from yesmerge.origins import git, github
from yesmerge.project import ProjectConfig
from yesmerge.store.tier_changes import tier_changes_of


class Worktree(FrozenModel):
    """The worktree whose diff the tier check reads, from the merge base to the head."""

    tree: Path
    base_sha: str
    head_sha: str
    config: ProjectConfig
    timeout: float


def compare_the_tier_with_the_diff(worktree: Worktree, records: PullRequestRecords, pr: int) -> None:
    """Demote a tier-auto PR with a protected change that no small change covers. Print the tier check
    of a tier-human PR that `yesmerge tier promote` would still move to tier auto, also past a
    challenger's demotion that the worktree's head clears. A tier-auto PR's markdown changes to
    protected paths, at any size, are an event of the signal `protected-change`, which
    `challenge_unanswered_events` runs the challenger on."""
    connection, work_item_id, repo = records.connection, records.item.id, records.project.repo
    rows = tier_changes_of(connection, work_item_id)
    current = current_tier([row.tier for row in rows])
    if current == "auto":
        _demote_an_uncovered_protected_change(worktree, repo, pr)
        return
    if current != "human":
        return
    facts = tier.promotion_facts(records, rows, partial(_protected_changes_at_the_head, worktree, repo, pr))
    if promotion_refusal(rows, "auto", facts) is None:
        _print_the_tier_check(
            worktree,
            repo,
            pr,
            lambda intake_line, human_list: tier_reason(rows[-1], intake_line, human_list, facts.cleared),
        )


def _protected_changes_at_the_head(worktree: Worktree, repo: str, pr: int) -> ProtectedChanges | None:
    """The protected changes of the worktree's head when the head is the PR's head. Otherwise print
    that the tier check waits for a checkpoint at the PR's head, and return None."""
    if _pull_request_at_the_head(worktree, repo, pr, f"the tier check of #{pr} waits") is None:
        return None
    files = _changed_files(worktree, repo, pr)
    return protected_changes(_protected_path_facts(worktree, files, _own_paths(worktree, repo, pr)))


def _demote_an_uncovered_protected_change(worktree: Worktree, repo: str, pr: int) -> None:
    """Demote the tier-auto PR when no small change covers one of its protected changes, such as an
    added file or a change to `yesmerge.toml`. The tier check of a later checkpoint offers the
    promotion once no protected change needs tier human."""
    if _pull_request_at_the_head(worktree, repo, pr, f"the protected paths of #{pr} wait") is None:
        return
    facts = _protected_path_facts(worktree, _changed_files(worktree, repo, pr), _own_paths(worktree, repo, pr))
    changes = protected_changes(facts)
    if changes.uncovered:
        tier.move(
            tier.TierMove("demote", pr, "human", "list-item", f"{CHECKPOINT_REASON_PREFIX}{changes.large_detail}")
        )


def _print_the_tier_check(  # noqa: PLR0913
    worktree: Worktree, repo: str, pr: int, reason_of: Callable[[str, EffectiveList], TierReason]
) -> None:
    """Print what the diff of the tier-human PR holds of the human list, beside the item that holds
    the PR at tier human. `reason_of` gives what holds the PR at tier human from the PR's intake line
    and the project's effective list. The migration files count only while the item of migrations is
    at `human`."""
    pull_request = _pull_request_at_the_head(worktree, repo, pr, f"the tier check of #{pr} waits")
    if pull_request is None:
        return
    files = _changed_files(worktree, repo, pr)
    human_list = project_human_list(worktree.config)
    outcome = protected_paths("auto", _protected_path_facts(worktree, files, _own_paths(worktree, repo, pr)))
    migrations = carried_migrations(files, worktree.config.deliver.migrations)
    diff = DiffOnTheHumanList(
        protected=None if outcome.passed else outcome.detail,
        migrations=migrations if human_list.at_human("migrations") else (),
    )
    print(tier_check(pr, reason_of(first_line(pull_request.body), human_list), diff))


def _changed_files(worktree: Worktree, repo: str, pr: int) -> list[ChangedFile]:
    """Every changed file of the PR. A file list that GitHub may have cut raises."""
    return github.whole_file_list(github.files(repo, pr, worktree.timeout), pr)


def _pull_request_at_the_head(worktree: Worktree, repo: str, pr: int, waiting: str) -> PullRequest | None:  # noqa: PLR0913
    """The PR when its head is the head of the worktree. Otherwise print that `waiting`, a subject and
    its verb, is for a checkpoint at the PR's head, and return None."""
    pull_request = github.pull_request(repo, pr, worktree.timeout)
    if pull_request.head_sha == worktree.head_sha:
        return pull_request
    print(f"{waiting} for a checkpoint at the PR's head {pull_request.head_sha[:8]}")
    return None


def _own_paths(worktree: Worktree, repo: str, pr: int) -> OwnPaths:
    """The own items with paths of the project, and the live read of the PR's conversation comments."""
    comments = partial(github.conversation_comments, repo, pr, worktree.timeout)
    return OwnPaths(project_human_list(worktree.config).path_items(), comments)


def _protected_path_facts(worktree: Worktree, files: Sequence[ChangedFile], own: OwnPaths) -> ProtectedPathFacts:
    """The facts of the protected files among `files`, between the merge base and the head of the
    worktree, with the own items with paths `own`."""
    config = worktree.config
    return ProtectedPathFacts(files, config.guard.protected_paths, config.tiers, partial(_texts_of, worktree), own)


def _texts_of(worktree: Worktree, path: str) -> FileTexts:
    """The file's text at the merge base and at the head of the worktree."""
    return FileTexts(
        before=git.file_at_ref(worktree.tree, worktree.base_sha, path, worktree.timeout),
        after=git.file_at_ref(worktree.tree, worktree.head_sha, path, worktree.timeout),
    )
