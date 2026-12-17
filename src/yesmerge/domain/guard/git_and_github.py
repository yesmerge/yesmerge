"""The git and GitHub rules: commits and pushes, the merge route, tier labels and the reads of comments."""

import re
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path

from yesmerge.domain.guard.paths import resolve
from yesmerge.domain.guard.verdicts import GitFacts, GuardContext, RuleText, Verdict, warn

_COMMIT_CREATING = frozenset({"commit", "merge", "rebase", "cherry-pick", "revert", "am"})
_GIT_OPTIONS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
_GIT_WRITES = _COMMIT_CREATING | {"push"}
_GH_GLOBAL_OPTIONS_WITH_VALUE = frozenset({"-R", "--repo", "--hostname"})
_GH_GLOBAL_OPTION_WITH_ATTACHED_VALUE = re.compile(r"-R.+|--(?:repo|hostname)=.*")
_GH_MERGE_PATH = re.compile(r"/merge/?$")
#: The option of `gh issue view` and `gh pr view` that prints the comments, alone or with a value.
_GH_COMMENTS_OPTION = re.compile(r"-c|--comments(?:=(?!false$).*)?")
#: A REST route that prints comments or reviews: the comments of a repository, an issue or a PR,
#: and the reviews of a PR.
_GH_COMMENT_READ_PATH = re.compile(r"/(?:comments|reviews)/?$")
#: The fields of `--json` that print the comments or the reviews of an issue or a PR.
_GH_JSON_COMMENT_FIELDS = frozenset({"comments", "reviews", "latestReviews"})
_GH_API_METHOD = re.compile(r"(?:-X=?|--method=)(?P<method>.+)")
_GH_API_BODY_OPTIONS = frozenset({"-f", "-F", "--raw-field", "--field", "--input"})
#: A body option of `gh api` with its value in the same word, such as `-fbody=done` or `--field=body=done`.
_GH_API_ATTACHED_BODY = re.compile(r"-[fF].+|--(?:raw-field|field|input)=.*")
#: The subcommands of `gh issue` and `gh pr` whose `--json` prints the fields that it names.
_GH_JSON_READS = frozenset({"view", "list", "status"})
_GH_API_OPTIONS_WITH_VALUE = _GH_API_BODY_OPTIONS | frozenset(
    {"-X", "--method", "-H", "--header", "--jq", "-q", "-t", "--template", "--cache", "-p", "--preview", "--hostname"}
)
_COMMIT_ON_MASTER = RuleText(
    fact="The commit lands on the default branch, outside any pull request.",
    consequence="The next push of the branch carries a change that no check passed and that no review read.",
    route="yesmerge work start <branch>",
)
_PUSH_TO_MASTER = RuleText(
    fact="The push changes the default branch without a pull request.",
    consequence="The default branch then holds a change that no check passed and that no review read.",
    route="Push the feature branch and deliver its pull request.",
)
_COMMENT_READ = RuleText(
    fact="The call prints the comments or the reviews of every author, and on a public repository any stranger can comment.",
    consequence="A stranger's text then reaches the session beside the human's words.",
    route="yesmerge comments <number> for each issue or PR, with --repo <owner/name> for another repository",
)
_FORCE_PUSH_FOREIGN = RuleText(
    fact="The forced push overwrites the named branch on the remote, and the checkout is on another branch.",
    consequence="The remote loses every commit of the named branch that the checkout lacks.",
    route="Push from the checkout of that branch, or push without force.",
)


@dataclass(frozen=True)
class _Git:
    """A git command: its subcommand, the folders that its `-C` options name in order, and the
    arguments after the subcommand."""

    subcommand: str | None
    folders: list[str]
    arguments: list[str]


def _read_git(tokens: list[str]) -> _Git:
    index, folders = 1, list[str]()
    while index < len(tokens) and tokens[index].startswith("-"):
        option = tokens[index]
        if option == "-C" and index + 1 < len(tokens):
            folders.append(tokens[index + 1])
        index += 2 if option in _GIT_OPTIONS_WITH_VALUE else 1
    if index >= len(tokens):
        return _Git(None, folders, [])
    return _Git(tokens[index], folders, tokens[index + 1 :])


def _run_folder(call: _Git, context: GuardContext) -> Path:
    """The folder where git runs: the folder after any `cd`, moved by each `-C` in turn, since git
    reads a relative `-C` from the folder that the `-C` before it named. The branch comes from this
    folder's checkout, since `--work-tree` alone moves no branch."""
    folder = context.cwd.resolve()
    for named in call.folders:
        folder = resolve(Path(named), replace(context, cwd=folder))
    return folder


def git_write_folder(tokens: list[str], context: GuardContext) -> Path | None:
    """The folder where a commit-creating git command or a push runs, or None for any other command."""
    if tokens[0] != "git" or (call := _read_git(tokens)).subcommand not in _GIT_WRITES:
        return None
    return _run_folder(call, context)


def git_write(tokens: list[str], context: GuardContext) -> Verdict | None:
    """A commit on the default branch, and a push to the default branch or forced onto another
    branch, are warned. A push whose target the guard cannot tell is allowed. The guard judges each
    one by the checkout where it runs. A commit in a repository of no registered project is allowed. A push
    from such a repository may still reach the project's remote, so the guard judges it with no
    branch and the project's default branch."""
    if tokens[0] != "git":
        return None
    call = _read_git(tokens)
    if call.subcommand not in _GIT_WRITES:
        return None
    checkout = context.git.checkout_at(_run_folder(call, context))
    if call.subcommand == "push":
        return _push_verdict(call.arguments, checkout, (checkout or context.git).default_branch())
    if checkout is not None and checkout.branch() == checkout.default_branch():
        return warn("commit-on-master", _COMMIT_ON_MASTER)
    return None


def _push_targets(arguments: list[str], checkout: GitFacts | None) -> list[str | None]:
    """The branches that a push updates, None for one the guard cannot tell. A push from a
    repository of no registered project has no branch for a bare push or for `HEAD`."""
    branch = checkout.branch() if checkout else None
    refspecs = [argument for argument in arguments if not argument.startswith("-")][1:]
    if not refspecs:
        return [(checkout.push_target() or branch) if checkout else None]
    targets: list[str | None] = []
    for refspec in refspecs:
        destination = refspec.lstrip("+").split(":")[-1].removeprefix("refs/heads/")
        targets.append(branch if destination == "HEAD" else destination)
    return targets


def _push_verdict(arguments: list[str], checkout: GitFacts | None, default_branch: str) -> Verdict | None:
    targets = _push_targets(arguments, checkout)
    if default_branch in targets:
        return warn("push-to-master", _PUSH_TO_MASTER)
    forced = any(argument == "-f" or argument.startswith(("--force", "+")) for argument in arguments)
    if forced and any(target not in (None, checkout.branch() if checkout else None) for target in targets):
        return warn("force-push-foreign", _FORCE_PUSH_FOREIGN)
    return None


def github(tokens: list[str], context: GuardContext) -> Verdict | None:
    """`gh pr merge` and a `gh api` write of a merge path are warned, and so are a by-hand change of a
    tier label and a read of the comments or the reviews of an issue or a PR."""
    if tokens[0] != "gh":
        return None
    group, *after_group = _without_gh_global_options(tokens[1:]) or [""]
    command = [group, *_without_gh_global_options(after_group)]
    head = command[:2]
    routes = context.rules.routes
    if head == ["pr", "merge"] or (head[:1] == ["api"] and _gh_api_merges(command[1:])):
        return warn(
            "merge-route",
            RuleText(
                fact="The call merges the pull request without the gate's checks and without the delivery steps.",
                consequence="The default branch then holds a change that no check passed and that no delivery deployed.",
                route=routes.merge,
            ),
        )
    if _gh_reads_comments(command):
        return warn("comment-read", _COMMENT_READ)
    if head in (["pr", "edit"], ["issue", "edit"], ["label", "delete"]) and any("tier:" in token for token in tokens):
        return warn(
            "tier-label-edit",
            RuleText(
                fact="The call sets or removes a tier label by hand.",
                consequence="The tier then changes without a line in the tier history.",
                route=f"`{routes.demote}` or `{routes.promote}` for a PR. An issue carries no tier.",
            ),
        )
    return None


def _without_gh_global_options(arguments: list[str]) -> list[str]:
    """The arguments after each leading `-R`, `--repo` or `--hostname` with its value, in the
    spelling `--repo x`, `--repo=x` or `-Rx`."""
    rest = list(arguments)
    while rest:
        if _GH_GLOBAL_OPTION_WITH_ATTACHED_VALUE.fullmatch(rest[0]):
            rest = rest[1:]
        elif rest[0] in _GH_GLOBAL_OPTIONS_WITH_VALUE:
            rest = rest[2:]
        else:
            break
    return rest


def _gh_reads_comments(command: list[str]) -> bool:
    """Whether a `gh` command prints the comments or the reviews of an issue or a PR: `view` with
    `--comments`, `--json` with a field of `_GH_JSON_COMMENT_FIELDS`, or a `gh api` read of a route
    that prints comments or reviews."""
    if command[:1] == ["api"]:
        method, path = _gh_api_request(command[1:])
        return method == "GET" and _GH_COMMENT_READ_PATH.search(path) is not None
    if command[:1] not in (["issue"], ["pr"]) or not _GH_JSON_READS.intersection(command[1:2]):
        return False
    fields = [value for flag, value in pairwise(command) if flag == "--json"]
    fields += [word.removeprefix("--json=") for word in command if word.startswith("--json=")]
    named = {field for value in fields for field in value.split(",")}
    viewed_with_comments = command[1:2] == ["view"] and any(_GH_COMMENTS_OPTION.fullmatch(word) for word in command)
    return viewed_with_comments or not named.isdisjoint(_GH_JSON_COMMENT_FIELDS)


def _gh_api_merges(arguments: list[str]) -> bool:
    """Whether a `gh api` call writes a path that ends in `/merge`."""
    method, path = _gh_api_request(arguments)
    return method != "GET" and _GH_MERGE_PATH.search(path) is not None


def _gh_api_request(arguments: list[str]) -> tuple[str, str]:
    """The method and the path without its query of a `gh api` call. `gh api` sends POST, not GET,
    once a field or a body file is given without a method."""
    method, path, has_body = None, "", False
    words = iter(arguments)
    for word in words:
        if (attached := _GH_API_METHOD.fullmatch(word)) is not None:
            method = attached["method"].upper()
        elif word in _GH_API_OPTIONS_WITH_VALUE:
            value = next(words, "")
            method = value.upper() if word in {"-X", "--method"} else method
            has_body = has_body or word in _GH_API_BODY_OPTIONS
        elif _GH_API_ATTACHED_BODY.fullmatch(word):
            has_body = True
        elif not word.startswith("-"):
            path = path or word.split("?", 1)[0]
    return method or ("POST" if has_body else "GET"), path
