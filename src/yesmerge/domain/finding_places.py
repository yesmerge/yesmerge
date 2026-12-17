"""The place of a recorded finding, read from the finding's comment on GitHub: the file and the line
that the finding names. A finding recorded before migration 0025 holds only the URL of its comment."""

import re
from typing import Literal

from yesmerge.domain.review_launch import REUSE_TAG
from yesmerge.domain.review_transcript import comment_ref
from yesmerge.domain.vendors import VENDORS
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.github import Comment, DiffComment

#: The repository and the PR of a recorded comment URL, such as
#: `https://github.com/acme/shop-app/pull/12#discussion_r4572281281`.
_PULL_REQUEST_URL = re.compile(r"^https://github\.com/([^/]+/[^/]+)/pull/(\d+)#")
#: The start of a comment that `comment_body` posts in the PR's conversation for a finding on a diff
#: line: the tag of the reviewer run, then the file and the line in one code span.
_CONVERSATION_PLACE = re.compile(
    rf"^(?:{'|'.join(map(re.escape, (*(vendor.identity for vendor in VENDORS.values()), REUSE_TAG)))}) `([^`\s]+):(\d+)` "
)


class CommentAddress(FrozenModel):
    """The comment that a recorded comment URL names: its repository, its PR, its kind and its id."""

    repo: str
    pr: int
    kind: Literal["diff", "conversation"]
    comment_id: int


def comment_address(url: str) -> CommentAddress | None:
    """The comment that `url` names, or None for a URL that names no comment of a PR, such as the URL
    of a whole review."""
    pull_request = _PULL_REQUEST_URL.match(url)
    if pull_request is None:
        return None
    try:
        kind, comment_id = comment_ref(url)
    except YesMergeError:
        return None
    return CommentAddress(repo=pull_request[1], pr=int(pull_request[2]), kind=kind, comment_id=comment_id)


def place_of_comment(comment: Comment | DiffComment) -> tuple[str, int | None] | None:
    """The file and the line that a finding's comment names, or None for a comment that names no
    place. A comment on the diff names its file, and the line at the commit it was posted on, which a
    comment on a whole file lacks. A comment of the conversation names a place only in the form that
    `comment_body` writes, because older comments name their places in free text."""
    if isinstance(comment, DiffComment):
        return comment.path, comment.original_line
    place = _CONVERSATION_PLACE.match(comment.body)
    return None if place is None else (place[1], int(place[2]))
