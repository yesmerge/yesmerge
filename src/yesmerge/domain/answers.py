"""The comment with which `yesmerge answer` gives a worker the human's answer."""

from datetime import UTC, datetime

from yesmerge.domain.markdown import markdown_quote


def answer_text(said_at: datetime, words: str) -> str:
    """The text of the comment that carries the human's message `words`, said at `said_at`."""
    return (
        f"The human answered at {said_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC with this message, which "
        f"`yesmerge answer` found in the transcript of their session:\n\n{markdown_quote(words)}"
    )
