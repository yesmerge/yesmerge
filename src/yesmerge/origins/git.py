"""The git origin: the facts of a folder's repository and the files of a commit, read from `git`
itself, and the few git writes the tool makes: fetch, worktree add and worktree remove, a merge
without a commit in a scratch worktree, a merge of the default branch into a PR's branch and its
push, the deletion of a local branch, the discard of a worktree's uncommitted changes, the tree of a worktree's files through a temporary index, the
`origin/HEAD` of a repository that lacks it, and the first commit of a new repository."""

import os
import re
import shutil
import sys
import tempfile
from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath

from yesmerge.config.github_apps import without_app
from yesmerge.models import YesMergeError
from yesmerge.models.checkout import CheckoutState
from yesmerge.origins.command import answer_or_none, run, run_unstripped, unreadable

_GITHUB_REMOTE = re.compile(r"github\.com[:/](?P<owner>[^/]+)/(?P<name>[^/]+?)(?:\.git)?/?$")
#: The folder of a repository, or the file of a linked worktree that points at it.
_GIT_ENTRY = ".git"
#: The exit status of `git remote get-url` for a remote that the repository lacks.
_NO_SUCH_REMOTE = 2
_WORKTREE_LINE = "worktree "
_BRANCH_REF = "refs/heads/"
#: The exit status of a git command that git stops with a fatal error, such as a folder that git
#: cannot read as a repository.
_GIT_FATAL = 128
_BRANCH_LINE = f"branch {_BRANCH_REF}"
#: The part of the name of the hidden folder into which `remove_worktree` moves a worktree before
#: git forgets it.
_PARKING_MARKER = ".removing-"
#: The line of `git ls-remote --symref origin HEAD` that names the branch `HEAD` points at.
_SYMBOLIC_HEAD = re.compile(r"^ref: refs/heads/(?P<branch>\S+)\tHEAD$", re.MULTILINE)
#: The git arguments that print the branch of `origin/HEAD`, such as `origin/main`, and exit 1 without it.
_ORIGIN_HEAD_READ = ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"]
#: The pathspec of every file of the worktree other than a Python file.
_NOT_PYTHON = [".", ":(exclude)*.py"]
#: The pathspec of every Python file of the worktree outside `docs/history/`, the folder of the dated
#: records, whose scripts, such as those of an investigation report, run only at their report's commit.
_MEASURED_PYTHON = ["*.py", ":(exclude)docs/history/"]
#: The count that `git diff --numstat` prints for a binary file in place of its added and removed lines.
_BINARY_COUNT = "-"
#: A full commit id, of SHA-1 or of SHA-256. `git diff-tree --stdin` prints any other line back, ended
#: by a newline in place of a NUL.
_FULL_COMMIT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
#: The count of ids that `git rev-list --parents` prints for a merge of two parents: the merge and each parent.
_MERGE_OF_TWO_IDS = 3
#: The width of the two status letters and the space before the path of a `git status --porcelain` entry.
_STATUS_CODE_WIDTH = 3
#: The bytes at the start of a file in which git looks for a NUL byte to tell a binary file.
_BINARY_PROBE_BYTES = 8000
#: The line of `git blame --porcelain` that opens each blamed line: the commit, the line's number in
#: that commit, and its number at the blamed revision.
_BLAME_HEADER = re.compile(r"^(?P<commit>[0-9a-f]{40}) \d+ (?P<line>\d+)(?: \d+)?$", re.MULTILINE)


def nearest_top_folder(folder: Path) -> Path | None:
    """The nearest folder at or above the absolute `folder` that holds a `.git` entry, the top
    folder of a checkout, or None outside every repository, where every other read of this module
    raises. Reads the file system, not git."""
    return next((parent for parent in (folder, *folder.parents) if (parent / _GIT_ENTRY).exists()), None)


def primary_checkout(folder: Path, timeout: float) -> Path:
    """The primary checkout of the repository that holds `folder`, also when `folder` is a
    linked worktree: the parent of the repository's common git directory."""
    common = _git(folder, ["rev-parse", "--path-format=absolute", "--git-common-dir"], timeout)
    return Path(common).parent


def origin_repository(folder: Path, timeout: float) -> str:
    """The `owner/name` on GitHub of the `origin` remote of the repository that holds `folder`."""
    if "origin" not in _git(folder, ["remote"], timeout).splitlines():
        raise YesMergeError(f"{folder} has no origin remote")
    url = _git(folder, ["remote", "get-url", "origin"], timeout)
    match = _GITHUB_REMOTE.search(url)
    if match is None:
        raise YesMergeError(f"the origin remote of {folder} is not a GitHub repository: {url}")
    return f"{match['owner']}/{match['name']}"


def origin_owner(folder: Path, timeout: float) -> str | None:
    """The owner on GitHub of the `origin` remote of the repository that holds `folder`, or None when
    no repository holds `folder`, the repository has no `origin` remote, or the remote is no repository
    on GitHub, such as a local folder."""
    command = ["git", "-C", str(folder), "remote", "get-url", "origin"]
    url = answer_or_none(command, timeout, none_on=(_NO_SUCH_REMOTE, _GIT_FATAL))
    match = None if url is None else _GITHUB_REMOTE.search(url)
    return None if match is None else match["owner"]


def current_branch(folder: Path, timeout: float) -> str | None:
    """The branch checked out in `folder`, or None when its HEAD is detached, as it is in the
    middle of a rebase or a bisect."""
    return _git(folder, ["branch", "--show-current"], timeout) or None


def worktree_of_branch(folder: Path, branch: str, timeout: float) -> Path | None:
    """The worktree that has `branch` checked out, in the repository that holds `folder`, or None
    when no worktree has it. The primary checkout counts as a worktree."""
    return worktrees(folder, timeout).get(branch)


def worktrees(folder: Path, timeout: float) -> dict[str, Path]:
    """Each branch's worktree in the repository that holds `folder`. The primary checkout counts
    as a worktree."""
    return worktrees_by_branch(_git(folder, ["worktree", "list", "--porcelain"], timeout))


def worktree_folders(folder: Path, timeout: float) -> list[Path]:
    """The top folder of every worktree of the repository that holds `folder`, the primary checkout
    first, a worktree with a detached HEAD included."""
    porcelain = _git(folder, ["worktree", "list", "--porcelain"], timeout)
    return [
        Path(line.removeprefix(_WORKTREE_LINE)) for line in porcelain.splitlines() if line.startswith(_WORKTREE_LINE)
    ]


def worktrees_by_branch(porcelain: str) -> dict[str, Path]:
    """Each branch's worktree, from `git worktree list --porcelain`. A worktree with a detached
    HEAD has no `branch` line, so it names no branch."""
    found: dict[str, Path] = {}
    for block in porcelain.split("\n\n"):
        lines = block.strip().splitlines()
        path = next((line.removeprefix(_WORKTREE_LINE) for line in lines if line.startswith(_WORKTREE_LINE)), None)
        branch = next((line.removeprefix(_BRANCH_LINE) for line in lines if line.startswith(_BRANCH_LINE)), None)
        if path is not None and branch is not None:
            found[branch] = Path(path)
    return found


def has_local_branch(folder: Path, branch: str, timeout: float) -> bool:
    """Whether the repository that holds `folder` has the local branch `branch`."""
    ref = f"refs/heads/{branch}"
    return ref in _git(folder, ["for-each-ref", "--format=%(refname)", ref], timeout).splitlines()


def has_remote_branch(folder: Path, branch: str, timeout: float) -> bool:
    """Whether the `origin` remote has `branch`, asked of the remote itself, so a branch pushed
    after the last fetch counts."""
    ref = f"refs/heads/{branch}"
    listed = _ask_origin(folder, ["ls-remote", "--heads", "origin", ref], timeout).splitlines()
    return any(line.split("\t")[-1] == ref for line in listed)


def default_branch(folder: Path, timeout: float) -> str:
    """The branch the `HEAD` of the `origin` remote names, asked of the remote itself."""
    command = ["ls-remote", "--symref", "origin", "HEAD"]
    printed = _ask_origin(folder, command, timeout)
    match = _SYMBOLIC_HEAD.search(printed)
    if match is None:
        raise unreadable(["git", "-C", str(folder), *command], printed)
    return match["branch"]


def origin_head(folder: Path, timeout: float) -> str | None:
    """The branch that `origin/HEAD` names in the repository's own refs, read without the network,
    or None when the repository has no `origin/HEAD`."""
    named = answer_or_none(["git", "-C", str(folder), *_ORIGIN_HEAD_READ], timeout)
    return None if named is None else named.removeprefix("origin/")


def fetched_default_branch(folder: Path, timeout: float) -> str:
    """The branch that `origin/HEAD` names in the repository's own refs. A repository that only
    pushed to `origin`, such as one that `gh repo create --source . --push` put on GitHub, has no
    `origin/HEAD`. For such a repository, `git remote set-head origin --auto` asks the remote once
    and writes the ref, so every later read needs no network. A failed `set-head` raises only when
    the ref is still missing, because a second guard run may hold git's lock on the ref and write
    it at the same moment."""
    named = origin_head(folder, timeout)
    if named is not None:
        return named
    try:
        _ask_origin(folder, ["remote", "set-head", "origin", "--auto"], timeout)
    except YesMergeError:
        if origin_head(folder, timeout) is None:
            raise
    return _git(folder, _ORIGIN_HEAD_READ, timeout).removeprefix("origin/")


def top_folder_and_branch(folder: Path, timeout: float) -> tuple[Path, str | None] | None:
    """The top folder of the worktree that holds `folder`, and its branch, or None for the branch
    when its HEAD is detached. `git symbolic-ref` names the branch of a repository without a commit
    too. None in place of both when git cannot read the repository, such as one whose `.git` file is
    no gitfile."""
    top = answer_or_none(["git", "-C", str(folder), "rev-parse", "--show-toplevel"], timeout, none_on=(_GIT_FATAL,))
    if top is None:
        return None
    head = answer_or_none(["git", "-C", str(folder), "symbolic-ref", "--quiet", "HEAD"], timeout)
    return Path(top), head.removeprefix(_BRANCH_REF) if head and head.startswith(_BRANCH_REF) else None


def push_target(folder: Path, timeout: float) -> str | None:
    """The branch that a bare `git push` in `folder` updates, or None when git can name none."""
    target = answer_or_none(
        ["git", "-C", str(folder), "rev-parse", "--abbrev-ref", "--verify", "--quiet", "@{push}"], timeout
    )
    return None if target is None else target.split("/", 1)[-1]


def top_folder(folder: Path, timeout: float) -> Path:
    """The top folder of the worktree that holds `folder`."""
    return Path(_git(folder, ["rev-parse", "--show-toplevel"], timeout))


def git_folder(folder: Path, timeout: float) -> Path:
    """The git folder of the worktree that holds `folder`. `git worktree remove` removes the git
    folder of a linked worktree with the worktree."""
    return Path(_git(folder, ["rev-parse", "--absolute-git-dir"], timeout))


def head_commit(folder: Path, timeout: float) -> str:
    """The commit id of the `HEAD` of `folder`."""
    return commit_of(folder, "HEAD", timeout)


def commit_of(folder: Path, revision: str, timeout: float) -> str:
    """The commit id that `revision` names, such as `origin/main`, or `<commit>^1` for the first
    parent of a commit. A revision that names no commit raises."""
    return _git(folder, ["rev-parse", "--verify", f"{revision}^{{commit}}"], timeout)


def changed_files_matching(top: Path, glob: str, timeout: float) -> list[str]:
    """The files of the worktree whose top folder is `top` that differ from its `HEAD`, staged or
    not, deleted, or untracked and not ignored, and that the glob matches, relative to `top`."""
    changed = _paths(top, ["diff", "--name-only", "--no-renames", "-z", "HEAD"], timeout)
    untracked = _paths(top, ["ls-files", "-z", "--others", "--exclude-standard"], timeout)
    return sorted(path for path in {*changed, *untracked} if PurePosixPath(path).full_match(glob))


def checkout_state(  # noqa: PLR0913
    checkout: Path, default_branch: str, migrations: str, migration_files: Sequence[str], timeout: float
) -> CheckoutState:
    """The primary checkout as the authorisation of a migration apply reads it: its branch and
    `HEAD`, `origin/<default_branch>` as it last fetched it, the changed or untracked files that the
    glob `migrations` matches, and which of `migration_files` it lacks."""
    return CheckoutState(
        branch=current_branch(checkout, timeout),
        head=head_commit(checkout, timeout),
        origin_head=commit_of(checkout, f"origin/{default_branch}", timeout),
        changed_migrations=tuple(changed_files_matching(checkout, migrations, timeout)),
        missing_migrations=tuple(path for path in migration_files if not (checkout / path).is_file()),
    )


def merge_without_commit(folder: Path, commit: str, timeout: float) -> None:
    """Merge `commit` into the worktree at `folder` and stop before the commit, so the worktree holds
    the merge result. A merge that conflicts raises. Git asks for an identity even for a merge it
    does not commit, so the merge names one, which no commit ever carries."""
    identity = ["-c", "user.name=yesmerge", "-c", "user.email=yesmerge@localhost"]
    _git(folder, [*identity, "merge", "--no-commit", "--no-ff", "--quiet", commit], timeout)


def merge(folder: Path, commit: str, timeout: float) -> None:
    """Merge `commit` into the branch of the worktree at `folder`, and commit the merge with git's own
    message. A merge that conflicts raises, and leaves the worktree in the merge with the conflicts."""
    _git(folder, ["merge", "--no-edit", "--quiet", commit], timeout)


def unmerged_files(folder: Path, timeout: float) -> list[str]:
    """The files that the merge in progress in the worktree at `folder` left with a conflict."""
    return _paths(folder, ["diff", "--name-only", "--diff-filter=U", "-z"], timeout)


def push(folder: Path, branch: str, timeout: float) -> None:
    """Push the `HEAD` of the worktree at `folder` to `branch` of the `origin` remote, without force,
    in the environment of `owner_environment` for the remote's owner on GitHub. A remote that is no
    repository on GitHub gets this process's environment without every App."""
    from yesmerge.origins.github_app_token import owner_environment  # noqa: PLC0415 -- the guard loads no App request

    command = ["git", "-C", str(folder), "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}"]
    owner = origin_owner(folder, timeout)
    environment = without_app(os.environ) if owner is None else owner_environment(owner, timeout)
    run(command, timeout, environment=environment)


def init_repository(folder: Path, branch: str, timeout: float) -> None:
    """Make `folder` a new git repository whose first branch is `branch`."""
    _git(folder, ["init", "--quiet", f"--initial-branch={branch}"], timeout)


def commit_every_file(folder: Path, message: str, timeout: float) -> None:
    """Commit every file of the worktree at `folder` that git does not ignore, under the git
    identity of the folder's configuration."""
    _git(folder, ["add", "--all"], timeout)
    _git(folder, ["commit", "--quiet", "--message", message], timeout)


def is_clean(folder: Path, timeout: float) -> bool:
    """Whether the worktree that holds `folder` has no change and no untracked file that git does
    not ignore."""
    return _git(folder, ["status", "--porcelain"], timeout) == ""


def discard_changes(folder: Path, timeout: float) -> list[str]:
    """Discard each change and each untracked file that git does not ignore in the worktree that
    holds `folder`, so that `is_clean` holds after it. Returns the paths that the discard reverted
    or removed. Ignored files stay, such as a `.venv` folder. A worktree that holds an untracked
    repository of its own fails the discard before the discard changes anything, so the repository
    keeps its commits. The clean runs before the reset, by the ignore rules that the status read,
    because the reset can take an ignore rule away."""
    status = ["git", "-C", str(folder), "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all"]
    entries = run_unstripped(status, timeout).split("\0")
    # A path that `git rm --cached` left untracked has two entries, so dict.fromkeys names it once.
    discarded = list(dict.fromkeys(entry[_STATUS_CODE_WIDTH:] for entry in entries if entry))
    # Git lists a nested repository as an untracked folder, or as a type change of a tracked path.
    if repositories := [path for path in discarded if (folder / path / _GIT_ENTRY).exists()]:
        raise YesMergeError(
            f"{folder} holds the nested repository {', '.join(repositories)}, so the discard keeps every edit"
        )
    _git(folder, ["clean", "-d", "--force", "--quiet"], timeout)
    _git(folder, ["reset", "--hard", "--quiet"], timeout)
    if not is_clean(folder, timeout):
        raise YesMergeError(f"{folder} still has changed or untracked files after the discard")
    return discarded


def worktree_tree(folder: Path, timeout: float) -> str:
    """The id of the tree that the files of the worktree at `folder` form, with each untracked file
    that git does not ignore. Git writes the tree through a temporary index, so the index of the
    worktree stays as it is. Two calls give the same id when no file of the tree changed between
    them."""
    with tempfile.TemporaryDirectory() as temporary:
        environment = os.environ | {"GIT_INDEX_FILE": str(Path(temporary) / "index")}
        command = ["git", "-C", str(folder)]
        run([*command, "add", "--all"], timeout, environment=environment)
        return run([*command, "write-tree"], timeout, environment=environment)


def tracked_files(top: Path, timeout: float) -> list[str]:
    """Every file that the index of the worktree whose top folder is `top` tracks, relative to `top`."""
    return _paths(top, ["ls-files", "-z", "--cached"], timeout)


def stage_files(top: Path, paths: Sequence[str], timeout: float) -> None:
    """Add the files of `paths`, relative to `top`, to the index of the worktree whose top folder is
    `top`."""
    _git(top, ["add", "--", *paths], timeout)


def python_files(top: Path, timeout: float) -> list[str]:
    """Every Python file of the worktree whose top folder is `top`, tracked or not, that git does
    not ignore and that exists, relative to `top`, outside `docs/history/`."""
    listed = _paths(
        top, ["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *_MEASURED_PYTHON], timeout
    )
    return [path for path in listed if (top / path).is_file()]


def changed_python_files(top: Path, commit: str, timeout: float) -> list[str]:
    """The Python files outside `docs/history/` that differ between `commit` and the worktree whose
    top folder is `top`, relative to `top`: committed or not, deleted, and untracked files that git
    does not ignore. A renamed file counts as its old path and its new path."""
    changed = _paths(top, ["diff", "--name-only", "--no-renames", "-z", commit, "--", *_MEASURED_PYTHON], timeout)
    untracked = _paths(top, ["ls-files", "-z", "--others", "--exclude-standard", "--", *_MEASURED_PYTHON], timeout)
    return sorted({*changed, *untracked})


def files_of_commits(folder: Path, commits: Iterable[str], timeout: float) -> dict[str, list[str]]:
    """The files that each commit of `commits` changed against its first parent, by the commit id, in
    one read of the repository that holds `folder`. A merge commit counts the files that differ from
    its first parent, the files that the merge brought. A commit that is no full commit id, that the
    repository does not hold, or that changed no file, is left out."""
    asked = {commit for commit in commits if _FULL_COMMIT_ID.fullmatch(commit)}
    if not asked:
        return {}
    arguments = ["diff-tree", "--stdin", "-r", "-z", "--name-only", "--no-renames", "--diff-merges=first-parent"]
    printed = run(["git", "-C", str(folder), *arguments], timeout, stdin="".join(f"{commit}\n" for commit in asked))
    files: dict[str, list[str]] = {}
    current: list[str] = []
    # git prints each commit id that it holds, then each path that the commit changed, every entry
    # ended by a NUL.
    for entry in filter(None, printed.split("\0")):
        if entry in asked:
            current = files.setdefault(entry, [])
        else:
            current.append(entry)
    return files


def other_line_growth(top: Path, commit: str, timeout: float) -> int:
    """The net lines that the files other than Python gained from `commit` to the worktree whose top
    folder is `top`, committed or not: git's count of added and removed lines for a tracked file,
    and the lines of an untracked file that git does not ignore. A binary file counts no line."""
    numstat = _git(top, ["diff", "--numstat", "--no-renames", "-z", commit, "--", *_NOT_PYTHON], timeout)
    growth = 0
    for entry in filter(None, numstat.split("\0")):
        added, removed, _path = entry.split("\t", 2)
        if added != _BINARY_COUNT:
            growth += int(added) - int(removed)
    untracked = _paths(top, ["ls-files", "-z", "--others", "--exclude-standard", "--", *_NOT_PYTHON], timeout)
    return growth + sum(_text_lines((top / path).read_bytes()) for path in untracked if (top / path).is_file())


def _text_lines(content: bytes) -> int:
    """The lines of a file as `git diff --numstat` counts them: none for a binary file, which holds a
    NUL byte among its first `_BINARY_PROBE_BYTES` bytes, and a last line without its newline too."""
    if b"\0" in content[:_BINARY_PROBE_BYTES]:
        return 0
    unterminated = bool(content) and not content.endswith(b"\n")
    return content.count(b"\n") + int(unterminated)


def tracked_files_changed_since(top: Path, commit: str, pathspec: str, timeout: float) -> list[str]:  # noqa: PLR0913 -- a bundle of `commit` and `pathspec` would serve this one read, and every git read here takes the folder and the timeout
    """The files that differ between `commit` and the worktree whose top folder is `top`, committed or
    not, that the pathspec matches and that the worktree still holds, relative to `top`. An untracked
    file is left out, and an added file counts once it is staged."""
    arguments = ["diff", "--name-only", "--no-renames", "--diff-filter=d", "-z", commit, "--", pathspec]
    return _paths(top, arguments, timeout)


def renamed_files_since(top: Path, commit: str, timeout: float) -> dict[str, str]:
    """The old path of each file that the worktree whose top folder is `top` holds under a new path
    since `commit`, by its new path, relative to `top`. A file that `git mv` moved counts once the
    move is staged."""
    fields = _paths(top, ["diff", "--name-status", "--find-renames", "--diff-filter=R", "-z", commit], timeout)
    # Each rename prints three fields: its status, such as `R100`, its old path and its new path.
    return {new: old for old, new in zip(fields[1::3], fields[2::3], strict=True)}


def files_between(folder: Path, base: str, head: str, timeout: float) -> list[str]:  # noqa: PLR0913 -- a bundle of `base` and `head` would serve this one read, and every git read here takes the folder and the timeout
    """The paths of the files that differ between `base` and `head`, two commits or two trees, relative
    to the top folder. A renamed file counts as its old path and its new path."""
    return _paths(folder, ["diff", "--name-only", "--no-renames", "-z", base, head, "--"], timeout)


def holds_file(folder: Path, ref: str, path: str, timeout: float) -> bool:  # noqa: PLR0913 -- the same four as `file_at_ref`, whose callers ask this first
    """Whether the commit that `ref` names holds a file at `path`, relative to the top folder."""
    return bool(_git(folder, ["ls-tree", "--name-only", ref, "--", path], timeout))


def head_holds_file(folder: Path, path: str, timeout: float) -> bool:
    """Whether the commit of HEAD holds a file at `path`, relative to the top folder, and not a folder.
    A repository without a commit holds none, where `holds_file` raises."""
    entry = answer_or_none(["git", "-C", str(folder), "rev-parse", "--verify", "--quiet", f"HEAD:{path}"], timeout)
    return entry is not None and _git(folder, ["cat-file", "-t", entry], timeout) == "blob"


def is_ignored(folder: Path, path: str, timeout: float) -> bool:
    """Whether git ignores the untracked file at `path`, relative to `folder`, by an ignore file of the
    repository or by the human's `core.excludesFile`. Git ignores no tracked file."""
    return answer_or_none(["git", "-C", str(folder), "check-ignore", "--quiet", "--", path], timeout) is not None


def file_at_ref(folder: Path, ref: str, path: str, timeout: float) -> str:  # noqa: PLR0913
    """The text of the file at `path`, relative to the top folder, at `ref`, without the blank
    space at its start and its end."""
    return _git(folder, ["show", f"{ref}:{path}"], timeout)


def diff(folder: Path, base: str, head: str, timeout: float) -> str:  # noqa: PLR0913
    """The diff from commit `base` to commit `head` in the form GitHub gives a PR's diff, whatever
    git's configuration says: the `a/` and `b/` prefixes, renames found, no colour, no external diff
    program and no text conversion of a binary file. The diff keeps its last line when that line
    is a blank context line, which a stripped output loses."""
    options = ["--no-color", "--no-ext-diff", "--no-textconv", "--find-renames", "--src-prefix=a/", "--dst-prefix=b/"]
    return run_unstripped(["git", "-C", str(folder), "diff", *options, base, head, "--"], timeout)


def subjects_of_file(folder: Path, path: str, since: datetime, timeout: float) -> list[str]:  # noqa: PLR0913
    """The subject of each commit on the first-parent line of `HEAD` since `since` that changed the
    file at `path`, newest first. A merge commit counts with its change against its first parent."""
    arguments = ["log", "--first-parent", f"--since={since.isoformat()}", "--format=%s", "HEAD", "--", path]
    return _git(folder, arguments, timeout).splitlines()


def subjects_naming(folder: Path, ref: str, text: str, timeout: float) -> list[str]:  # noqa: PLR0913 -- a bundle of `ref` and `text` would serve this one read, and every git read here takes the folder and the timeout
    """The subject of each commit whose message holds `text`, the newest first. The read takes only the
    commits made on the branch `ref` itself, so it leaves out the commits that a merge brought."""
    command = ["log", "--first-parent", "--format=%s", "--fixed-strings", f"--grep={text}", ref]
    return _git(folder, command, timeout).splitlines()


def log_of_file(folder: Path, path: str, since: datetime, timeout: float) -> str:  # noqa: PLR0913
    """The commits on the first-parent line of `HEAD` since `since` that changed the file or folder at
    `path`, newest first: for each commit a heading with its short hash, its date and its subject, then
    its message body and the files that it changed. A merge commit counts with its change against its
    first parent."""
    arguments = [
        "log",
        "--first-parent",
        f"--since={since.isoformat()}",
        "--date=short",
        "--format=## %h %ad %s%n%n%b",
        "--stat",
        "HEAD",
        "--",
        path,
    ]
    return _git(folder, arguments, timeout)


def commits_of_file(folder: Path, path: str, since: datetime, timeout: float) -> list[tuple[str, datetime]]:  # noqa: PLR0913 -- a `PathHistory` in place of `path` and `since` would tie this git read to the domain
    """The hash and the commit time of each commit on the first-parent line of `HEAD` since `since`
    that changed the file at `path`, oldest first. A merge commit counts with its change against its
    first parent, at the time of the merge."""
    arguments = ["log", "--first-parent", "--reverse", f"--since={since.isoformat()}", "--format=%H %cI", "HEAD"]
    lines = _git(folder, [*arguments, "--", path], timeout).splitlines()
    return [(commit, datetime.fromisoformat(time)) for commit, time in (line.split(" ") for line in lines)]


def file_before(folder: Path, path: str, before: datetime, timeout: float) -> str | None:  # noqa: PLR0913 -- a `PathHistory` in place of `path` and `before` would tie this git read to the domain
    """The text of the file at `path` at the newest commit on the first-parent line of `HEAD` before
    `before`, as `file_at_ref` gives it. None when no such commit exists, and when that commit holds
    no such file."""
    arguments = ["rev-list", "-1", "--first-parent", f"--before={before.isoformat()}", "HEAD"]
    commit = _git(folder, arguments, timeout)
    return file_at_commit(folder, commit, path, timeout) if commit else None


def file_at_commit(folder: Path, commit: str, path: str, timeout: float) -> str | None:  # noqa: PLR0913 -- a bundle of `commit` and `path` would serve this one read, and every git read here takes the folder and the timeout
    """The text of the file at `path` at `commit`, as `file_at_ref` gives it. None when the commit holds
    no such file."""
    if not holds_file(folder, commit, path, timeout):
        return None
    return file_at_ref(folder, commit, path, timeout)


@contextmanager
def detached_worktree(folder: Path, commit: str, timeout: float) -> Generator[Path]:
    """A worktree with `commit` checked out on a detached `HEAD`, in a temporary folder, removed
    when the block ends. It shares the object store of the repository that holds `folder`.

    The block may fill the worktree with many files, such as a virtual environment. Python deletes
    the folder with no time limit, and `git worktree remove` then drops only the worktree's record,
    so `timeout` never bounds the deletion of the files.

    A failed `git worktree prune` before the block and a failed `git worktree remove` after the
    block print a warning and raise nothing, so a git call that cleans up records never decides the
    outcome of the block. The prune before the next scratch worktree drops a record that a failed
    removal left. A failed delete of the files still raises, after the removal of the record."""
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch).resolve() / "tree"
        _clean_up_records(folder, ["worktree", "prune"], timeout)
        _git(folder, ["worktree", "add", "--detach", "--quiet", str(path), commit], timeout)
        try:
            yield path
        finally:
            try:
                shutil.rmtree(path)
            finally:
                _clean_up_records(folder, ["worktree", "remove", "--force", str(path)], timeout)


def shared_clone(folder: Path, path: Path, commit: str, timeout: float) -> None:  # noqa: PLR0913 -- every git call here takes the folder and the timeout, and a bundle of `path` and `commit` would serve this one call
    """Clone the repository whose top folder is `folder` into `path`, with `commit` checked out on a
    detached `HEAD`. The clone reads the object store of that repository and copies no object. Unlike
    a worktree, the clone has refs of its own, so a ref set in the clone leaves the repository as it
    was. The clone has no remote, so a `git fetch` in it fails and moves no ref."""
    _git(folder, ["clone", "--shared", "--no-checkout", "--quiet", str(folder), str(path)], timeout)
    _git(path, ["remote", "remove", "origin"], timeout)
    _git(path, ["checkout", "--quiet", "--detach", commit], timeout)


def set_branch(folder: Path, branch: str, commit: str, timeout: float) -> None:  # noqa: PLR0913 -- every git call here takes the folder and the timeout, and a bundle of `branch` and `commit` would serve this one call
    """Point the branch `branch` and the ref `origin/<branch>` of the repository at `folder` to
    `commit`, so that `git diff origin/<branch>...HEAD` diffs against `commit`."""
    _git(folder, ["update-ref", f"refs/heads/{branch}", commit], timeout)
    _git(folder, ["update-ref", f"refs/remotes/origin/{branch}", commit], timeout)


def _clean_up_records(folder: Path, arguments: list[str], timeout: float) -> None:
    """Run the git command that cleans up worktree records, or print a warning when git fails."""
    try:
        _git(folder, arguments, timeout)
    except YesMergeError as error:
        print(
            f"warning: a cleanup of scratch worktree records failed, and the next prune retries it: {error}",
            file=sys.stderr,
        )


def merge_base(folder: Path, first: str, second: str, timeout: float) -> str:  # noqa: PLR0913
    """The commit id of the best common ancestor of two commits, such as `origin/main` and a
    work item's branch."""
    return _git(folder, ["merge-base", first, second], timeout)


def commits_of(folder: Path, head: str, excluded: Sequence[str], timeout: float) -> set[str]:  # noqa: PLR0913 -- a bundle of `head` and `excluded` would serve this one read, and every git read here takes the folder and the timeout
    """The ids of the commits that `head` reaches and no commit of `excluded` reaches."""
    return set(_git(folder, ["rev-list", head, "--not", *excluded], timeout).split())


def is_clean_merge(folder: Path, commit: str, timeout: float) -> bool:
    """Whether `commit` merges two parents and holds the tree of git's own merge of them, so that the
    commit brings no change of its own, such as the resolution of a conflict."""
    commit_and_parents = _git(folder, ["rev-list", "--parents", "--max-count=1", commit], timeout).split()
    if len(commit_and_parents) != _MERGE_OF_TWO_IDS:
        return False
    merged = answer_or_none(["git", "-C", str(folder), "merge-tree", "--write-tree", *commit_and_parents[1:]], timeout)
    return merged == _git(folder, ["rev-parse", f"{commit}^{{tree}}"], timeout)


def blame(folder: Path, revision: str, path: str, lines: Iterable[int], timeout: float) -> dict[int, str]:  # noqa: PLR0913 -- a bundle of `path` and `lines` would serve this one read, and every git read here takes the folder and the timeout
    """The id of the commit that wrote each of `lines` of the file at `path` at `revision`."""
    options = [f"-L{line},{line}" for line in lines]
    output = _git(folder, ["blame", "--porcelain", *options, revision, "--", path], timeout)
    return {int(found["line"]): found["commit"] for found in _BLAME_HEADER.finditer(output)}


def is_ancestor(folder: Path, ancestor: str, descendant: str, timeout: float) -> bool:  # noqa: PLR0913
    """Whether the commit that `ancestor` names is `descendant` or an ancestor of it."""
    command = ["git", "-C", str(folder), "merge-base", "--is-ancestor", ancestor, descendant]
    return answer_or_none(command, timeout) is not None


def commit_of_prefix(folder: Path, prefix: str, timeout: float) -> str | None:
    """The full id of the one commit whose id starts with `prefix`, or None when no commit of the
    repository that holds `folder`, or more than one, starts with it."""
    return answer_or_none(
        ["git", "-C", str(folder), "rev-parse", "--verify", "--quiet", f"{prefix}^{{commit}}"], timeout
    )


def fetch(folder: Path, branch: str, timeout: float) -> None:
    """Bring `origin/<branch>` level with the `origin` remote, so a later read of that ref sees
    what was pushed after the last fetch."""
    _ask_origin(folder, ["fetch", "origin", branch], timeout)


def fetch_commit(folder: Path, commit: str, timeout: float) -> None:
    """Bring `commit` from the `origin` remote into the repository that holds `folder`, so a later
    read of its files finds it. GitHub gives any commit of a PR by its full id. A commit that the
    repository already holds is not fetched, because its id fixes its content."""
    if commit_of_prefix(folder, commit, timeout) == commit:
        return
    _ask_origin(folder, ["fetch", "--quiet", "origin", commit], timeout)


def add_worktree(folder: Path, path: Path, branch: str, timeout: float) -> None:  # noqa: PLR0913
    """Create a worktree at `path` with the existing `branch` checked out, never reset. A local
    branch wins over `origin/<branch>`, even when `origin/<branch>` is ahead of it. Without a
    local branch, git creates one from `origin/<branch>`."""
    _git(folder, ["worktree", "add", str(path), branch], timeout)


def add_worktree_on_new_branch(folder: Path, path: Path, branch: str, start_point: str, timeout: float) -> None:  # noqa: PLR0913
    """Create a worktree at `path` on the new branch `branch`, which starts at `start_point`."""
    _git(folder, ["worktree", "add", "-b", branch, str(path), start_point], timeout)


def remove_worktree(folder: Path, path: Path, timeout: float) -> None:
    """Remove the worktree at `path`. A worktree with changes or untracked files stays, because
    someone may still work in it. The folder first moves into a hidden folder beside it, so that
    `git worktree remove` only forgets the worktree, within `timeout`, and the files go after git
    forgot them. A large folder, such as one with a `.venv`, then never stops half-deleted where git
    still lists the worktree. Each hidden folder beside `path` whose worktree git no longer lists
    goes too, such as one whose deletion failed or stopped in an earlier removal."""
    if path.is_dir():
        _forget_parked(folder, path, timeout)
    else:
        _git(folder, ["worktree", "remove", str(path)], timeout)
    _delete_forgotten_parkings(folder, path.parent, timeout)


def _forget_parked(folder: Path, path: Path, timeout: float) -> None:
    """Move the worktree at `path` into a new hidden folder beside it, and let git forget the
    worktree. A worktree with changes, or one that git refuses to forget, moves back to `path`. A
    worktree that cannot move stays at `path`, and its hidden folder goes, such as on Windows, where a
    process whose working folder lies inside the worktree holds the folder in place."""
    parking = Path(tempfile.mkdtemp(prefix=f".{path.name}{_PARKING_MARKER}", dir=path.parent))
    try:
        parked = path.rename(parking / path.name)
    except OSError as error:
        parking.rmdir()
        raise YesMergeError(f"the worktree {path} cannot move: {error}") from error
    try:
        if not is_clean(parked, timeout):
            raise YesMergeError(f"the worktree {path} has changed or untracked files")
        _git(folder, ["worktree", "remove", str(path)], timeout)
    except YesMergeError:
        parked.rename(path)
        parking.rmdir()
        raise


def _delete_forgotten_parkings(folder: Path, parent: Path, timeout: float) -> None:
    """Delete each hidden folder of `_forget_parked` in `parent` that holds no worktree that git
    lists. A folder whose worktree git still lists stays, because another removal may still check it."""
    listed = {worktree.resolve() for worktree in worktree_folders(folder, timeout)}
    for parking in parent.glob(f".*{_PARKING_MARKER}*"):
        worktree = parent / parking.name.removeprefix(".").rpartition(_PARKING_MARKER)[0]
        if worktree.resolve() in listed:
            continue
        try:
            shutil.rmtree(parking)
        except OSError as error:
            raise YesMergeError(f"the files of a removed worktree stay in {parking}: {error}") from error


def delete_branch(folder: Path, branch: str, timeout: float) -> None:
    """Delete the local branch `branch` with `git branch -d`. Git refuses a branch that a worktree
    has checked out, and a branch merged neither into its upstream nor into `HEAD`, and so does this
    function, because the branch may hold work that nothing else keeps."""
    _git(folder, ["branch", "--delete", "--quiet", branch], timeout)


def _git(folder: Path, arguments: list[str], timeout: float) -> str:
    return run(["git", "-C", str(folder), *arguments], timeout)


def _ask_origin(folder: Path, arguments: list[str], timeout: float) -> str:
    """The output of a git command that reads the `origin` remote. The command runs in this process's
    environment without every App, so that git signs in as the human, who reaches the repositories of
    every owner. The App of a session reaches only the repositories of its own owner."""
    return run(["git", "-C", str(folder), *arguments], timeout, environment=without_app(os.environ))


def _paths(folder: Path, arguments: list[str], timeout: float) -> list[str]:
    """The paths a git command prints separated by NUL, as `-z` makes it."""
    return [path for path in _git(folder, arguments, timeout).split("\0") if path]
