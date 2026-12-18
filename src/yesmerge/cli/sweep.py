"""The sweep, the first step of the runner pass, and `yesmerge lease sweep`, which runs the sweep
alone. The sweep ends the stale leases, then sweeps the work items of every project: it adopts an
open PR that has no work item, writes the PR numbers, writes the intake rows, with `--tiers` repairs
the tier labels of a PR whose labels show less attention than its tier, and removes the worktrees of
ended work. Last, it marks the sessions of finished workers archived. The sweep closes no work item.
`sweep_tiers`, `ended_worktrees` and `finished_workers` hold three of these steps."""

import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from yesmerge.cli.ended_worktrees import clean_up_ended_worktrees
from yesmerge.cli.error_log import PassErrors
from yesmerge.cli.finished_workers import archive_finished_workers
from yesmerge.cli.lease import bind_a_late_worker, lease_stale_reason
from yesmerge.cli.runner_lock import runner_lock
from yesmerge.cli.sweep_tiers import adopt_open_pull_requests, record_the_intakes, repair_tier_labels
from yesmerge.config import MachineConfig, load_machine_config
from yesmerge.domain.leases import NEVER_BOUND
from yesmerge.models import YesMergeError
from yesmerge.models.work import LeaseChangedError, PullRequestTakenError, WorkItem, WorkItemChangedError
from yesmerge.origins import claude, git
from yesmerge.services.github_cache import BRANCHES, LIVE, OPEN_PULL_REQUESTS, GithubCache, cached
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.projects import list_projects, project_of_id
from yesmerge.store.runner_errors import log_runner_error
from yesmerge.store.work import end_lease, open_leases, open_work_items, set_pr_number


@dataclass(frozen=True)
class _SweepScope:
    """What the sweep of every project reads: the work items that a lease holds, how old a cached
    read may be, whether the sweep repairs the tier labels, and the error log of the pass that runs
    the sweep, which a sweep outside a pass has not."""

    held: set[int]
    max_age: timedelta
    repair_tiers: bool
    errors: PassErrors | None


@dataclass(frozen=True)
class _ProjectFacts:
    """What the sweep reads once for each project: the cached open PR of each branch, and the
    worktree of each branch."""

    cache: GithubCache
    open_pr_of_branch: dict[str, int]
    worktrees: dict[str, Path]


def sweep(repair_tiers: bool) -> int:
    """`yesmerge lease sweep`, under the runner's lock. Exits 1 when a work item or a repair failed."""
    config = load_machine_config()
    with runner_lock(wait=True), open_database() as connection:
        return 0 if run_sweep(connection, config, repair_tiers=repair_tiers) else 1


def run_sweep(  # noqa: PLR0913
    connection: Connection, config: MachineConfig, *, repair_tiers: bool, errors: PassErrors | None = None
) -> bool:
    """End every open lease whose holder left the session list or whose process died, and every
    runner's claim that no session took in time. Bind instead a runner's claim whose worker the
    session list shows only after the launch stopped waiting. Then sweep the work items, as
    `sweep_work_items` says. Returns whether every work item and every repair succeeded. A lease that
    ends because its worker's session never appeared goes to the runner's error log. A pass gives its
    `errors`, which log the failures of the work items and of the projects. The caller holds the
    runner's lock."""
    _end_stale_leases(connection, config)
    return sweep_work_items(connection, config, repair_tiers=repair_tiers, errors=errors)


def _end_stale_leases(connection: Connection, config: MachineConfig) -> None:
    leases = open_leases(connection)
    if not leases:
        return
    # Read after the leases, so every session bound to a lease read here is already listed.
    sessions = claude.session_list(config.call_timeout_seconds)
    for lease in leases:
        try:
            bound = bind_a_late_worker(connection, lease, sessions, config)
            reason = lease_stale_reason(bound, sessions, config)
            if reason is None:
                continue
            end_lease(connection, lease, reason, datetime.now(UTC))
        except LeaseChangedError:
            print(f"lease {lease.id} of {lease.branch} changed during the sweep; left as it is")
        except YesMergeError as error:
            print(f"lease {lease.id} of {lease.branch} could not be judged: {error}; left as it is")
        else:
            print(f"ended lease {lease.id} of {lease.branch}: {reason}")
            if reason == NEVER_BOUND:
                repo = project_of_id(connection, lease.project_id).repo
                log_runner_error(repo, f"{lease.branch}: {reason}")


def sweep_work_items(  # noqa: PLR0913
    connection: Connection, config: MachineConfig, *, repair_tiers: bool, errors: PassErrors | None = None
) -> bool:
    """In every project, adopt each open PR that has no work item, and write the PR number of each
    open work item whose PR the sweep finds. The sweep closes no work item. The supervisor step of a
    runner pass closes the items of a project whose `[runner]` is enabled, so `yesmerge lease sweep`
    alone and a project whose runner is off leave every item open. With `repair_tiers`, then repair
    the tier labels. Then clean up the worktree of each branch whose work ended, as `clean_up_ended_worktrees` says.
    Last, mark the sessions of finished workers archived, as `archive_finished_workers` says. A project,
    a work item or an archive that fails is printed, and logged to `errors` when a pass runs the sweep,
    and the sweep goes on. Returns whether every project, every work item, every repair and the
    archive succeeded."""
    held = {lease.work_item_id for lease in open_leases(connection)}
    scope = _SweepScope(held, timedelta(minutes=config.board_max_age_minutes), repair_tiers, errors)
    succeeded = True
    for project in list_projects(connection):
        cache = GithubCache(connection, project, config.call_timeout_seconds)
        try:
            succeeded &= _swept_project(cache, scope)
        except YesMergeError as error:
            _report_failure(scope, project.repo, f"the sweep failed on {project.repo}: {error}")
            succeeded = False
    try:
        archive_finished_workers(connection, config.call_timeout_seconds)
    except YesMergeError as error:
        _report_failure(scope, None, f"the sweep archived no session of a finished worker: {error}")
        succeeded = False
    return succeeded


def _report_failure(scope: _SweepScope, repo: str | None, failure: str) -> None:
    """Print the failure to standard error. In a pass, start the printed line with `yesmerge: <repo>:
    `, as the pass's failures of a project start, or with `yesmerge: ` for a failure of no project.
    Log the failure to the pass's error log."""
    if scope.errors is None:
        print(failure, file=sys.stderr)
        return
    print(f"yesmerge: {failure}" if repo is None else f"yesmerge: {repo}: {failure}", file=sys.stderr)
    scope.errors.log(repo, failure)


def _swept_project(cache: GithubCache, scope: _SweepScope) -> bool:
    """Sweep the work items of the cache's project, then clean up its worktrees of ended work. A read
    of the project's open PRs, of its worktrees or of the session list that fails raises. Returns
    whether every work item and every repair succeeded."""
    open_prs = cached(cache, OPEN_PULL_REQUESTS, "", scope.max_age).answer
    adopt_open_pull_requests(cache, open_prs)
    worktrees = git.worktrees(cache.project.primary_checkout, cache.timeout)
    succeeded = True
    items = open_work_items(cache.connection, cache.project.id)
    if items:
        facts = _ProjectFacts(
            cache, {pull_request.head_branch: pull_request.number for pull_request in open_prs.pull_requests}, worktrees
        )
        for item in items:
            succeeded &= _swept(facts, scope, item)
        record_the_intakes(cache, open_prs)
        if scope.repair_tiers:
            succeeded &= repair_tier_labels(cache, open_prs)
    clean_up_ended_worktrees(cache, worktrees, scope.held)
    return succeeded


def _swept(facts: _ProjectFacts, scope: _SweepScope, item: WorkItem) -> bool:
    """Sweep one work item. Returns False, after reporting the failure, when the item failed."""
    try:
        _sweep_item(facts, item, held=item.id in scope.held)
    except WorkItemChangedError:
        print(f"the work item of {item.branch} changed during the sweep; left as it is")
    except PullRequestTakenError as taken:
        print(f"{taken}; the work item of {item.branch} is left as it is")
    except YesMergeError as error:
        repo = facts.cache.project.repo
        _report_failure(scope, repo, f"the sweep failed on the work item of {item.branch}: {error}")
        return False
    return True


def _sweep_item(facts: _ProjectFacts, item: WorkItem, *, held: bool) -> None:
    """Write the PR number of the item when the item records none and the sweep finds its PR."""
    if item.pr_number is not None:
        return
    pr_number = _pr_number(facts, item, held=held)
    if pr_number is not None:
        set_pr_number(facts.cache.connection, item, pr_number)
        print(f"wrote PR #{pr_number} to the work item of {item.branch}")


def _pr_number(facts: _ProjectFacts, item: WorkItem, *, held: bool) -> int | None:
    """The open PR of the item's branch, for an item that records no PR. An item that no lease
    holds and that has no worktree takes the newest PR of its branch opened since the item started,
    read live, so that a PR that opened and closed between two sweeps counts too. A PR opened
    before the item started belongs to an earlier work item of the same branch."""
    known = facts.open_pr_of_branch.get(item.branch)
    if known is not None or held or has_worktree(facts.worktrees, item.branch):
        return known
    branch = cached(facts.cache, BRANCHES, item.branch, LIVE).answer[item.branch]
    since_start = [pull_request for pull_request in branch.pull_requests if pull_request.created_at >= item.started_at]
    return max(since_start, key=lambda pull_request: pull_request.created_at).number if since_start else None


def has_worktree(worktrees: dict[str, Path], branch: str) -> bool:
    """Whether the branch has a worktree among `worktrees`, as `git.worktrees` reads them. A worktree
    that git lists but whose folder is gone counts as none."""
    worktree = worktrees.get(branch)
    return worktree is not None and worktree.is_dir()
