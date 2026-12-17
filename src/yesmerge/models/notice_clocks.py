"""The row of `notice_clocks`: the clock of the notice of one item that waits for the human, and
the claim of a notice. Also the keys of the items."""

import hashlib

from pydantic import AwareDatetime

from yesmerge.models import FrozenModel
from yesmerge.models.work import WorkItem

#: The key prefix of the decision of a session with no lease at all.
SESSION_KEY_PREFIX = "session:"
#: How many hex characters of the hash of a stop's text a stop's key carries.
_STOP_HASH_CHARACTERS = 12
#: The key prefix of the notice of a state of the supervisor step.
SUPERVISOR_KEY_PREFIX = "supervisor:"


class NoticeClock(FrozenModel):
    """When the notice of one item that waits for the human last went, keyed for example `pr:641` or
    `launch:plan/T7`."""

    project_id: int
    item_key: str
    notified_at: AwareDatetime | None


class NoticeClaim(FrozenModel):
    """The claim of an item's one notice, which a release empties when a send failed."""

    project_id: int
    item_key: str
    claimed_at: AwareDatetime


def pr_item_key(number: int) -> str:
    return f"pr:{number}"


def stop_item_key(waits_for: str, stop_text: str) -> str:
    """The key of one stop for the human, such as `decision:plan/T7:3f2a9c0e1b4d`: the key of what
    the stop waits for, such as `pr:641` or `decision:plan/T7`, and a hash of the stop's text. A new
    stop of the same PR or branch gets a new key, so its notice goes too. A stop that repeats the
    same text keeps the key, so its notice goes once."""
    digest = hashlib.sha256(stop_text.encode()).hexdigest()[:_STOP_HASH_CHARACTERS]
    return f"{waits_for}:{digest}"


def session_decision_key(session_id: str, work_item: WorkItem | None) -> str:
    """The key of the decisions a session waits at: `decision:<branch>` of `work_item`, the work item
    of the session's newest lease on the project, open or ended, or `session:<id>` for a session with
    no lease at all. The branch of the session's folder would not do, because every session of the
    primary checkout reads the same branch. `stop_item_key` names one stop under this key."""
    return f"{SESSION_KEY_PREFIX}{session_id}" if work_item is None else f"decision:{work_item.branch}"


def launch_item_key(branch: str) -> str:
    """The key of the item that waits for the human while the branch carries a launch note."""
    return f"launch:{branch}"


def supervisor_item_key(state: str, branch: str) -> str:
    """The key of the notice that the supervisor step sends while the branch stays in the state."""
    return f"{SUPERVISOR_KEY_PREFIX}{state}:{branch}"


def supervisor_key_branch(item_key: str) -> str:
    """The branch of the key of a supervisor notice. A state holds no colon, and a git branch holds
    none either."""
    return item_key.removeprefix(SUPERVISOR_KEY_PREFIX).split(":", 1)[1]
