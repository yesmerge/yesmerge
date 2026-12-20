"""The place of a recorded finding, read from its comment URL and its comment."""

import pytest

from yesmerge.domain.finding_places import CommentAddress, comment_address, place_of_comment
from yesmerge.domain.review_launch import CLAUDE_IDENTITY, REUSE_TAG, ReviewerFinding, comment_body
from yesmerge.models.github import Comment, DiffComment

PULL_REQUEST = "https://github.com/msoikis/devcycle/pull/2184"


def diff_comment(original_line: int | None) -> DiffComment:
    return DiffComment.model_validate(
        {
            "id": 4572281281,
            "html_url": f"{PULL_REQUEST}#discussion_r4572281281",
            "path": "src/yesmerge/cli/review.py",
            "line": 463,
            "original_line": original_line,
            "body": "[Codex] **nit** text",
            "user": {"login": "msoikis"},
            "author_association": "OWNER",
            "created_at": "2026-11-14T10:00:00Z",
        }
    )


def conversation_comment(body: str) -> Comment:
    return Comment.model_validate(
        {
            "id": 6855992200,
            "html_url": f"{PULL_REQUEST}#issuecomment-6855992200",
            "body": body,
            "user": {"login": "msoikis"},
            "author_association": "OWNER",
            "created_at": "2026-11-14T10:00:00Z",
        }
    )


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            f"{PULL_REQUEST}#discussion_r4572281281",
            CommentAddress(repo="msoikis/devcycle", pr=2184, kind="diff", comment_id=4572281281),
        ),
        (
            f"{PULL_REQUEST}#issuecomment-6855992200",
            CommentAddress(repo="msoikis/devcycle", pr=2184, kind="conversation", comment_id=6855992200),
        ),
        (f"{PULL_REQUEST}#pullrequestreview-5333232776", None),
        (f"{PULL_REQUEST}#issuecomment-round2-browser", None),
        ("https://example.com/msoikis/devcycle/pull/2184#discussion_r4572281281", None),
    ],
    ids=["diff", "conversation", "whole-review", "made-up-id", "other-host"],
)
def test_a_comment_url_names_its_repository_its_pr_and_its_comment(url: str, expected: CommentAddress | None) -> None:
    assert comment_address(url) == expected


@pytest.mark.parametrize(
    ("comment", "expected"),
    [
        (diff_comment(455), ("src/yesmerge/cli/review.py", 455)),
        (diff_comment(None), ("src/yesmerge/cli/review.py", None)),
        (conversation_comment(f"{CLAUDE_IDENTITY} `tests/conftest.py:116` **nit**"), ("tests/conftest.py", 116)),
        (conversation_comment("[Codex] `README.md:9` **must-fix** text"), ("README.md", 9)),
        (
            conversation_comment(f"{REUSE_TAG} `src/yesmerge/store/usage.py:272` **nit**"),
            ("src/yesmerge/store/usage.py", 272),
        ),
        (conversation_comment("[Claude] **must-fix** — stale comment, `scripts/policy.py:7` (outside the diff)"), None),
        (conversation_comment("[Claude] `src/yesmerge/cli/usage.py:136-137` **nit**"), None),
    ],
    ids=[
        "diff-line-at-posting",
        "diff-whole-file",
        "conversation-claude",
        "conversation-codex",
        "conversation-reuse",
        "conversation-free-text",
        "conversation-line-range",
    ],
)
def test_a_comment_gives_the_place_of_its_finding(
    comment: Comment | DiffComment, expected: tuple[str, int | None] | None
) -> None:
    assert place_of_comment(comment) == expected


def test_the_place_of_a_conversation_comment_is_the_place_that_the_launch_wrote_into_it() -> None:
    finding = ReviewerFinding(path="src/yesmerge/store/reviews.py", line=46, body="[Claude] **nit** text")
    body = comment_body(finding, in_conversation=True)
    assert place_of_comment(conversation_comment(body)) == ("src/yesmerge/store/reviews.py", 46)
