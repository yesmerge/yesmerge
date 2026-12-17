"""The pure parts of the reviews: the scrub of a transcript's replies."""

import pytest

from yesmerge.domain.review_transcript import build_transcript, scrub
from yesmerge.models import YesMergeError
from yesmerge.models.github import PullRequestComments
from yesmerge.models.reviews import Vendor


@pytest.mark.parametrize(
    ("text", "other", "implementer", "expected"),
    [
        ("Codex filed it too", "codex", "claude", "the other reviewer filed it too"),
        ("[CODEX] and [codex] agree", "codex", None, "the other reviewer and the other reviewer agree"),
        (
            "[Claude] Accepted: Claude filed it too",
            "claude",
            "claude",
            "the implementer Accepted: the other reviewer filed it too",
        ),
        ("[Claude] Accepted", "codex", "claude", "[Claude] Accepted"),
        (
            "codex-strong and gpt-codex, as Codex's reply says",
            "codex",
            None,
            "codex-strong and gpt-codex, as the other reviewer's reply says",
        ),
        ("Claudette and claude_code", "claude", None, "Claudette and claude_code"),
    ],
    ids=[
        "bare-name",
        "any-case",
        "the-implementer-is-the-other-vendor",
        "own-vendor-stays",
        "a-model-name-keeps-its-words",
        "a-longer-word-stays",
    ],
)
def test_a_reply_loses_the_other_vendors_name(  # noqa: PLR0913
    text: str, other: Vendor, implementer: Vendor | None, expected: str
) -> None:
    assert scrub(text, other, implementer) == expected


def test_a_recorded_url_that_names_no_comment_is_refused() -> None:
    with pytest.raises(
        YesMergeError, match="no comment id in the recorded comment URL https://github.com/acme/widget/pull/7"
    ):
        build_transcript(
            PullRequestComments(on_diff=(), conversation=()), ["https://github.com/acme/widget/pull/7"], "claude", None
        )
