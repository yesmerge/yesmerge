"""The file of prior findings that a later round's reviewer reads instead of the PR's comments:
the reviewer's own findings and the replies under them.

The file tells a finding by the URL its run recorded, never by the `[Claude]` or `[Codex]` at the
start of a comment, because one GitHub account writes every comment and the vendors mark their
comments differently. Each reply loses the other vendor's name, since the implementer's replies
discuss the other reviewer's findings, which this reviewer may not read."""

import re
from collections.abc import Iterable
from typing import Literal

from yesmerge.domain.vendors import VENDORS
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.github import PullRequestComments, writer
from yesmerge.models.reviews import Vendor

OTHER_REVIEWER = "the other reviewer"
THE_IMPLEMENTER = "the implementer"

#: A comment on the diff and a comment of the conversation have separate id sequences.
type _CommentRef = tuple[Literal["diff", "conversation"], int]
_DIFF_URL = re.compile(r"#discussion_r(\d+)$")
_CONVERSATION_URL = re.compile(r"#issuecomment-(\d+)$")


class TranscriptEntry(FrozenModel):
    id: int
    in_reply_to_id: int | None
    path: str | None
    line: int | None
    kind: Literal["finding", "reply"]
    #: The login and the role of the comment's author, as `writer` of `models.github` gives them.
    writer: str
    body: str


def build_transcript(  # noqa: PLR0913
    comments: PullRequestComments, own_urls: Iterable[str], reviewer: Vendor, implementer: Vendor | None
) -> list[TranscriptEntry]:
    """The comments of the PR, on the diff and in the conversation, that the reviewer's URLs name,
    and each reply on the diff to one of them with the name of each other vendor scrubbed, ordered by id,
    each with its writer.
    A conversation comment is never a reply, because GitHub threads only the comments on the diff."""
    others: list[Vendor] = [vendor for vendor in VENDORS if vendor != reviewer]
    own = {comment_ref(url) for url in own_urls}
    entries = [
        TranscriptEntry(
            id=comment.id,
            in_reply_to_id=None,
            path=None,
            line=None,
            kind="finding",
            writer=writer(comment),
            body=comment.body,
        )
        for comment in comments.conversation
        if ("conversation", comment.id) in own
    ]
    for comment in comments.on_diff:
        if comment.in_reply_to_id is None and ("diff", comment.id) in own:
            entries.append(TranscriptEntry(kind="finding", writer=writer(comment), **comment.model_dump()))
        elif comment.in_reply_to_id is not None and ("diff", comment.in_reply_to_id) in own:
            body = comment.body
            for other in others:
                body = scrub(body, other, implementer)
            entries.append(
                TranscriptEntry(kind="reply", writer=writer(comment), **comment.model_dump(exclude={"body"}), body=body)
            )
    return sorted(entries, key=lambda entry: entry.id)


def scrub(text: str, other: Vendor, implementer: Vendor | None) -> str:
    """The text with each mention of the other vendor, in any case, as "the other reviewer". A
    mention is the vendor's name in brackets, or the name as a word of its own, so that a model name
    such as `codex-strong` keeps its words. When the other vendor also implemented the change, its
    bracketed name marks the implementer's own reply, and becomes "the implementer"."""
    if implementer == other:
        text = re.sub(rf"\[{other}\]", THE_IMPLEMENTER, text, flags=re.IGNORECASE)
    return re.sub(rf"\[{other}\]|(?<![\w-]){other}(?![\w-])", OTHER_REVIEWER, text, flags=re.IGNORECASE)


def comment_ref(url: str) -> _CommentRef:
    """The kind and the id of the comment a recorded URL names. A URL that names no comment raises,
    because dropping it would leave a finding and its replies out of the file."""
    stripped = url.rstrip("/")
    if match := _DIFF_URL.search(stripped):
        return "diff", int(match[1])
    if match := _CONVERSATION_URL.search(stripped):
        return "conversation", int(match[1])
    raise YesMergeError(f"no comment id in the recorded comment URL {url}")
