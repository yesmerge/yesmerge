"""`cached`: the stored copy while it is young enough, otherwise a new answer from GitHub. `refresh_copies`:
the new answers of the stale copies, from parallel calls."""

import sqlite3
import threading
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from conftest import CALL_TIMEOUT, github_sample
from pydantic import JsonValue

from yesmerge.models import Project, YesMergeError
from yesmerge.models.github import NO_SUB_ISSUES, BacklogIssue, ChangedFile
from yesmerge.models.obs_github import GithubObservation
from yesmerge.origins import github
from yesmerge.services.github_cache import (
    BACKLOG_ISSUES,
    BRANCHES,
    CLOSED_PULL_REQUESTS,
    DIFF,
    FILES,
    LIVE,
    MERGEABILITY,
    OPEN_PULL_REQUESTS,
    PARALLEL_CALLS,
    PULL_REQUEST,
    REVIEW_THREADS,
    CachedKind,
    GithubCache,
    NoSavedCopyError,
    cached,
    calls_for_stale_copies,
    copies_in_background,
    refresh_copies,
    stored_copy,
)
from yesmerge.store.obs_github import find_observation, put_observation
from yesmerge.store.transaction import write_transaction

HOUR = timedelta(hours=1)


class Asked:
    """Stands in for one `origins.github` read: records each call and answers from a sample."""

    def __init__(self, answer: object) -> None:
        self.answer = answer
        self.calls: list[tuple[object, ...]] = []

    def __call__(self, *arguments: object) -> object:
        self.calls.append(arguments)
        return self.answer


@pytest.fixture
def cache(connection: sqlite3.Connection) -> GithubCache:
    """The cache of the sample project 1, `acme/widget`."""
    return GithubCache(
        connection, Project(id=1, repo="acme/widget", primary_checkout=Path("/src/widget")), CALL_TIMEOUT
    )


@pytest.fixture
def open_pull_requests(monkeypatch: pytest.MonkeyPatch) -> Asked:
    asked = Asked(github.parse_open_pull_requests(github_sample("open_pull_requests")).kept)
    monkeypatch.setattr(github, "open_pull_requests", asked)
    return asked


def test_a_young_copy_is_returned_without_asking_github(cache: GithubCache, open_pull_requests: Asked) -> None:
    first = cached(cache, OPEN_PULL_REQUESTS, "", HOUR)
    second = cached(cache, OPEN_PULL_REQUESTS, "", HOUR)
    assert open_pull_requests.calls == [("acme/widget", CALL_TIMEOUT)]
    assert second == first


def test_a_maximum_age_of_zero_asks_github_again_and_replaces_the_copy(
    cache: GithubCache, open_pull_requests: Asked
) -> None:
    first = cached(cache, OPEN_PULL_REQUESTS, "", HOUR)
    second = cached(cache, OPEN_PULL_REQUESTS, "", timedelta(0))
    assert len(open_pull_requests.calls) == 2
    assert second.observed_at > first.observed_at
    stored = find_observation(cache.connection, 1, "open_prs", "")
    assert stored is not None and stored.observed_at == second.observed_at


@pytest.mark.parametrize(
    ("observed_ago", "payload"),
    [(2 * HOUR, {"default_branch": "main"}), (timedelta(0), {"written_by": "an older yesmerge"})],
    ids=["too-old", "another-shape"],
)
def test_a_stale_or_unreadable_copy_is_replaced(  # noqa: PLR0913
    cache: GithubCache, open_pull_requests: Asked, observed_ago: timedelta, payload: JsonValue
) -> None:
    put_observation(
        cache.connection,
        GithubObservation(
            project_id=1, kind="open_prs", key="", payload=payload, observed_at=datetime.now(UTC) - observed_ago
        ),
    )
    assert cached(cache, OPEN_PULL_REQUESTS, "", HOUR).answer == open_pull_requests.answer
    assert len(open_pull_requests.calls) == 1


def test_a_cached_backlog_without_the_parent_of_each_issue_counts_as_missing(cache: GithubCache) -> None:
    """A backlog that YesMerge cached before it read the parent would hide every plan of a parent issue."""
    issue: JsonValue = {"number": 7, "title": "a", "body": "", "labels": [], "created_at": "2026-09-01T00:00:00Z"}
    observation = GithubObservation(
        project_id=1, kind=BACKLOG_ISSUES.name, key="", payload=[issue], observed_at=datetime.now(UTC)
    )
    put_observation(cache.connection, observation)
    assert stored_copy(cache.connection, 1, BACKLOG_ISSUES, "") is None


def test_a_call_inside_a_transaction_is_refused_before_github_is_asked(
    cache: GithubCache, open_pull_requests: Asked
) -> None:
    with (
        pytest.raises(AssertionError, match="no transaction may span a network call"),
        write_transaction(cache.connection),
    ):
        cached(cache, OPEN_PULL_REQUESTS, "", HOUR)
    assert open_pull_requests.calls == []


class KindCase(NamedTuple):
    kind: CachedKind[Any]
    #: The name of the `origins.github` function the kind asks.
    read: str
    key: str
    #: What the function receives between the repository and the timeout.
    arguments: tuple[object, ...]
    answer: object


BRANCH_NAMES = ["dev-infra-repo", "master", "yesmerge-no-such-branch"]


@pytest.mark.parametrize(
    "case",
    [
        KindCase(
            BACKLOG_ISSUES,
            "open_backlog_issues",
            "",
            (),
            [
                BacklogIssue(
                    number=707,
                    title="Raise the gap",
                    body="",
                    labels=("backlog",),
                    created_at=datetime(2026, 9, 1, tzinfo=UTC),
                    parent=None,
                    sub_issues=NO_SUB_ISSUES,
                    author="acme",
                    author_role="OWNER",
                )
            ],
        ),
        KindCase(
            BRANCHES,
            "branches",
            " ".join(BRANCH_NAMES),
            (BRANCH_NAMES,),
            github.parse_branches(BRANCH_NAMES, github_sample("branches")).kept,
        ),
        KindCase(
            PULL_REQUEST,
            "pull_request",
            "708",
            (708,),
            github.parse_pull_request(github_sample("pull_request_merged")),
        ),
        KindCase(
            MERGEABILITY,
            "mergeability",
            "709",
            (709,),
            github.parse_pull_request(github_sample("pull_request_open")),
        ),
        KindCase(
            CLOSED_PULL_REQUESTS,
            "pull_requests_closed_since",
            "2026-08-27",
            (date(2026, 8, 27),),
            github.parse_closed_pull_requests(github_sample("closed_pull_request_titles")),
        ),
        KindCase(FILES, "files", "474", (474,), github.parse_pages(ChangedFile, github_sample("files"))),
        KindCase(
            DIFF,
            "diff",
            "474",
            (474,),
            "diff --git a/common/src/common/schema_refs.py b/common/src/common/schema_refs.py",
        ),
        KindCase(
            REVIEW_THREADS,
            "review_threads",
            "708",
            (708,),
            github.parse_review_threads(github_sample("review_threads")).kept,
        ),
    ],
    ids=["issues", "branches", "pr", "mergeable", "closed_prs", "files", "diff", "threads"],
)
def test_each_kind_asks_github_with_its_key_and_reads_its_copy_back(
    cache: GithubCache, monkeypatch: pytest.MonkeyPatch, case: KindCase
) -> None:
    asked = Asked(case.answer)
    monkeypatch.setattr(github, case.read, asked)
    cached(cache, case.kind, case.key, HOUR)
    assert cached(cache, case.kind, case.key, HOUR).answer == case.answer
    assert asked.calls == [("acme/widget", *case.arguments, CALL_TIMEOUT)]


def test_a_new_copy_of_a_one_copy_kind_replaces_the_copies_of_its_other_keys(
    cache: GithubCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github, "pull_requests_closed_since", Asked([]))
    monkeypatch.setattr(github, "open_backlog_issues", Asked([]))
    cached(cache, BACKLOG_ISSUES, "", HOUR)
    for day in ("2026-08-27", "2026-08-28"):
        cached(cache, CLOSED_PULL_REQUESTS, day, HOUR)
    rows = cache.connection.execute('SELECT kind, "key" FROM obs_github ORDER BY kind').fetchall()
    assert rows == [("backlog_issues", ""), ("closed_prs", "2026-08-28")]


def files_of(number: int) -> list[ChangedFile]:
    return [
        ChangedFile.model_validate(
            {"filename": f"src/{number}.py", "additions": 1, "deletions": 0, "status": "modified"}
        )
    ]


class FilesByNumber:
    """Stands in for `github.files`: the files of each PR, a failure for each number of `failing`, and
    the thread of each call."""

    def __init__(self, *failing: int) -> None:
        self.failing = set(failing)
        self.threads: list[str] = []

    def __call__(self, _repo: str, number: int, _timeout: float) -> list[ChangedFile]:
        self.threads.append(threading.current_thread().name)
        if number in self.failing:
            raise YesMergeError(f"HTTP 502 on the files of #{number}")
        return files_of(number)


def test_refreshed_copies_come_from_threads_and_a_young_copy_asks_nothing(
    cache: GithubCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = FilesByNumber()
    monkeypatch.setattr(github, "files", asked)
    cached(cache, FILES, "1", HOUR)
    refresh_copies(cache, calls_for_stale_copies(cache, FILES, ["1", "2", "3"], HOUR))
    assert [cached(cache, FILES, key, HOUR).answer for key in ("2", "3")] == [files_of(2), files_of(3)]
    first, *refreshed = asked.threads
    assert first == threading.current_thread().name
    assert len(refreshed) == 2 and all(thread.startswith("github") for thread in refreshed)


def test_a_failed_call_stores_no_copy_and_the_other_calls_store_theirs(
    cache: GithubCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github, "files", FilesByNumber(2))
    refresh_copies(cache, calls_for_stale_copies(cache, FILES, ["1", "2"], HOUR))
    assert stored_copy(cache.connection, 1, FILES, "2") is None
    stored = stored_copy(cache.connection, 1, FILES, "1")
    assert stored is not None and stored.answer == files_of(1)


def test_the_calls_of_a_refresh_run_at_the_same_time(cache: GithubCache, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each call waits until every call has started, so calls that ran one at a time would break the barrier."""
    barrier = threading.Barrier(PARALLEL_CALLS, timeout=5)

    def files(_repo: str, number: int, _timeout: float) -> list[ChangedFile]:
        barrier.wait()
        return files_of(number)

    monkeypatch.setattr(github, "files", files)
    refresh_copies(cache, calls_for_stale_copies(cache, FILES, [str(number) for number in range(PARALLEL_CALLS)], HOUR))
    assert stored_copy(cache.connection, 1, FILES, str(PARALLEL_CALLS - 1)) is not None


def test_the_background_calls_run_while_the_block_runs_and_store_their_copies_when_it_ends(
    cache: GithubCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The call waits until the block lets it answer, so calls that ran after the block would time out."""
    started, answer = threading.Event(), threading.Event()

    def files(_repo: str, number: int, _timeout: float) -> list[ChangedFile]:
        started.set()
        assert answer.wait(5)
        return files_of(number)

    monkeypatch.setattr(github, "files", files)
    with copies_in_background(cache, calls_for_stale_copies(cache, FILES, ["1"], HOUR)):
        assert started.wait(5)
        assert stored_copy(cache.connection, 1, FILES, "1") is None
        answer.set()
    stored = stored_copy(cache.connection, 1, FILES, "1")
    assert stored is not None and stored.answer == files_of(1)


def test_a_refresh_inside_a_transaction_is_refused_before_github_is_asked(
    cache: GithubCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = FilesByNumber()
    monkeypatch.setattr(github, "files", asked)
    calls = calls_for_stale_copies(cache, FILES, ["1"], HOUR)
    with (
        pytest.raises(AssertionError, match="no transaction may span a network call"),
        write_transaction(cache.connection),
    ):
        refresh_copies(cache, calls)
    assert asked.threads == []


def test_a_saved_only_cache_reads_a_copy_of_any_age_and_never_asks_github(
    cache: GithubCache, open_pull_requests: Asked
) -> None:
    first = cached(cache, OPEN_PULL_REQUESTS, "", HOUR)
    saved = replace(cache, saved_only=True)
    assert cached(saved, OPEN_PULL_REQUESTS, "", LIVE) == first
    assert calls_for_stale_copies(saved, OPEN_PULL_REQUESTS, [""], LIVE) == []
    with pytest.raises(NoSavedCopyError, match="no saved copy of backlog_issues '' of acme/widget"):
        cached(saved, BACKLOG_ISSUES, "", HOUR)
    assert open_pull_requests.calls == [("acme/widget", CALL_TIMEOUT)]
