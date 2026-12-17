"""`yesmerge work start`: claim a branch for this session, then make its worktree ready.
`yesmerge work close`: close the branch's work item."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from yesmerge.cli.closing import print_closing, work_item_closing
from yesmerge.cli.lease import caller_session_id, naming_the_holder, stale_lease_end
from yesmerge.config import load_machine_config
from yesmerge.models import YesMergeError
from yesmerge.models.work import Claim, Intake, Outcome
from yesmerge.origins import git
from yesmerge.project import ProjectSection, Step, default_branch_of, load_project_config
from yesmerge.project.commands import run_step
from yesmerge.store.connection import open_database
from yesmerge.store.projects import registered_project
from yesmerge.store.work import claim, close_work_item, find_open_work_item, open_lease_of_branch


def start(branch: str, intake: Intake | None) -> int:
    """Claim the branch for the caller's session, then create its worktree and run the project's
    setup steps. Without an intake, a new work item stays untiered until the tier line of its PR.
    A rerun by the session that holds the lease continues from the worktree."""
    caller = caller_session_id()
    machine = load_machine_config()
    checkout = git.primary_checkout(Path.cwd(), machine.call_timeout_seconds)
    project_config = load_project_config(checkout)
    with open_database() as connection, naming_the_holder():
        project = registered_project(connection, checkout)
        held = open_lease_of_branch(connection, project.id, branch)
        if held is not None and held.session_id == caller:
            print(f"this session holds lease {held.id} of {branch}; continuing from its worktree")
        else:
            ends = stale_lease_end(connection, held, machine)
            request = Claim(
                project_id=project.id,
                branch=branch,
                session_id=caller,
                acquired_by="human",
                at=datetime.now(UTC),
                intake=intake,
                untiered=intake is None,
                ends=ends,
            )
            lease = claim(connection, request)
            if ends is not None:
                print(f"ended lease {ends.lease.id} of {branch}: {ends.reason}")
            print(f"opened lease {lease.id} of {branch} for session {caller}")
    worktree = find_or_create_worktree(checkout, branch, project_config.project, machine.call_timeout_seconds)
    _run_setup(project_config.setup.steps, worktree, branch)
    print(f"ready: {branch} in {worktree}")
    return 0


def close(branch: str, outcome: Outcome) -> int:
    """End the open lease of the branch's work item with `complete`, then close the item with the
    outcome and the usage of every lease window, the open lease's window up to the close, and of
    every review run. The next sweep removes the branch's worktree."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = git.primary_checkout(Path.cwd(), timeout)
    with open_database() as connection:
        project = registered_project(connection, checkout)
        item = find_open_work_item(connection, project.id, branch)
        if item is None:
            raise YesMergeError(f"{branch} has no open work item")
        closing = work_item_closing(connection, item, outcome, datetime.now(UTC))
        close_work_item(connection, closing)
    print_closing(closing)
    return 0


def find_or_create_worktree(checkout: Path, branch: str, section: ProjectSection, timeout: float) -> Path:  # noqa: PLR0913
    """The branch's worktree, created under the worktrees root when the branch has none. A branch
    that exists here or on `origin` is checked out as it is. A new branch starts at the default
    branch of `origin`."""
    found = git.worktree_of_branch(checkout, branch, timeout)
    if found is not None:
        if not found.is_dir():
            raise YesMergeError(f"git lists {found} as the worktree of {branch}, but the folder is gone")
        print(f"worktree {found} exists")
        return found
    path = section.worktrees_folder(checkout) / branch
    if git.has_local_branch(checkout, branch, timeout):
        git.add_worktree(checkout, path, branch, timeout)
    elif git.has_remote_branch(checkout, branch, timeout):
        git.fetch(checkout, branch, timeout)
        git.add_worktree(checkout, path, branch, timeout)
    else:
        default_branch = default_branch_of(section, checkout, timeout)
        git.fetch(checkout, default_branch, timeout)
        git.add_worktree_on_new_branch(checkout, path, branch, f"origin/{default_branch}", timeout)
    print(f"worktree {path} created")
    return path


def _run_setup(steps: Sequence[Step], worktree: Path, branch: str) -> None:
    """Run every setup step in order. A failed step stops the command and keeps the lease, and the
    same command runs every step again."""
    for step in steps:
        try:
            run_step(step, worktree)
        except YesMergeError as error:
            raise YesMergeError(
                f"{error}\nthe lease of {branch} stays with this session; run the same command again after the fix"
            ) from error
        print(f"step {step.name}: done")
