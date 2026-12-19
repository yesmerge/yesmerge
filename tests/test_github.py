"""`origins.github`: the parse functions over answers of the made-up repository acme/shop-app,
and from msoikis/devcycle for the CI runs, the mergeability retries, the calls that reach `gh`, and the contract tests against GitHub."""

import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, get_args
from zoneinfo import ZoneInfo

import pytest
from conftest import CALL_TIMEOUT, github_sample
from pydantic import TypeAdapter, ValidationError

from yesmerge.config import github_apps, private_text
from yesmerge.config.github_apps import GH_FOLDER_VARIABLE, RegisteredApp
from yesmerge.models import YesMergeError
from yesmerge.models.github import (
    BACKLOG_LABEL,
    GHOST_LOGIN,
    NO_SUB_ISSUES,
    TIER_LABEL_PREFIX,
    ChangedFile,
    Closing,
    DiffComment,
    DroppedItem,
    FiledIssue,
    IssueReference,
    IssueState,
    Label,
    LabelList,
    LabelNames,
    LineComment,
    ListedIssue,
    Mergeable,
    NewIssue,
    PostedComment,
    PostedText,
    PullRequest,
    PullRequestState,
    SubIssueCount,
)
from yesmerge.models.tier_changes import Tier
from yesmerge.origins import github
from yesmerge.origins.command import run
from yesmerge.store import dropped_github_items, masked_github_texts
from yesmerge.store.dropped_github_items import DROPPED_GITHUB_ITEMS_LOG
from yesmerge.store.logs import log_folder
from yesmerge.store.masked_github_texts import MASKED_GITHUB_TEXTS_LOG

#: The made-up repository of the samples.
REPO = "acme/shop-app"
#: The merged PR of the samples, labelled `tier:human` when it opened.
MERGED_PR = 708
MERGED_PR_COMMIT = "794a1d8710a6072dcafaa745121382ce086ce614"
#: The first parent of the merge commit of `MERGED_PR`, which the compare sample compares.
MERGED_PR_BASE = "25e854554f249da58b7657595969e00a2bad247c"
#: The PR whose conversation comments the comments sample holds, and whose reviews the reviews sample holds.
COMMENTED_PR = 709
SUMMARY_MARKER = "<!-- complexity-summary -->"
#: The PR whose diff comments the diff comments sample holds, with the replies of two reviewers.
REVIEWED_PR = 635

#: The repository that the contract tests read on GitHub, YesMerge's own.
LIVE_REPO = "msoikis/devcycle"
#: A merged PR of `LIVE_REPO`, whose resolved review threads hold the owner's comments. Its facts no
#: longer change.
LIVE_MERGED_PR = 2829
LIVE_MERGED_PR_BRANCH = "backlog/2814"
LIVE_MERGED_PR_MERGED_AT = datetime(2026, 12, 14, 17, 55, 10, tzinfo=UTC)
LIVE_MERGED_PR_COMMIT = "c45577e787d8fd554bac4e7c9620d4e6b18221ee"
#: The head of `LIVE_MERGED_PR`, and the first parent of its merge commit, which is also their merge base.
LIVE_MERGED_PR_HEAD = "4e012562ed1dd6aeb4c283741e7268aa89cad46a"
LIVE_MERGED_PR_BASE = "e48cefb4990035665074e5f820523352665b62d7"
#: A merged PR of `LIVE_REPO` with a review that holds a text, a summary comment and comments on its diff.
LIVE_COMMENTED_PR = 24
LIVE_REVIEW_WITH_TEXT = 5319296260
LIVE_SUMMARY_COMMENT = 5834522532
LIVE_DIFF_COMMENTS = {4105861750, 4105861763, 4105909847, 4105910393}


#: What `gh api` prints for the issue that `create_issue` opens.
FILED_ISSUE = '{"number": 12, "author": "acme", "author_role": "OWNER"}'


def edited_sample(name: str, edit: Callable[[Any], None]) -> str:
    """A recorded sample after `edit` changed its decoded JSON in place."""
    decoded = json.loads(github_sample(name))
    edit(decoded)
    return json.dumps(decoded)


class FakeGh:
    """Stands in for the command runner of `origins.github`: records each command and answers it
    with the recorded sample."""

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.commands: list[list[str]] = []
        self.environments: list[Mapping[str, str] | None] = []

    def __call__(self, command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        self.commands.append(list(command))
        self.environments.append(environment)
        return self.answer


@pytest.fixture
def fake_gh(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], FakeGh]:
    def install(answer: str) -> FakeGh:
        fake = FakeGh(answer)
        monkeypatch.setattr(github, "run", fake)
        return fake

    return install


def test_the_open_pull_requests_of_every_page_come_with_the_default_branch() -> None:
    answer = github.parse_open_pull_requests(github_sample("open_pull_requests")).kept
    assert answer.default_branch == "master"
    assert [(pr.number, pr.head_branch, pr.head_sha[:8], pr.labels) for pr in answer.pull_requests] == [
        (495, "analysis-field-groups/T7", "ac4b9175", ("tier:human",)),
        (496, "analysis-field-groups/T5", "86840d7e", ("tier:human",)),
        (499, "analysis-field-groups/T9", "c458fd8f", ("tier:human",)),
    ]
    assert answer.pull_requests[0].created_at == datetime(2026, 9, 12, 11, 34, 51, tzinfo=UTC)


def test_the_open_pull_requests_and_the_pull_requests_of_a_branch_leave_out_a_strangers() -> None:
    def make_the_first_pull_request_a_strangers(pages: Any) -> None:
        pages[0]["data"]["repository"]["pullRequests"]["nodes"][0]["authorAssociation"] = "CONTRIBUTOR"

    def make_the_branchs_pull_request_a_strangers(pages: Any) -> None:
        pages[0]["data"]["repository"]["pulls0"]["nodes"][0]["authorAssociation"] = "NONE"

    output = edited_sample("open_pull_requests", make_the_first_pull_request_a_strangers)
    assert [pr.number for pr in github.parse_open_pull_requests(output).kept.pull_requests] == [496, 499]
    output = edited_sample("branches", make_the_branchs_pull_request_a_strangers)
    found = github.parse_branches(["dev-infra-repo", "master", "yesmerge-no-such-branch"], output).kept
    assert (found["dev-infra-repo"].exists, found["dev-infra-repo"].pull_requests) == (True, ())


def test_a_pull_request_with_more_labels_than_one_page_is_refused() -> None:
    def add_a_hidden_label(pages: Any) -> None:
        pages[1]["data"]["repository"]["pullRequests"]["nodes"][0]["labels"]["totalCount"] = 101

    with pytest.raises(YesMergeError, match="PR #499 carries 101 labels"):
        github.parse_open_pull_requests(edited_sample("open_pull_requests", add_a_hidden_label))


@pytest.mark.parametrize(
    ("name", "state", "mergeable", "merge_sha", "merged_at"),
    [
        ("pull_request_open", "OPEN", "MERGEABLE", None, None),
        ("pull_request_merged", "MERGED", "UNKNOWN", MERGED_PR_COMMIT, datetime(2026, 9, 24, 16, 19, 6, tzinfo=UTC)),
    ],
    ids=["open", "merged"],
)
def test_a_pull_request_reads_its_state_and_its_merge(  # noqa: PLR0913
    name: str, state: str, mergeable: str, merge_sha: str | None, merged_at: datetime | None
) -> None:
    answer = github.parse_pull_request(github_sample(name))
    assert (answer.state, answer.mergeable, answer.merge_sha, answer.merged_at) == (
        state,
        mergeable,
        merge_sha,
        merged_at,
    )
    assert (answer.base_branch, answer.labels, answer.author, answer.author_role) == (
        "master",
        ("tier:human",),
        "acme",
        "OWNER",
    )
    assert answer.body.startswith("Tier: C — C list:")


def _pull_request_node(pages: Any) -> Any:
    """The PR of a sample answer to the query of one PR."""
    return pages[0]["data"]["repository"]["pullRequest"]


@pytest.mark.parametrize(
    ("author", "login"),
    [
        ({"__typename": "User", "login": "acme"}, "acme"),
        ({"__typename": "Bot", "login": "dependabot"}, "dependabot[bot]"),
        (None, GHOST_LOGIN),
    ],
    ids=["user", "bot", "deleted-account"],
)
def test_a_pull_request_reads_the_login_of_its_author_as_rest_spells_it(
    author: dict[str, str] | None, login: str
) -> None:
    def give_the_author(pages: Any) -> None:
        _pull_request_node(pages)["author"] = author

    assert github.parse_pull_request(edited_sample("pull_request_open", give_the_author)).author == login


def test_a_read_pull_request_with_more_labels_than_one_page_is_refused() -> None:
    def add_labels_past_the_page(pages: Any) -> None:
        _pull_request_node(pages)["labels"]["totalCount"] = 101

    with pytest.raises(YesMergeError, match="PR #709 carries 101 labels"):
        github.parse_pull_request(edited_sample("pull_request_open", add_labels_past_the_page))


def test_a_pull_request_is_read_by_one_graphql_query_of_its_number(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh(github_sample("pull_request_open"))
    assert github.pull_request("acme/widget", COMMENTED_PR, CALL_TIMEOUT).number == COMMENTED_PR
    (command,) = fake.commands
    assert (command[:6], command[-2:]) == (
        ["gh", "api", "graphql", "--paginate", "--slurp", "-f"],
        ["-F", f"number={COMMENTED_PR}"],
    )


def _closer_answer(*closers: object) -> str:
    """An answer to `_CLOSER_QUERY` whose newest close event, if any, has the last closer."""
    nodes = [{"closer": closer} for closer in closers]
    return json.dumps([{"data": {"repository": {"issue": {"timelineItems": {"nodes": nodes}}}}}])


@pytest.mark.parametrize(
    ("answer", "closing"),
    [
        (
            _closer_answer({"__typename": "PullRequest", "number": 12, "repository": {"nameWithOwner": "Acme/Widget"}}),
            12,
        ),
        (_closer_answer(), None),
        (_closer_answer(None), None),
        (_closer_answer({"__typename": "Commit"}), None),
        (
            _closer_answer({"__typename": "PullRequest", "number": 12, "repository": {"nameWithOwner": "acme/other"}}),
            None,
        ),
    ],
    ids=[
        "a-pull-request-of-the-repository",
        "never-closed",
        "closed-by-a-person",
        "closed-by-a-commit",
        "another-repository",
    ],
)
def test_the_closing_pull_request_is_the_closer_of_the_newest_close(answer: str, closing: int | None) -> None:
    assert github.parse_closing_pull_request("acme/widget", answer) == closing


def test_a_merged_pull_request_without_a_merge_commit_is_refused() -> None:
    def drop_the_commit(pages: Any) -> None:
        _pull_request_node(pages)["mergeCommit"] = None

    with pytest.raises(ValidationError, match="PR #708 merged and gives no merge commit"):
        github.parse_pull_request(edited_sample("pull_request_merged", drop_the_commit))


def test_the_pull_requests_closed_since_a_day_read_their_titles_and_times() -> None:
    closed = github.parse_closed_pull_requests(github_sample("closed_pull_request_titles"))
    assert [(pr.number, pr.title, pr.head_branch, pr.merged_at) for pr in closed] == [
        (
            737,
            "Design spec and plan: yesmerge phase 4, authority and delivery",
            "yesmerge-phase4-spec",
            closed[0].closed_at,
        ),
        (725, "Switch attention to yesmerge", "yesmerge-phase3/T11", closed[1].closed_at),
        (500, "Require a live worker's pid to sit in its own worktree", "runner-phantom-worker", None),
    ]
    assert closed[2].closed_at == datetime(2026, 9, 12, 20, 54, 20, tzinfo=UTC)


def test_the_pull_requests_closed_since_a_day_come_from_one_search(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh(github_sample("closed_pull_request_titles"))
    assert len(github.pull_requests_closed_since("acme/widget", date(2026, 8, 27), CALL_TIMEOUT)) == 3
    (command,) = fake.commands
    assert (command[:5], command[-2:]) == (
        ["gh", "api", "graphql", "--paginate", "--slurp"],
        ["-f", "search=repo:acme/widget is:pr is:closed closed:>=2026-08-27"],
    )


def test_a_closed_pull_request_carries_the_login_and_the_role_of_its_author() -> None:
    closed = github.parse_closed_pull_requests(github_sample("closed_pull_request_titles"))
    assert {(pr.author, pr.author_role) for pr in closed} == {("acme", "OWNER")}


def test_a_day_with_as_many_closed_pull_requests_as_the_search_gives_is_refused(
    fake_gh: Callable[[str], FakeGh], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_gh(github_sample("closed_pull_request_titles"))
    monkeypatch.setattr(github, "CLOSED_SEARCH_LIMIT", 3)
    with pytest.raises(YesMergeError, match="acme/widget has 3 or more PRs closed since 2026-08-27"):
        github.pull_requests_closed_since("acme/widget", date(2026, 8, 27), CALL_TIMEOUT)


def test_the_files_of_every_page_carry_the_path_before_a_rename() -> None:
    assert [
        (file.path, file.status, file.previous_path) for file in github.parse_pages(ChangedFile, github_sample("files"))
    ] == [
        ("apps/order_insights/src/order_insights/batch_providers/_claude_schema.py", "modified", None),
        (
            "common/src/common/schema_refs.py",
            "renamed",
            "apps/order_insights/src/order_insights/schema_refs.py",
        ),
        ("apps/order_insights/src/order_insights/providers/gemini.py", "modified", None),
    ]


def test_a_comparison_reads_the_merge_base_and_the_changed_paths() -> None:
    comparison = github.parse_comparison(github_sample("compare"))
    assert comparison.merge_base == MERGED_PR_BASE
    assert comparison.paths[0] == "docs/superpowers/plans/2026-09-24-yesmerge-plan.md"
    assert len(comparison.paths) == 5


def test_the_check_runs_come_from_every_page() -> None:
    runs = github.parse_check_runs(github_sample("check_runs"))
    assert [(run.name, run.status, run.conclusion) for run in runs] == [
        ("tests (ubuntu-latest)", "completed", "success"),
        ("platform-check (windows-latest)", "in_progress", None),
        ("lint", "completed", "skipped"),
    ]


#: What `gh pr diff` printed for a PR of acme/shop-app that deletes 31,566 lines.
DIFF_TOO_LARGE = (
    "could not find pull request diff: HTTP 406: Sorry, the diff exceeded the maximum number of lines (20000) "
    "(https://api.github.com/repos/acme/shop-app/pulls/751)\nPullRequest.diff too_large"
)


_LINE_COMMENT = LineComment(path="app/a.py", line=9, commit="c0ffee", body="text")


@pytest.mark.parametrize(
    ("call", "stderr", "refused"),
    [
        (lambda: github.diff("acme/widget", 7, CALL_TIMEOUT), DIFF_TOO_LARGE, github.DiffTooLargeError),
        (lambda: github.diff("acme/widget", 7, CALL_TIMEOUT), "gh: Forbidden (HTTP 403)", YesMergeError),
        (
            lambda: github.issue("acme/widget", 878, CALL_TIMEOUT),
            "gh: This issue was deleted (HTTP 410)",
            github.IssueGoneError,
        ),
        (lambda: github.issue("acme/widget", 878, CALL_TIMEOUT), "gh: Not Found (HTTP 404)", github.IssueGoneError),
        (lambda: github.issue("acme/widget", 878, CALL_TIMEOUT), "gh: Forbidden (HTTP 403)", YesMergeError),
        (
            lambda: github.pull_request("acme/widget", 878, CALL_TIMEOUT),
            "gh: Could not resolve to a PullRequest with the number of 878.",
            github.PullRequestGoneError,
        ),
        (
            lambda: github.pull_request("acme/widget", 878, CALL_TIMEOUT),
            "gh: Could not resolve to a Repository with the name 'acme/widget'.",
            YesMergeError,
        ),
        (
            lambda: github.add_line_comment("acme/widget", 7, _LINE_COMMENT, CALL_TIMEOUT),
            "gh: Validation Failed (HTTP 422)",
            github.LineRefusedError,
        ),
        (
            lambda: github.add_line_comment("acme/widget", 7, _LINE_COMMENT, CALL_TIMEOUT),
            "HTTP 502: Bad Gateway",
            YesMergeError,
        ),
    ],
    ids=[
        "diff-too-large",
        "diff-other-failure",
        "issue-deleted",
        "issue-never-made",
        "issue-other-failure",
        "pull-request-gone",
        "pull-request-other-failure",
        "line-refused",
        "line-other-failure",
    ],
)
def test_only_the_refusal_that_a_call_names_raises_its_own_error_with_the_message_kept(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch, call: Callable[[], object], stderr: str, refused: type[YesMergeError]
) -> None:
    messages: list[str] = []

    def failing(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        messages.append(f"`{' '.join(command)}` exited 1: {stderr}")
        raise YesMergeError(messages[-1])

    monkeypatch.setattr(github, "run", failing)
    with pytest.raises(YesMergeError) as raised:
        call()
    assert (type(raised.value), [str(raised.value)]) == (refused, messages)


def test_a_review_thread_reads_its_first_comment_or_empty_when_it_was_deleted() -> None:
    def delete_the_first_comment(pages: Any) -> None:
        pages[0]["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"][1]["comments"]["nodes"] = []

    threads = github.parse_review_threads(edited_sample("review_threads", delete_the_first_comment)).kept
    assert [
        (thread.id, thread.resolved, thread.first_comment[:30], thread.first_comment_id, thread.trusted_comment_count)
        for thread in threads
    ] == [
        ("PRRT_kwDOPh8WZM6lniWq", True, "**[Claude] must-fix — Page and", 2381236842, 2),
        ("PRRT_kwDOPh8WZM6lniWw", True, "", None, 1),
    ]
    assert [(thread.first_comment_author, thread.first_comment_author_role) for thread in threads] == [
        ("acme", "OWNER"),
        (None, None),
    ]


def test_a_review_thread_that_an_untrusted_author_started_is_left_out() -> None:
    def make_the_first_author_a_stranger(pages: list[dict[str, Any]]) -> None:
        thread = pages[0]["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"][0]
        thread["comments"]["nodes"][0]["authorAssociation"] = "NONE"

    threads = github.parse_review_threads(edited_sample("review_threads", make_the_first_author_a_stranger))
    assert [thread.id for thread in threads.kept] == ["PRRT_kwDOPh8WZM6lniWw"]
    assert threads.dropped == [DroppedItem(id=2381236842, author="acme", author_role="NONE")]


@pytest.mark.parametrize(("role", "count"), [("OWNER", 2), ("COLLABORATOR", 2), ("NONE", 1), ("CONTRIBUTOR", 1)])
def test_a_review_thread_counts_only_the_replies_of_a_trusted_author(role: str, count: int) -> None:
    def give_the_reply_the_role(pages: list[dict[str, Any]]) -> None:
        thread = pages[0]["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"][0]
        thread["authors"]["nodes"][1]["authorAssociation"] = role

    threads = github.parse_review_threads(edited_sample("review_threads", give_the_reply_the_role))
    assert (threads.kept[0].trusted_comment_count, threads.dropped) == (count, [])


#: The slug of the App that `register_app` stores for the owner `msoikis`.
APP_SLUG = "msoikis-yesmerge"


def register_app() -> None:
    """Store the `app.json` of an App of `msoikis` with the slug `APP_SLUG`, as `yesmerge github-app add` does."""
    folder = github_apps.app_folder("msoikis").path
    folder.mkdir(parents=True)
    app = RegisteredApp(app_id=123456, installation_id=7, slug=APP_SLUG)
    (folder / "app.json").write_text(app.model_dump_json(), encoding="utf-8")


@pytest.mark.parametrize(
    ("role", "login", "trusted"),
    [
        ("NONE", f"{APP_SLUG}[bot]", True),
        ("CONTRIBUTOR", "MSoikis-YesMerge[bot]", True),
        ("NONE", "dependabot[bot]", False),
        ("CONTRIBUTOR", APP_SLUG, False),
        ("COLLABORATOR", "dependabot[bot]", True),
    ],
    ids=["registered-bot", "registered-bot-in-another-spelling", "other-bot", "person-with-the-slug", "trusted-role"],
)
def test_an_author_is_trusted_by_a_trusted_role_or_as_the_bot_of_a_registered_app(
    role: str, login: str, trusted: bool
) -> None:
    register_app()
    assert github.trusted_author(role, login) is trusted


def test_a_machine_without_an_app_trusts_no_bot_by_its_login() -> None:
    assert github.trusted_author("NONE", f"{APP_SLUG}[bot]") is False


def test_the_texts_of_the_bot_of_a_registered_app_are_read_from_graphql_and_from_rest(
    fake_gh: Callable[[str], FakeGh],
) -> None:
    register_app()

    def make_the_reply_the_bots(pages: list[dict[str, Any]]) -> None:
        thread = pages[0]["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"][0]
        thread["authors"]["nodes"][1] = {
            "author": {"__typename": "Bot", "login": APP_SLUG},
            "authorAssociation": "NONE",
        }

    def make_the_first_comment_the_bots(pages: list[list[dict[str, Any]]]) -> None:
        pages[0][0] |= {"author_association": "NONE", "user": {"login": f"{APP_SLUG}[bot]"}}

    threads = github.parse_review_threads(edited_sample("review_threads", make_the_reply_the_bots))
    fake_gh(edited_sample("comments", make_the_first_comment_the_bots))
    read = github.conversation_comments("acme/widget", COMMENTED_PR, CALL_TIMEOUT)
    assert threads.kept[0].trusted_comment_count == 2
    assert [(comment.id, comment.author) for comment in read][0] == (5822091725, f"{APP_SLUG}[bot]")


def test_the_reviews_read_every_page_and_keep_the_reviews_that_hold_a_text(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh(github_sample("pull_request_reviews"))
    reviews = github.pull_request_reviews("acme/widget", COMMENTED_PR, CALL_TIMEOUT)
    assert [(review.id, review.author, review.body[:20]) for review in reviews] == [
        (5309175361, "acme", "[Claude] Clean-code "),
        (5309216030, "acme", "[Claude] Review cycl"),
    ]
    assert reviews[0].created_at == datetime(2026, 9, 24, 19, 28, 43, tzinfo=UTC)
    assert fake.commands == [
        [
            "gh",
            "api",
            "--method",
            "GET",
            "--paginate",
            "--slurp",
            "-f",
            "per_page=100",
            f"repos/acme/widget/pulls/{COMMENTED_PR}/reviews",
        ]
    ]


@pytest.mark.parametrize(
    ("role", "state", "kept"),
    [
        ("OWNER", "COMMENTED", True),
        ("MEMBER", "APPROVED", True),
        ("COLLABORATOR", "CHANGES_REQUESTED", True),
        ("CONTRIBUTOR", "COMMENTED", False),
        ("NONE", "CHANGES_REQUESTED", False),
        ("OWNER", "PENDING", False),
    ],
)
def test_a_review_is_read_only_when_its_author_is_trusted_and_it_was_submitted(
    role: str, state: str, kept: bool
) -> None:
    def give_the_first_review_the_role_and_the_state(pages: list[list[dict[str, Any]]]) -> None:
        pages[0][0] |= {"author_association": role, "state": state}
        if state == "PENDING":
            del pages[0][0]["submitted_at"]

    sample = edited_sample("pull_request_reviews", give_the_first_review_the_role_and_the_state)
    read = github.parse_pull_request_reviews(sample)
    assert [review.id for review in read.kept] == ([5309175361, 5309216030] if kept else [5309216030])
    assert [item.id for item in read.dropped] == ([5309175361] if role not in github.TRUSTED_AUTHOR_ROLES else [])


@pytest.mark.parametrize(
    ("resolved", "error"),
    [(True, None), (False, "GitHub shows the thread unresolved after the resolution")],
    ids=["resolved", "still-unresolved"],
)
def test_a_resolved_thread_reads_its_answer_and_a_thread_github_still_shows_open_raises(
    monkeypatch: pytest.MonkeyPatch, resolved: bool, error: str | None
) -> None:
    answer = json.dumps({"data": {"resolveReviewThread": {"thread": {"isResolved": resolved}}}})
    commands: list[list[str]] = []

    def answered(command: list[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        commands.append(command)
        return answer

    monkeypatch.setattr(github, "run", answered)
    if error is None:
        github.resolve_review_thread("acme/widget", "PRRT_1", CALL_TIMEOUT)
    else:
        with pytest.raises(YesMergeError, match=error):
            github.resolve_review_thread("acme/widget", "PRRT_1", CALL_TIMEOUT)
    assert len(commands) == 1
    assert commands[0][-2:] == ["-f", "thread=PRRT_1"]


def test_each_branch_reads_whether_it_exists_and_its_pull_requests() -> None:
    names = ["dev-infra-repo", "master", "yesmerge-no-such-branch"]
    found = github.parse_branches(names, github_sample("branches")).kept
    assert {name: (branch.exists, [pr.number for pr in branch.pull_requests]) for name, branch in found.items()} == {
        "dev-infra-repo": (True, [MERGED_PR]),
        "master": (True, []),
        "yesmerge-no-such-branch": (False, []),
    }
    assert found["dev-infra-repo"].pull_requests[0].merged_at == datetime(2026, 9, 24, 16, 19, 6, tzinfo=UTC)


def gh_failure(stderr: str) -> YesMergeError:
    return YesMergeError(f"`gh api graphql` exited 1: {stderr}")


GATEWAY_TIMEOUT = "gh: HTTP 504"
INTERNAL_ERROR = "gh: HTTP 500"


@pytest.mark.parametrize(
    ("failures", "reads", "raised"),
    [
        ([], 1, None),
        ([GATEWAY_TIMEOUT], 2, None),
        (["gh: HTTP 502", "gh: Service Unavailable (HTTP 503)"], 3, None),
        ([INTERNAL_ERROR], 2, None),
        (["unexpected end of JSON input"], 2, None),
        ([GATEWAY_TIMEOUT] * 3, github.READ_TRIES, GATEWAY_TIMEOUT),
        (["gh: Bad credentials (HTTP 401)"], 2, None),
        (["gh: Bad credentials (HTTP 401)"] * 3, github.READ_TRIES, "HTTP 401"),
        (["gh: Not Found (HTTP 404)"], 1, "HTTP 404"),
    ],
    ids=[
        "answers-at-once",
        "answers-on-the-second-try",
        "answers-on-the-third-try",
        "answers-after-an-internal-error",
        "answers-after-an-answer-that-ended-early",
        "never-answers",
        "answers-after-a-refused-sign-in",
        "refuses-the-sign-in-on-every-try",
        "other-failure",
    ],
)
def test_a_read_asks_again_only_after_a_server_failure_or_a_refused_sign_in(
    failures: list[str], reads: int, raised: str | None
) -> None:
    remaining = [gh_failure(stderr) for stderr in failures]
    asked: list[None] = []
    waits: list[float] = []

    def read() -> str:
        asked.append(None)
        if remaining:
            raise remaining.pop(0)
        return "answer"

    if raised is None:
        assert github.read_through_transient_failures(read, waits.append) == "answer"
    else:
        with pytest.raises(YesMergeError, match=raised):
            github.read_through_transient_failures(read, waits.append)
    assert (len(asked), waits) == (reads, [github.READ_WAIT_SECONDS] * (reads - 1))


def fail_once_then_answer(monkeypatch: pytest.MonkeyPatch, stderr: str, sample: str) -> list[float]:
    """Make `gh` fail once with `stderr` and then answer with `sample`. The list returned holds each
    wait between two tries."""
    return fail_once_then_print(monkeypatch, stderr, github_sample(sample))


def fail_once_then_print(monkeypatch: pytest.MonkeyPatch, stderr: str, output: str) -> list[float]:
    """Make `gh` fail once with `stderr` and then print `output`. The list returned holds each wait
    between two tries."""
    answers: list[str | YesMergeError] = [gh_failure(stderr), output]

    def flaky(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        answer = answers.pop(0)
        if isinstance(answer, YesMergeError):
            raise answer
        return answer

    waits: list[float] = []
    monkeypatch.setattr(github, "run", flaky)
    monkeypatch.setattr(time, "sleep", waits.append)
    return waits


@pytest.mark.parametrize(
    "read",
    [lambda: github.diff(REPO, 7, CALL_TIMEOUT), lambda: github.repository_name(REPO, CALL_TIMEOUT)],
    ids=["diff", "repository-name"],
)
def test_a_direct_gh_read_survives_one_refused_sign_in(
    monkeypatch: pytest.MonkeyPatch, read: Callable[[], str]
) -> None:
    waits = fail_once_then_print(monkeypatch, "gh: Bad credentials (HTTP 401)", "answer")
    assert (read(), waits) == ("answer", [github.READ_WAIT_SECONDS])


def test_the_branches_read_survives_one_gateway_timeout_of_github(monkeypatch: pytest.MonkeyPatch) -> None:
    waits = fail_once_then_answer(monkeypatch, GATEWAY_TIMEOUT, "branches")
    found = github.branches(REPO, ["dev-infra-repo", "master", "yesmerge-no-such-branch"], CALL_TIMEOUT)
    assert ([name for name, branch in found.items() if branch.exists], waits) == (
        ["dev-infra-repo", "master"],
        [github.READ_WAIT_SECONDS],
    )


def test_the_open_items_read_survives_one_internal_error_of_github(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub once answered `HTTP 500` to the read of a project's open issues, and the
    runner's pass failed for that project."""
    waits = fail_once_then_answer(monkeypatch, INTERNAL_ERROR, "issues")
    found = github.open_items(REPO, CALL_TIMEOUT)
    assert ([item.number for item in found], waits) == ([707, 706, 709], [github.READ_WAIT_SECONDS])


@pytest.mark.parametrize(
    "write",
    [
        lambda: github.create_issue("acme/widget", NewIssue(title="a title", body="a body", labels=()), CALL_TIMEOUT),
        lambda: github.merge("acme/widget", 7, "c0ffee", CALL_TIMEOUT),
    ],
    ids=["create-issue", "merge"],
)
def test_a_write_asks_once_after_a_server_failure_of_github(
    monkeypatch: pytest.MonkeyPatch, write: Callable[[], object]
) -> None:
    commands: list[Sequence[str]] = []

    def failing(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        commands.append(command)
        raise gh_failure(GATEWAY_TIMEOUT)

    monkeypatch.setattr(github, "run", failing)
    with pytest.raises(YesMergeError, match=GATEWAY_TIMEOUT):
        write()
    assert len(commands) == 1


def test_the_backlog_is_asked_for_by_the_mark_and_holds_no_pull_request(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh(github_sample("issues"))
    issues = github.open_backlog_issues("acme/widget", CALL_TIMEOUT)
    assert [(issue.number, issue.labels) for issue in issues] == [(707, ("tier:human",)), (706, ("tier:human",))]
    (command,) = fake.commands
    assert command[-1] == "repos/acme/widget/issues?state=open&labels=backlog"


def close_issue_706_as_not_planned(pages: Any) -> None:
    pages[0][1] |= {"state": "closed", "state_reason": "not_planned", "closed_at": "2026-10-01T08:00:00Z"}


def test_a_list_of_issues_reads_how_and_when_each_closed_and_no_pull_request() -> None:
    issues = github.parse_listed_issues(edited_sample("issues", close_issue_706_as_not_planned)).kept
    assert [(issue.number, issue.closing, issue.closed_at) for issue in issues] == [
        (707, None, None),
        (706, "closed as not planned", datetime(2026, 10, 1, 8, 0, tzinfo=UTC)),
    ]


@pytest.mark.parametrize(
    "labels",
    [[{"name": "tier:auto", "color": "0e8a16"}], ["tier:auto"], ("tier:auto",)],
    ids=["github-objects", "cached-names", "names-of-a-constructor"],
)
def test_the_label_names_come_from_github_objects_and_from_names(labels: object) -> None:
    assert TypeAdapter(LabelNames).validate_python(labels) == ("tier:auto",)


def test_label_names_refuse_a_value_that_is_no_list() -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(LabelNames).validate_python("tier:auto")


def test_the_labels_of_every_page_are_read_with_the_color_in_capitals() -> None:
    labels = github.parse_pages(Label, github_sample("labels"))
    assert [label.name for label in labels] == [
        "bug",
        "cleanup",
        "documentation",
        "duplicate",
        "enhancement",
        "good first issue",
    ]
    assert labels[0] == Label(name="bug", color="D73A4A", description="Something isn't working")


def test_the_comments_by_marker_are_the_marked_ones_of_every_page(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh(github_sample("comments"))
    found = github.comments_by_marker("acme/widget", COMMENTED_PR, SUMMARY_MARKER, CALL_TIMEOUT)
    assert [comment.id for comment in found] == [5822091725]
    assert fake.commands == [
        [
            "gh",
            "api",
            "--method",
            "GET",
            "--paginate",
            "--slurp",
            "-f",
            "per_page=100",
            f"repos/acme/widget/issues/{COMMENTED_PR}/comments",
        ]
    ]


@pytest.mark.parametrize(
    ("role", "kept"),
    [
        ("OWNER", True),
        ("MEMBER", True),
        ("COLLABORATOR", True),
        ("CONTRIBUTOR", False),
        ("FIRST_TIME_CONTRIBUTOR", False),
        ("NONE", False),
    ],
)
def test_a_conversation_comment_is_read_only_when_its_author_is_trusted(
    fake_gh: Callable[[str], FakeGh], role: str, kept: bool
) -> None:
    def give_the_first_comment_the_role(pages: list[list[dict[str, Any]]]) -> None:
        pages[0][0]["author_association"] = role

    fake_gh(edited_sample("comments", give_the_first_comment_the_role))
    read = github.conversation_comments("acme/widget", COMMENTED_PR, CALL_TIMEOUT)
    assert [comment.id for comment in read] == ([5822091725, 5822357379] if kept else [5822357379])


def test_a_diff_comment_of_an_untrusted_author_is_left_out(fake_gh: Callable[[str], FakeGh]) -> None:
    def make_the_first_author_a_stranger(pages: list[list[dict[str, Any]]]) -> None:
        for comment in (comment for page in pages for comment in page):
            comment["author_association"] = "OWNER"
        pages[0][0]["author_association"] = "NONE"

    fake_gh(edited_sample("diff_comments", make_the_first_author_a_stranger))
    read = github.diff_comments("acme/widget", REVIEWED_PR, CALL_TIMEOUT)
    stranger = json.loads(github_sample("diff_comments"))[0][0]["id"]
    assert len(read) == 22
    assert stranger not in {comment.id for comment in read}


def test_the_diff_comments_read_the_comment_each_reply_answers() -> None:
    on_diff = github.parse_pages(DiffComment, github_sample("diff_comments"))
    reply = next(comment for comment in on_diff if comment.id == 4056247892)
    assert (reply.in_reply_to_id, reply.path, reply.line) == (4056221655, ".codex/mcp/grafana.sh", 17)
    assert on_diff[0].in_reply_to_id is None
    assert len(on_diff) == 23


@pytest.mark.parametrize(
    ("write", "command"),
    [
        (
            lambda: github.add_line_comment(
                "acme/widget", 7, LineComment(path="app/a.py", line=9, commit="c0ffee", body="text"), CALL_TIMEOUT
            ),
            [
                "POST",
                "repos/acme/widget/pulls/7/comments",
                *("-f", "path=app/a.py", "-f", "commit_id=c0ffee", "-f", "side=RIGHT", "-f", "body=text"),
                *("-F", "line=9", "--jq", ".html_url"),
            ],
        ),
        (
            lambda: github.edit_issue_body("acme/widget", 7, "text", CALL_TIMEOUT),
            ["PATCH", "repos/acme/widget/issues/7", "-f", "body=text"],
        ),
        (
            lambda: github.close_issue("acme/widget", 7, "not_planned", CALL_TIMEOUT),
            ["PATCH", "repos/acme/widget/issues/7", "-f", "state=closed", "-f", "state_reason=not_planned"],
        ),
        (
            lambda: github.add_comment("acme/widget", 7, "text", CALL_TIMEOUT),
            ["POST", "repos/acme/widget/issues/7/comments", "-f", "body=text", "--jq", ".html_url"],
        ),
        (
            lambda: github.edit_comment("acme/widget", 41, "text", CALL_TIMEOUT),
            ["PATCH", "repos/acme/widget/issues/comments/41", "-f", "body=text"],
        ),
        (
            lambda: github.delete_comment("acme/widget", 41, CALL_TIMEOUT),
            ["DELETE", "repos/acme/widget/issues/comments/41"],
        ),
        (
            lambda: github.add_label("acme/widget", 7, "tier:human", CALL_TIMEOUT),
            ["POST", "repos/acme/widget/issues/7/labels", "-f", "labels[]=tier:human"],
        ),
        (
            lambda: github.remove_label("acme/widget", 7, "good first/issue #1?", CALL_TIMEOUT),
            ["DELETE", "repos/acme/widget/issues/7/labels/good%20first%2Fissue%20%231%3F"],
        ),
    ],
    ids=[
        "line-comment",
        "edit-issue-body",
        "close-issue",
        "add-comment",
        "edit-comment",
        "delete-comment",
        "add-label",
        "remove-label",
    ],
)
def test_each_write_calls_gh_api_once_with_its_method_route_and_fields(
    fake_gh: Callable[[str], FakeGh], write: Callable[[], object], command: list[str]
) -> None:
    fake = fake_gh("")
    write()
    assert fake.commands == [["gh", "api", "--method", *command]]


@pytest.mark.parametrize(
    ("call", "answer", "by_the_app"),
    [
        (lambda: github.add_comment("acme/widget", 7, "text", CALL_TIMEOUT), "https://github.com/acme/widget/7", True),
        (
            lambda: github.create_label(
                "Acme/widget", Label(name="hold", color="000000", description="x"), CALL_TIMEOUT
            ),
            "",
            True,
        ),
        (
            lambda: github.add_comment("other/widget", 7, "text", CALL_TIMEOUT),
            "https://github.com/other/widget/7",
            False,
        ),
        (lambda: github.diff("acme/widget", 7, CALL_TIMEOUT), "diff --git a/x b/x", False),
    ],
    ids=["comment", "label-in-another-spelling", "comment-of-an-owner-without-an-app", "read"],
)
def test_only_a_write_to_a_repository_of_an_owner_with_an_app_runs_as_the_app(  # noqa: PLR0913 -- the fixtures and the case
    monkeypatch: pytest.MonkeyPatch,
    fake_gh: Callable[[str], FakeGh],
    register_app: Callable[[str], Path],
    call: Callable[[], object],
    answer: str,
    by_the_app: bool,
) -> None:
    """A read, and a write to a repository of another owner, run under gh's own sign-in, also in a
    session that holds the App of `acme`, because that App reaches only the repositories of `acme`."""
    gh_folder = register_app("acme")
    monkeypatch.setenv("GH_TOKEN", "the-earlier-agents-token")
    monkeypatch.setenv(GH_FOLDER_VARIABLE, str(gh_folder))
    fake = fake_gh(answer)
    call()
    (environment,) = fake.environments
    assert environment is not None
    assert (environment.get(GH_FOLDER_VARIABLE) == str(gh_folder)) is by_the_app
    assert ("GH_TOKEN" not in environment) is by_the_app
    assert ("GIT_CONFIG_COUNT" in environment) is by_the_app


def test_a_write_of_an_owner_whose_app_got_no_token_raises_and_posts_nothing(
    fake_gh: Callable[[str], FakeGh], register_app: Callable[[str], Path]
) -> None:
    """No write of an owner with an App falls back to gh's own sign-in."""
    gh_folder = register_app("acme")
    expired = time.time() - 2 * 3600
    os.utime(gh_folder / "hosts.yml", (expired, expired))
    (gh_folder.parent / "1.pem").unlink()
    fake = fake_gh("https://github.com/acme/widget/7")
    with pytest.raises(YesMergeError, match="the GitHub App of acme got no token"):
        github.add_comment("acme/widget", 7, "text", CALL_TIMEOUT)
    assert fake.commands == []


def test_a_posted_comment_returns_its_id_and_the_text_that_github_holds(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh('{"id": 9, "body": "Read ~/dev/<private>/app.py"}')
    posted = github.add_comment_as_posted("acme/widget", 7, "text", CALL_TIMEOUT)
    assert posted == PostedComment(id=9, body="Read ~/dev/<private>/app.py")
    assert fake.commands == [
        [
            *("gh", "api", "--method", "POST", "repos/acme/widget/issues/7/comments"),
            *("-f", "body=text", "--jq", "{id: .id, body: .body}"),
        ]
    ]


def test_a_new_issue_carries_its_labels_and_returns_its_number(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh(FILED_ISSUE)
    new = NewIssue(title="Raise the gap", body="**Why:** slow", labels=("tier:human", "cleanup"))
    assert github.create_issue("acme/widget", new, CALL_TIMEOUT) == FiledIssue(
        number=12, author="acme", author_role="OWNER"
    )
    fields = [
        "-f",
        "title=Raise the gap",
        "-f",
        "body=**Why:** slow",
        "-f",
        "labels[]=tier:human",
        "-f",
        "labels[]=cleanup",
    ]
    jq = "{number: .number, author: .user.login, author_role: .author_association}"
    assert fake.commands == [["gh", "api", "--method", "POST", "repos/acme/widget/issues", *fields, "--jq", jq]]


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ({}, "open"),
        ({"state": "closed", "state_reason": "not_planned"}, "closed as not planned"),
        ({"state": "closed", "state_reason": "completed"}, "closed as completed"),
    ],
    ids=["open", "not-planned", "completed"],
)
def test_a_named_item_reads_open_or_how_it_closed(
    fake_gh: Callable[[str], FakeGh], changed: dict[str, str], expected: str
) -> None:
    fields = json.loads(github_sample("issues"))[0][0] | changed
    fake_gh(json.dumps(fields))
    assert github.named_item_state("acme/widget", 878, CALL_TIMEOUT) == expected


def test_a_named_item_that_github_holds_nothing_under_reads_not_on_github(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        raise YesMergeError(f"`{' '.join(command)}` exited 1: gh: Not Found (HTTP 404)")

    monkeypatch.setattr(github, "run", failing)
    assert github.named_item_state("acme/widget", 878, CALL_TIMEOUT) == "not on GitHub"


@pytest.mark.parametrize(
    ("index", "expected"),
    [
        (0, ("open", ("tier:human",), False)),
        (2, ("open", ("tier:human",), True)),
    ],
    ids=["an-issue", "a-pull-request"],
)
def test_an_issue_reads_its_state_its_labels_and_whether_it_is_a_pull_request(
    index: int, expected: tuple[str, tuple[str, ...], bool]
) -> None:
    fields = json.loads(github_sample("issues"))[0][index]
    found = github.parse_issue(json.dumps(fields))
    assert (found.state, found.labels, found.pull_request) == expected
    assert found.sub_issues == NO_SUB_ISSUES
    assert (found.title, found.body) == (fields["title"], fields["body"])


@pytest.mark.parametrize(
    ("index", "changed", "closing"),
    [
        (0, {}, None),
        (0, {"state": "closed", "state_reason": "completed"}, "closed as completed"),
        (0, {"state": "closed", "state_reason": None}, "closed as completed"),
        (0, {"state": "closed", "state_reason": "not_planned"}, "closed as not planned"),
        (0, {"state": "closed", "state_reason": "duplicate"}, "closed as not planned"),
        (2, {}, None),
        (2, {"state": "closed", "pull_request": {"merged_at": "2026-10-02T09:00:00Z"}}, "merged"),
        (2, {"state": "closed", "pull_request": {"merged_at": None}}, "closed without a merge"),
    ],
)
def test_an_issue_or_a_pull_request_reads_how_it_closed(
    index: int, changed: dict[str, object], closing: Closing | None
) -> None:
    fields = json.loads(github_sample("issues"))[0][index] | changed
    assert github.parse_issue(json.dumps(fields)).closing == closing


def test_the_issues_changed_since_a_time_and_the_issues_of_a_label_leave_the_pull_requests_out(
    fake_gh: Callable[[str], FakeGh],
) -> None:
    fake = fake_gh(github_sample("issues"))
    since = datetime(2026, 9, 24, 4, 30, tzinfo=ZoneInfo("Europe/Berlin"))
    listed = github.issues_changed_since("acme/widget", since, CALL_TIMEOUT)
    assert [(issue.number, issue.closed_at) for issue in listed] == [(707, None), (706, None)]
    assert github.issues_with_label("acme/widget", "direction", "closed", CALL_TIMEOUT) == listed
    assert github.sub_issues("acme/widget", 695, CALL_TIMEOUT) == listed
    assert [command[-1] for command in fake.commands] == [
        "repos/acme/widget/issues?state=all&since=2026-09-24T02:30:00Z",
        "repos/acme/widget/issues?state=closed&labels=direction",
        "repos/acme/widget/issues/695/sub_issues",
    ]


@pytest.mark.parametrize(
    ("page_sizes", "whole"),
    [
        ([0], True),
        ([3], True),
        ([100, 4], True),
        ([0, 4], False),
        ([100, 0], False),
        ([60, 4], False),
    ],
    ids=["no-issue", "one-page", "two-pages", "empty-first-page", "empty-last-page", "short-first-page"],
)
def test_a_label_list_is_whole_when_every_page_before_the_last_is_full_and_no_later_page_is_empty(
    page_sizes: list[int], whole: bool
) -> None:
    issue = json.loads(github_sample("issues"))[0][0]
    pages = [[issue | {"number": size * 1000 + index} for index in range(size)] for size in page_sizes]
    answer = github.parse_label_list(json.dumps(pages)).kept
    assert (answer.whole, len(answer.issues)) == (whole, sum(page_sizes))


_LISTED = tuple(github.parse_listed_issues(github_sample("issues")).kept)
_WHOLE = LabelList(issues=_LISTED, whole=True)
_EMPTY = LabelList(issues=(), whole=True)
_MISSING_A_PAGE = LabelList(issues=_LISTED[:1], whole=False)


@pytest.mark.parametrize(
    ("answers", "found"),
    [
        ([_WHOLE], list(_LISTED)),
        ([_EMPTY, _EMPTY, _WHOLE], list(_LISTED)),
        ([_MISSING_A_PAGE, _MISSING_A_PAGE, _WHOLE], list(_LISTED)),
        ([_EMPTY, _EMPTY, _EMPTY], []),
    ],
    ids=["listed-at-once", "listed-after-empty-answers", "listed-after-missing-pages", "no-issue-carries-the-label"],
)
def test_the_list_of_a_label_asks_again_after_an_empty_answer_or_a_missing_page(
    monkeypatch: pytest.MonkeyPatch, answers: list[LabelList], found: list[ListedIssue]
) -> None:
    asked = _answer_label_lists(monkeypatch, answers)
    assert github.issues_with_label("acme/widget", BACKLOG_LABEL, "all", CALL_TIMEOUT) == found
    assert asked == [BACKLOG_LABEL] * len(answers)


def test_the_list_of_a_label_raises_when_a_page_went_missing_and_no_whole_answer_listed_an_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_label_lists(monkeypatch, [_EMPTY, _MISSING_A_PAGE, _EMPTY])
    with pytest.raises(YesMergeError, match="missing page in 1 of 3 tries"):
        github.issues_with_label("acme/widget", BACKLOG_LABEL, "all", CALL_TIMEOUT)


def test_the_backlog_asks_again_after_an_answer_that_misses_a_page(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _answer_label_lists(monkeypatch, [_MISSING_A_PAGE, _WHOLE])
    backlog = github.open_backlog_issues("acme/widget", CALL_TIMEOUT)
    assert ([issue.number for issue in backlog], asked) == ([issue.number for issue in _LISTED], [BACKLOG_LABEL] * 2)


def _answer_label_lists(monkeypatch: pytest.MonkeyPatch, answers: list[LabelList]) -> list[str]:
    """Make `label_list` give `answers` in order, and return the labels it is asked for."""
    remaining = list(answers)
    asked: list[str] = []

    def label_list(repo: str, label: str, state: IssueState, timeout: float) -> LabelList:  # noqa: PLR0913
        asked.append(label)
        return remaining.pop(0)

    monkeypatch.setattr(github, "label_list", label_list)
    return asked


def make_issue_706_a_sub_issue_of_issue_707(pages: Any) -> None:
    pages[0][0]["sub_issues_summary"] = {"total": 3, "completed": 1, "percent_completed": 33}
    pages[0][1]["parent_issue_url"] = f"{pages[0][1]['repository_url']}/issues/707"


def test_a_parent_in_another_repository_is_no_parent() -> None:
    def link_to_another_repository(pages: Any) -> None:
        pages[0][1]["parent_issue_url"] = "https://api.github.com/repos/acme/other/issues/707"

    issues = github.parse_listed_issues(edited_sample("issues", link_to_another_repository)).kept
    assert [issue.parent for issue in issues] == [None, None]


@pytest.mark.parametrize(
    ("parent_url", "outside"),
    [
        ("https://api.github.com/repos/acme/other/issues/707", IssueReference(repo="acme/other", number=707)),
        (None, None),
    ],
    ids=["another-repository", "no-parent"],
)
def test_an_issue_reads_a_parent_in_another_repository(parent_url: str | None, outside: IssueReference | None) -> None:
    fields = json.loads(github_sample("issues"))[0][0] | {"parent_issue_url": parent_url}
    found = github.parse_issue(json.dumps(fields))
    assert (found.parent, found.outside_parent) == (None, outside)


def test_an_issue_reads_a_parent_in_its_own_repository_as_its_parent() -> None:
    fields = json.loads(github_sample("issues"))[0][0]
    fields["parent_issue_url"] = f"{fields['repository_url']}/issues/707"
    found = github.parse_issue(json.dumps(fields))
    assert (found.parent, found.outside_parent) == (707, None)


#: The repository of the issue of the sample `issues`.
_SAMPLE_REPOSITORY = "acme/shop-app"


@pytest.mark.parametrize(
    ("parent_issue_url", "reference", "name"),
    [
        (
            "https://api.github.com/repos/acme/other/issues/707",
            IssueReference(repo="acme/other", number=707),
            "acme/other#707",
        ),
        (
            f"https://api.github.com/repos/{_SAMPLE_REPOSITORY}/issues/707",
            IssueReference(repo=_SAMPLE_REPOSITORY, number=707),
            "#707",
        ),
        (None, None, None),
    ],
    ids=["another-repository", "its-own-repository", "no-parent"],
)
def test_the_parent_reference_of_an_issue_names_the_parent_with_its_repository(
    parent_issue_url: str | None, reference: IssueReference | None, name: str | None
) -> None:
    """The issue's own repository is named in another case too, which GitHub reads as the same name."""
    fields = json.loads(github_sample("issues"))[0][0] | {"parent_issue_url": parent_issue_url}
    found = github.parse_issue(json.dumps(fields)).parent_reference(_SAMPLE_REPOSITORY)
    assert found == reference
    assert (None if found is None else found.name_in(_SAMPLE_REPOSITORY.upper())) == name


def move_issue_707_to_another_repository(pages: Any) -> None:
    """Issue 707 lies in `acme/widget`, while issue 706 stays in `acme/shop-app`."""
    make_issue_706_a_sub_issue_of_issue_707(pages)
    pages[0][0]["repository_url"] = "https://api.github.com/repos/acme/widget"


def test_a_listed_issue_reads_its_repository_and_its_parent_and_an_open_item_its_title_and_sub_issue_count() -> None:
    output = edited_sample("issues", move_issue_707_to_another_repository)
    listed = github.parse_listed_issues(output).kept
    assert [(issue.number, issue.repo, issue.parent, issue.sub_issues) for issue in listed] == [
        (707, "acme/widget", None, SubIssueCount(total=3, closed=1)),
        (706, "acme/shop-app", 707, SubIssueCount(total=0, closed=0)),
    ]
    assert [(item.number, item.title, item.sub_issues) for item in github.parse_open_items(output)] == [
        (707, "Raise the stock monitor gap threshold above the retry delay", SubIssueCount(total=3, closed=1)),
        (706, "Restart the payment worker stuck on one queue", SubIssueCount(total=0, closed=0)),
        (709, "Record the human's rulings on yesmerge merges and review arm", None),
    ]


def pull_request_answer(role: str) -> str:
    """The open PR sample, by an author of `role`."""

    def give_the_author_the_role(pages: Any) -> None:
        _pull_request_node(pages)["authorAssociation"] = role

    return edited_sample("pull_request_open", give_the_author_the_role)


@pytest.mark.parametrize(("role", "trusted"), [("OWNER", True), ("COLLABORATOR", True), ("CONTRIBUTOR", False)])
def test_one_pull_request_reads_its_title_and_its_body_only_from_a_trusted_author(role: str, trusted: bool) -> None:
    sample = _pull_request_node(json.loads(github_sample("pull_request_open")))
    found = github.parse_pull_request(pull_request_answer(role))
    shown = (sample["title"], sample["body"]) if trusted else (github.STRANGER_TEXT, github.STRANGER_TEXT)
    assert ((found.title, found.body), found.labels, found.head_branch) == (
        shown,
        ("tier:human",),
        "review-arm-rulings",
    )


def test_the_sub_issues_keep_a_strangers_issue_with_the_note_in_place_of_its_text() -> None:
    def make_issue_707_a_strangers(pages: Any) -> None:
        pages[0][0]["author_association"] = "NONE"

    found = github.parse_sub_issues(edited_sample("issues", make_issue_707_a_strangers))
    masked = [(issue.number, issue.title, issue.body, issue.closing) for issue in found if issue.number == 707]
    assert masked == [(707, github.STRANGER_TEXT, github.STRANGER_TEXT, None)]
    assert [issue.number for issue in found] == [707, 706]


def test_the_list_of_issues_leaves_out_a_strangers_issue_and_the_open_items_mask_it() -> None:
    def make_issue_707_a_strangers(pages: Any) -> None:
        pages[0][0]["author_association"] = "NONE"

    output = edited_sample("issues", make_issue_707_a_strangers)
    assert [issue.number for issue in github.parse_listed_issues(output).kept] == [706]
    items = [(item.number, item.title == github.STRANGER_TEXT) for item in github.parse_open_items(output)]
    assert items == [(707, True), (706, False), (709, False)]


@pytest.mark.parametrize(
    ("role", "trusted"),
    [("OWNER", True), ("MEMBER", True), ("COLLABORATOR", True), ("CONTRIBUTOR", False), ("NONE", False)],
)
def test_one_issue_reads_its_title_and_its_body_only_from_a_trusted_author(role: str, trusted: bool) -> None:
    fields = json.loads(github_sample("issues"))[0][0] | {"author_association": role}
    found = github.parse_issue(json.dumps(fields))
    shown = (fields["title"], fields["body"]) if trusted else (github.STRANGER_TEXT, github.STRANGER_TEXT)
    assert ((found.title, found.body), found.labels) == (shown, ("tier:human",))


def test_a_new_issue_with_a_parent_becomes_its_sub_issue(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh(FILED_ISSUE)
    github.create_issue("acme/widget", NewIssue(title="a title", body="a body", labels=(), parent=7), CALL_TIMEOUT)
    assert fake.commands[1] == ["gh", "issue", "edit", "12", "--repo", "acme/widget", "--parent", "7"]


def test_a_failed_sub_issue_link_names_the_issue_that_was_filed(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        if command[1] == "issue":
            raise YesMergeError("`gh issue edit` exited 1: not found")
        return FILED_ISSUE

    monkeypatch.setattr(github, "run", answer)
    new = NewIssue(title="a title", body="a body", labels=(), parent=7)
    with pytest.raises(YesMergeError, match="filed #12, but did not make it a sub-issue of #7"):
        github.create_issue("acme/widget", new, CALL_TIMEOUT)


def test_the_branches_are_asked_once_each_in_one_call(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh(github_sample("branches"))
    names = ["dev-infra-repo", "master", "dev-infra-repo", "yesmerge-no-such-branch"]
    assert list(github.branches("acme/widget", names, CALL_TIMEOUT)) == [
        "dev-infra-repo",
        "master",
        "yesmerge-no-such-branch",
    ]
    (command,) = fake.commands
    assert command[:5] == ["gh", "api", "graphql", "--paginate", "--slurp"]
    assert command[7:11] == ["-f", "owner=acme", "-f", "name=widget"]
    assert command[-4:] == ["-f", "branch2=yesmerge-no-such-branch", "-f", "ref2=refs/heads/yesmerge-no-such-branch"]


def test_no_branches_make_no_call(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh("")
    assert github.branches("acme/widget", [], CALL_TIMEOUT) == {}
    assert fake.commands == []


def test_a_merge_names_the_expected_head_and_returns_the_merge_commit(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh('{"sha": "5e1f", "merged": true, "message": "Pull Request successfully merged"}')
    assert github.merge("acme/widget", 7, "a1b2", CALL_TIMEOUT) == "5e1f"
    assert fake.commands == [
        [
            "gh",
            "api",
            "--method",
            "PUT",
            "repos/acme/widget/pulls/7/merge",
            "-f",
            "sha=a1b2",
            "-f",
            "merge_method=merge",
        ]
    ]


@pytest.mark.parametrize(
    ("read", "output", "command"),
    [
        (lambda: github.files("acme/widget", 7, CALL_TIMEOUT), "[[{}]]", "`gh api --method GET"),
        (lambda: github.pull_request("acme/widget", 7, CALL_TIMEOUT), "not json", "`gh api graphql"),
        (lambda: github.open_pull_requests("acme/widget", CALL_TIMEOUT), '[{"data": null}]', "`gh api graphql"),
    ],
    ids=["missing-field", "not-json", "null-object"],
)
def test_an_answer_of_another_shape_raises_an_error_that_names_the_command(  # noqa: PLR0913
    fake_gh: Callable[[str], FakeGh], read: Callable[[], object], output: str, command: str
) -> None:
    fake_gh(output)
    with pytest.raises(YesMergeError, match="printed what this YesMerge cannot read") as refusal:
        read()
    assert str(refusal.value).startswith(command)


def pull_request(state: PullRequestState, mergeable: Mergeable) -> PullRequest:
    return github.parse_pull_request(github_sample("pull_request_open")).model_copy(
        update={"state": state, "mergeable": mergeable}
    )


@pytest.mark.parametrize(
    ("answers", "reads", "settled"),
    [
        ([("OPEN", "MERGEABLE")], 1, "MERGEABLE"),
        ([("OPEN", "CONFLICTING")], 1, "CONFLICTING"),
        ([("OPEN", "UNKNOWN"), ("OPEN", "MERGEABLE")], 2, "MERGEABLE"),
        ([("OPEN", "UNKNOWN")] * 4, github.MERGEABILITY_TRIES, "UNKNOWN"),
        ([("MERGED", "UNKNOWN")], 1, "UNKNOWN"),
        ([("CLOSED", "UNKNOWN")], 1, "UNKNOWN"),
    ],
    ids=["mergeable", "conflicting", "settles-on-the-second-try", "never-settles", "merged", "closed"],
)
def test_mergeability_asks_again_only_while_an_open_pull_request_is_unknown(
    answers: list[tuple[PullRequestState, Mergeable]], reads: int, settled: str
) -> None:
    remaining = [pull_request(state, mergeable) for state, mergeable in answers]
    waits: list[float] = []
    answer = github.settle_mergeability(lambda: remaining.pop(0), waits.append)
    assert (answer.mergeable, len(answers) - len(remaining), waits) == (
        settled,
        reads,
        [github.MERGEABILITY_WAIT_SECONDS] * (reads - 1),
    )


def trusted_numbers(route: str) -> list[int]:
    """The sorted numbers of every item of the REST list at `route` whose author is trusted, as
    `gh api` reads them directly."""
    roles = ",".join(f'"{role}"' for role in sorted(github.TRUSTED_AUTHOR_ROLES))
    query = f".[] | select(.author_association | IN({roles})) | .number"
    return sorted(int(line) for line in gh("api", "--paginate", f"{route}&per_page=100", "--jq", query).split())


def gh(*arguments: str) -> str:
    """`gh` run directly, as the contract tests compare with it. A failure names gh's standard error,
    which `yesmerge health contract-tests` reads for a lost connection."""
    return run(["gh", *arguments], CALL_TIMEOUT)


@pytest.mark.contract
def test_the_repository_name_is_github_s_spelling() -> None:
    assert github.repository_name(LIVE_REPO.upper(), CALL_TIMEOUT) == LIVE_REPO


@pytest.mark.contract
def test_a_repository_gh_cannot_read_raises_an_error_that_names_the_command() -> None:
    with pytest.raises(YesMergeError, match="`gh repo view msoikis/devcycle-no-such-repository"):
        github.repository_name("msoikis/devcycle-no-such-repository", CALL_TIMEOUT)


@pytest.mark.contract
def test_the_open_pull_requests_match_the_rest_list_of_the_trusted_authors() -> None:
    answer = github.open_pull_requests(LIVE_REPO, CALL_TIMEOUT)
    listed = trusted_numbers(f"repos/{LIVE_REPO}/pulls?state=open")
    assert sorted(pr.number for pr in answer.pull_requests) == listed
    assert answer.default_branch == gh(
        "repo", "view", LIVE_REPO, "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name"
    )


@pytest.mark.contract
def test_a_merged_pull_request_and_its_mergeability_read_its_merge() -> None:
    for answer in (
        github.pull_request(LIVE_REPO, LIVE_MERGED_PR, CALL_TIMEOUT),
        github.mergeability(LIVE_REPO, LIVE_MERGED_PR, CALL_TIMEOUT),
    ):
        assert (answer.state, answer.merge_sha, answer.head_branch, answer.author, answer.author_role) == (
            "MERGED",
            LIVE_MERGED_PR_COMMIT,
            LIVE_MERGED_PR_BRANCH,
            "msoikis",
            "OWNER",
        )


@pytest.mark.contract
def test_the_closing_pull_request_of_the_issue_of_a_merged_branch_is_the_merged_pull_request() -> None:
    issue = int(LIVE_MERGED_PR_BRANCH.removeprefix("backlog/"))
    assert github.closing_pull_request(LIVE_REPO, issue, CALL_TIMEOUT) == LIVE_MERGED_PR


@pytest.mark.contract
def test_the_pull_requests_closed_since_its_merge_day_hold_a_merged_one() -> None:
    closed = {
        pr.number: pr
        for pr in github.pull_requests_closed_since(LIVE_REPO, LIVE_MERGED_PR_MERGED_AT.date(), CALL_TIMEOUT)
    }
    merged = closed[LIVE_MERGED_PR]
    assert (merged.head_branch, merged.merged_at) == (LIVE_MERGED_PR_BRANCH, LIVE_MERGED_PR_MERGED_AT)


@pytest.mark.contract
def test_the_files_and_the_diff_match_gh_pr_view() -> None:
    paths = [file.path for file in github.files(LIVE_REPO, LIVE_MERGED_PR, CALL_TIMEOUT)]
    assert paths == json.loads(
        gh("pr", "view", str(LIVE_MERGED_PR), "--repo", LIVE_REPO, "--json", "files", "--jq", "[.files[].path]")
    )
    changed = github.diff(LIVE_REPO, LIVE_MERGED_PR, CALL_TIMEOUT)
    assert all(f"diff --git a/{path} b/{path}" in changed for path in paths)


@pytest.mark.contract
def test_the_comparison_of_a_merged_pull_request_holds_its_files() -> None:
    comparison = github.compare(LIVE_REPO, LIVE_MERGED_PR_BASE, LIVE_MERGED_PR_HEAD, CALL_TIMEOUT)
    assert comparison.merge_base == LIVE_MERGED_PR_BASE
    assert list(comparison.paths) == [file.path for file in github.files(LIVE_REPO, LIVE_MERGED_PR, CALL_TIMEOUT)]


@pytest.mark.contract
def test_the_review_threads_of_a_merged_pull_request_are_resolved() -> None:
    threads = github.review_threads(LIVE_REPO, LIVE_MERGED_PR, CALL_TIMEOUT)
    assert threads and all(thread.resolved and thread.first_comment for thread in threads)
    assert all(thread.trusted_comment_count >= 1 for thread in threads)


@pytest.mark.contract
def test_the_reviews_of_a_commented_pull_request_hold_its_review_with_a_text() -> None:
    reviews = github.pull_request_reviews(LIVE_REPO, LIVE_COMMENTED_PR, CALL_TIMEOUT)
    answer = json.loads(gh("api", f"repos/{LIVE_REPO}/pulls/{LIVE_COMMENTED_PR}/reviews/{LIVE_REVIEW_WITH_TEXT}"))
    (review,) = reviews
    expected = {
        "id": LIVE_REVIEW_WITH_TEXT,
        "body": answer["body"],
        "author": answer["user"]["login"],
        "created_at": datetime.fromisoformat(answer["submitted_at"]),
    }
    # Names the fields that differ, so that no review text reaches the health log of the contract tests.
    assert answer["body"]
    assert [field for field, value in expected.items() if getattr(review, field) != value] == []


@pytest.mark.contract
def test_the_branches_say_which_exist() -> None:
    found = github.branches(LIVE_REPO, ["main", "yesmerge-no-such-branch"], CALL_TIMEOUT)
    assert (found["main"].exists, found["yesmerge-no-such-branch"].exists) == (True, False)


@pytest.mark.contract
def test_the_backlog_issues_match_the_rest_list_of_the_trusted_authors() -> None:
    marked = trusted_numbers(f"repos/{LIVE_REPO}/issues?state=open&labels={BACKLOG_LABEL}")
    pull_requests = trusted_numbers(f"repos/{LIVE_REPO}/pulls?state=open")
    issues = [number for number in marked if number not in pull_requests]
    assert sorted(issue.number for issue in github.open_backlog_issues(LIVE_REPO, CALL_TIMEOUT)) == issues


@pytest.mark.contract
def test_the_changed_texts_hold_the_newest_issue_conversation_comment_and_review_comment() -> None:
    register_app()
    lists = ("issues?state=all&", "issues/comments?", "pulls/comments?")
    newest = [
        next(
            item
            for item in json.loads(gh("api", f"repos/{LIVE_REPO}/{path}sort=updated&direction=desc&per_page=100"))
            if github.trusted_author(item["author_association"], item["user"]["login"])
        )
        for path in lists
    ]
    since = min(datetime.fromisoformat(item["updated_at"]) for item in newest)
    places = {text.place for text in github.texts_changed_since(LIVE_REPO, since, CALL_TIMEOUT)}
    assert {item["html_url"] for item in newest} <= places


@pytest.mark.contract
def test_an_issue_and_a_pull_request_read_as_issues() -> None:
    (backlog_item, *_) = github.open_backlog_issues(LIVE_REPO, CALL_TIMEOUT)
    found = github.issue(LIVE_REPO, backlog_item.number, CALL_TIMEOUT)
    assert (found.state, found.labels, found.pull_request) == ("open", backlog_item.labels, False)
    assert github.issue(LIVE_REPO, LIVE_MERGED_PR, CALL_TIMEOUT).pull_request


@pytest.mark.contract
def test_the_comments_by_marker_all_start_with_the_marker() -> None:
    found = github.comments_by_marker(LIVE_REPO, LIVE_COMMENTED_PR, SUMMARY_MARKER, CALL_TIMEOUT)
    assert found and all(comment.body.startswith(SUMMARY_MARKER) for comment in found)


@pytest.mark.contract
def test_the_comments_of_a_reviewed_pr_hold_its_findings_and_replies() -> None:
    comments = github.pull_request_comments(LIVE_REPO, LIVE_COMMENTED_PR, CALL_TIMEOUT)
    assert {comment.id for comment in comments.on_diff} >= LIVE_DIFF_COMMENTS
    assert any(comment.id == LIVE_SUMMARY_COMMENT for comment in comments.conversation)


@pytest.mark.contract
def test_the_tier_labels_exist() -> None:
    assert {f"{TIER_LABEL_PREFIX}{tier}" for tier in get_args(Tier)} <= {
        label.name for label in github.labels(LIVE_REPO, CALL_TIMEOUT)
    }


def test_the_label_calls_read_the_labels_and_edit_a_label(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh('[[{"name": "tier:human", "color": "b3322e", "description": null}]]')
    assert github.labels("acme/widget", CALL_TIMEOUT) == [Label(name="tier:human", color="B3322E", description="")]
    human = Label(name="tier:human", color="B3322E", description="Human approves the merge")
    github.edit_label("acme/widget", "tier:human", human, CALL_TIMEOUT)
    rest = ["gh", "api", "--method", "GET", "--paginate", "--slurp", "-f", "per_page=100"]
    assert fake.commands == [
        [*rest, "repos/acme/widget/labels"],
        ["gh", "label", "edit", "tier:human", "--repo", "acme/widget", "--name", "tier:human"]
        + ["--color", "B3322E", "--description", "Human approves the merge"],
    ]


def test_a_label_create_passes_force_so_that_an_existing_label_is_updated(fake_gh: Callable[[str], FakeGh]) -> None:
    fake = fake_gh("")
    github.create_label(
        "acme/widget", Label(name="backlog", color="5319E7", description="A backlog issue"), CALL_TIMEOUT
    )
    assert fake.commands == [
        ["gh", "label", "create", "backlog", "--repo", "acme/widget", "--color", "5319E7"]
        + ["--description", "A backlog issue", "--force"],
    ]


def test_an_issue_reads_when_it_closed() -> None:
    fields = json.loads(github_sample("issues"))[0][0]
    closed = fields | {"state": "closed", "state_reason": "completed", "closed_at": "2026-10-02T09:00:00Z"}
    assert github.parse_issue(json.dumps(closed)).closed_at == datetime(2026, 10, 2, 9, 0, tzinfo=UTC)
    assert github.parse_issue(json.dumps(fields | {"closed_at": None})).closed_at is None


@pytest.mark.parametrize(
    ("output", "version"),
    [
        ("gh version 2.96.0 (2026-07-02)\nhttps://github.com/cli/cli/releases/tag/v2.96.0", (2, 96, 0)),
        ("gh version 2.45.0 (2024-03-04)", (2, 45, 0)),
        ("gh version 2.108.1-3-gabcdef (2026-12-01)", (2, 108, 1)),
    ],
    ids=["release", "ubuntu-24.04", "build-past-a-tag"],
)
def test_parse_version_reads_the_first_line_of_gh_version(output: str, version: github.GhVersion) -> None:
    assert github.parse_version(output) == version


@pytest.mark.parametrize("output", ["gh version DEV", ""], ids=["build-without-a-tag", "empty"])
def test_parse_version_refuses_an_output_without_a_version(output: str) -> None:
    with pytest.raises(YesMergeError, match="printed no version"):
        github.parse_version(output)


def test_the_oldest_gh_version_sorts_below_a_newer_minor_number() -> None:
    assert github.OLDEST_GH_VERSION < (2, 108, 0)
    assert github.shown_version(github.OLDEST_GH_VERSION) == "2.94.0"


def _logged_drops() -> list[dict[str, Any]]:
    """Each line of the log of dropped GitHub items, without its time."""
    return _logged_lines(DROPPED_GITHUB_ITEMS_LOG)


def _logged_lines(log_name: str) -> list[dict[str, Any]]:
    """Each line of the log `log_name`, without its time."""
    paths = sorted(log_folder().glob(f"{log_name}-*.jsonl"))
    lines = [json.loads(text) for path in paths for text in path.read_text(encoding="utf-8").splitlines()]
    return [{key: value for key, value in line.items() if key != "at"} for line in lines]


def _first_rest_item_by_a_stranger(pages: Any) -> None:
    pages[0][0] |= {"author_association": "CONTRIBUTOR", "user": {"login": "stranger"}}


def _first_thread_by_a_stranger(pages: Any) -> None:
    first = pages[0]["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"][0]["comments"]["nodes"][0]
    first |= {"authorAssociation": "CONTRIBUTOR", "author": {"__typename": "User", "login": "stranger"}}


@pytest.mark.parametrize(
    ("read", "sample", "make_a_stranger", "dropped_id"),
    [
        (github.conversation_comments, "comments", _first_rest_item_by_a_stranger, 5822091725),
        (github.diff_comments, "diff_comments", _first_rest_item_by_a_stranger, 4056221652),
        (github.pull_request_reviews, "pull_request_reviews", _first_rest_item_by_a_stranger, 5309175361),
        (github.review_threads, "review_threads", _first_thread_by_a_stranger, 2381236842),
    ],
    ids=["conversation", "diff", "reviews", "threads"],
)
def test_each_read_logs_each_item_it_drops_by_ids_login_and_role_without_its_text(  # noqa: PLR0913 -- one object of the four columns would hide the parametrize table
    fake_gh: Callable[[str], FakeGh],
    read: Callable[[str, int, float], Sequence[Any]],
    sample: str,
    make_a_stranger: Callable[[Any], None],
    dropped_id: int,
) -> None:
    fake_gh(edited_sample(sample, make_a_stranger))
    kept = read("acme/widget", COMMENTED_PR, CALL_TIMEOUT)
    assert dropped_id not in {getattr(item, "id", None) for item in kept}
    name = read.__name__
    assert _logged_drops() == [
        {
            "level": "WARNING",
            "repo": "acme/widget",
            "number": COMMENTED_PR,
            "read": name,
            "id": dropped_id,
            "author": "stranger",
            "author_role": "CONTRIBUTOR",
            "message": f"{name} dropped an item by a CONTRIBUTOR",
        }
    ]


def _first_open_pull_request_by_a_stranger(pages: Any) -> None:
    node = pages[0]["data"]["repository"]["pullRequests"]["nodes"][0]
    node |= {"authorAssociation": "CONTRIBUTOR", "author": {"__typename": "User", "login": "stranger"}}


def _branch_pull_request_by_a_stranger(pages: Any) -> None:
    node = pages[0]["data"]["repository"]["pulls0"]["nodes"][0]
    node |= {"authorAssociation": "CONTRIBUTOR", "author": {"__typename": "User", "login": "stranger"}}


#: Each list of a repository's issues or PRs that drops a stranger's item: the read's name, its call, its
#: sample, the edit that makes the sample's first item a stranger's, and the number of that item.
_LIST_DROPS = [
    (
        "issues_changed_since",
        lambda: github.issues_changed_since("acme/widget", datetime(2026, 9, 1, tzinfo=UTC), CALL_TIMEOUT),
        "issues",
        _first_rest_item_by_a_stranger,
        707,
    ),
    (
        "label_list",
        lambda: github.label_list("acme/widget", BACKLOG_LABEL, "open", CALL_TIMEOUT),
        "issues",
        _first_rest_item_by_a_stranger,
        707,
    ),
    (
        "open_pull_requests",
        lambda: github.open_pull_requests("acme/widget", CALL_TIMEOUT),
        "open_pull_requests",
        _first_open_pull_request_by_a_stranger,
        495,
    ),
    (
        "branches",
        lambda: github.branches("acme/widget", ["dev-infra-repo"], CALL_TIMEOUT),
        "branches",
        _branch_pull_request_by_a_stranger,
        708,
    ),
]


@pytest.mark.parametrize("case", _LIST_DROPS, ids=[case[0] for case in _LIST_DROPS])
def test_each_list_of_the_repository_logs_each_issue_or_pull_request_it_drops_by_its_number(
    fake_gh: Callable[[str], FakeGh], case: tuple[str, Callable[[], object], str, Callable[[Any], None], int]
) -> None:
    name, read, sample, make_a_stranger, dropped_number = case
    fake_gh(edited_sample(sample, make_a_stranger))
    read()
    assert [
        (line["read"], line["number"], line["id"], line["author"], line["author_role"]) for line in _logged_drops()
    ] == [(name, None, dropped_number, "stranger", "CONTRIBUTOR")]


def test_a_read_that_drops_nothing_logs_nothing(fake_gh: Callable[[str], FakeGh]) -> None:
    fake_gh(github_sample("comments"))
    assert len(github.conversation_comments("acme/widget", COMMENTED_PR, CALL_TIMEOUT)) == 2
    assert _logged_drops() == []


def test_a_log_that_cannot_be_written_is_printed_and_the_read_goes_on(
    fake_gh: Callable[[str], FakeGh], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def full_disk(*arguments: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(dropped_github_items, "append_log_line", full_disk)
    fake_gh(edited_sample("comments", _first_rest_item_by_a_stranger))
    assert [comment.id for comment in github.conversation_comments("acme/widget", COMMENTED_PR, CALL_TIMEOUT)] == [
        5822357379
    ]
    assert "the log of dropped GitHub items could not be written: [Errno 28]" in capsys.readouterr().err


def test_an_issue_and_a_listed_issue_carry_the_login_and_the_role_of_their_author() -> None:
    listed = github.parse_listed_issues(github_sample("issues")).kept
    assert {(issue.author, issue.author_role) for issue in listed} == {("acme", "OWNER")}
    fields = json.loads(github_sample("issues"))[0][0] | {
        "user": {"login": "stranger"},
        "author_association": "NONE",
    }
    found = github.parse_issue(json.dumps(fields))
    assert (found.author, found.author_role) == ("stranger", "NONE")


#: A private name of the test's names file, which the file holds in lowercase.
PRIVATE_NAME = "Hushproject"
#: The read of the visibility of `acme/widget`.
VISIBILITY_READ = ["gh", "api", "repos/acme/widget", "--jq", ".private"]


class FakeRepository:
    """Stands in for the command runner of `origins.github`: answers the read of the visibility of
    `acme/widget` with `private`, and each other command with `answer`."""

    def __init__(self, private: bool, answer: str) -> None:
        self.private = private
        self.answer = answer
        self.commands: list[list[str]] = []

    def __call__(self, command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        self.commands.append(list(command))
        return f"{json.dumps(self.private)}\n" if list(command) == VISIBILITY_READ else self.answer


def _leaking_text() -> str:
    """A text that holds the home folder and the private name."""
    return f"Read {Path.home().as_posix()}/dev/{PRIVATE_NAME.upper()}/app.py"


def _name_alias() -> str:
    """The alias of the private name under the key of the test's machine."""
    return next(
        term.alias
        for term in private_text.with_name_aliases(private_text.machine_terms())
        if term.text == PRIVATE_NAME.lower()
    )


def _fake_repository(monkeypatch: pytest.MonkeyPatch, private: bool, answer: str) -> FakeRepository:  # noqa: FBT001
    """Install the fake runner, and write the private name into the test's names file."""
    private_text.NAMES_FILE.write_text(f"# The private projects.\n{PRIVATE_NAME.lower()}\n", encoding="utf-8")
    fake = FakeRepository(private, answer)
    monkeypatch.setattr(github, "run", fake)
    return fake


#: Each write of a text: the call with the text, the answer of gh, the name of the write and its target.
_TEXT_WRITE_CASES: list[tuple[Callable[[str], object], str, str, int | None]] = [
    (
        lambda text: github.create_issue("acme/widget", NewIssue(title=text, body=text, labels=()), CALL_TIMEOUT),
        FILED_ISSUE,
        "create_issue",
        None,
    ),
    (lambda text: github.edit_issue_body("acme/widget", 7, text, CALL_TIMEOUT), "", "edit_issue_body", 7),
    (lambda text: github.add_comment("acme/widget", 7, text, CALL_TIMEOUT), "https://x/7", "add_comment", 7),
    (
        lambda text: github.add_comment_as_posted("acme/widget", 7, text, CALL_TIMEOUT),
        '{"id": 9, "body": "x"}',
        "add_comment",
        7,
    ),
    (lambda text: github.edit_comment("acme/widget", 41, text, CALL_TIMEOUT), "", "edit_comment", 41),
    (
        lambda text: github.add_line_comment(
            "acme/widget", 7, LineComment(path="app/a.py", line=9, commit="c0ffee", body=text), CALL_TIMEOUT
        ),
        "https://x/7#r1",
        "add_line_comment",
        7,
    ),
]
TEXT_WRITES = pytest.mark.parametrize(
    ("write", "answer", "name", "target"),
    _TEXT_WRITE_CASES,
    ids=["create-issue", "edit-issue-body", "add-comment", "add-comment-as-posted", "edit-comment", "add-line-comment"],
)


@TEXT_WRITES
def test_a_write_to_a_public_repository_masks_the_home_folder_and_each_private_name(  # noqa: PLR0913 -- the fixture and the case
    monkeypatch: pytest.MonkeyPatch, write: Callable[[str], object], answer: str, name: str, target: int | None
) -> None:
    fake = _fake_repository(monkeypatch, private=False, answer=answer)

    write(_leaking_text())

    read, posted = fake.commands
    assert read == VISIBILITY_READ
    texts = [option.partition("=")[2] for option in posted if option.startswith(("title=", "body="))]
    assert texts and set(texts) == {f"Read ~/dev/{_name_alias()}/app.py"}
    labels = ["name 2 of the names file", "the home folder"]
    assert _logged_lines(MASKED_GITHUB_TEXTS_LOG) == [
        {
            "level": "WARNING",
            "repo": "acme/widget",
            "write": name,
            "target": target,
            "terms": labels,
            "message": f"{name} masked {', '.join(labels)}",
        }
    ]


@TEXT_WRITES
def test_a_write_to_a_private_repository_posts_its_text_as_it_was(  # noqa: PLR0913 -- the fixture and the case
    monkeypatch: pytest.MonkeyPatch, write: Callable[[str], object], answer: str, name: str, target: int | None
) -> None:
    fake = _fake_repository(monkeypatch, private=True, answer=answer)

    write(_leaking_text())

    read, posted = fake.commands
    assert read == VISIBILITY_READ
    assert f"body={_leaking_text()}" in posted
    assert _logged_lines(MASKED_GITHUB_TEXTS_LOG) == []


def test_a_clean_text_is_posted_without_a_read_of_the_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_repository(monkeypatch, private=False, answer="https://x/7")

    github.add_comment("acme/widget", 7, f"Read ~/dev/{PRIVATE_NAME[:4]}/app.py", CALL_TIMEOUT)

    (posted,) = fake.commands
    assert f"body=Read ~/dev/{PRIVATE_NAME[:4]}/app.py" in posted


def test_a_masked_write_whose_log_cannot_be_written_prints_the_failure_and_posts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def full_disk(*arguments: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(masked_github_texts, "append_log_line", full_disk)
    fake = _fake_repository(monkeypatch, private=False, answer="https://x/7")

    github.add_comment("acme/widget", 7, _leaking_text(), CALL_TIMEOUT)

    assert f"body=Read ~/dev/{_name_alias()}/app.py" in fake.commands[-1]
    assert "the log of masked GitHub texts could not be written: [Errno 28]" in capsys.readouterr().err


#: A text that holds a made-up GitHub token, built at run time, so that no secret scan of a push reads
#: this file as a real token.
SECRET_TEXT = f"gh: HTTP 401, Authorization: token ghp_{'a1B2' * 9}"


@TEXT_WRITES
def test_a_write_to_a_public_repository_whose_text_holds_a_secret_posts_nothing(  # noqa: PLR0913 -- the fixture and the case
    monkeypatch: pytest.MonkeyPatch, write: Callable[[str], object], answer: str, name: str, target: int | None
) -> None:
    fake = _fake_repository(monkeypatch, private=False, answer=answer)

    with pytest.raises(github.SecretRefusedError) as refusal:
        write(SECRET_TEXT)

    assert fake.commands == [VISIBILITY_READ]
    assert str(refusal.value) == (
        f"{name} posts nothing to the public repository acme/widget, because its text holds a GitHub token, "
        "the value of an Authorization header. Remove the secret from the text."
    )


def test_a_write_to_a_public_repository_whose_text_holds_the_value_of_a_secret_of_the_machine_posts_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The test's machine config folder is `tmp_path`, so the notices file is its `notices.env`."""
    topic = f"https://ntfy.example/{'a1B2' * 4}"
    (tmp_path / "notices.env").write_text(f"NTFY_TOPIC_URL={topic}\n", encoding="utf-8")
    fake = _fake_repository(monkeypatch, private=False, answer="https://x/7")

    with pytest.raises(github.SecretRefusedError) as refusal:
        github.add_comment("acme/widget", 7, f"notice failed: POST {topic.upper()}?x=1", CALL_TIMEOUT)

    assert fake.commands == [VISIBILITY_READ]
    assert str(refusal.value) == (
        "add_comment posts nothing to the public repository acme/widget, because its text holds "
        "the value of NTFY_TOPIC_URL. Remove the secret from the text."
    )


def test_a_write_to_a_private_repository_posts_a_secret_as_it_was_after_one_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_repository(monkeypatch, private=True, answer="https://x/7")
    text = f"{SECRET_TEXT} in {_leaking_text()}"

    github.add_comment("acme/widget", 7, text, CALL_TIMEOUT)

    read, posted = fake.commands
    assert read == VISIBILITY_READ
    assert f"body={text}" in posted


def _listed_text(page: str, route: str, **fields: object) -> dict[str, object]:
    """An item of a REST list by an owner, unless `fields` gives another role."""
    owner = {"id": 5, "user": {"login": "ann"}, "author_association": "OWNER", "body": None}
    return owner | {"html_url": f"https://github.com/acme/widget/{page}", "url": f"https://x/{route}"} | fields


def test_the_changed_texts_hold_each_list_and_the_review_summaries_of_each_changed_pr_by_a_trusted_author(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    review = _listed_text("", "", id=6, state="COMMENTED", body="A summary", submitted_at="2026-12-17T07:00:00Z")
    stranger = {"author_association": "NONE", "body": "A stranger's text"}
    pages = {
        "issues?state=all&": [
            _listed_text("issues/7", "issues/7", title="A title"),
            _listed_text("pull/8", "issues/8", title="A PR", number=8, pull_request={}),
            _listed_text("pull/9", "issues/9", title="A stranger's PR", number=9, pull_request={}, **stranger),
        ],
        "issues/comments?": [_listed_text("pull/8#issuecomment-9", "issues/comments/9", body="A comment")],
        "pulls/comments?": [_listed_text("pull/8#discussion_r4", "pulls/comments/4", **stranger)],
        "pulls/8/reviews": [review | stranger],
        "pulls/9/reviews": [review],
    }
    paths: list[str] = []

    def answer(command: Sequence[str], *_arguments: object, **_options: object) -> str:
        paths.append(command[-1].removeprefix("repos/acme/widget/"))
        return json.dumps([pages[paths[-1].split("since=")[0]]])

    monkeypatch.setattr(github, "run", answer)

    texts = github.texts_changed_since("acme/widget", datetime(2026, 12, 17, 6, 30, 15, 500, tzinfo=UTC), CALL_TIMEOUT)

    assert [(text.kind, text.texts, text.route) for text in texts] == [
        ("issue", ("A title",), "https://x/issues/7"),
        ("PR", ("A PR",), "https://x/issues/8"),
        ("comment", ("A comment",), "https://x/issues/comments/9"),
        ("review summary", ("A summary",), "repos/acme/widget/pulls/9/reviews/6"),
    ]
    assert texts[-1].place == "https://github.com/acme/widget/pull/9#pullrequestreview-6"
    assert paths[:3] == [
        "issues?state=all&since=2026-12-17T06:30:15Z",
        "issues/comments?since=2026-12-17T06:30:15Z",
        "pulls/comments?since=2026-12-17T06:30:15Z",
    ]
    assert sorted(paths[3:]) == ["pulls/8/reviews", "pulls/9/reviews"]


@pytest.mark.parametrize(
    ("page", "method"), [("issues/7", "PATCH"), ("pull/8#pullrequestreview-6", "PUT")], ids=["issue", "review"]
)
def test_the_edit_of_a_posted_text_sends_only_the_parts_that_it_holds(
    fake_gh: Callable[[str], FakeGh], page: str, method: str
) -> None:
    fake = fake_gh("{}")
    text = PostedText(place=f"https://github.com/acme/widget/{page}", route="the/route", author="ann", body="New")

    github.edit_posted_text("acme/widget", text, CALL_TIMEOUT)

    assert fake.commands == [["gh", "api", "--method", method, "the/route", "-f", "body=New"]]
