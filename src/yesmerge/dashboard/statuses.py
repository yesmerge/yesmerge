"""The statuses of the Tasks tab: the groups of the page, the label and the detail of each row's status,
and the tables of the status words of the board's rows, the asks and the backlog issues."""

from typing import Literal, get_args

from yesmerge.domain.backlog import BacklogWaitKind
from yesmerge.models import FrozenModel
from yesmerge.models.board import AskWords, BoardState, BranchFacts, DeliveryWait

#: The groups of the Tasks tab by the next step of a row, in the order of the page. Each is also the
#: value of the address's `show` filter that lists the group alone.
Group = Literal["needs-you", "running", "up-next", "waiting", "done"]
GROUPS: tuple[Group, ...] = get_args(Group)
#: The short label of a row's status. A status that waits for the human is one of the first seven.
StatusLabel = Literal[
    "Approve",
    "Decide",
    "Look",
    "Your step",
    "Merged · your step",
    "Merged · your decision",
    "Merged · delivery failed",
    "Merged · delivering",
    "Merged · checking",
    "Running",
    "Blocked",
    "Waits",
    "Held",
    "Scheduled",
    "Done",
    "Closed",
]


class Status(FrozenModel):
    """What a row of the Tasks tab waits for: its short label, the group of the page that lists it,
    and one line of detail."""

    label: StatusLabel
    group: Group
    detail: str = ""
    #: The lines that the hover of `detail` adds to it.
    hint: str = ""
    #: The row is a parent issue that waits only for its sub-issues.
    waits_on_sub_issues: bool = False


class BacklogStatus(FrozenModel):
    """The status of the work on a backlog issue whose branch has no row on the board."""

    status: Status
    #: The PR that the work opened.
    pr: int | None = None
    #: A Start now of the issue runs, so the page reads the list again until it ends.
    starting: bool = False
    #: A throttled launch note of the issue's branch gave the status.
    throttled: bool = False
    #: `yesmerge runner launch` refuses the issue's branch, because a holder keeps the branch while it
    #: drives nothing, or because the branch's PR merged or closed. True also for a PR that opened after
    #: the board's last read, whose branch a launch can still start.
    launch_refused: bool = False


def idle_session_words(facts: BranchFacts) -> str:
    """What the session of a branch that no holder drives did last: the turn-end line of its last turn,
    or that it keeps the branch between turns, or that no session holds the branch."""
    line = facts.last_turn_end_line
    if line:
        return f"its session ended at {line}"
    return "its session holds it between turns" if facts.kept else "no session holds it"


def parent_status(detail: str) -> Status:
    """The status of a parent issue that waits for its sub-issues, with the words of `parent_wait_text`."""
    return Status(label="Waits", group="waiting", detail=detail, waits_on_sub_issues=True)


def up_next(detail: str) -> BacklogStatus:
    """The status of a backlog issue in the group Up next, with `detail`."""
    return BacklogStatus(status=Status(label="Waits", group="up-next", detail=detail))


#: The statuses of a backlog issue with no PR, no Start now, no lease and no launch note.
RUNNER_OFF = up_next("for Start now: the runner switch of the project is off")
AUTO_START_OFF = up_next("for Start now: the backlog switch of the project is off")
OUT_OF_LINE = up_next("for the runner pass: its branch has a PR or an open work item but no worker")
#: The label, the group and the start of the detail of each wait of `backlog_wait` that names no other
#: issue, so each wait but `sub-issues` and `after`.
WAIT_STATUSES: dict[BacklogWaitKind, tuple[StatusLabel, Group, str]] = {
    "held": ("Held", "waiting", ""),
    "human action": ("Your step", "needs-you", ""),
    "not before": ("Scheduled", "waiting", "not before "),
}
#: The detail of an issue with the label `human-action` whose After line names no open item.
YOUR_STEP = "a step that only you can do"
#: The status of each ask: the ask's verb is the label, and the rest of its words the detail. A
#: decision's detail is the start of its text.
ASK_STATUSES: dict[AskWords, tuple[StatusLabel, str]] = {
    "Approve the spec": ("Approve", "the spec"),
    "Approve the implementation": ("Approve", "the implementation"),
    "Decide a demoted PR": ("Decide", "a demoted PR"),
    "Decide": ("Decide", ""),
    "Look — nobody is driving it": ("Look", "nobody is driving it"),
    "Look — you answered it in another session": ("Look", "you answered it in another session"),
}
#: The label and the group of each delivery wait while no session works on the merged task.
DELIVERY_STATUSES: dict[DeliveryWait, tuple[StatusLabel, Group]] = {
    "delivering": ("Merged · delivering", "running"),
    "your step": ("Merged · your step", "needs-you"),
    "your decision": ("Merged · your decision", "needs-you"),
    "delivery failed": ("Merged · delivery failed", "needs-you"),
    "checking": ("Merged · checking", "waiting"),
}
#: The status of each state of a board row whose status names no fact of the row.
STATE_STATUSES: dict[BoardState, Status] = {
    # Only an issue that the backlog does not list, such as one that the human just dropped, shows this state.
    "cannot start": Status(label="Closed", group="done", detail="its PR merged"),
    "abandoned": Status(label="Closed", group="done", detail="its PR closed without a merge"),
    "held": Status(label="Held", group="waiting", detail="you said hold"),
    "orphaned": Status(label="Waits", group="up-next", detail="the next runner pass resumes its worker"),
    "ready": Status(label="Waits", group="up-next", detail="the next runner pass starts it"),
}
