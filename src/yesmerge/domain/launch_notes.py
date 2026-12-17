"""The rule of a launch note's notice: the work that the note held back ends when the branch's
newest work item closes after the note's `since`."""

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import get_args

from yesmerge.models.launch_notes import LaunchNote
from yesmerge.models.work import Outcome, WorkItem

#: Every outcome of a closed work item.
ANY_OUTCOME: frozenset[Outcome] = frozenset(get_args(Outcome))
#: The outcomes of a work item whose work finished. A merge, a session's `yesmerge work close` or
#: `yesmerge backlog drop` sets them.
FINISHED_OUTCOMES: frozenset[Outcome] = frozenset({"completed", "resolved"})


def closed_after_note(
    note: LaunchNote, items_of_branch: Sequence[WorkItem], outcomes: Collection[Outcome]
) -> datetime | None:
    """The close of the branch's newest work item, when that item closed with one of `outcomes` after
    the note's `since`. `items_of_branch` lists the oldest item first. The work the note held back has
    then ended. None while the note still stands."""
    newest = items_of_branch[-1] if items_of_branch else None
    if newest is None or newest.closed_at is None or newest.outcome not in outcomes:
        return None
    return newest.closed_at if newest.closed_at > note.since else None
