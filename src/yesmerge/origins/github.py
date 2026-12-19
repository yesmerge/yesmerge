"""The GitHub origin: a repository's pull requests, branches, issues, labels, PR comments, PR
reviews and the comparison of two commits, read through `gh`, and the writes the tool makes there:
the merge of an expected head, a new, edited or deleted label, the labels and the comments of a PR
or an issue, a new issue, its body and its close. Each write runs under the GitHub App of the
repository's owner when this machine registered one, as `yesmerge.config.github_apps` says, and else
under gh's own sign-in. Each write waits for its turn, as `yesmerge.store.github_write_pace` says.
Each read runs under gh's own sign-in, as `human_environment` says.

Each read makes one `gh` call, which fetches every page, and hands the output to a pure `parse_`
function or to the validation of a model, whose fields name GitHub's keys. A read that GitHub
answers with a server failure or a refused sign-in runs up to `READ_TRIES` times.
`issues_with_label` lists a label up to `LABEL_LIST_TRIES` times while the list is empty or misses
a page.
`mergeability` asks up to `MERGEABILITY_TRIES` times, and `compare` reads the one page that lists
the files. A trusted author is one whom `trusted_author` trusts. A list of comments,
reviews, issues or PRs leaves out each item of another author, except `sub_issues` and `open_items`.
These two, and the read of one issue or PR, give `STRANGER_TEXT` as another author's title, and as
the body where the read gives one.
`pull_requests_closed_since` keeps the titles of every author for the history tab, which shows them
to the human. The GitHub cache stores those titles too, where `yesmerge sql` can read them.
Each issue, PR, comment, review and review thread that a read returns carries the login and the role
of its author. A read logs each item that it leaves out to the log of `store.dropped_github_items`.
Each write of a text, such as an issue body or a comment, to a public repository masks the private
text of `config.private_text` in it, and logs the write to the log of `store.masked_github_texts`.
Such a write whose text holds a secret, such as a token, raises `SecretRefusedError` and posts
nothing."""

import json
import os
import re
import time
from collections.abc import Callable, Generator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, TypeAdapter

from yesmerge.config.github_apps import registered_apps, without_app
from yesmerge.config.private_text import found_labels, found_secrets, machine_terms, public_text
from yesmerge.models import YesMergeError
from yesmerge.models.github import (
    BACKLOG_LABEL,
    GHOST_LOGIN,
    NO_SUB_ISSUES,
    REVIEW_MARK,
    BacklogIssue,
    Branch,
    BranchPullRequest,
    ChangedFile,
    CheckRun,
    ClosedPullRequestTitle,
    Closing,
    Comment,
    Comparison,
    DiffComment,
    DroppedItem,
    FiledIssue,
    Issue,
    IssueCloseReason,
    IssueReference,
    IssueState,
    Label,
    LabelList,
    LineComment,
    ListedIssue,
    NamedItemState,
    NewIssue,
    OpenItem,
    OpenPullRequest,
    OpenPullRequests,
    PostedComment,
    PostedText,
    PullRequest,
    PullRequestComments,
    PullRequestReview,
    ReviewThread,
    SubIssueCount,
)
from yesmerge.origins.command import run, unreadable
from yesmerge.origins.github_app_token import owner_environment
from yesmerge.store.dropped_github_items import GithubRead, log_dropped_items
from yesmerge.store.github_write_pace import paced_write
from yesmerge.store.masked_github_texts import GithubWrite, log_masked_text

#: The roles of an author, by GitHub's field `author_association`, whose comments, reviews, issues
#: and PRs the tool reads: the repository's owner, the members of its organization and its
#: collaborators. An agent acts on the text that it reads, and on a public repository any stranger
#: can open an issue or a PR and comment.
TRUSTED_AUTHOR_ROLES = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
#: The title and the body of an issue or a PR whose author `trusted_author` does not trust.
STRANGER_TEXT = "(left out: the author is not the repository's owner, a member or a collaborator)"
#: The state of a review that its reviewer has not submitted yet. Only the reviewer sees such a
#: review, and it has no time of submission.
_PENDING_REVIEW = "PENDING"
#: GitHub answers `UNKNOWN` to the first question after a push and computes the answer then. One
#: retry after two seconds has always been enough. The third try is the margin.
MERGEABILITY_TRIES = 3
MERGEABILITY_WAIT_SECONDS = 2.0
#: GitHub answers a read with a server failure or a refused sign-in for a few seconds at times, and
#: answers the same read seconds later. A read changes nothing, so asking again is safe.
READ_TRIES = 3
READ_WAIT_SECONDS = 2.0
#: GitHub sometimes answers a page of the list of a label's issues with `200 OK` and an empty array
#: although issues fill the page, 1 call in about 30 on 2026-10-22. An empty first page
#: of two hid two issues from the supervisor on 2026-10-22. Each call fails
#: independently of the call before, so three empty answers in a row mean that no issue carries the
#: label.
LABEL_LIST_TRIES = 3
#: The status of a server failure, as gh prints it.
SERVER_FAILURE_STATUS = re.compile(r"\bHTTP (?:500|502|503|504)\b")
#: A server failure as gh prints it: the status, or `unexpected end of JSON input` when GitHub
#: answered a failure with a JSON body that ends early, which gh fails to parse before it prints the
#: status, as for the read of one issue on 2026-11-03.
_SERVER_FAILURE = re.compile(rf"{SERVER_FAILURE_STATUS.pattern}|unexpected end of JSON input")
#: A refused sign-in as gh prints it. GitHub sometimes refuses a valid sign-in for a few seconds. On
#: 2026-11-24 at 23:20 UTC, one read of the runner's pass got `Bad credentials (HTTP 401)`.
#: The next read of the same pass passed a second later, with no new sign-in. A read asks
#: again after the refusal, so that only a sign-in that GitHub refuses on every try fails the read.
_REFUSED_SIGN_IN = re.compile(r"\bHTTP 401\b")
#: The most files GitHub lists in the comparison of two commits.
COMPARE_FILE_LIMIT = 300
#: The most characters GitHub takes in the body of one comment.
COMMENT_LENGTH_LIMIT = 65_536
#: The most files GitHub lists of one PR.
PULL_REQUEST_FILE_LIMIT = 3000
#: How `gh` reports a PR diff that GitHub refuses to build, such as one of more than 20,000 lines.
_DIFF_TOO_LARGE = re.compile(r"\bHTTP 406\b")
#: How `gh` reports a review comment whose fields GitHub refuses, such as a line outside the diff.
_LINE_REFUSED = re.compile(r"\bHTTP 422\b")
#: How `gh` reports a number that GitHub holds no issue or PR under: 404 for a number never used,
#: 410 for a deleted issue.
_ISSUE_GONE = re.compile(r"\bHTTP (404|410)\b")
#: How `gh` reports a number that GitHub shows no PR under, in its answer to a GraphQL query.
_PULL_REQUEST_GONE = re.compile(r"Could not resolve to a PullRequest with the number of \d+")
#: The PRs `branches` reads for one branch. Two PRs on one branch already make the board refuse it.
BRANCH_PULL_REQUESTS = 10
#: The most PRs `pull_requests_closed_since` reads, the most that GitHub's search returns. A day
#: with more is refused, because the PRs past the limit would go unread.
CLOSED_SEARCH_LIMIT = 1000
_PAGE_SIZE = 100
#: The PRs whose reviews `texts_changed_since` reads at one time.
_REVIEW_READERS = 8
#: A search, because `gh pr list` gives no role of a PR's author. `gh api --paginate` follows the one
#: `pageInfo` of a query that takes `$endCursor`.
_CLOSED_PULL_REQUESTS_QUERY = f"""
query($search: String!, $endCursor: String) {{
  search(query: $search, type: ISSUE, first: {_PAGE_SIZE}, after: $endCursor) {{
    pageInfo {{ hasNextPage endCursor }}
    nodes {{ ... on PullRequest {{ number title headRefName mergedAt closedAt author {{ __typename login }} authorAssociation }} }}
  }}
}}
"""
#: A GraphQL query, because `gh pr view` gives no role of the PR's author.
_PULL_REQUEST_QUERY = f"""
query($owner: String!, $name: String!, $number: Int!) {{
  repository(owner: $owner, name: $name) {{
    pullRequest(number: $number) {{
      number title body state isDraft headRefName headRefOid baseRefName mergeable mergedAt
      mergeCommit {{ oid }} author {{ __typename login }} authorAssociation
      labels(first: {_PAGE_SIZE}) {{ totalCount nodes {{ name }} }}
    }}
  }}
}}
"""
#: `gh api --paginate` follows the one `pageInfo` of a query that takes `$endCursor`.
_OPEN_PULL_REQUESTS_QUERY = f"""
query($owner: String!, $name: String!, $endCursor: String) {{
  repository(owner: $owner, name: $name) {{
    defaultBranchRef {{ name }}
    pullRequests(states: OPEN, first: {_PAGE_SIZE}, after: $endCursor) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{
        number title createdAt updatedAt headRefName headRefOid isDraft author {{ __typename login }} authorAssociation
        labels(first: {_PAGE_SIZE}) {{ totalCount nodes {{ name }} }}
      }}
    }}
  }}
}}
"""
_REVIEW_THREADS_QUERY = f"""
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequest(number: $number) {{
      reviewThreads(first: {_PAGE_SIZE}, after: $endCursor) {{
        pageInfo {{ hasNextPage endCursor }}
        nodes {{
          id isResolved
          comments(first: 1) {{ nodes {{ body databaseId author {{ __typename login }} authorAssociation }} }}
          authors: comments(first: {_PAGE_SIZE}) {{ nodes {{ author {{ __typename login }} authorAssociation }} }}
        }}
      }}
    }}
  }}
}}
"""
#: The newest close of an issue, and the PR whose merge made it, such as by a line `Closes #12` of the
#: PR's body. The REST API names no PR in a close.
_CLOSER_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      timelineItems(itemTypes: [CLOSED_EVENT], last: 1) {
        nodes { ... on ClosedEvent { closer { __typename ... on PullRequest { number repository { nameWithOwner } } } } }
      }
    }
  }
}
"""
_RESOLVE_REVIEW_THREAD_MUTATION = """
mutation($thread: ID!) {
  resolveReviewThread(input: {threadId: $thread}) { thread { isResolved } }
}
"""

#: One object of a GitHub JSON answer. The model each parse function builds validates every
#: field it takes.
type _Object = dict[str, Any]
#: One field of a REST write. A text value passes as `-f`, and a number passes as `-F`, which
#: GitHub reads as a number.
type _Field = tuple[str, str | int]
#: Makes `gh api` print only the URL of the comment it added.
_URL_ONLY = ("--jq", ".html_url")
#: Makes `gh api` print the id and the text of the comment it posted.
_POSTED_COMMENT = ("--jq", "{id: .id, body: .body}")
#: Makes `gh api` print the number of the issue it opened, and the login and the role of its author.
_FILED_ISSUE = ("--jq", "{number: .number, author: .user.login, author_role: .author_association}")
#: The end of a bot's login in GitHub's REST answers, which GraphQL leaves out.
_BOT_SUFFIX = "[bot]"
#: Validates a field that no model holds.
_TEXT = TypeAdapter(str)
_NUMBER = TypeAdapter(int)
_FLAG = TypeAdapter(bool)


@dataclass(frozen=True)
class TrustedRead[Answer]:
    """The answer of a read, which holds the items of a trusted author, and the items that the read
    left out because their author has another role."""

    kept: Answer
    dropped: list[DroppedItem]


class DiffTooLargeError(YesMergeError):
    """GitHub refuses to build the diff of a PR this large."""


class LineRefusedError(YesMergeError):
    """GitHub refuses a review comment on a line, such as a line outside the PR's diff."""


class IssueGoneError(YesMergeError):
    """GitHub holds no issue or PR under the number, because none was made or the issue was deleted."""


class PullRequestGoneError(YesMergeError):
    """GitHub shows no PR under the number. GitHub can hide a PR for some hours and show the PR again."""


class SecretRefusedError(YesMergeError):
    """A write to a public repository whose text holds a secret, such as a token. The message names the
    kind of each secret, never its value."""


def repository_is_private(repo: str, timeout: float) -> bool:
    """Whether `repo` is private, so that only its collaborators read it."""
    return _read(["gh", "api", f"repos/{repo}", "--jq", ".private"], _FLAG.validate_json, timeout)


def repository_name(repo: str, timeout: float) -> str:
    """The `owner/name` of `repo` as GitHub spells it now. Raises when `gh` cannot read the
    repository."""
    return _read(["gh", "repo", "view", repo, "--json", "nameWithOwner", "--jq", ".nameWithOwner"], str, timeout)


#: The check of the one account that every gh call of YesMerge uses, the active account of
#: github.com. Without the two flags, gh also fails on an expired token of an inactive account or of
#: another host.
_SIGN_IN_CHECK = ["gh", "auth", "status", "--hostname", "github.com", "--active"]


def sign_in_failure(timeout: float) -> str | None:
    """Why `gh auth status` finds no working sign-in of the active account of github.com, such as a
    missing or an expired one, or None while that account is signed in. The check runs in the
    environment of the reads, `human_environment`. The call runs once, because a retry cannot repair a
    sign-in."""
    try:
        run(_SIGN_IN_CHECK, timeout, environment=human_environment())
    except YesMergeError as error:
        return str(error)
    return None


#: A version of gh: its major, minor and patch numbers.
type GhVersion = tuple[int, int, int]
#: The oldest gh that runs every gh call of YesMerge. gh 2.94.0 added `gh issue edit --parent`, which
#: `make_sub_issue` runs. Older calls need gh 2.57.0 for `gh auth status --active`, and gh 2.48.0 for
#: `gh api --slurp`. Ubuntu 24.04 installs gh 2.45 from its own package archive.
OLDEST_GH_VERSION: GhVersion = (2, 94, 0)
#: The page that says how to install the newest gh on each platform.
GH_INSTALL_PAGE = "https://github.com/cli/cli#installation"
_VERSION_CALL = ["gh", "--version"]
#: The first line of `gh --version`, such as `gh version 2.96.0 (2026-07-02)`.
_VERSION_LINE = re.compile(r"^gh version (\d+)\.(\d+)\.(\d+)\b")


def version(timeout: float) -> GhVersion:
    """The version of the gh that the PATH finds. Raises when gh cannot run or prints no version."""
    return parse_version(run(_VERSION_CALL, timeout))


def parse_version(output: str) -> GhVersion:
    """The version that the output of `gh --version` names. Raises on an output without a version,
    such as the `gh version DEV` of a build from source without a tag."""
    match = _VERSION_LINE.match(output)
    if match is None:
        first_line = output.splitlines()[0] if output else ""
        raise YesMergeError(f"`gh --version` printed no version: {first_line!r}")
    major, minor, patch = (int(number) for number in match.groups())
    return major, minor, patch


def shown_version(gh_version: GhVersion) -> str:
    """The version as gh prints it, such as `2.94.0`."""
    return ".".join(str(number) for number in gh_version)


def open_pull_requests(repo: str, timeout: float) -> OpenPullRequests:
    """Every open PR, drafts included, and the name of the default branch, from one query."""
    trusted = _read(_graphql(repo, _OPEN_PULL_REQUESTS_QUERY), parse_open_pull_requests, timeout)
    return _kept(trusted, GithubRead(repo=repo, number=None, read="open_pull_requests"))


def pull_request(repo: str, number: int, timeout: float) -> PullRequest:
    """One PR in any state, merged ones included, as `parse_pull_request` reads it. A number that
    GitHub shows no PR under raises `PullRequestGoneError`."""
    with _reclassified(_PULL_REQUEST_GONE, PullRequestGoneError):
        return _read(_graphql(repo, _PULL_REQUEST_QUERY, ["-F", f"number={number}"]), parse_pull_request, timeout)


def pull_requests_closed_since(repo: str, day: date, timeout: float) -> list[ClosedPullRequestTitle]:
    """Every PR that merged or closed without a merge on `day` or later, with its title, from one
    GraphQL search. GitHub's search reads the day in UTC."""
    search = f"repo:{repo} is:pr is:closed closed:>={day.isoformat()}"
    command = ["gh", "api", "graphql", "--paginate", "--slurp"]
    command += ["-f", f"query={_CLOSED_PULL_REQUESTS_QUERY}", "-f", f"search={search}"]
    closed = _read(command, parse_closed_pull_requests, timeout)
    if len(closed) >= CLOSED_SEARCH_LIMIT:
        raise YesMergeError(
            f"{repo} has {CLOSED_SEARCH_LIMIT} or more PRs closed since {day}, and YesMerge reads no more"
        )
    return closed


def parse_closed_pull_requests(output: str) -> list[ClosedPullRequestTitle]:
    """Every PR of every page of the answer to `_CLOSED_PULL_REQUESTS_QUERY`."""
    return [
        ClosedPullRequestTitle.model_validate(node | {"author": _graphql_login(node)})
        for page in json.loads(output)
        for node in page["data"]["search"]["nodes"]
    ]


def mergeability(repo: str, number: int, timeout: float) -> PullRequest:
    """The PR as `pull_request` reads it, after GitHub has computed whether it merges."""
    return settle_mergeability(lambda: pull_request(repo, number, timeout), time.sleep)


def settle_mergeability(read: Callable[[], PullRequest], sleep: Callable[[float], None]) -> PullRequest:
    """Read the PR up to `MERGEABILITY_TRIES` times while its `mergeable` is `UNKNOWN`. A PR that
    is not open returns at once, because GitHub never computes the answer for one. A PR still
    `UNKNOWN` after the last try returns as it is, and the caller refuses to guess."""
    answer = read()
    for _ in range(MERGEABILITY_TRIES - 1):
        if answer.mergeable != "UNKNOWN" or answer.state != "OPEN":
            break
        sleep(MERGEABILITY_WAIT_SECONDS)
        answer = read()
    return answer


def files(repo: str, number: int, timeout: float) -> list[ChangedFile]:
    """The files the PR changes. GitHub lists at most `PULL_REQUEST_FILE_LIMIT` files, so a list of
    that length may be cut."""
    return _read(_rest_list(f"repos/{repo}/pulls/{number}/files"), partial(parse_pages, ChangedFile), timeout)


def whole_file_list(files: list[ChangedFile], number: int) -> list[ChangedFile]:
    """`files` of PR `number`. A list that GitHub may have cut raises, so no changed file goes unseen."""
    if len(files) >= PULL_REQUEST_FILE_LIMIT:
        raise YesMergeError(
            f"GitHub lists only the first {PULL_REQUEST_FILE_LIMIT} files of #{number}, "
            "so a protected path or a migration file may be missing"
        )
    return files


def diff(repo: str, number: int, timeout: float) -> str:
    """The PR's diff. A diff that GitHub refuses to build raises `DiffTooLargeError`."""
    with _reclassified(_DIFF_TOO_LARGE, DiffTooLargeError):
        return _read(["gh", "pr", "diff", str(number), "--repo", repo], str, timeout)


def compare(repo: str, base: str, head: str, timeout: float) -> Comparison:  # noqa: PLR0913
    """The merge base of `base` and `head`, and the files changed between it and `head`. GitHub
    lists at most `COMPARE_FILE_LIMIT` files, so a list of that length may be cut."""
    return _read(["gh", "api", f"repos/{repo}/compare/{base}...{head}"], parse_comparison, timeout)


def compared_files(repo: str, base: str, head: str, timeout: float) -> list[ChangedFile]:  # noqa: PLR0913
    """The files changed between the merge base of `base` and `head`, and `head`, such as the files of
    a PR at an earlier head. GitHub may cut a list of `COMPARE_FILE_LIMIT` files, so the function
    raises on a list of that length."""
    files = _read(["gh", "api", f"repos/{repo}/compare/{base}...{head}"], parse_compared_files, timeout)
    if len(files) >= COMPARE_FILE_LIMIT:
        raise YesMergeError(f"GitHub lists only the first {COMPARE_FILE_LIMIT} files of {base}...{head}")
    return files


def check_runs(repo: str, commit: str, timeout: float) -> list[CheckRun]:
    """The newest run of each check of each check suite at `commit`, such as each job of a GitHub
    Actions workflow. One name can occur twice, such as for a push and a pull request."""
    return _read(_rest_list(f"repos/{repo}/commits/{commit}/check-runs"), parse_check_runs, timeout)


def parse_check_runs(output: str) -> list[CheckRun]:
    """Every check run of every page. Each page of GitHub's answer is an object that holds its runs
    under `check_runs`."""
    return [CheckRun.model_validate(run) for page in json.loads(output) for run in page["check_runs"]]


def review_threads(repo: str, number: int, timeout: float) -> list[ReviewThread]:
    """The review threads of PR `number` whose first comment is by a trusted author, or was deleted."""
    command = _graphql(repo, _REVIEW_THREADS_QUERY, ["-F", f"number={number}"])
    return _kept(
        _read(command, parse_review_threads, timeout), GithubRead(repo=repo, number=number, read="review_threads")
    )


def resolve_review_thread(repo: str, thread_id: str, timeout: float) -> None:
    """Mark the review thread `thread_id` of the repository `repo` resolved. The thread's id alone
    names no repository, so the write learns the owner of its App from `repo`. A thread that GitHub
    still shows unresolved raises."""
    command = ["gh", "api", "graphql", "-f", f"query={_RESOLVE_REVIEW_THREAD_MUTATION}", "-f", f"thread={thread_id}"]
    _write(repo, command, parse_resolved_thread, timeout)


def branches(repo: str, names: Sequence[str], timeout: float) -> dict[str, Branch]:
    """Each branch of `names`: whether it exists on GitHub, and its first `BRANCH_PULL_REQUESTS`
    PRs of every state. One GraphQL call answers for every branch."""
    unique = list(dict.fromkeys(names))
    if not unique:
        return {}
    variables = [
        field
        for index, name in enumerate(unique)
        for field in ("-f", f"branch{index}={name}", "-f", f"ref{index}=refs/heads/{name}")
    ]
    trusted = _read(
        _graphql(repo, _branches_query(len(unique)), variables), lambda output: parse_branches(unique, output), timeout
    )
    return _kept(trusted, GithubRead(repo=repo, number=None, read="branches"))


def open_backlog_issues(repo: str, timeout: float) -> list[BacklogIssue]:
    """Every open issue that carries the label `backlog`: the backlog."""
    listed = issues_with_label(repo, BACKLOG_LABEL, "open", timeout)
    return [BacklogIssue(**issue.model_dump(exclude={"closed_at", "closing"})) for issue in listed]


def issues_changed_since(repo: str, since: datetime, timeout: float) -> list[ListedIssue]:
    """Every issue, open or closed, that changed at `since` or later, without the PRs."""
    path = f"repos/{repo}/issues?state=all&since={_utc_text(since)}"
    return _kept(
        _read(_rest_list(path), parse_listed_issues, timeout),
        GithubRead(repo=repo, number=None, read="issues_changed_since"),
    )


def texts_changed_since(repo: str, since: datetime, timeout: float) -> list[PostedText]:
    """Every issue, PR, conversation comment and review comment of `repo` that changed at `since` or
    later, and the summary of every review of a PR that changed, when the text's author is trusted. The
    scan edits a text that holds a private term, and a stranger's text is no leak of the project. GitHub
    lists the review summaries only per PR and without a time filter, so an old one comes back at each
    later change of its PR."""
    read = GithubRead(repo=repo, number=None, read="texts_changed_since")
    changed = f"since={_utc_text(since)}"
    issues, pull_requests = _read(_rest_list(f"repos/{repo}/issues?state=all&{changed}"), _parse_issue_texts, timeout)
    comments = [
        _read(_rest_list(f"repos/{repo}/{path}?{changed}"), partial(parse_trusted_pages, PostedText), timeout)
        for path in ("issues/comments", "pulls/comments")
    ]
    texts = [text for trusted in (issues, *comments) for text in _kept(trusted, read)]
    with ThreadPoolExecutor(_REVIEW_READERS) as readers:
        summaries = readers.map(partial(_review_summaries, repo, timeout), pull_requests)
        return texts + [summary for of_one_pr in summaries for summary in of_one_pr]


def _parse_issue_texts(output: str) -> tuple[TrustedRead[list[PostedText]], list[int]]:
    """The issues and the PRs of a trusted author, and the number of every PR of the list. A PR of a
    stranger can hold a review of a trusted author."""
    numbers = [item["number"] for item in _items(output) if "pull_request" in item]
    return parse_trusted_pages(PostedText, output), numbers


def _review_summaries(repo: str, timeout: float, number: int) -> list[PostedText]:
    return [
        PostedText(
            place=f"https://github.com/{repo}/pull/{number}{REVIEW_MARK}-{review.id}",
            route=f"repos/{repo}/pulls/{number}/reviews/{review.id}",
            author=review.author,
            body=review.body,
        )
        for review in pull_request_reviews(repo, number, timeout)
    ]


def edit_posted_text(repo: str, text: PostedText, timeout: float) -> None:
    """Replace the title and the body of a posted text by those that `text` holds. A missing one stays
    as it is on GitHub."""
    parts = [(name, value) for name, value in (("title", text.title), ("body", text.body)) if value is not None]
    values = _public_texts(
        GithubWrite(repo=repo, write="edit_posted_text", target=None), [value for _, value in parts], timeout
    )
    fields: list[_Field] = [(name, value) for (name, _), value in zip(parts, values, strict=True)]
    method = "PUT" if REVIEW_MARK in text.place else "PATCH"
    _write(repo, _rest_write(method, text.route, fields), str, timeout)


def label_list(repo: str, label: str, state: IssueState, timeout: float) -> LabelList:  # noqa: PLR0913
    """The issues in `state` that carry `label`, without the PRs, and whether every page came whole."""
    path = f"repos/{repo}/issues?state={state}&labels={quote(label)}"
    return _kept(
        _read(_rest_list(path), parse_label_list, timeout), GithubRead(repo=repo, number=None, read="label_list")
    )


def issues_with_label(repo: str, label: str, state: IssueState, timeout: float) -> list[ListedIssue]:  # noqa: PLR0913
    """Every issue in `state` that carries `label`, without the PRs. GitHub may answer a page of the
    list with an empty array although issues fill the page. The function asks again after an empty
    answer and after an answer that misses a page, up to `LABEL_LIST_TRIES` times in all. Only empty
    answers of whole pages mean that no issue carries the label. Raises when an answer missed a page
    and no whole answer listed an issue."""
    answers: list[LabelList] = []
    for _ in range(LABEL_LIST_TRIES):
        answer = label_list(repo, label, state, timeout)
        if answer.whole and answer.issues:
            return list(answer.issues)
        answers.append(answer)
    if all(answer.whole for answer in answers):
        return []
    raise YesMergeError(
        f"GitHub answered the list of the issues of the label {label} of {repo} with a missing page "
        f"in {sum(not answer.whole for answer in answers)} of {LABEL_LIST_TRIES} tries"
    )


def sub_issues(repo: str, number: int, timeout: float) -> list[ListedIssue]:
    """Every sub-issue of issue `number`, open or closed."""
    return _read(_rest_list(f"repos/{repo}/issues/{number}/sub_issues"), parse_sub_issues, timeout)


def open_items(repo: str, timeout: float) -> list[OpenItem]:
    """Every open issue and every open PR, each with its labels."""
    return _read(_rest_list(f"repos/{repo}/issues?state=open"), parse_open_items, timeout)


def issue(repo: str, number: int, timeout: float) -> Issue:
    """Issue `number`, or the issue side of PR `number`. A number that GitHub holds no issue or PR
    under raises `IssueGoneError`."""
    with _reclassified(_ISSUE_GONE, IssueGoneError):
        return _read(["gh", "api", f"repos/{repo}/issues/{number}"], parse_issue, timeout)


def named_item(repo: str, number: int, timeout: float) -> Issue | None:
    """Issue or PR `number`, or None when GitHub holds nothing under `number`."""
    try:
        return issue(repo, number, timeout)
    except IssueGoneError:
        return None


def named_item_state(repo: str, number: int, timeout: float) -> NamedItemState:
    """Whether issue or PR `number` is open, how it closed, or that GitHub holds nothing under `number`."""
    return state_of_named_item(named_item(repo, number, timeout))


def state_of_named_item(item: Issue | None) -> NamedItemState:
    """Whether the item that `named_item` read is open, how it closed, or that GitHub holds nothing
    under its number."""
    return "not on GitHub" if item is None else item.closing or "open"


def create_issue(repo: str, new: NewIssue, timeout: float) -> FiledIssue:
    """Open the issue and return its number and its author."""
    title, body = _public_texts(
        GithubWrite(repo=repo, write="create_issue", target=None), [new.title, new.body], timeout
    )
    fields = [("title", title), ("body", body), *(("labels[]", label) for label in new.labels)]
    command = [*_rest_write("POST", f"repos/{repo}/issues", fields), *_FILED_ISSUE]
    filed = _write(repo, command, FiledIssue.model_validate_json, timeout)
    if new.parent is not None:
        make_sub_issue(repo, filed.number, new.parent, timeout)
    return filed


def make_sub_issue(repo: str, number: int, parent: int, timeout: float) -> None:  # noqa: PLR0913
    """Make issue `number` a sub-issue of issue `parent`. The REST call that creates an issue takes no
    parent, and `gh issue create --parent` refuses a label that the repository lacks, which the REST
    call creates."""
    try:
        _run_write(repo, ["gh", "issue", "edit", str(number), "--repo", repo, "--parent", str(parent)], timeout)
    except YesMergeError as error:
        raise YesMergeError(f"filed #{number}, but did not make it a sub-issue of #{parent}: {error}") from error


def edit_issue_body(repo: str, number: int, body: str, timeout: float) -> None:  # noqa: PLR0913
    (body,) = _public_texts(GithubWrite(repo=repo, write="edit_issue_body", target=number), [body], timeout)
    _write(repo, _rest_write("PATCH", f"repos/{repo}/issues/{number}", [("body", body)]), str, timeout)


def close_issue(repo: str, number: int, reason: IssueCloseReason, timeout: float) -> None:  # noqa: PLR0913
    fields = [("state", "closed"), ("state_reason", reason)]
    _write(repo, _rest_write("PATCH", f"repos/{repo}/issues/{number}", fields), str, timeout)


def reopen_issue(repo: str, number: int, timeout: float) -> None:
    _write(repo, _rest_write("PATCH", f"repos/{repo}/issues/{number}", [("state", "open")]), str, timeout)


def closing_pull_request(repo: str, number: int, timeout: float) -> int | None:
    """The PR of `repo` whose merge made the newest close of issue `number`, or None when the issue
    never closed, or when a person or a commit closed it last."""
    command = _graphql(repo, _CLOSER_QUERY, ["-F", f"number={number}"])
    return _read(command, partial(parse_closing_pull_request, repo), timeout)


def parse_closing_pull_request(repo: str, output: str) -> int | None:
    """The answer to `_CLOSER_QUERY`: the number of the closing PR when it lies in `repo`."""
    (repository,) = _repositories(output)
    nodes = repository["issue"]["timelineItems"]["nodes"]
    closer = nodes[-1]["closer"] if nodes else None
    if closer is None or closer["__typename"] != "PullRequest":
        return None
    if _TEXT.validate_python(closer["repository"]["nameWithOwner"]).lower() != repo.lower():
        return None
    return _NUMBER.validate_python(closer["number"])


def comments_by_marker(repo: str, number: int, marker: str, timeout: float) -> list[Comment]:  # noqa: PLR0913
    """The conversation comments of PR `number` whose body starts with `marker`, oldest first. A
    command marks the comment it keeps up to date this way."""
    return [comment for comment in conversation_comments(repo, number, timeout) if comment.body.startswith(marker)]


def conversation_comments(repo: str, number: int, timeout: float) -> list[Comment]:
    """The comments of the conversation of PR or issue `number` by a trusted author, oldest first."""
    trusted = _read(
        _rest_list(f"repos/{repo}/issues/{number}/comments"), partial(parse_trusted_pages, Comment), timeout
    )
    return _kept(trusted, GithubRead(repo=repo, number=number, read="conversation_comments"))


def pull_request_comments(repo: str, number: int, timeout: float) -> PullRequestComments:
    """The review comments on the diff of PR `number`, replies included, and the comments of its
    conversation, each by a trusted author and oldest first."""
    return PullRequestComments(
        on_diff=tuple(diff_comments(repo, number, timeout)),
        conversation=tuple(conversation_comments(repo, number, timeout)),
    )


def diff_comments(repo: str, number: int, timeout: float) -> list[DiffComment]:
    """The review comments on the diff of PR `number` by a trusted author, replies included, oldest first."""
    trusted = _read(
        _rest_list(f"repos/{repo}/pulls/{number}/comments"), partial(parse_trusted_pages, DiffComment), timeout
    )
    return _kept(trusted, GithubRead(repo=repo, number=number, read="diff_comments"))


def pull_request_reviews(repo: str, number: int, timeout: float) -> list[PullRequestReview]:
    trusted = _read(_rest_list(f"repos/{repo}/pulls/{number}/reviews"), parse_pull_request_reviews, timeout)
    return _kept(trusted, GithubRead(repo=repo, number=number, read="pull_request_reviews"))


def parse_pull_request_reviews(output: str) -> TrustedRead[list[PullRequestReview]]:
    """Each submitted review that holds a text, oldest first, kept when its author is trusted. A review
    without a text only groups its comments on the diff, which `diff_comments` reads."""
    submitted = [item for item in _items(output) if item["state"] != _PENDING_REVIEW and item["body"]]
    return TrustedRead(
        kept=[PullRequestReview.model_validate(item) for item in submitted if _trusted(item)],
        dropped=[_dropped(item, item["id"]) for item in submitted if not _trusted(item)],
    )


def add_comment(repo: str, number: int, body: str, timeout: float) -> str:  # noqa: PLR0913
    """Add a comment to the conversation of PR or issue `number`, and return the comment's URL."""
    return _write(repo, [*_comment_post(repo, number, body, timeout), *_URL_ONLY], str, timeout)


def add_comment_as_posted(repo: str, number: int, body: str, timeout: float) -> PostedComment:  # noqa: PLR0913 -- one IssueReference for repo and number would differ from add_comment
    """Add a comment to the conversation of PR or issue `number`, and return the comment's id and the
    text that GitHub holds, which the mask of `_public_texts` can differ from `body`."""
    command = [*_comment_post(repo, number, body, timeout), *_POSTED_COMMENT]
    return _write(repo, command, PostedComment.model_validate_json, timeout)


def _comment_post(repo: str, number: int, body: str, timeout: float) -> list[str]:  # noqa: PLR0913 -- one IssueReference for repo and number would differ from both posts
    """The `gh api` command that posts `body` as a comment of PR or issue `number`, after the mask of
    `_public_texts`."""
    (body,) = _public_texts(GithubWrite(repo=repo, write="add_comment", target=number), [body], timeout)
    return _rest_write("POST", f"repos/{repo}/issues/{number}/comments", [("body", body)])


def edit_comment(repo: str, comment_id: int, body: str, timeout: float) -> None:  # noqa: PLR0913
    """Replace the body of a comment of a PR's conversation."""
    (body,) = _public_texts(GithubWrite(repo=repo, write="edit_comment", target=comment_id), [body], timeout)
    _write(repo, _rest_write("PATCH", f"repos/{repo}/issues/comments/{comment_id}", [("body", body)]), str, timeout)


def delete_comment(repo: str, comment_id: int, timeout: float) -> None:
    """Delete a comment of a PR's conversation."""
    _write(repo, _rest_write("DELETE", f"repos/{repo}/issues/comments/{comment_id}"), str, timeout)


def add_line_comment(repo: str, number: int, comment: LineComment, timeout: float) -> str:  # noqa: PLR0913
    """Add a review comment on one line of the diff of PR `number`, at one commit of the PR, and
    return the comment's URL. A line that GitHub refuses raises `LineRefusedError`."""
    fields: list[_Field] = [("path", comment.path), ("commit_id", comment.commit), ("side", "RIGHT")]
    (body,) = _public_texts(GithubWrite(repo=repo, write="add_line_comment", target=number), [comment.body], timeout)
    fields += [("body", body), ("line", comment.line)]
    command = _rest_write("POST", f"repos/{repo}/pulls/{number}/comments", fields)
    with _reclassified(_LINE_REFUSED, LineRefusedError):
        return _write(repo, [*command, *_URL_ONLY], str, timeout)


def merge(repo: str, number: int, expected_head: str, timeout: float) -> str:  # noqa: PLR0913
    """Merge PR `number` with a merge commit and return the commit's id. GitHub refuses the merge,
    and the call raises, when the PR's head is no longer `expected_head`."""
    fields = [("sha", expected_head), ("merge_method", "merge")]
    return _write(repo, _rest_write("PUT", f"repos/{repo}/pulls/{number}/merge", fields), parse_merge_commit, timeout)


def labels(repo: str, timeout: float) -> list[Label]:
    return _read(_rest_list(f"repos/{repo}/labels"), partial(parse_pages, Label), timeout)


def create_label(repo: str, label: Label, timeout: float) -> None:
    """Create the label, or give an existing label of that name the color and the description of
    `label`. Two runs of `yesmerge project add` on one repository, such as two runners of one workflow
    run, can both find the label missing, and the second create then passes too."""
    options = ["--repo", repo, "--color", label.color, "--description", label.description, "--force"]
    _run_write(repo, ["gh", "label", "create", label.name, *options], timeout)


def edit_label(repo: str, name: str, label: Label, timeout: float) -> None:  # noqa: PLR0913
    """Give the label `name` the name, the color and the description of `label`. A rename moves the
    label on every issue and PR, open and closed."""
    options = ["--repo", repo, "--name", label.name, "--color", label.color, "--description", label.description]
    _run_write(repo, ["gh", "label", "edit", name, *options], timeout)


def add_label(repo: str, number: int, label: str, timeout: float) -> None:  # noqa: PLR0913
    """Add one label to PR or issue `number` and leave its other labels as they are."""
    _write(repo, _rest_write("POST", f"repos/{repo}/issues/{number}/labels", [("labels[]", label)]), str, timeout)


def remove_label(repo: str, number: int, label: str, timeout: float) -> None:  # noqa: PLR0913
    """Remove one label from PR or issue `number`. GitHub refuses a label the PR or issue does not carry.
    The route quotes the label, so a label with a space, `/`, `#` or `?` names that label."""
    _write(repo, _rest_write("DELETE", f"repos/{repo}/issues/{number}/labels/{quote(label, safe='')}"), str, timeout)


def parse_open_pull_requests(output: str) -> TrustedRead[OpenPullRequests]:
    """Every page's PRs, kept when their author is trusted. The default branch comes from the first page."""
    pages = _repositories(output)
    nodes = [node for page in pages for node in page["pullRequests"]["nodes"]]
    return TrustedRead(
        kept=OpenPullRequests(
            default_branch=pages[0]["defaultBranchRef"]["name"],
            pull_requests=tuple(_open_pull_request(node) for node in nodes if _graphql_trusted(node)),
        ),
        dropped=[_dropped_node(node, node["number"]) for node in nodes if not _graphql_trusted(node)],
    )


def parse_comparison(output: str) -> Comparison:
    fields = json.loads(output)
    return Comparison(
        merge_base=fields["merge_base_commit"]["sha"], paths=tuple(file["filename"] for file in fields["files"])
    )


def parse_compared_files(output: str) -> list[ChangedFile]:
    return [ChangedFile.model_validate(file) for file in json.loads(output)["files"]]


def parse_review_threads(output: str) -> TrustedRead[list[ReviewThread]]:
    """Each review thread, kept when its first comment is by a trusted author or was deleted. The query
    reads the text of the first comment only, and the authors' roles of the first `_PAGE_SIZE` comments."""
    nodes = [node for page in _repositories(output) for node in page["pullRequest"]["reviewThreads"]["nodes"]]
    firsts = [next(iter(node["comments"]["nodes"]), None) for node in nodes]
    return TrustedRead(
        kept=[
            _review_thread(node, first)
            for node, first in zip(nodes, firsts, strict=True)
            if first is None or _graphql_trusted(first)
        ],
        dropped=[
            _dropped_node(first, first["databaseId"]) for first in firsts if first and not _graphql_trusted(first)
        ],
    )


def _review_thread(node: _Object, first: _Object | None) -> ReviewThread:
    """The thread of `node`. `first` is the thread's first comment, or None when that comment was deleted."""
    return ReviewThread(
        id=node["id"],
        resolved=node["isResolved"],
        first_comment="" if first is None else first["body"],
        first_comment_id=None if first is None else first["databaseId"],
        first_comment_author=None if first is None else _graphql_login(first),
        first_comment_author_role=None if first is None else first["authorAssociation"],
        trusted_comment_count=sum(_graphql_trusted(author) for author in node["authors"]["nodes"]),
    )


def trusted_author(role: str, login: str) -> bool:
    """Whether YesMerge reads the texts of the author with the role `role` and the login `login`, in the
    REST spelling with the suffix `[bot]`. It trusts a role of `TRUSTED_AUTHOR_ROLES`, and the bot of
    each App that this machine registered. GitHub gives a bot the role `CONTRIBUTOR` or `NONE`, and
    allows no `[` in the login of a person, so no person can take the login of a bot."""
    if role in TRUSTED_AUTHOR_ROLES:
        return True
    if not login.endswith(_BOT_SUFFIX):
        return False
    return login.lower() in {app.bot_login.lower() for app in registered_apps().values()}


def _graphql_trusted(node: _Object) -> bool:
    """Whether `trusted_author` trusts the author of a GraphQL node."""
    return trusted_author(node["authorAssociation"], _graphql_login(node))


def _dropped_node(node: _Object, item_id: int) -> DroppedItem:
    """The GraphQL node that a read drops, by `item_id`, its number or its id, and by its author."""
    return DroppedItem(id=item_id, author=_graphql_login(node), author_role=node["authorAssociation"])


def _graphql_login(node: _Object) -> str:
    """The login of the author of a GraphQL node, as GitHub's REST answers spell it. GitHub gives a null
    author for a deleted account. GraphQL spells a bot's login without the suffix `[bot]` that REST
    gives it, such as `dependabot` for `dependabot[bot]`."""
    author = node["author"]
    if author is None:
        return GHOST_LOGIN
    return f"{author['login']}{_BOT_SUFFIX}" if author["__typename"] == "Bot" else author["login"]


def parse_resolved_thread(output: str) -> None:
    if json.loads(output)["data"]["resolveReviewThread"]["thread"]["isResolved"] is not True:
        raise ValueError("GitHub shows the thread unresolved after the resolution")


def parse_branches(names: Sequence[str], output: str) -> TrustedRead[dict[str, Branch]]:
    """The answer to `_branches_query`, whose aliases number the branches in the order of `names`. It
    keeps the PRs of a trusted author only, because a stranger can open a PR from a fork's branch of
    the same name."""
    (repository,) = _repositories(output)
    pulls = [repository[f"pulls{index}"]["nodes"] for index in range(len(names))]
    return TrustedRead(
        kept={
            name: Branch(
                exists=repository[f"ref{index}"] is not None,
                pull_requests=tuple(_branch_pull_request(node) for node in pulls[index] if _graphql_trusted(node)),
            )
            for index, name in enumerate(names)
        },
        dropped=[
            _dropped_node(node, node["number"]) for nodes in pulls for node in nodes if not _graphql_trusted(node)
        ],
    )


def _branch_pull_request(node: _Object) -> BranchPullRequest:
    return BranchPullRequest(
        number=node["number"],
        title=node["title"],
        draft=node["isDraft"],
        created_at=node["createdAt"],
        closed_at=node["closedAt"],
        merged_at=node["mergedAt"],
        author=_graphql_login(node),
        author_role=node["authorAssociation"],
    )


def parse_listed_issues(output: str) -> TrustedRead[list[ListedIssue]]:
    """The issues, kept when their author is trusted. The issues list also holds the PRs, which carry a
    `pull_request` field and are left out without a log line."""
    issues = [issue for issue in _items(output) if "pull_request" not in issue]
    return TrustedRead(
        kept=[_listed_issue(issue) for issue in issues if _trusted(issue)],
        dropped=[_dropped(issue, issue["number"]) for issue in issues if not _trusted(issue)],
    )


def parse_sub_issues(output: str) -> list[ListedIssue]:
    """Every sub-issue, a stranger's one too, with `STRANGER_TEXT` as a stranger's title and body. A
    stranger's open sub-issue still holds its parent open."""
    return [_listed_issue(issue) for issue in _items(output) if "pull_request" not in issue]


def _listed_issue(issue: _Object) -> ListedIssue:
    title, body = _trusted_text(issue, _trusted(issue))
    return ListedIssue(
        number=issue["number"],
        title=title,
        body=body,
        labels=_names(issue["labels"]),
        created_at=issue["created_at"],
        repo=_repository_name(issue["repository_url"]),
        closed_at=issue["closed_at"],
        closing=_closing(issue),
        parent=_parent(issue),
        sub_issues=_sub_issue_count(issue["sub_issues_summary"]),
        author=issue["user"]["login"],
        author_role=issue["author_association"],
    )


def _trusted_text(item: _Object, trusted: bool) -> tuple[str, str]:
    """The title and the body of an issue or a PR, or `STRANGER_TEXT` as both when `trusted` is false.
    The caller decides `trusted`, because the REST answer and the GraphQL answer give the author's role
    and login under different keys."""
    if not trusted:
        return STRANGER_TEXT, STRANGER_TEXT
    return item["title"], item["body"] or ""


def parse_label_list(output: str) -> TrustedRead[LabelList]:
    """The pages count every item, the PRs among them, so a whole page before the last holds
    `_PAGE_SIZE` items. GitHub never links to an empty page, so only a sole page may be empty."""
    pages: list[list[_Object]] = json.loads(output)
    *earlier, last = pages
    whole = all(len(page) == _PAGE_SIZE for page in earlier) and (not earlier or bool(last))
    listed = parse_listed_issues(output)
    return TrustedRead(kept=LabelList(issues=tuple(listed.kept), whole=whole), dropped=listed.dropped)


def parse_issue(output: str) -> Issue:
    """Only a PR carries the `pull_request` field. The issue or PR of a stranger reads with
    `STRANGER_TEXT` as its title and its body."""
    fields = json.loads(output)
    title, body = _trusted_text(fields, _trusted(fields))
    return Issue(
        title=title,
        body=body,
        created_at=fields["created_at"],
        labels=_names(fields["labels"]),
        state=fields["state"],
        pull_request="pull_request" in fields,
        closing=_closing(fields),
        closed_at=fields.get("closed_at"),
        parent=_parent(fields),
        outside_parent=_outside_parent(fields),
        sub_issues=_sub_issues(fields) or NO_SUB_ISSUES,
        author=fields["user"]["login"],
        author_role=fields["author_association"],
    )


def _closing(fields: _Object) -> Closing | None:
    """A PR's issue side carries `merged_at` in its `pull_request` field. GitHub reads an issue closed
    as a duplicate as not done, like one closed as not planned."""
    if fields["state"] == "open":
        return None
    if "pull_request" in fields:
        return "merged" if fields["pull_request"]["merged_at"] else "closed without a merge"
    return "closed as not planned" if fields["state_reason"] in ("not_planned", "duplicate") else "closed as completed"


def parse_merge_commit(output: str) -> str:
    return _TEXT.validate_python(json.loads(output)["sha"])


def parse_open_items(output: str) -> list[OpenItem]:
    """Every open issue and PR, with `STRANGER_TEXT` as a stranger's title, so that an After line
    that names a stranger's open item still waits for it. Only a PR carries the `pull_request` field."""
    return [
        OpenItem(
            number=item["number"],
            title=_trusted_text(item, _trusted(item))[0],
            labels=_names(item["labels"]),
            pull_request="pull_request" in item,
            sub_issues=_sub_issues(item),
            author=item["user"]["login"],
            author_role=item["author_association"],
            trusted=_trusted(item),
        )
        for item in _items(output)
    ]


def _parent(issue: _Object) -> int | None:
    """The number at the end of the issue's `parent_issue_url`. GitHub leaves the field out of an issue
    without a parent. A parent of another repository counts as no parent, since its number names
    another issue in this repository."""
    parts = _parent_parts(issue)
    return parts[1] if parts is not None and parts[0] == issue["repository_url"] else None


def _outside_parent(issue: _Object) -> IssueReference | None:
    """The parent of the issue when the parent lies in another repository, from the repository part of
    the issue's `parent_issue_url`, such as `.../repos/acme/shop-app/issues/12`."""
    parts = _parent_parts(issue)
    if parts is None or parts[0] == issue["repository_url"]:
        return None
    return IssueReference(repo=_repository_name(parts[0]), number=parts[1])


def _repository_name(api_url: str) -> str:
    """The `owner/name` of a repository's API address, such as `.../repos/msoikis/devcycle`."""
    return api_url.split("/repos/", 1)[1]


def _parent_parts(issue: _Object) -> tuple[str, int] | None:
    """The repository's API address and the number of the issue's `parent_issue_url`, or None without a
    parent."""
    url = issue.get("parent_issue_url")
    if url is None:
        return None
    repository, number = url.rsplit("/issues/", 1)
    return repository, _NUMBER.validate_python(number)


def _sub_issues(item: _Object) -> SubIssueCount | None:
    """GitHub's count of the item's sub-issues. GitHub leaves `sub_issues_summary` out of a PR."""
    summary = item.get("sub_issues_summary")
    return None if summary is None else _sub_issue_count(summary)


def _sub_issue_count(summary: _Object) -> SubIssueCount:
    """GitHub's `completed` counts every closed sub-issue, also one closed as not planned."""
    return SubIssueCount(total=summary["total"], closed=summary["completed"])


def parse_numbers(output: str) -> list[int]:
    return [_NUMBER.validate_python(item["number"]) for item in _items(output)]


def parse_pull_request(output: str) -> PullRequest:
    """The answer to `_PULL_REQUEST_QUERY`, with `STRANGER_TEXT` as a stranger's title and body."""
    (repository,) = _repositories(output)
    node = repository["pullRequest"]
    title, body = _trusted_text(node, _graphql_trusted(node))
    fields = {"title": title, "body": body, "labels": _label_page(node), "author": _graphql_login(node)}
    return PullRequest.model_validate(node | fields)


def _label_page(node: _Object) -> list[_Object]:
    """The labels of a PR. A PR whose labels do not fit in one page raises, because the page it leaves
    out may hold the PR's tier label."""
    labels = node["labels"]
    if labels["totalCount"] > len(labels["nodes"]):
        raise YesMergeError(
            f"PR #{node['number']} carries {labels['totalCount']} labels, "
            f"and YesMerge reads only the first {_PAGE_SIZE}"
        )
    return labels["nodes"]


def _open_pull_request(node: _Object) -> OpenPullRequest:
    return OpenPullRequest(
        number=node["number"],
        title=node["title"],
        head_branch=node["headRefName"],
        head_sha=node["headRefOid"],
        draft=node["isDraft"],
        labels=_names(_label_page(node)),
        created_at=node["createdAt"],
        updated_at=node["updatedAt"],
        author=_graphql_login(node),
        author_role=node["authorAssociation"],
    )


def _branches_query(count: int) -> str:
    """One query for `count` branches. For branch `i`, the alias `pulls{i}` lists its PRs of every
    state, and the alias `ref{i}` is null when the branch is not on GitHub."""
    variables = "".join(f", $branch{index}: String!, $ref{index}: String!" for index in range(count))
    fields = " ".join(
        f"pulls{index}: pullRequests(headRefName: $branch{index}, first: {BRANCH_PULL_REQUESTS}) "
        "{ nodes { number title isDraft createdAt closedAt mergedAt author { __typename login } authorAssociation } } "
        f"ref{index}: ref(qualifiedName: $ref{index}) {{ name }}"
        for index in range(count)
    )
    return (
        f"query($owner: String!, $name: String!{variables}) {{ repository(owner: $owner, name: $name) {{ {fields} }} }}"
    )


def _names(labels: list[_Object]) -> tuple[str, ...]:
    return tuple(label["name"] for label in labels)


def read_through_transient_failures(read: Callable[[], str], sleep: Callable[[float], None]) -> str:
    """The answer of `read`, asked up to `READ_TRIES` times while GitHub answers with a server
    failure or a refused sign-in. Every other error raises at once, and so does the failure of the
    last try."""
    for _ in range(READ_TRIES - 1):
        try:
            return read()
        except YesMergeError as error:
            message = str(error)
            if not (_SERVER_FAILURE.search(message) or _REFUSED_SIGN_IN.search(message)):
                raise
        sleep(READ_WAIT_SECONDS)
    return read()


@contextmanager
def _reclassified(status: re.Pattern[str], error_type: type[YesMergeError]) -> Generator[None]:
    """Raise `error_type` in place of a `YesMergeError` whose message names `status`."""
    try:
        yield
    except YesMergeError as error:
        if status.search(str(error)):
            raise error_type(str(error)) from error
        raise


def _read[Answer](command: list[str], parse: Callable[[str], Answer], timeout: float) -> Answer:
    """What `parse` reads from the output of `command`, which changes nothing on GitHub and so runs
    again after a server failure of GitHub or a refused sign-in. The read runs under gh's own sign-in,
    as `human_environment` says."""
    environment = human_environment()
    return _parsed(
        command,
        parse,
        read_through_transient_failures(lambda: run(command, timeout, environment=environment), time.sleep),
    )


def human_environment() -> dict[str, str]:
    """The environment of a read of a repository: this process's environment without every App of
    `config.github_apps`, so that gh reads the human's sign-in, which reaches the repositories of every
    owner. An App reaches only the repositories of its own owner."""
    return without_app(os.environ)


def _write[Answer](repo: str, command: list[str], parse: Callable[[str], Answer], timeout: float) -> Answer:  # noqa: PLR0913 -- one object of the repository and the command would change each caller for one word
    """What `parse` reads from the output of `command`, which writes to the repository `repo` on GitHub
    and so runs once. GitHub may have made the write before a server failure, and a second run would
    make it twice."""
    return _parsed(command, parse, _run_write(repo, command, timeout))


def _run_write(repo: str, command: list[str], timeout: float) -> str:
    """The output of `command`, which writes to the repository `repo` on GitHub, run in the
    environment of `owner_environment` for the repository's owner, at the pace of `paced_write`. The
    `timeout` limits the command and the renewal of the token alone, not the wait for its turn."""
    environment = owner_environment(repo.partition("/")[0], timeout)
    with paced_write():
        return run(command, timeout, environment=environment)


def _public_texts(write: GithubWrite, texts: Sequence[str], timeout: float) -> list[str]:
    """`texts` as `write` posts them. In a public repository, each private name and the home folder get
    the alias of `public_text`, and the write logs the labels of the masked terms. A text that holds a
    secret of `found_secrets` raises `SecretRefusedError` there. The read of the repository runs only
    when a text holds such a term or a secret, so a clean text costs no call to GitHub."""
    terms = machine_terms()
    labels = found_labels(texts, terms)
    kinds = found_secrets(texts)
    if not (labels or kinds) or repository_is_private(write.repo, timeout):
        return list(texts)
    if kinds:
        raise SecretRefusedError(
            f"{write.write} posts nothing to the public repository {write.repo}, because its text holds "
            f"{', '.join(kinds)}. Remove the secret from the text."
        )
    log_masked_text(write, labels)
    return [public_text(text) for text in texts]


def _rest_write(method: str, route: str, fields: Sequence[_Field] = ()) -> list[str]:
    """The `gh api` command that writes `fields` to the REST route with `method`."""
    options = [option for name, value in fields for option in _field_option(name, value)]
    return ["gh", "api", "--method", method, route, *options]


def _field_option(name: str, value: str | int) -> tuple[str, str]:
    """The `gh api` option of one field: `-F` for a number, so GitHub reads a number, and `-f` for text."""
    return ("-F" if isinstance(value, int) else "-f", f"{name}={value}")


def _parsed[Answer](command: list[str], parse: Callable[[str], Answer], output: str) -> Answer:
    """What `parse` reads from `output`. Output of another shape raises the error that names
    `command`."""
    try:
        return parse(output)
    except (LookupError, TypeError, ValueError) as error:
        raise unreadable(command, str(error)) from error


def _graphql(repo: str, query: str, variables: Sequence[str] = ()) -> list[str]:
    """The command that prints every page of a GraphQL answer, as one JSON array of pages. The
    owner and the name pass as strings, so a repository named `true` or `123` stays one."""
    owner, name = repo.split("/")
    fields = ["-f", f"query={query}", "-f", f"owner={owner}", "-f", f"name={name}", *variables]
    return ["gh", "api", "graphql", "--paginate", "--slurp", *fields]


def _repositories(output: str) -> list[_Object]:
    """The `repository` object of each page of a GraphQL answer."""
    return [page["data"]["repository"] for page in json.loads(output)]


def _utc_text(moment: datetime) -> str:
    """The moment as GitHub's REST API reads a time, in UTC to the second."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rest_list(path: str) -> list[str]:
    """The command that prints every page of a REST list, as one JSON array of pages."""
    return ["gh", "api", "--method", "GET", "--paginate", "--slurp", "-f", f"per_page={_PAGE_SIZE}", path]


def parse_pages[Model: BaseModel](model: type[Model], output: str) -> list[Model]:
    """Every item of every page of a REST list, as `model` validates it from GitHub's keys."""
    return [model.model_validate(item) for item in _items(output)]


def parse_trusted_pages[Model: BaseModel](model: type[Model], output: str) -> TrustedRead[list[Model]]:
    """Every comment of every page of a REST list, as `model` validates it from GitHub's keys, kept when
    `trusted_author` trusts its author."""
    items = _items(output)
    return TrustedRead(
        kept=[model.model_validate(item) for item in items if _trusted(item)],
        dropped=[_dropped(item, item["id"]) for item in items if not _trusted(item)],
    )


def _trusted(item: _Object) -> bool:
    """Whether `trusted_author` trusts the author of an item of a REST answer."""
    return trusted_author(item["author_association"], item["user"]["login"])


def _dropped(item: _Object, item_id: int) -> DroppedItem:
    """The item of a REST list that a read drops, by `item_id`, its number or its id, and by its author."""
    return DroppedItem(id=item_id, author=item["user"]["login"], author_role=item["author_association"])


def _kept[Answer](trusted: TrustedRead[Answer], read: GithubRead) -> Answer:
    """The kept items of `trusted`, after one log line for each item that `read` dropped."""
    log_dropped_items(read, trusted.dropped)
    return trusted.kept


def _items(output: str) -> list[_Object]:
    """Every item of every page of a REST list."""
    return [item for page in json.loads(output) for item in page]
