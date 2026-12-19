"""The writer of the log of dropped GitHub items, `dropped-github-items-<year>-<month>.jsonl`, which the
health monitor reads. A read of `origins.github` drops an item, such as a comment, a review thread or
an issue of a list, whose author `trusted_author` of `origins.github` does not trust. The read logs one
line for each such item at WARNING, so that the weekly health report counts the paths by which
strangers' text reaches YesMerge. A line holds the item's number or id, the number of the PR or the
issue whose items the read lists, and the author's login and role. It never holds the item's text."""

import sys
from collections.abc import Sequence
from datetime import UTC, datetime

from pydantic import computed_field

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.github import AuthorRole, DroppedItem
from yesmerge.store.logs import append_log_line

DROPPED_GITHUB_ITEMS_LOG = "dropped-github-items"


class GithubRead(FrozenModel):
    """One read of a repository's items. `number` is the number of the PR or the issue whose items the
    read lists, or None for a list of the repository's issues or PRs. `read` is the name of the read's
    function in `origins.github`, such as `conversation_comments`."""

    repo: str
    number: int | None
    read: str


class DroppedItemLine(FrozenModel):
    """One line of the log: the read, and the dropped item by `DroppedItem`'s id, with the login and
    the role of its author."""

    repo: str
    number: int | None
    read: str
    id: int
    author: str
    author_role: AuthorRole

    @computed_field
    @property
    def message(self) -> str:
        """The text whose signature the health monitor counts: the read and the role, without the login
        and the ids, so that one signature counts one path."""
        return f"{self.read} dropped an item by a {self.author_role}"


def log_dropped_items(read: GithubRead, dropped: Sequence[DroppedItem]) -> None:
    """Append one line for each item of `dropped` to the log. When the log cannot be written, the
    function prints the error to standard error, and the caller goes on."""
    try:
        for item in dropped:
            line = DroppedItemLine(**read.model_dump(), **item.model_dump())
            append_log_line(DROPPED_GITHUB_ITEMS_LOG, datetime.now(UTC), "WARNING", line)
    except (OSError, YesMergeError) as log_error:
        print(f"yesmerge: the log of dropped GitHub items could not be written: {log_error}", file=sys.stderr)
