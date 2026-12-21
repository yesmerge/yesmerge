"""`cached`, the one read of a GitHub fact that the board, a report or the sweep needs, and
`refresh_copies`, which asks GitHub in parallel for the copies that later `cached` reads will need. A
merge decision never reads through them: it asks `origins.github` live."""

from collections.abc import Callable, Generator, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from pydantic import TypeAdapter, ValidationError

from yesmerge.models import Project, YesMergeError
from yesmerge.models.github import (
    BACKLOG_LABEL,
    BacklogIssue,
    Branch,
    ChangedFile,
    CheckRun,
    ClosedPullRequestTitle,
    Comparison,
    DiffComment,
    Issue,
    ListedIssue,
    OpenItem,
    OpenPullRequests,
    PullRequest,
    ReviewThread,
)
from yesmerge.models.obs_github import GithubObservation
from yesmerge.origins import github
from yesmerge.store.connection import Connection
from yesmerge.store.obs_github import find_observation, put_observation


@dataclass(frozen=True)
class CachedKind[Answer]:
    """One kind of cached answer: the `origins.github` read that answers it for a repository, a
    key and a call timeout, and the type of the answer. Each kind has its own name."""

    name: str
    ask: Callable[[str, str, float], Answer]
    answer_type: TypeAdapter[Answer]
    #: A new copy of a one-copy kind replaces the project's copies under every other key.
    one_copy: bool = False


#: The key is empty.
OPEN_PULL_REQUESTS = CachedKind(
    "open_prs", lambda repo, _key, timeout: github.open_pull_requests(repo, timeout), TypeAdapter(OpenPullRequests)
)
#: The key is empty.
BACKLOG_ISSUES = CachedKind(
    "backlog_issues",
    lambda repo, _key, timeout: github.open_backlog_issues(repo, timeout),
    TypeAdapter(list[BacklogIssue]),
)
#: The key is `open`.
OPEN_ITEMS = CachedKind(
    "open_items", lambda repo, _key, timeout: github.open_items(repo, timeout), TypeAdapter(list[OpenItem])
)
#: The key is `all`.
BACKLOG_ISSUES_OF_EVERY_STATE = CachedKind(
    "backlog_issues_of_every_state",
    lambda repo, _key, timeout: github.issues_with_label(repo, BACKLOG_LABEL, "all", timeout),
    TypeAdapter(list[ListedIssue]),
)
#: The start of the key of `ISSUE`, which the number of the issue follows.
ISSUE_KEY = "issue "
#: The key is `ISSUE_KEY` and the number of an issue.
ISSUE = CachedKind(
    "issue",
    lambda repo, key, timeout: github.issue(repo, int(key.removeprefix(ISSUE_KEY)), timeout),
    TypeAdapter(Issue),
)
#: The start of the key of `SUB_ISSUES`, which the number of the parent issue follows.
SUB_ISSUES_KEY = "sub-issues of "
#: The key is `SUB_ISSUES_KEY` and the number of a parent issue.
SUB_ISSUES = CachedKind(
    "sub_issues",
    lambda repo, key, timeout: github.sub_issues(repo, int(key.removeprefix(SUB_ISSUES_KEY)), timeout),
    TypeAdapter(list[ListedIssue]),
)
#: The key is the branch names, separated by spaces, which git refuses in a branch name.
BRANCHES = CachedKind(
    "branches",
    lambda repo, key, timeout: github.branches(repo, key.split(" "), timeout),
    TypeAdapter(dict[str, Branch]),
)
#: The key is the first day of the history window, in ISO format. The key moves every day, so a
#: new copy replaces the older days' copies.
CLOSED_PULL_REQUESTS = CachedKind(
    "closed_prs",
    lambda repo, key, timeout: github.pull_requests_closed_since(repo, date.fromisoformat(key), timeout),
    TypeAdapter(list[ClosedPullRequestTitle]),
    one_copy=True,
)
#: The key is `<base sha>..<head sha>`. The answer is the paths that differ between the merge base
#: of the two commits and the head.
COMPARE = CachedKind(
    "compare",
    lambda repo, key, timeout: github.compare(repo, *_commits(key), timeout).paths,
    TypeAdapter(tuple[str, ...]),
)
#: The key is a commit sha.
CHECK_RUNS = CachedKind(
    "check_runs", lambda repo, key, timeout: github.check_runs(repo, key, timeout), TypeAdapter(list[CheckRun])
)
#: The key of each kind below is the PR number.
PULL_REQUEST = CachedKind(
    "pr", lambda repo, key, timeout: github.pull_request(repo, int(key), timeout), TypeAdapter(PullRequest)
)
MERGEABILITY = CachedKind(
    "mergeable", lambda repo, key, timeout: github.mergeability(repo, int(key), timeout), TypeAdapter(PullRequest)
)
FILES = CachedKind(
    "files", lambda repo, key, timeout: github.files(repo, int(key), timeout), TypeAdapter(list[ChangedFile])
)
DIFF = CachedKind("diff", lambda repo, key, timeout: github.diff(repo, int(key), timeout), TypeAdapter(str))
REVIEW_THREADS = CachedKind(
    "threads",
    lambda repo, key, timeout: github.review_threads(repo, int(key), timeout),
    TypeAdapter(list[ReviewThread]),
)
DIFF_COMMENTS = CachedKind(
    "diff_comments",
    lambda repo, key, timeout: github.diff_comments(repo, int(key), timeout),
    TypeAdapter(list[DiffComment]),
)


#: The kinds that the History view reads at any age. A copy of another kind is read only while it is
#: younger than the board's age, `board_max_age_minutes` of the machine config.
KINDS_READ_AT_ANY_AGE = (FILES.name, ISSUE.name)


def comparison_kind(default_branch: str) -> CachedKind[Comparison]:
    """The kind whose key is a head sha and whose answer compares the default branch with that head."""
    return CachedKind(
        "comparison",
        lambda repo, key, timeout: github.compare(repo, default_branch, key, timeout),
        TypeAdapter(Comparison),
    )


def _commits(key: str) -> tuple[str, str]:
    base, head = key.split("..")
    return base, head


@dataclass(frozen=True)
class GithubCache:
    """The copies of one project's GitHub answers, read and written through the command's
    connection. `timeout` bounds each call to GitHub."""

    connection: Connection
    project: Project
    timeout: float
    #: Read each copy at any age and ask GitHub nothing, as the dashboard's first board after a start
    #: does. A read of a missing copy raises `NoSavedCopyError`.
    saved_only: bool = False


class NoSavedCopyError(Exception):
    """A cache of `saved_only` holds no copy of a read. It is no `YesMergeError`, so no check of the gate
    turns it into a failed check: the dashboard builds that project's board from GitHub instead."""


#: The `max_age` of a read that asks GitHub now and stores the answer as the new copy.
LIVE = timedelta(0)


@dataclass(frozen=True)
class Observed[Answer]:
    answer: Answer
    #: When the call that gave the answer started.
    observed_at: datetime


def cached[Answer](cache: GithubCache, kind: CachedKind[Answer], key: str, max_age: timedelta) -> Observed[Answer]:  # noqa: PLR0913
    """The stored copy of the answer while it is younger than `max_age`. Otherwise GitHub's answer
    now, which replaces the copy. No transaction may span the call to GitHub, so
    the caller may not hold one. A cache of `saved_only` gives the stored copy at any age."""
    if cache.saved_only:
        return _saved_copy(cache, kind, key)
    if cache.connection.in_transaction:
        raise AssertionError("cached calls GitHub, and no transaction may span a network call")
    stored = _young_copy(cache, kind, key, max_age)
    if stored is not None:
        return stored
    observed_at = datetime.now(UTC)
    answer = kind.ask(cache.project.repo, key, cache.timeout)
    put_copy(cache, kind, key, Observed(answer, observed_at))
    return Observed(answer, observed_at)


def put_copy[Answer](cache: GithubCache, kind: CachedKind[Answer], key: str, observed: Observed[Answer]) -> None:  # noqa: PLR0913
    """Store the answer as the copy of `kind` and `key`."""
    put_observation(cache.connection, _observation(cache.project, kind, key, observed), only_copy=kind.one_copy)


def _observation[Answer](  # noqa: PLR0913 — one object of the four would be the row that this function builds.
    project: Project, kind: CachedKind[Answer], key: str, observed: Observed[Answer]
) -> GithubObservation:
    """The row that stores the answer as the project's copy of `kind` and `key`."""
    payload = kind.answer_type.dump_python(observed.answer, mode="json")
    return GithubObservation(
        project_id=project.id, kind=kind.name, key=key, payload=payload, observed_at=observed.observed_at
    )


#: The most calls to GitHub that one `copies_in_background` makes at one time. GitHub limits the
#: concurrent requests of one account, so the pool stays small. The board holds two such pools at one
#: time, the copies of its PRs and one level of its plans.
PARALLEL_CALLS = 6


@dataclass(frozen=True)
class CopyCall:
    """One call to GitHub whose answer becomes the new copy of one kind and key. `observe` touches no
    connection, so a thread of `refresh_copies` can make the call."""

    observe: Callable[[], GithubObservation]
    one_copy: bool


def calls_for_stale_copies[Answer](  # noqa: PLR0913 — one object of the cache and the age would copy GateRun, which reads this module.
    cache: GithubCache, kind: CachedKind[Answer], keys: Iterable[str], max_age: timedelta
) -> list[CopyCall]:
    """The call for each key of `keys` whose stored copy of `kind` is not younger than `max_age`. A cache
    of `saved_only` makes no call."""
    if cache.saved_only:
        return []
    project, timeout = cache.project, cache.timeout

    def call(key: str) -> CopyCall:
        def observe() -> GithubObservation:
            observed_at = datetime.now(UTC)
            return _observation(project, kind, key, Observed(kind.ask(project.repo, key, timeout), observed_at))

        return CopyCall(observe=observe, one_copy=kind.one_copy)

    return [call(key) for key in keys if _young_copy(cache, kind, key, max_age) is None]


def refresh_copies(cache: GithubCache, calls: Sequence[CopyCall]) -> None:
    """Make the calls, `PARALLEL_CALLS` at a time, and store each answer as the new copy, as
    `copies_in_background` does around no other work."""
    with copies_in_background(cache, calls):
        pass


@contextmanager
def copies_in_background(cache: GithubCache, calls: Sequence[CopyCall]) -> Generator[None]:
    """Make the calls, `PARALLEL_CALLS` at a time, while the caller's block runs, and store each answer
    as the new copy when the block ends. The block can read other copies meanwhile, such as the plans of
    the board while the copies of its PRs arrive. Only the calling thread reads and writes the database.
    A call that fails stores nothing, so the later `cached` read of that copy asks GitHub again, and its
    caller meets the error."""
    if cache.connection.in_transaction:
        raise AssertionError("copies_in_background calls GitHub, and no transaction may span a network call")
    with ThreadPoolExecutor(max_workers=PARALLEL_CALLS, thread_name_prefix="github") as pool:
        answers = [(call, pool.submit(call.observe)) for call in calls]
        yield
        for call, answer in answers:
            try:
                observation = answer.result()
            except YesMergeError:
                continue
            put_observation(cache.connection, observation, only_copy=call.one_copy)


def _young_copy[Answer](  # noqa: PLR0913
    cache: GithubCache, kind: CachedKind[Answer], key: str, max_age: timedelta
) -> Observed[Answer] | None:
    """The stored copy when it is younger than `max_age`."""
    stored = stored_copy(cache.connection, cache.project.id, kind, key)
    if stored is None or datetime.now(UTC) - stored.observed_at >= max_age:
        return None
    return stored


def _saved_copy[Answer](cache: GithubCache, kind: CachedKind[Answer], key: str) -> Observed[Answer]:
    """The stored copy at any age. A missing copy raises, because a cache of `saved_only` asks GitHub
    nothing."""
    stored = stored_copy(cache.connection, cache.project.id, kind, key)
    if stored is None:
        raise NoSavedCopyError(f"no saved copy of {kind.name} {key!r} of {cache.project.repo}")
    return stored


def stored_copy[Answer](  # noqa: PLR0913
    connection: Connection, project_id: int, kind: CachedKind[Answer], key: str
) -> Observed[Answer] | None:
    """The stored copy of the answer, of any age, without asking GitHub. A copy that an older
    YesMerge wrote in another shape counts as missing, because the table holds nothing GitHub
    cannot give again."""
    stored = find_observation(connection, project_id, kind.name, key)
    if stored is None:
        return None
    try:
        return Observed(kind.answer_type.validate_python(stored.payload), stored.observed_at)
    except ValidationError:
        return None
