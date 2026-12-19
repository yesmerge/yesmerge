"""`yesmerge claude-file write <path> --from <the draft>`: write a file that Claude Code protects, such
as a skill or `.pre-commit-config.yaml`, into the worktree of a feature branch. Claude Code refuses a
headless worker's own write of such a file, and a program that a Bash call starts writes the file
without the refusal. Each write adds a line to the log `claude-files`, which the health step counts in
the weekly health report."""

from datetime import UTC, datetime
from pathlib import Path

from yesmerge.config import load_machine_config
from yesmerge.domain.claude_files import check_front_matter, check_path
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.origins import git
from yesmerge.project import default_branch_of, load_project_config
from yesmerge.store.logs import append_log_line

CLAUDE_FILES_LOG = "claude-files"


class ClaudeFileLine(FrozenModel):
    """One write of the command: the worktree, its branch, and what the command wrote."""

    worktree: Path
    branch: str
    wrote: str


def write(target: Path, draft: Path) -> int:
    """Copy the text of `draft` to `target`, a path that `check_path` allows in the worktree that
    holds the current folder, and log the write. Refuses the primary checkout, a detached HEAD, the
    default branch, every other path and refused front matter."""
    timeout = load_machine_config().call_timeout_seconds
    tree = git.top_folder(Path.cwd(), timeout)
    branch = _feature_branch(tree, timeout)
    resolved = (Path.cwd() / target).resolve()
    if not resolved.is_relative_to(tree.resolve()):
        raise YesMergeError(f"{target} lies outside the worktree {tree}")
    relative = resolved.relative_to(tree.resolve()).as_posix()
    check_path(relative)
    if not draft.is_file():
        raise YesMergeError(f"{draft} is no file; write the draft into a file first")
    text = draft.read_text(encoding="utf-8")
    check_front_matter(relative, text)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(text, encoding="utf-8")
    line = ClaudeFileLine(worktree=tree, branch=branch, wrote=f"wrote {relative}")
    append_log_line(CLAUDE_FILES_LOG, datetime.now(UTC), "WARNING", line)
    print(f"{line.wrote} on the branch {branch}")
    return 0


def _feature_branch(tree: Path, timeout: float) -> str:
    """The branch of the worktree at `tree`. Raises for the primary checkout, a detached HEAD and the
    default branch, where a written file takes effect at once, with no PR and no review by the human."""
    checkout = git.primary_checkout(tree, timeout)
    if tree.resolve() == checkout.resolve():
        raise YesMergeError(f"{tree} is the primary checkout; run the command in the worktree of a feature branch")
    branch = git.current_branch(tree, timeout)
    if branch is None:
        raise YesMergeError(f"{tree} has a detached HEAD; check out a feature branch")
    if branch == default_branch_of(load_project_config(checkout).project, checkout, timeout):
        raise YesMergeError(f"{tree} is on the default branch {branch}; run the command on a feature branch")
    return branch
