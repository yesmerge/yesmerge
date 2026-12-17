"""How the guard reads a path, and the path rule of a write, `protected-path`: the folders of the
scheduled jobs, the `.git` entry of a checkout, the primary checkout's live code and the protected paths of `[guard]`."""

import re
from collections.abc import Sequence
from pathlib import Path

from yesmerge.config.paths import LAUNCH_AGENTS, SYSTEMD_USER_UNITS
from yesmerge.domain.guard.verdicts import GuardContext, RuleText, Verdict, warn
from yesmerge.platform import current_platform

PROTECTED_PATH_RULE = "protected-path"
#: The folder of a repository, or the file of a linked worktree that points at it.
GIT_ENTRY = ".git"
#: Where a path lies that names an unknown user's home folder, a folder of no rule.
UNRESOLVABLE = Path("/dev/null/unresolvable")
_GLOB_CHARS = frozenset("*?[")
#: A word that holds one of these characters names no path.
_UNRESOLVABLE_MARKS = frozenset("$`")
_LIVE_AT_ONCE = "so the write takes effect at once, with no pull request and no review by the human."
#: The folders from which launchd and systemd load this user's jobs.
_JOB_FOLDERS = (LAUNCH_AGENTS, SYSTEMD_USER_UNITS)
#: The commands that move the folder of the commands after them.
CD_COMMANDS = frozenset({"cd", "pushd"})
#: The suffix of the file of a Windows program.
_WINDOWS_PROGRAM_SUFFIX = ".exe"
#: The start of a path in the form of Git Bash, such as `/c` of `/c/Users/me`, which names a drive of
#: Windows.
_GIT_BASH_DRIVE = re.compile(r"/(?P<drive>[a-zA-Z])(?=/|$)")


def resolvable(word: str) -> bool:
    """Whether a word names a path: a word that still holds `$` or a backtick lies in no folder."""
    return not _UNRESOLVABLE_MARKS & set(word)


def resolve(path: Path, context: GuardContext) -> Path:
    """The absolute path, read from the folder where the command runs."""
    return _resolve_in(path, context.cwd)


def _resolve_in(path: Path, folder: Path) -> Path:
    """The absolute path, read from `folder`."""
    try:
        expanded = windows_form(path).expanduser()
    except RuntimeError:
        return UNRESOLVABLE
    return (expanded if expanded.is_absolute() else folder / expanded).resolve()


def program_name(word: str) -> str:
    """The name of the program that a word runs, so `/usr/bin/git` is `git`. On Windows the name drops
    the suffix `.exe`, so `git.exe` is `git`."""
    name = Path(word).name
    if current_platform() == "windows" and name.lower().endswith(_WINDOWS_PROGRAM_SUFFIX):
        return name[: -len(_WINDOWS_PROGRAM_SUFFIX)]
    return name


def windows_form(path: Path) -> Path:
    """On Windows, the path that a path in the form of Git Bash names, such as `C:/Users/me` for
    `/c/Users/me`. Every other path, and every path on macOS and Linux, stays as it is."""
    text = path.as_posix()
    drive = _GIT_BASH_DRIVE.match(text)
    if current_platform() != "windows" or drive is None:
        return path
    return Path(f"{drive['drive'].upper()}:/{text[drive.end() :].lstrip('/')}")


def folder_after(words: list[str], cwd: Path) -> Path:
    """The folder of the commands after a simple command that runs in `cwd`, given its words from its
    program on: the folder that `cd` or `pushd` moves into, or else `cwd`. `cd -` and a folder whose
    word still holds `$` move into no folder."""
    if not words or words[0] not in CD_COMMANDS:
        return cwd
    operand = next((word for word in words[1:] if word == "-" or not word.startswith("-")), "~")
    return _resolve_in(Path(operand), cwd) if operand != "-" and resolvable(operand) else UNRESOLVABLE


def literal_prefix(path: Path) -> Path:
    """The part of a path before its first glob character, so `~/.claude/proj*/x` reads as `~/.claude`."""
    parts = path.parts
    first_glob = next((index for index, part in enumerate(parts) if _GLOB_CHARS & set(part)), len(parts))
    return Path(*parts[:first_glob])


def has_path_prefix(relative: str, prefixes: Sequence[str]) -> bool:
    """Whether a path relative to the top folder starts with a prefix: a whole folder `.agent/`, a
    whole file `CLAUDE.md` or the start of a name `.claude/settings`."""
    return any(relative == prefix.rstrip("/") or relative.startswith(prefix) for prefix in prefixes)


def _has_prefix(resolved: Path, checkout: Path, prefixes: Sequence[str]) -> bool:
    """Whether the path, read below the checkout, starts with a prefix."""
    try:
        relative = resolved.relative_to(checkout.resolve()).as_posix()
    except ValueError:
        return False
    return has_path_prefix(relative, prefixes)


def path_write_verdict(path: Path, context: GuardContext) -> Verdict | None:
    """A protected path is warned on the default branch and on a detached head, where a write is live
    at once, and allowed on a feature branch, which reaches the default branch only through the gate."""
    resolved = resolve(path, context)
    rules = context.rules
    primary = context.primary_checkout
    if any(resolved.is_relative_to(folder.resolve()) for folder in _JOB_FOLDERS):
        return _protected(f"{path} is a scheduled job of this machine")
    if (entry := git_entry_verdict(path, context)) is not None:
        return entry
    if _has_prefix(resolved, primary, rules.primary_checkout_live_paths):
        return _protected(f"{path} is live code of the primary checkout")
    top_folder = context.git.top_folder()
    if primary.resolve() != top_folder.resolve() and _has_prefix(resolved, primary, rules.protected_paths):
        return _protected(f"{path} is a protected file of the primary checkout")
    if not _has_prefix(resolved, top_folder, rules.protected_paths):
        return None
    branch = context.git.branch()
    if branch is not None and branch != context.git.default_branch():
        return None
    return _protected(f"{path} is a protected file, and the checkout is on the default branch or a detached head")


def git_entry_verdict(path: Path, context: GuardContext) -> Verdict | None:
    """A write over, or a deletion of, the `.git` entry of a checkout or of the files below it, as in
    `rm -rf .git/*`, is warned on any branch."""
    entry = resolve(literal_prefix(path), context)
    if entry.name != GIT_ENTRY:
        return None
    return warn(
        PROTECTED_PATH_RULE,
        RuleText(
            fact=f"{path} is the `.git` entry of a checkout, the folder or the file that ties the checkout to its repository.",
            consequence="A write over the entry or its deletion cuts the checkout off its repository, so git and the guard fail there.",
            route=f"Write to another path. `git -C {context.primary_checkout} worktree repair {entry.parent}` "
            "restores the `.git` file of a linked worktree.",
        ),
    )


def _protected(what_the_path_is: str) -> Verdict:
    return warn(
        PROTECTED_PATH_RULE,
        RuleText(
            fact=f"{what_the_path_is}, {_LIVE_AT_ONCE}",
            consequence="A mistake in the file then takes effect before anyone reads the file.",
            route="Edit the file on a feature branch.",
        ),
    )
