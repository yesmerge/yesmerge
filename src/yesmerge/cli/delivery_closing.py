"""`yesmerge complete` and `yesmerge resolve`: the close of a PR's open delivery with what the
session observed or why the delivery ends, the close of the issue of a merged PR's `backlog/<n>`
branch, and the cleanup that follows the close of a merged delivery. Each command acts on the
project whose repository holds the current folder, and runs only in that project's primary checkout."""

import sys
from collections.abc import Sequence
from datetime import UTC, datetime

from yesmerge.cli.backlog import (
    IssueClose,
    MergedBranch,
    close_issue_with_comment,
    close_the_delivered_issue,
    close_the_finished_parent_of_branch,
    file_the_after_the_merge_commands,
)
from yesmerge.cli.closing import print_closing, work_item_closing
from yesmerge.cli.deliveries import owner_lives
from yesmerge.cli.note import project_database, refuse_outside_primary_checkout
from yesmerge.cli.runner_pass import hand_off
from yesmerge.cli.work_items import numbered_work_item_of_pr
from yesmerge.cli.worktree_cleanup import clean_up
from yesmerge.config import load_machine_config
from yesmerge.domain.deliveries import APPLY_HOURS, owes_migration, probes_text, production_check_title
from yesmerge.models import Project, YesMergeError
from yesmerge.models.deliveries import DeliveryClosing, DeliveryFacts, DeliveryStep
from yesmerge.models.work import Outcome, WorkItem
from yesmerge.origins import github
from yesmerge.project import load_project_config
from yesmerge.project.settings import settings_of
from yesmerge.store.connection import Connection
from yesmerge.store.deliveries import close_delivery, open_deliveries_of_project


def complete(pr: int, observed: str) -> int:
    """Close the issue of the PR's backlog branch as `_close_the_issue` does. Then close the PR's
    delivery, whose probes passed, with the observation, and close its work item as `completed`. Then
    close the PR's production-check issues as `_close_the_production_check_issues` does, close the
    parent of the branch's backlog issue as `close_the_finished_parent_of_branch` does, run the cleanup,
    and while the project's runner switch is on the runner's hand-off."""
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (connection, project):
        refuse_outside_primary_checkout(project, "complete", timeout)
        item, row = _open_delivery_of_pr(connection, project, pr)
        if row.stage < DeliveryStep.VERIFIED:
            raise YesMergeError(
                f"the delivery of #{pr} stands at step {int(row.stage)}, and {probes_text(row)}; "
                f"`yesmerge deliver {pr}` carries it on"
            )
        config = load_project_config(project.primary_checkout)
        runner_enabled = settings_of(connection, project).runner_enabled
        merged_branch = MergedBranch(repo=project.repo, timeout=timeout, pr=pr, branch=row.branch)
        _close_the_issue(merged_branch, f"Closed: #{pr} works in production: {observed}")
        _close(connection, item, row, observed, "completed")
    _close_the_production_check_issues(project.repo, pr, observed, timeout)
    close_the_finished_parent_of_branch(project.repo, row.branch, timeout)
    clean_up(project.primary_checkout, config.teardown.steps, row.branch, timeout)
    if runner_enabled:
        hand_off(pr, row.branch)
    return 0


def resolve(pr: int, reason: str, *, migration_applied: bool) -> int:
    """Close the PR's delivery with the reason. A merged delivery whose probes have not passed first
    files the commands of the PR body's section "After the merge" as
    `file_the_after_the_merge_commands` does, so that a failed filing leaves the delivery open for a
    rerun. A merged delivery then closes the issue of the branch as `_close_the_issue` does, which
    stays open while a filed command is an open sub-issue. A merged delivery also closes its work item as
    `resolved`, closes the PR's production-check issues as `_close_the_production_check_issues` does,
    closes the parent of the branch's backlog issue as `close_the_finished_parent_of_branch` does,
    and runs the cleanup. A delivery that never merged closes alone, so a later delivery
    of the PR finds its work item open. A delivery that owes production a migration closes only
    with `migration_applied`, the session's word that the migration was applied by hand."""
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (connection, project):
        refuse_outside_primary_checkout(project, "resolve", timeout)
        item, row = _open_delivery_of_pr(connection, project, pr)
        if owner_lives(row, timeout):
            raise YesMergeError(f"the delivery of #{pr} runs in process {row.owner_pid}; resolve it once it ends")
        merged = row.stage >= DeliveryStep.MERGED
        if merged and owes_migration(row) and not migration_applied:
            raise YesMergeError(_owed_migration(pr, row.migration_files or ()))
        if merged:
            merged_branch = MergedBranch(repo=project.repo, timeout=timeout, pr=pr, branch=row.branch)
            if row.stage < DeliveryStep.VERIFIED:
                for line in file_the_after_the_merge_commands(merged_branch):
                    print(line)
            ended = f"Closed: the delivery of #{pr} ends without its production check: {reason}"
            _close_the_issue(merged_branch, ended)
        steps = load_project_config(project.primary_checkout).teardown.steps if merged else []
        _close(connection, item, row, reason, "resolved" if merged else None)
    if not merged:
        print(f"#{pr} never merged, so its work item stays open for a later delivery")
        return 0
    _close_the_production_check_issues(project.repo, pr, reason, timeout)
    close_the_finished_parent_of_branch(project.repo, row.branch, timeout)
    clean_up(project.primary_checkout, steps, row.branch, timeout)
    return 0


def _close_the_issue(merged_branch: MergedBranch, comment: str) -> None:
    """Close the branch's backlog issue as `close_the_delivered_issue` does, and print what the close did.
    A failed GitHub call raises before the close of the delivery, so that a rerun closes both. The runner
    would replace an open issue whose delivery and work item closed by a new issue."""
    said = close_the_delivered_issue(merged_branch, comment)
    if said is not None:
        print(said)


def _close_the_production_check_issues(repo: str, pr: int, note: str, timeout: float) -> None:  # noqa: PLR0913
    """Close as completed each open backlog issue with the production-check title of the PR,
    after a comment that quotes the note of the delivery's close, as `close_issue_with_comment` does,
    and print what the close did. The work item of the issue's branch stays open. A failed GitHub
    call prints a note that names the command of the close by hand, and never stops the close of the
    delivery, which closed already."""
    title = production_check_title(pr)
    close = IssueClose(
        reason="completed",
        comment=f"The delivery of #{pr} closed: {note}",
        verb="closed",
        text=f"the delivery of #{pr} closed",
    )
    try:
        for issue in github.open_backlog_issues(repo, timeout):
            if issue.title == title:
                print(close_issue_with_comment(repo, timeout, issue.number, close))
    except YesMergeError as error:
        print(
            f"could not close the production-check issues of #{pr}: {error}; close each open backlog issue titled "
            f'"{title}" with `gh issue close <the issue> --repo {repo} --reason completed`',
            file=sys.stderr,
        )


def _open_delivery_of_pr(connection: Connection, project: Project, pr: int) -> tuple[WorkItem, DeliveryFacts]:
    """The PR's work item and its open delivery. A PR without an open delivery is refused."""
    item = numbered_work_item_of_pr(connection, project, pr)
    rows = [row for row in open_deliveries_of_project(connection, project.id) if row.work_item_id == item.id]
    if not rows:
        raise YesMergeError(f"#{pr} has no open delivery")
    if len(rows) > 1:
        raise AssertionError(f"deliveries {', '.join(str(row.id) for row in rows)} of #{pr} are all open")
    return item, rows[0]


def _close(connection: Connection, item: WorkItem, row: DeliveryFacts, note: str, outcome: Outcome | None) -> None:  # noqa: PLR0913
    """Close the delivery with its note, and with an outcome also its open work item, in one
    transaction. A work item that closed already stays as it closed."""
    at = datetime.now(UTC)
    closing = None if outcome is None or item.outcome is not None else work_item_closing(connection, item, outcome, at)
    close_delivery(connection, row, DeliveryClosing(note=note, at=at, work_item=closing))
    print(f"closed the delivery of #{row.pr_number}: {note}")
    if closing is not None:
        print_closing(closing)
    elif outcome is not None:
        print(f"the work item of {item.branch} closed already as {item.outcome}")


def _owed_migration(pr: int, files: Sequence[str]) -> str:
    return (
        f"the delivery of #{pr} owes production {', '.join(files)}, and closing it does not undo the code that "
        f"needs them; `yesmerge deliver {pr}` applies them within {APPLY_HOURS} hours of the merge. After that, "
        f"apply them by hand under the human's approval, then run "
        f'`yesmerge resolve {pr} --reason "<how they were applied>" --migration-applied`'
    )
