"""The git and GitHub rules: commits and pushes, the merge route, tier labels, the reads of comments and
the texts that a `gh` call posts to a public repository."""

import re
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path

from yesmerge.config.private_text import found_labels, found_secrets, found_terms, machine_terms, with_name_aliases
from yesmerge.domain.guard.paths import resolve
from yesmerge.domain.guard.shell import SimpleCommand, heredoc_bodies
from yesmerge.domain.guard.verdicts import GitFacts, GuardContext, RuleText, Verdict, refuse, warn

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
PUBLIC_TEXT_RULE = "public-text"
#: The `gh` commands that post a text, beside `gh api`.
_GH_TEXT_POSTS = frozenset(
    {("issue", "create"), ("issue", "comment"), ("issue", "edit"), ("pr", "create"), ("pr", "comment")}
    | {("pr", "edit"), ("pr", "review"), ("release", "create"), ("release", "edit")}
    | {("issue", "close"), ("issue", "reopen"), ("pr", "close"), ("pr", "reopen")}
)
#: The options of a command of `_GH_TEXT_POSTS` that hold a text. `-c` of `gh pr review` takes no
#: value, so the rule reads the next word as a text too.
_GH_TEXT_OPTIONS = frozenset({"-t", "--title", "-b", "--body", "-n", "--notes", "-c", "--comment"})
#: The options of a command of `_GH_TEXT_POSTS` that name the file of a text.
_GH_TEXT_FILE_OPTIONS = frozenset({"-F", "--body-file", "--notes-file"})
#: The options of `gh api` that hold a field of plain text, as `<key>=<value>`.
_GH_API_RAW_FIELD_OPTIONS = frozenset({"-f", "--raw-field"})
#: The options of `gh api` that hold a typed field, as `<key>=<value>`, whose value `@<file>` names the
#: file of the value.
_GH_API_TYPED_FIELD_OPTIONS = frozenset({"-F", "--field"})
_GH_REPO_OPTIONS = frozenset({"-R", "--repo"})
#: The programs that copy the text of the files that they name, as `cat <draft> > <body>` does.
_TEXT_COPIERS = frozenset({"cat", "cp", "mv", "sed", "awk", "head", "tail"})
#: The programs that print their own words, as `printf '[Claude] '` does.
_TEXT_PRINTERS = frozenset({"echo", "printf"})
#: The repository of a REST path or of a URL of github.com.
_GH_REPOSITORY = re.compile(r"(?:^/?repos/|^https://github\.com/)(?P<repository>[^/?]+/[^/?]+)")
#: The repository that `gh` reads from the checkout of the folder where it runs.
_CHECKOUT_REPOSITORY = "{owner}/{repo}"
#: The consequence of a post that the rule `public-text` stops, after a first clause that says what
#: every reader of GitHub can do.
_EDIT_HISTORY = "{exposure}, and GitHub keeps it in the edit history of a body or a comment after a later edit."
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
    command = _gh_command(tokens[1:])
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


def _gh_command(arguments: list[str]) -> list[str]:
    """The words of a `gh` call after `gh`, without the global options before and after the group, such
    as `["pr", "merge", "1"]` for `gh -R o/r pr merge 1`."""
    group, *after_group = _without_gh_global_options(arguments) or [""]
    return [group, *_without_gh_global_options(after_group)]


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


@dataclass(frozen=True)
class _TextPost:
    """A `gh` call that posts texts: the repository it posts to, the texts, whether it posts a file, and
    its context."""

    repository: str
    texts: list[str]
    posts_a_file: bool
    context: GuardContext


def public_text(command: str, commands: list[SimpleCommand]) -> Verdict | None:
    """The verdict of the first `gh` call of `command` that posts private text to a public repository,
    the calls with a refusal first. The rule refuses a call whose text holds a secret of
    `found_secrets`, such as a token, because no report needs the value of a secret. The rule warns
    on a call whose text holds a private name or the home folder, the terms of `machine_terms`. The
    texts of a call are the values of its text options, the files that it names and the sources of
    `_source_texts`, which may feed a text. A source that feeds no post, such as the script of
    `python3 - <<'EOF'`, therefore also stops the post of the same call. The rule reads the visibility
    of a repository only for a call whose text holds a term or a secret, and stops at the first public
    repository, so that the reads stay inside the time of the hook."""
    stops = [
        (verdict, post)
        for index, simple in enumerate(commands)
        if (post := _text_post(simple)) is not None
        and (verdict := _public_text_stop(post, _source_texts(command, commands[: index + 1], post))) is not None
    ]
    for verdict, post in sorted(stops, key=lambda stop: stop[0].rank(), reverse=True):
        if not post.context.repository_is_private(post.repository, post.context.cwd):
            return verdict
    return None


def _source_texts(command: str, commands: list[SimpleCommand], post: _TextPost) -> list[str]:
    """The texts that may feed `post`: each heredoc of `command`, as `--body "$(cat <<'EOF'` feeds a
    text. For a post of a file, also each text of `_call_sources` of `commands`, the commands of
    the call up to the post and the post itself, whose `<` can feed its stdin."""
    heredocs = heredoc_bodies(command)
    return [*heredocs, *_call_sources(commands)] if post.posts_a_file else heredocs


def _call_sources(commands: list[SimpleCommand]) -> list[str]:
    """The texts from which a command of the call can write a posted file before the post, or feed the
    post's stdin: the words of a program of `_TEXT_PRINTERS`, the text of each file that a program of
    `_TEXT_COPIERS` names, and the text of each file of a `<`. An example is `cat <draft> > <body>`. The
    words and the files of any other program stay out, such as the files of `git add`."""
    texts: list[str] = []
    for simple in commands:
        program, *arguments = simple.words or [""]
        texts += arguments if program in _TEXT_PRINTERS else []
        files = [
            *(arguments if program in _TEXT_COPIERS else []),
            *(target for redirect, target in simple.redirects if redirect == "<"),
        ]
        texts += [_file_text(Path(file), simple.context) for file in files]
    return texts


def _public_text_stop(post: _TextPost, sources: list[str]) -> Verdict | None:
    """The verdict on `post` when its repository is public: a refusal when its texts or `sources` hold
    a secret, else a warning when they hold a term, else None."""
    texts = [*sources, *post.texts]
    if kinds := found_secrets(texts):
        return refuse(PUBLIC_TEXT_RULE, _secret_text(kinds))
    terms = machine_terms()
    if not (labels := found_labels(texts, terms)):
        return None
    found = dict.fromkeys(term for text in texts for term in found_terms(text, terms))
    aliases = [f"{term.alias} in place of {term.label}" for term in with_name_aliases([*found])]
    return warn(
        PUBLIC_TEXT_RULE,
        RuleText(
            fact=f"The call posts to a public repository a text that holds {', '.join(labels)}.",
            consequence=_EDIT_HISTORY.format(exposure="Every reader of GitHub then reads the term"),
            route=f"Write {', '.join(aliases)}, then post the text.",
        ),
    )


def _secret_text(kinds: tuple[str, ...]) -> RuleText:
    """The text of the refusal of a post that holds the secrets of `kinds`."""
    return RuleText(
        fact=f"The call posts to a public repository a text that holds {', '.join(kinds)}.",
        consequence=_EDIT_HISTORY.format(exposure="Every reader of GitHub then can use the secret"),
        route="Remove the secret from the text, then post the text. When the secret stands in a heredoc "
        "or a file that feeds no post, run that command in a Bash call of its own.",
    )


def _text_post(command: SimpleCommand) -> _TextPost | None:
    """The post of a `gh` command of `_GH_TEXT_POSTS` or of a `gh api` write, or None for any other
    command."""
    if command.words[:1] != ["gh"]:
        return None
    group, *arguments = _gh_command(command.words[1:])
    if group == "api" and (request := _gh_api_request(arguments))[0] != "GET":
        (texts, files), target = _gh_api_texts(arguments), request[1]
    elif (group, *arguments[:1]) in _GH_TEXT_POSTS:
        texts, files = _option_values(arguments, _GH_TEXT_OPTIONS), _option_values(arguments, _GH_TEXT_FILE_OPTIONS)
        target = _post_target(arguments)
    else:
        return None
    texts += [_file_text(Path(file), command.context) for file in files]
    return _TextPost(_repository(command.words, target), texts, bool(files), command.context)


def _post_target(arguments: list[str]) -> str:
    """The first URL of github.com after the subcommand that is no value of a text option or a file
    option. `gh` takes the URL also after the options. `-c` and `--comment` of `gh pr review` take no
    value."""
    with_value = _GH_TEXT_OPTIONS | _GH_TEXT_FILE_OPTIONS
    if arguments[:1] == ["review"]:
        with_value -= {"-c", "--comment"}
    words = iter(arguments[1:])
    for word in words:
        if word in with_value:
            next(words, None)
        elif _GH_REPOSITORY.match(word):
            return word
    return ""


def _gh_api_texts(arguments: list[str]) -> tuple[list[str], list[str]]:
    """The values of the fields of a `gh api` call, and the files that it names by `@<file>` of a typed
    field or by `--input`."""
    raw = [field.partition("=")[2] for field in _option_values(arguments, _GH_API_RAW_FIELD_OPTIONS)]
    typed = [field.partition("=")[2] for field in _option_values(arguments, _GH_API_TYPED_FIELD_OPTIONS)]
    texts = [*raw, *(value for value in typed if not value.startswith("@"))]
    files = [value[1:] for value in typed if value.startswith("@")]
    return texts, [*files, *_option_values(arguments, frozenset({"--input"}))]


def _option_values(arguments: list[str], options: frozenset[str]) -> list[str]:
    """The value of each option of `options`, in the spelling `--body x`, `--body=x`, `-b x` or `-b=x`."""
    values: list[str] = []
    for word, following in pairwise([*arguments, ""]):
        name, equals, attached = word.partition("=")
        if word in options:
            values.append(following)
        elif equals and name in options:
            values.append(attached)
    return values


def _file_text(file: Path, context: GuardContext) -> str:
    """The text of a file that a call names, or no text when the file does not exist yet, such as a file
    that an earlier command of the call writes. `_source_texts` reads the sources of such a file. A file
    that the guard cannot read, such as `/etc/sudoers`, gives no text either, because the call runs as
    the same user and cannot read it. The name `-` of stdin names no file."""
    path = resolve(file, context)
    try:
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    except PermissionError:
        return ""


def _repository(words: list[str], target: str) -> str:
    """The repository of a `gh` call: its `-R` or `--repo`, else the repository of its target, the REST
    path or the URL of an issue or a PR, else the repository of the checkout where it runs."""
    named = _option_values(words, _GH_REPO_OPTIONS)
    if named:
        return named[0]
    match = _GH_REPOSITORY.search(target)
    return _CHECKOUT_REPOSITORY if match is None else match["repository"]
