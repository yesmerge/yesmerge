"""Export the merges of the private working copy into a local checkout of the public repository.

Run the script in the primary checkout of the private repository:

    uv run python scripts/export.py <the public checkout> [--through <commit>] [--names <the names file>] [--squash]

The script exports each commit of the first-parent line of `--through`, by default `main`, after the
newest commit that the public checkout already holds. Each public commit names its private commit in
the trailer `Exported-From`. The private commit ids reveal nothing on their own, so the trailer
publishes them on purpose. When the public checkout has no commit yet, the script exports only
`--through`, as one first commit without the private history. With `--squash`, the script exports
only `--through`, as one commit with its title, in place of every commit that the public checkout
lacks. A leaking commit stops each later export. So the maintainer removes the leak in the private
repository, runs `--squash --through <the merge of the repair>`, and then exports without
`--squash`. The merge of the repair is the commit that puts the repair on the first-parent line of
`main`. The script refuses a `--squash` through a commit off that line, such as the tip of the
repair branch, because the next export would read the leaking commit again. A PR title with a
private name stays in the private history, so the merge of the repair is the next commit of `main`
with a clean title.

For each exported commit, the script builds the commit's files in a temporary folder:

1. It leaves out the private paths of `PRIVATE_PATHS`: the dated records, the launch kit and every
   add-on, because each add-on is held back at the first release.
2. It leaves out each file of `CHECKED_FOLDERS` that holds a private name or the home folder. A public
   line that names such a file leads nowhere in the public repository, so the export reports each such
   line and stops nothing.
3. It writes the version of the newest release tag that the commit reaches into the plugin manifest,
   so that `claude plugin validate plugin --strict` passes.
4. It locks `uv.lock` again without the add-ons, and keeps the `exclude-newer` time of the private
   lock, so that the time changes only when the private lock changes.

The leak check of `scripts/leak_check.py` then fails the export when a file, a path or the commit
message holds a private name or the home folder. The export needs the names file of the leak check,
with one name or more. The plugin check then runs
`claude plugin validate plugin --strict`. When both checks pass, the script commits the files to the
public checkout as one commit with the PR's title, under the author `AUTHOR_NAME <AUTHOR_EMAIL>`,
which hides the maintainer's mail address. The script pushes nothing."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from leak_check import file_report, file_text

from yesmerge.config.private_text import NAMES_FILE, LeakTerm, found_terms, home_terms, private_names
from yesmerge.origins.command import runnable
from yesmerge.store.connection import DatabaseOperationalError, take_lock

#: The folders that the export always leaves out: the dated records, the launch kit and the add-ons.
PRIVATE_PATHS = ("docs/history", "docs/launch-kit", "addons")
#: The folders whose files the export leaves out one by one, when a file holds a private name.
CHECKED_FOLDERS = ("docs/specs", "docs/plans", "docs/proposals")
#: The author and the committer of each public commit.
AUTHOR_NAME = "YesMerge"
AUTHOR_EMAIL = "hello@yesmerge.dev"
#: The trailer of a public commit that names the private commit it came from.
TRAILER = "Exported-From"
FIRST_COMMIT_MESSAGE = "The first public version of YesMerge"
DEFAULT_THROUGH = "main"
#: The last line of a leak report and of the refusal of a squash off the first-parent line of main.
SQUASH_HINT = (
    "remove the private text in the private repository, export with --squash --through <the merge of the repair>, "
    "then export without --squash"
)
PLUGIN_MANIFEST = "plugin/.claude-plugin/plugin.json"
VERSION_KEY = "version"
#: The indent of the plugin manifest of the private repository.
MANIFEST_INDENT = 2
LOCK_FILE = "uv.lock"
#: The line of `uv.lock` that holds the newest upload time that the lock accepts. From uv 0.13 on,
#: a lock with a relative window, such as `exclude-newer-span = "P7D"`, holds a dummy time here,
#: followed by a comment.
EXCLUDE_NEWER_LINE = re.compile(r'^exclude-newer = "[^"]*"(?: #.*)?$', re.MULTILINE)
#: The pattern of the release tags `vX.Y.Z`, as `scripts/release.py` makes them.
RELEASE_TAG = "v[0-9]*"
#: The subject of the merge commit of a GitHub PR, whose body starts with the PR's title.
MERGE_SUBJECT = re.compile(r"Merge pull request #\d+ from ")
#: The variable that gives hatch-vcs the version in a folder without git.
VERSION_VARIABLE = "SETUPTOOLS_SCM_PRETEND_VERSION"
#: The names of the archive of a private commit and of the folder of its files, in the scratch folder.
ARCHIVE_NAME, TREE_NAME = "commit.tar", "tree"
#: The length of the private commit id in a printed line.
SHORT_ID_LENGTH = 12
#: The file in the git folder of the public checkout whose lock lets one export at a time write.
LOCK_NAME = "yesmerge-export.lock"
PLUGIN_CHECK = ("claude", "plugin", "validate", "plugin", "--strict")


def run(command: Sequence[str], folder: Path, environment: dict[str, str] | None = None) -> str:
    """The output of `command` in `folder`. A failed command stops the export with its error."""
    done = subprocess.run(
        runnable(command, environment), cwd=folder, capture_output=True, encoding="utf-8", check=False, env=environment
    )
    if done.returncode != 0:
        raise SystemExit(f"{' '.join(command)} failed in {folder}: {(done.stderr or done.stdout).strip()}")
    return done.stdout


def succeeds(command: Sequence[str], folder: Path) -> bool:
    """Whether `command` exits 0 in `folder`, for a command whose exit code is its answer."""
    return subprocess.run(runnable(command), cwd=folder, capture_output=True, check=False).returncode == 0


def git(folder: Path, *arguments: str) -> str:
    return run(("git", *arguments), folder).strip()


def leak_terms(names_file: Path, home: Path) -> list[LeakTerm]:
    """The private names of `names_file` and both forms of the home folder. A missing names file, or
    one without a name, stops the export."""
    if not names_file.is_file():
        raise SystemExit(f"write the private names into {names_file}, one per line, before the export")
    names = private_names(names_file)
    if not names:
        raise SystemExit(f"{names_file} holds no private name; write one per line")
    return [*names, *home_terms(home)]


def tree_files(tree: Path) -> list[Path]:
    """Each file and each symbolic link of `tree`, because git commits a link with its target."""
    return sorted(path for path in tree.rglob("*") if path.is_symlink() or path.is_file())


def leak_report(tree: Path, message: str, terms: Sequence[LeakTerm]) -> list[str]:
    """One line per place of `tree` or of the commit message that holds a term. A line names the
    place, with `{private}` in place of each term in a path, and the term's label, never the term itself,
    so that the report leaks nothing."""
    report = [f"the commit message holds {term.label}" for term in found_terms(message, terms)]
    for path in tree_files(tree):
        report += file_report(path.relative_to(tree).as_posix(), path, terms)
    return report


def write_tree(source: Path, commit: str, tree: Path) -> None:
    """Write the files of `commit` without `PRIVATE_PATHS` into the empty folder `tree`."""
    excludes = [f":(exclude){path}" for path in PRIVATE_PATHS]
    archive = tree.parent / ARCHIVE_NAME
    git(source, "archive", "--format=tar", f"--output={archive}", commit, "--", ".", *excludes)
    with tarfile.open(archive) as files:
        files.extractall(tree, filter="data")
    archive.unlink()


def leave_out_private_files(tree: Path, terms: Sequence[LeakTerm]) -> list[str]:
    """Remove each file of `CHECKED_FOLDERS` that holds a term, and return their paths in `tree`."""
    private = [
        path
        for folder in CHECKED_FOLDERS
        for path in tree_files(tree / folder)
        if found_terms(f"{path.relative_to(tree).as_posix()}\n{file_text(path)}", terms)
    ]
    for path in private:
        path.unlink()
    return [path.relative_to(tree).as_posix() for path in private]


def left_out_links(tree: Path, left_out: Sequence[str]) -> list[str]:
    """One line per line of `tree` and document of `left_out` that the line names by its file name. The
    file name finds each form of a link, such as a full path, a relative link or a GitHub link. Each
    file name of `CHECKED_FOLDERS` starts with a date, so one file name names one document."""
    documents = {PurePosixPath(document).name: document for document in left_out}
    report: list[str] = []
    for path in tree_files(tree):
        place = path.relative_to(tree).as_posix()
        lines = enumerate(file_text(path).splitlines(), start=1)
        report += [
            f"{place}:{number} links to the left-out document {document}"
            for number, line in lines
            for name, document in documents.items()
            if name in line
        ]
    return report


def release_version(source: Path, commit: str) -> str:
    """The version of the newest release tag that `commit` reaches, such as `0.150.0` for `v0.150.0`."""
    return git(source, "describe", "--tags", "--abbrev=0", f"--match={RELEASE_TAG}", commit).removeprefix("v")


def set_plugin_version(tree: Path, version: str) -> None:
    """Write `version` into the plugin manifest, as `claude plugin validate --strict` asks."""
    manifest = tree / PLUGIN_MANIFEST
    fields = json.loads(manifest.read_text(encoding="utf-8")) | {VERSION_KEY: version}
    manifest.write_text(json.dumps(fields, indent=MANIFEST_INDENT, ensure_ascii=False) + "\n", encoding="utf-8")


def relock(tree: Path, version: str) -> None:
    """Lock `uv.lock` again in `tree`, which holds no add-on. Keep the `exclude-newer` time of the
    private lock, and check that the lock still fits the project with that time."""
    lock = tree / LOCK_FILE
    private_time = EXCLUDE_NEWER_LINE.search(lock.read_text(encoding="utf-8"))
    environment = os.environ | {VERSION_VARIABLE: version}
    run(("uv", "lock", "--quiet"), tree, environment)
    if private_time is not None:
        lock.write_text(
            EXCLUDE_NEWER_LINE.sub(private_time.group(0), lock.read_text(encoding="utf-8"), count=1),
            encoding="utf-8",
            newline="",
        )
    run(("uv", "lock", "--check", "--quiet"), tree, environment)


def commit_message(source: Path, commit: str) -> str:
    """The PR's title, from the body of a GitHub merge commit, or else the commit's subject."""
    subject, _, body = git(source, "log", "-1", "--format=%B", commit).partition("\n")
    title = body.strip().partition("\n")[0] if MERGE_SUBJECT.match(subject) else ""
    return title or subject


def has_commit(public: Path) -> bool:
    return succeeds(("git", "rev-parse", "--verify", "--quiet", "HEAD"), public)


def exported_commit(public: Path) -> str | None:
    """The newest private commit that the public checkout holds, or `None` when it has no commit."""
    if not has_commit(public):
        return None
    exported = git(public, "log", f"--format=%(trailers:key={TRAILER},valueonly)").split()
    if not exported:
        raise SystemExit(f"no commit of {public} names its private commit in the trailer {TRAILER}")
    return exported[0]


def commits_to_export(source: Path, public: Path, through: str) -> list[str]:
    """The private commits that the public checkout lacks, oldest first. A public checkout without a
    commit gets `through` alone."""
    last = exported_commit(public)
    newest = git(source, "rev-parse", "--verify", f"{through}^{{commit}}")
    if last is None:
        return [newest]
    if not succeeds(("git", "merge-base", "--is-ancestor", last, newest), source):
        raise SystemExit(f"the exported commit {last} is no ancestor of {through}")
    return git(source, "rev-list", "--reverse", "--first-parent", f"{last}..{newest}").split()


@dataclass(frozen=True)
class PublicExport:
    """The private checkout, the public checkout and the leak terms of one run of the export."""

    source: Path
    public: Path
    terms: Sequence[LeakTerm]
    #: Whether the run exports only `--through`. Its commit then also stands when the public files stay
    #: the same, so that `Exported-From` moves past the leaking commits that the repair replaces.
    squash: bool

    def export_commit(self, commit: str, title: str) -> None:
        """Build, check and commit the public version of one private commit, under `title`."""
        message = f"{title}\n\n{TRAILER}: {commit}\n"
        with tempfile.TemporaryDirectory() as scratch:
            tree = Path(scratch) / TREE_NAME
            tree.mkdir()
            write_tree(self.source, commit, tree)
            left_out = leave_out_private_files(tree, self.terms)
            links = left_out_links(tree, left_out)
            version = release_version(self.source, commit)
            set_plugin_version(tree, version)
            relock(tree, version)
            report = leak_report(tree, message, self.terms)
            if report:
                raise SystemExit(
                    f"the leak check of {commit} found private text:\n" + "\n".join([*report, SQUASH_HINT])
                )
            run(PLUGIN_CHECK, tree)
            public_commit = self.commit_tree(tree, message)
        short_id = commit[:SHORT_ID_LENGTH]
        if public_commit is None:
            print(f"{short_id}: no public change")
        else:
            print(f"{short_id}: exported as {public_commit}, {title}, without {len(left_out)} private documents")
        for link in links:
            print(f"{short_id}: warning: {link}", file=sys.stderr)

    def commit_tree(self, tree: Path, message: str) -> str | None:
        """Commit the files of `tree` as the whole content of the public checkout, and return the new
        commit. Return `None` when the files equal the checkout's last commit and the run is no squash.
        The add takes each file, also one that an ignore file of the machine names, because each file
        of `tree` is a tracked file."""
        git_folder = git(self.public, "rev-parse", "--absolute-git-dir")
        in_tree = ("git", f"--git-dir={git_folder}", f"--work-tree={tree}")
        run((*in_tree, "add", "--all", "--force"), tree)
        if not self.squash and succeeds((*in_tree, "diff", "--cached", "--quiet"), tree):
            git(self.public, "reset", "--quiet")
            return None
        author = {"GIT_AUTHOR_NAME": AUTHOR_NAME, "GIT_AUTHOR_EMAIL": AUTHOR_EMAIL}
        committer = {"GIT_COMMITTER_NAME": AUTHOR_NAME, "GIT_COMMITTER_EMAIL": AUTHOR_EMAIL}
        commit = (*in_tree, "commit", "--quiet", "--no-verify", "--allow-empty", "--message", message)
        run(commit, tree, os.environ | author | committer)
        git(self.public, "reset", "--hard", "--quiet")
        return git(self.public, "rev-parse", "--short", "HEAD")


@contextmanager
def export_lock(public: Path) -> Generator[None]:
    """Hold the lock of the public checkout, so that a second export stops before it reads the checkout."""
    with (Path(git(public, "rev-parse", "--absolute-git-dir")) / LOCK_NAME).open("a", encoding="utf-8") as lock:
        try:
            take_lock(lock, 0)
        except DatabaseOperationalError:
            raise SystemExit(f"another export writes to {public}; wait for it to end") from None
        yield


def require_clean(public: Path) -> None:
    """Refuse a change and an untracked file, which the reset after a public commit could overwrite,
    whatever the git config of the checkout says about untracked files. An ignored file counts as
    disposable, as its ignore rule says."""
    if git(public, "status", "--porcelain", "--untracked-files=all"):
        raise SystemExit(f"{public} holds uncommitted changes or untracked files; remove them before the export")


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="export.py", description="Export the private merges to the public checkout.")
    parser.add_argument("public", type=Path, help="the local checkout of the public repository")
    parser.add_argument("--through", default=DEFAULT_THROUGH, help="the newest private commit to export")
    parser.add_argument("--names", type=Path, default=NAMES_FILE, help="the file of the private names")
    parser.add_argument("--squash", action="store_true", help="export only --through, as one commit")
    options = parser.parse_args(arguments)
    if shutil.which(PLUGIN_CHECK[0]) is None:
        raise SystemExit(f"the plugin check needs the program {PLUGIN_CHECK[0]} on PATH")
    terms = leak_terms(options.names, Path.home())
    source = Path.cwd()
    public = options.public.resolve()
    with export_lock(public):
        require_clean(public)
        commits = commits_to_export(source, public, options.through)
        if options.squash:
            commits = commits[-1:]
            through = git(source, "rev-parse", "--verify", f"{options.through}^{{commit}}")
            if through not in git(source, "rev-list", "--first-parent", DEFAULT_THROUGH).split():
                raise SystemExit(
                    f"--squash needs a --through on the first-parent line of {DEFAULT_THROUGH}: {SQUASH_HINT}"
                )
        export = PublicExport(source, public, terms, options.squash)
        for commit in commits:
            export.export_commit(commit, commit_message(source, commit) if has_commit(public) else FIRST_COMMIT_MESSAGE)
    print(f"read {len(commits)} private commits into {public}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
