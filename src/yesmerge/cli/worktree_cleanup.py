"""The cleanup of a branch whose work ended: the `[teardown]` steps of `yesmerge.toml` in the
branch's worktree, the end of the processes that still run in the worktree, then the removal of the
worktree and of the local branch."""

import os
from collections.abc import Sequence
from pathlib import Path

from yesmerge.models import YesMergeError
from yesmerge.origins import git, processes
from yesmerge.project import Step, load_project_config
from yesmerge.project.commands import run_step

#: How long a process that runs in a removed worktree has to exit on SIGTERM before SIGKILL.
_EXIT_GRACE_SECONDS = 5.0


def clean_up_closed_branch(checkout: Path, branch: str, timeout: float) -> str | None:
    """Run the cleanup of the branch whose work ended, with the `[teardown]` steps of the
    `yesmerge.toml` in `checkout`. A `yesmerge.toml` that cannot be read removes nothing and never
    fails the caller. Returns why the branch's worktree stays, or None when git lists no worktree of
    the branch any more."""
    try:
        steps = load_project_config(checkout).teardown.steps
    except YesMergeError as error:
        print(f"cleanup: removed nothing of {branch}: {error}")
        return str(error)
    return clean_up(checkout, steps, branch, timeout)


def clean_up(checkout: Path, steps: Sequence[Step], branch: str, timeout: float) -> str | None:  # noqa: PLR0913
    """The cleanup of `branch` after its work ended, in the project whose primary checkout is
    `checkout`: run each `[teardown]` step in the branch's worktree, which `git worktree list` names,
    end the processes that run in the worktree, remove the worktree, then delete the branch with
    `git branch -d`. A worktree with changes keeps the worktree, the branch, its processes and what
    the steps would remove. A failure stops the cleanup and never fails the caller. Prints what the
    cleanup removed, what it left and why. Returns why the worktree stays, or None when git lists no
    worktree of the branch any more."""
    try:
        worktree = git.worktree_of_branch(checkout, branch, timeout)
    except YesMergeError as error:
        print(f"cleanup: removed nothing of {branch}: {error}")
        return str(error)
    if worktree is None:
        print(f"cleanup: git lists no worktree of {branch}")
    else:
        left = _left_worktree(checkout, worktree, steps, timeout)
        if left is not None:
            print(f"cleanup: left the worktree {worktree} and the branch {branch}: {left}")
            return left
        print(f"cleanup: removed the worktree {worktree}")
    _delete_branch(checkout, branch, timeout)
    return None


def _left_worktree(checkout: Path, worktree: Path, steps: Sequence[Step], timeout: float) -> str | None:  # noqa: PLR0913
    """Tear down and remove the branch's worktree. Returns why the worktree stays, or None when it went."""
    try:
        _tear_down(checkout, worktree, steps, timeout)
        _end_processes(worktree, timeout)
        git.remove_worktree(checkout, worktree, timeout)
    except YesMergeError as error:
        return str(error)
    return None


def _delete_branch(checkout: Path, branch: str, timeout: float) -> None:
    try:
        if not git.has_local_branch(checkout, branch, timeout):
            print(f"cleanup: the checkout has no local branch {branch}")
            return
        git.delete_branch(checkout, branch, timeout)
    except YesMergeError as error:
        print(f"cleanup: left the branch {branch}: {error}")
        return
    print(f"cleanup: deleted the branch {branch}")


def _end_processes(worktree: Path, timeout: float) -> None:
    """End each process whose working folder is the worktree or a folder inside it, such as a server
    that a session started there and left behind. This process and the processes that started it
    keep running. So does every process under a starter that runs in the worktree, such as the
    session that runs the cleanup, its shells and its tool servers."""
    table = processes.process_table(timeout)
    folders = processes.working_folders(timeout)
    inside = worktree.resolve()

    def runs_inside(pid: int) -> bool:
        return pid in folders and folders[pid].is_relative_to(inside)

    starters = processes.lineage(os.getpid(), table)
    spared = starters.union(*(processes.tree(pid, table) for pid in starters if runs_inside(pid)))
    strays = [row for row in table if row.pid not in spared and runs_inside(row.pid)]
    for row in strays:
        print(f"cleanup: ending the process {row.pid}, which runs in {folders[row.pid]}: {row.command}")
    processes.end([row.pid for row in strays], _EXIT_GRACE_SECONDS)


def _tear_down(checkout: Path, worktree: Path, steps: Sequence[Step], timeout: float) -> None:  # noqa: PLR0913
    """Run each teardown step in the worktree. The primary checkout and a worktree with changes are
    refused. A worktree whose folder is gone runs no step."""
    if worktree.resolve() == checkout.resolve():
        raise YesMergeError("the branch is checked out in the primary checkout")
    if not worktree.is_dir():
        print(f"cleanup: ran no teardown step, because the folder {worktree} is gone")
        return
    if not git.is_clean(worktree, timeout):
        raise YesMergeError("the worktree has changed or untracked files, so it keeps what the teardown removes")
    for step in steps:
        run_step(step, worktree)
        print(f"cleanup: ran the teardown step {step.name} in {worktree}")
