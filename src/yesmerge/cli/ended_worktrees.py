"""The sweep's cleanup of the worktrees of ended work. On every sweep, each worktree of a project
whose branch's work ended loses its worktree and its branch, as `clean_up_closed_branch` says, once
no live Claude session runs in the worktree. A background session at rest whose every lease the
runner started, on a work item that closed, stops first, because Windows lets no process remove a
folder in which another process works. The work of a branch ended when the branch's newest work
item closed with any outcome, or when the delivery of that item merged. A worktree whose branch has
no work item stays, because YesMerge did not make it. Just before each removal, the sweep reads
the branch's work items again, and keeps the worktree of a branch that `yesmerge work start`
reclaimed during the pass. A worktree of ended work that stays more than one day goes to the
runner's error log once."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from yesmerge.cli.finished_workers import finished_worker_sessions
from yesmerge.cli.worktree_cleanup import clean_up_closed_branch
from yesmerge.domain.wedge import at_rest
from yesmerge.models import ClaudeSession, YesMergeError
from yesmerge.origins import claude, processes, transcripts
from yesmerge.project import load_project_config
from yesmerge.services.github_cache import GithubCache
from yesmerge.store.deliveries import deliveries_of_project
from yesmerge.store.logs import LoggedLine, home_shortened, logged_between
from yesmerge.store.runner_errors import RUNNER_ERRORS_LOG, RunnerErrorLine, log_runner_error
from yesmerge.store.work import every_lease, every_work_item, open_lease_of_branch, work_items_of_branch

#: How long a worktree of ended work may stay before the sweep logs it to the runner's error log.
REPORT_AFTER = timedelta(days=1)


@dataclass(frozen=True)
class _EndedWork:
    branch: str
    work_item_id: int
    worktree: Path
    ended_at: datetime


class _LoggedFailure(LoggedLine, RunnerErrorLine):
    """A line of the runner's error log, with its time."""


def clean_up_ended_worktrees(cache: GithubCache, worktrees: dict[str, Path], held: set[int]) -> None:
    """Clean up the branch of each of the project's `worktrees` whose work ended and in which no live
    Claude session runs, after `_stopped_every_holder` stopped the runner's idle workers of closed work. A
    merged work item that a lease in `held` holds has not ended. Log once to the runner's error log
    each worktree of ended work that stays more than `REPORT_AFTER` after its work ended, with the
    reason it stays. A live session in the worktree is no failure, and is not logged."""
    ended = _ended_work(cache, worktrees, held)
    if not ended:
        return
    now = datetime.now(UTC)
    live = _live_sessions(cache.timeout, now - transcripts.RECENT_WORK_WINDOW)
    for work in ended:
        worktree = work.worktree.resolve()
        holders = [session for session, folders in live if any(folder.is_relative_to(worktree) for folder in folders)]
        try:
            if not _stopped_every_holder(cache, work, holders) or _reclaimed(cache, work):
                continue
        except YesMergeError as error:
            left = str(error)
            print(f"cleanup: left the worktree {work.worktree}: {left}")
        else:
            left = clean_up_closed_branch(cache.project.primary_checkout, work.branch, cache.timeout)
        if left is not None and now - work.ended_at > REPORT_AFTER:
            _report_once(cache.project.repo, work, left, now)


def _stopped_every_holder(cache: GithubCache, work: _EndedWork, holders: Sequence[ClaudeSession]) -> bool:
    """Stop each live session of `holders`, which work in the worktree of the ended work, when each
    holder is a background session at rest whose every lease the runner started, on a work item that
    closed, as `finished_worker_sessions` reads the leases. Returns whether no holder works there any
    more. Any other holder keeps the worktree, and no holder stops. A project config that cannot be read, and a holder that does not stop, raise
    `YesMergeError` with the reason."""
    if not holders:
        return True
    finished = finished_worker_sessions(every_lease(cache.connection), every_work_item(cache.connection))
    if any(session.kind != "background" or session.session_id not in finished for session in holders):
        return False
    markers = load_project_config(cache.project.primary_checkout).runner.job_command_markers
    table = processes.process_table(cache.timeout)
    if not all(at_rest(session, table, markers) for session in holders):
        return False
    for session in holders:
        try:
            claude.stop_and_wait(session, cache.timeout)
        except YesMergeError as error:
            raise YesMergeError(f"the worker {session.session_id} did not stop: {error}") from error
        print(f"cleanup: stopped the worker {session.session_id} of closed work, at rest in {work.worktree}")
    return True


def _ended_work(cache: GithubCache, worktrees: dict[str, Path], held: set[int]) -> list[_EndedWork]:
    """The worktrees, the primary checkout left out, whose branch's newest work item closed, or
    merged while no lease holds it, with the time the work ended."""
    merged_unheld = {
        delivery.work_item_id: delivery.merged_at
        for delivery in deliveries_of_project(cache.connection, cache.project.id)
        if delivery.merged_at is not None and delivery.work_item_id not in held
    }
    primary = cache.project.primary_checkout.resolve()
    ended: list[_EndedWork] = []
    for branch, worktree in worktrees.items():
        items = work_items_of_branch(cache.connection, cache.project.id, branch)
        if not items or worktree.resolve() == primary:
            continue
        newest = items[-1]
        ended_at = newest.closed_at or merged_unheld.get(newest.id)
        if ended_at is not None:
            ended.append(_EndedWork(branch, newest.id, worktree, ended_at))
    return ended


def _reclaimed(cache: GithubCache, work: _EndedWork) -> bool:
    """Whether the branch's work began again since the sweep read it: a newer work item, or an open
    lease on the ended item. `yesmerge work start` claims a branch without the runner lock, so it may
    do either during the pass."""
    newest = work_items_of_branch(cache.connection, cache.project.id, work.branch)[-1]
    open_lease = open_lease_of_branch(cache.connection, cache.project.id, work.branch)
    return newest.id != work.work_item_id or open_lease is not None


def _live_sessions(timeout: float, since: datetime) -> list[tuple[ClaudeSession, set[Path]]]:
    """Each live Claude session, with the resolved folders that it works in: the folder that the
    session list gives it, and each folder that its transcript shows it worked in at `since` or later."""
    live = [session for session in claude.session_list(timeout) if claude.has_live_process(session)]
    return [
        (
            session,
            {folder.resolve() for folder in (session.cwd, *transcripts.folders_worked_in(session.session_id, since))},
        )
        for session in live
    ]


def _report_once(repo: str, work: _EndedWork, left: str, now: datetime) -> None:  # noqa: PLR0913
    """Log the worktree that stays to the runner's error log at ERROR, unless the log holds a line of
    that worktree since its work ended. The log holds the worktree's path in the `~` form, and in the
    full form in a line of a release before that form."""
    subject = f"the worktree {work.worktree} of the ended work of {work.branch} stays"
    logged = logged_between(RUNNER_ERRORS_LOG, _LoggedFailure, work.ended_at, now)
    if any(line.project == repo and line.error.startswith((subject, home_shortened(subject))) for line in logged):
        return
    log_runner_error(repo, f"{subject}: {left}")
