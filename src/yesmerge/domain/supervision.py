"""The state table of the runner supervisor: the facts of one subject, a branch with its work item,
PR, launch note and delivery, and the one state that the first row whose detection holds gives the
subject. The functions read the facts and write nothing."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

#: The kinds of a Claude session, as `ClaudeSession.kind` holds them.
type SessionKind = Literal["interactive", "background"]
#: The value of a field that the facts do not read.
NOT_READ = "n/a"


class Answer(StrEnum):
    NO = "no"
    YES = "yes"
    NOT_READ = NOT_READ


class WorkItemField(StrEnum):
    NONE = "none"
    OPEN = "open"


class PullRequestField(StrEnum):
    NONE = "none"
    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"
    #: GitHub shows no PR under the number that the work item or the delivery holds.
    GONE = "gone"


class BacklogField(StrEnum):
    NOT_A_BACKLOG_BRANCH = "not a backlog branch"
    ISSUE_OPEN = "issue open"
    ISSUE_CLOSED = "issue closed"
    #: GitHub holds no issue under the branch's number.
    ISSUE_GONE = "issue gone"


class HolderField(StrEnum):
    NONE = "none"
    WORKER_IN_TURN = "runner worker in a turn"
    WORKER_AT_REST = "runner worker at rest"
    INTERACTIVE_IN_TURN = "interactive in a turn"
    INTERACTIVE_AT_REST = "interactive at rest"
    NOT_READ = NOT_READ


class RestedFor(StrEnum):
    UNDER_60_MINUTES = "under 60 minutes"
    SIXTY_MINUTES_OR_MORE = "60 minutes or more"
    NOT_READ = NOT_READ


class TurnEndLineField(StrEnum):
    NONE = "none"
    DECISION_OR_HOLD = "decision or hold"
    APPROVAL = "approval"
    DONE = "done"
    WAITING = "waiting"
    OTHER = "other"
    NOT_READ = NOT_READ


class NoteField(StrEnum):
    NONE = "none"
    THROTTLED = "throttled"
    FAILED = "failed"
    CAPPED = "capped"


class NoteAge(StrEnum):
    UNDER_24_HOURS = "under 24 hours"
    TWENTY_FOUR_HOURS_OR_MORE = "24 hours or more"
    NOT_READ = NOT_READ


class DeliveryField(StrEnum):
    NONE = "none"
    OPEN = "open"
    STUCK = "stuck"
    OWES_AN_OBSERVATION = "owes an observation"
    #: Owes an observation, and merged more than `OBSERVATION_DEADLINE` before the pass.
    OVERDUE = "observation overdue"
    #: Observation overdue, and every backlog issue with the delivery's observation title closed.
    OBSERVATION_ISSUE_CLOSED = "observation issue closed"
    NOT_READ = NOT_READ


class TierField(StrEnum):
    AUTO = "auto"
    HUMAN = "human"
    NOT_READ = NOT_READ


HOLDERS_AT_REST = frozenset({HolderField.WORKER_AT_REST, HolderField.INTERACTIVE_AT_REST})
RUNNER_WORKERS = frozenset({HolderField.WORKER_IN_TURN, HolderField.WORKER_AT_REST})
_HOLDERS_IN_A_TURN = frozenset({HolderField.WORKER_IN_TURN, HolderField.INTERACTIVE_IN_TURN})
_LIVE_DELIVERIES = frozenset(
    {
        DeliveryField.OPEN,
        DeliveryField.STUCK,
        DeliveryField.OWES_AN_OBSERVATION,
        DeliveryField.OVERDUE,
        DeliveryField.OBSERVATION_ISSUE_CLOSED,
    }
)
_NO_LIVE_PULL_REQUEST = frozenset({PullRequestField.NONE, PullRequestField.CLOSED})
#: The PRs whose branch can have an open delivery. A merged PR can be gone from GitHub.
_MAY_HAVE_A_DELIVERY = frozenset({PullRequestField.MERGED, PullRequestField.GONE})


def is_runner_worker(kind: SessionKind, by_runner: bool) -> bool:
    """Whether a live session of `kind` on a lease is a runner worker: a background session whose
    lease the runner opened. A background session of the human is no runner worker, so the step reads
    it as an interactive holder, the row "idle interactive holder"."""
    return kind == "background" and by_runner


def holder_without_session(starting: bool) -> HolderField:
    """The holder field of a lease with no live listed session. A lease that still holds while its
    runner's worker starts reads as a runner worker in a turn."""
    return HolderField.WORKER_IN_TURN if starting else HolderField.NONE


def holder_of_session(kind: SessionKind, by_runner: bool, at_rest: bool) -> HolderField:
    """The holder field of a lease's live session of `kind`. `by_runner` says whether the runner
    opened the lease."""
    worker = is_runner_worker(kind, by_runner)
    if at_rest:
        return HolderField.WORKER_AT_REST if worker else HolderField.INTERACTIVE_AT_REST
    return HolderField.WORKER_IN_TURN if worker else HolderField.INTERACTIVE_IN_TURN


class UnreadFieldError(ValueError):
    """Facts whose fields are not read exactly when `read_fields` says, or that make no subject."""


@dataclass(frozen=True)
class SubjectFacts:
    """The facts of one subject. A field that is not read holds `n/a`."""

    work_item: WorkItemField
    pull_request: PullRequestField
    backlog: BacklogField
    note: NoteField
    tried_by_this_pass: Answer
    holder: HolderField = HolderField.NOT_READ
    rested_for: RestedFor = RestedFor.NOT_READ
    turn_end_line: TurnEndLineField = TurnEndLineField.NOT_READ
    wedged: Answer = Answer.NOT_READ
    note_age: NoteAge = NoteAge.NOT_READ
    work_finished_after_note: Answer = Answer.NOT_READ
    delivery: DeliveryField = DeliveryField.NOT_READ
    tier: TierField = TierField.NOT_READ
    moved_within_3_hours: Answer = Answer.NOT_READ
    issue_waits: Answer = Answer.NOT_READ
    ended_without_a_pr_before: Answer = Answer.NOT_READ
    has_worktree: Answer = Answer.NOT_READ
    worker_started: Answer = Answer.NOT_READ
    #: Whether a live session holds the lease and ended its last turn at `GATE: waiting` 90 minutes
    #: or more ago, with no model response since.
    waited_90_minutes: Answer = Answer.NOT_READ

    def __post_init__(self) -> None:
        for name, read in read_fields(self).items():
            if (getattr(self, name) == NOT_READ) == read:
                raise UnreadFieldError(f"{name} is {getattr(self, name)}, but `read_fields` says otherwise")
        if not makes_a_subject(self):
            raise UnreadFieldError(f"{self} makes no subject")


def read_fields(facts: SubjectFacts) -> dict[str, bool]:
    """Whether the facts read each field that they read only on a condition, by the field's name,
    given the fields that the condition depends on."""
    item_open = facts.work_item == WorkItemField.OPEN
    note = facts.note != NoteField.NONE
    pull_open = facts.pull_request == PullRequestField.OPEN
    issue_open = facts.backlog == BacklogField.ISSUE_OPEN
    return {
        "holder": item_open,
        "rested_for": facts.holder in HOLDERS_AT_REST,
        "turn_end_line": item_open,
        "wedged": facts.holder in RUNNER_WORKERS,
        "note_age": note,
        "work_finished_after_note": note,
        "delivery": facts.pull_request in _MAY_HAVE_A_DELIVERY,
        "tier": pull_open,
        "moved_within_3_hours": pull_open,
        "issue_waits": issue_open,
        "ended_without_a_pr_before": issue_open,
        "has_worktree": _unheld_without_a_pr(facts),
        "worker_started": _unheld_without_a_pr(facts),
        "waited_90_minutes": facts.turn_end_line == TurnEndLineField.WAITING,
    }


def _unheld_without_a_pr(facts: SubjectFacts) -> bool:
    """Whether the work item is open, with no PR and no holder."""
    return (
        facts.work_item == WorkItemField.OPEN
        and facts.pull_request == PullRequestField.NONE
        and facts.holder == HolderField.NONE
    )


def makes_a_subject(facts: SubjectFacts) -> bool:
    """Whether the branch has an open work item, an open PR, a launch note or a live delivery."""
    return (
        facts.work_item == WorkItemField.OPEN
        or facts.pull_request == PullRequestField.OPEN
        or facts.note != NoteField.NONE
        or facts.delivery in _LIVE_DELIVERIES
    )


class State(StrEnum):
    """The states of `_TABLE`, in table order."""

    WEDGED_AT_A_HUMAN_STOP = "wedged at a stop for the human"
    TRIED_BY_THE_PASS = "tried by the pass"
    STUCK_DELIVERY = "stuck delivery"
    OBSERVATION_ISSUE_CLOSED = "observation issue closed, delivery open"
    OBSERVATION_OVERDUE = "observation overdue"
    DELIVERY_IN_PROGRESS = "delivery in progress"
    MERGED_ITEM_OPEN = "merged, item open"
    ISSUE_DROPPED_ITEM_OPEN = "issue dropped, item open"
    PR_CLOSED_ITEM_OPEN = "PR closed, item open"
    NO_PR_NO_LEASE_NO_WORKTREE = "no PR, no lease, no worktree"
    WAITS_FOR_THE_HUMAN = "waits for the human"
    CAPPED_WORK_FINISHED = "capped, work finished"
    CAPPED = "capped"
    BLOCKED_ISSUE = "blocked issue"
    NO_WORKER_STARTED = "no worker started"
    ENDED_WITHOUT_A_PR = "ended without a PR"
    ISSUE_GONE_ITEM_OPEN = "issue gone, item open"
    IDLE_INTERACTIVE_HOLDER = "idle interactive holder"
    LONG_WAIT = "long wait"
    PR_GONE_ITEM_OPEN = "PR gone, item open"
    IDLE_WORK = "idle work"
    THROTTLED = "throttled"
    FAILED_NOTE_WORK_ENDED = "failed note, work ended"
    STALLED_PR = "stalled PR"
    MOVING = "moving"
    UNRECOGNISED = "unrecognised"


def _ended_without_a_pr(facts: SubjectFacts) -> bool:
    return facts.backlog == BacklogField.ISSUE_OPEN and _unheld_without_a_pr(facts)


def _idle_item(facts: SubjectFacts) -> bool:
    """Whether the work item is open, and no session or a session at rest holds it."""
    return facts.work_item == WorkItemField.OPEN and (
        facts.holder == HolderField.NONE or facts.holder in HOLDERS_AT_REST
    )


def _rested_an_hour(facts: SubjectFacts) -> bool:
    return facts.rested_for == RestedFor.SIXTY_MINUTES_OR_MORE


#: The detection of each row of the state table, in the order the rows apply. The last row holds
#: for every subject. The row "worker without a gate line" is gone: `rest_verdict` of
#: `yesmerge.domain.runner` stops that worker in the idle stop of the pass, before the launches.
_TABLE: tuple[tuple[State, Callable[[SubjectFacts], bool]], ...] = (
    (
        State.WEDGED_AT_A_HUMAN_STOP,
        lambda facts: facts.wedged == Answer.YES and facts.turn_end_line == TurnEndLineField.DECISION_OR_HOLD,
    ),
    (State.TRIED_BY_THE_PASS, lambda facts: facts.tried_by_this_pass == Answer.YES),
    (State.STUCK_DELIVERY, lambda facts: facts.delivery == DeliveryField.STUCK),
    (State.OBSERVATION_ISSUE_CLOSED, lambda facts: facts.delivery == DeliveryField.OBSERVATION_ISSUE_CLOSED),
    # An overdue delivery files its observation issue before the branch counts as a delivery in
    # progress, which the step leaves alone.
    (State.OBSERVATION_OVERDUE, lambda facts: facts.delivery == DeliveryField.OVERDUE),
    (
        State.DELIVERY_IN_PROGRESS,
        lambda facts: facts.delivery in {DeliveryField.OPEN, DeliveryField.OWES_AN_OBSERVATION},
    ),
    (
        State.MERGED_ITEM_OPEN,
        lambda facts: (
            facts.pull_request == PullRequestField.MERGED
            and facts.work_item == WorkItemField.OPEN
            and facts.delivery == DeliveryField.NONE
        ),
    ),
    (
        State.ISSUE_DROPPED_ITEM_OPEN,
        lambda facts: (
            facts.backlog == BacklogField.ISSUE_CLOSED
            and facts.work_item == WorkItemField.OPEN
            and facts.pull_request in _NO_LIVE_PULL_REQUEST
        ),
    ),
    (
        State.PR_CLOSED_ITEM_OPEN,
        lambda facts: (
            facts.pull_request == PullRequestField.CLOSED
            and facts.work_item == WorkItemField.OPEN
            and facts.holder == HolderField.NONE
        ),
    ),
    # The sweep records an unrecorded PR before the supervisor step runs, so an item whose PR
    # closed meets the row above. An item with no PR, no lease and no worktree meets this row
    # before every later row.
    (State.NO_PR_NO_LEASE_NO_WORKTREE, lambda facts: facts.has_worktree == Answer.NO),
    (
        State.WAITS_FOR_THE_HUMAN,
        lambda facts: facts.turn_end_line in {TurnEndLineField.DECISION_OR_HOLD, TurnEndLineField.APPROVAL},
    ),
    (
        State.CAPPED_WORK_FINISHED,
        lambda facts: facts.note == NoteField.CAPPED and facts.work_finished_after_note == Answer.YES,
    ),
    (State.CAPPED, lambda facts: facts.note == NoteField.CAPPED),
    (State.BLOCKED_ISSUE, lambda facts: _ended_without_a_pr(facts) and facts.issue_waits == Answer.YES),
    # A launch that failed before its worker started spends no tokens, so its ending counts toward no cap.
    (State.NO_WORKER_STARTED, lambda facts: _ended_without_a_pr(facts) and facts.worker_started == Answer.NO),
    (State.ENDED_WITHOUT_A_PR, _ended_without_a_pr),
    # GitHub can show the issue again. The closed item then leaves the issue in the backlog line.
    (
        State.ISSUE_GONE_ITEM_OPEN,
        lambda facts: facts.backlog == BacklogField.ISSUE_GONE and _unheld_without_a_pr(facts),
    ),
    (
        State.IDLE_INTERACTIVE_HOLDER,
        lambda facts: (
            facts.pull_request == PullRequestField.OPEN
            and facts.tier == TierField.AUTO
            and facts.holder == HolderField.INTERACTIVE_AT_REST
            and _rested_an_hour(facts)
        ),
    ),
    (State.LONG_WAIT, lambda facts: facts.waited_90_minutes == Answer.YES),
    # GitHub can show the PR again, and the sweep adopts no PR that a closed item carries. So the
    # step leaves the close of the item to the human.
    (State.PR_GONE_ITEM_OPEN, lambda facts: facts.pull_request == PullRequestField.GONE and _idle_item(facts)),
    (State.IDLE_WORK, lambda facts: facts.pull_request in _NO_LIVE_PULL_REQUEST and _idle_item(facts)),
    (State.THROTTLED, lambda facts: facts.note == NoteField.THROTTLED),
    (
        State.FAILED_NOTE_WORK_ENDED,
        lambda facts: facts.note == NoteField.FAILED and facts.work_item == WorkItemField.NONE,
    ),
    (
        State.STALLED_PR,
        lambda facts: facts.pull_request == PullRequestField.OPEN and facts.moved_within_3_hours == Answer.NO,
    ),
    (
        State.MOVING,
        lambda facts: (
            facts.holder in _HOLDERS_IN_A_TURN
            or facts.rested_for == RestedFor.UNDER_60_MINUTES
            or facts.moved_within_3_hours == Answer.YES
        ),
    ),
    (State.UNRECOGNISED, lambda _facts: True),
)


def state_of(facts: SubjectFacts) -> State:
    """The state of the first row of the table whose detection holds."""
    return next(state for state, holds in _TABLE if holds(facts))
