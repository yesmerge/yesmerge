"""The state table of the runner supervisor: one facts value per row, and every valid combination of
the facts, none of which reaches the state "unrecognised"."""

import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from enum import StrEnum
from itertools import product

import pytest

from yesmerge.domain.supervision import (
    HOLDERS_AT_REST,
    NOT_READ,
    RUNNER_WORKERS,
    Answer,
    BacklogField,
    DeliveryField,
    HolderField,
    NoteAge,
    NoteField,
    PullRequestField,
    RestedFor,
    SessionKind,
    State,
    SubjectFacts,
    TierField,
    TurnEndLineField,
    UnreadFieldError,
    WorkItemField,
    holder_of_session,
    holder_without_session,
    is_runner_worker,
    state_of,
)

#: The values of each field that is read, without `n/a`.
YES_OR_NO = (Answer.NO, Answer.YES)
#: The number of valid combinations of the facts, with the delivery values `observation overdue` and
#: `observation issue closed`, the field `has_worktree` of the row "no PR, no lease, no worktree", the
#: field `worker_started` of the row "no worker started", the field `waited_90_minutes` of the row
#: "long wait", and the values `gone` of a PR and `issue gone` of a backlog issue.
VALID_COMBINATIONS = 236_362
#: How much CPU time the enumeration may take. It took 5.5 seconds on GitHub's Windows machine,
#: beside three other test processes.
TIME_LIMIT_SECONDS = 10
#: How long the test of `timed` sleeps, as a process waits for the CPU on a loaded machine.
SLEEP_SECONDS = 0.5
#: The most CPU time that sleeping for `SLEEP_SECONDS` may cost.
SLEEP_CPU_LIMIT_SECONDS = 0.1


def read_values[Field: StrEnum](values: type[Field], read: bool) -> tuple[Field, ...]:
    """Each value of the field but `n/a` when the field is read, else `n/a` alone."""
    return tuple(value for value in values if (value.value == NOT_READ) != read)


def valid_combinations() -> Iterator[SubjectFacts]:
    """Every combination of the facts that makes a subject, in which each field holds `n/a` exactly
    when the facts before it leave the field unread, such as the holder of a work item that is not
    open."""
    for work_item, pull, backlog, note, tried in product(
        WorkItemField, PullRequestField, BacklogField, NoteField, YES_OR_NO
    ):
        item_open, issue_open = work_item == WorkItemField.OPEN, backlog == BacklogField.ISSUE_OPEN
        for holder, turn_end_line, delivery, tier, moved, after, before, note_age, finished in product(
            read_values(HolderField, item_open),
            read_values(TurnEndLineField, item_open),
            read_values(DeliveryField, pull in {PullRequestField.MERGED, PullRequestField.GONE}),
            read_values(TierField, pull == PullRequestField.OPEN),
            read_values(Answer, pull == PullRequestField.OPEN),
            read_values(Answer, issue_open),
            read_values(Answer, issue_open),
            read_values(NoteAge, note != NoteField.NONE),
            read_values(Answer, note != NoteField.NONE),
        ):
            live_delivery = delivery not in {DeliveryField.NONE, DeliveryField.NOT_READ}
            if not (item_open or pull == PullRequestField.OPEN or note != NoteField.NONE or live_delivery):
                continue
            unheld_without_a_pr = item_open and pull == PullRequestField.NONE and holder == HolderField.NONE
            for rested, wedged, worktree, started, waited in product(
                read_values(RestedFor, holder in HOLDERS_AT_REST),
                read_values(Answer, holder in RUNNER_WORKERS),
                read_values(Answer, unheld_without_a_pr),
                read_values(Answer, unheld_without_a_pr),
                read_values(Answer, turn_end_line == TurnEndLineField.WAITING),
            ):
                yield SubjectFacts(
                    work_item=work_item,
                    pull_request=pull,
                    backlog=backlog,
                    note=note,
                    tried_by_this_pass=tried,
                    holder=holder,
                    rested_for=rested,
                    turn_end_line=turn_end_line,
                    wedged=wedged,
                    note_age=note_age,
                    work_finished_after_note=finished,
                    delivery=delivery,
                    tier=tier,
                    moved_within_3_hours=moved,
                    issue_waits=after,
                    ended_without_a_pr_before=before,
                    has_worktree=worktree,
                    worker_started=started,
                    waited_90_minutes=waited,
                )


def timed[Result](work: Callable[[], Result]) -> tuple[Result, float]:
    """The result of `work`, and the CPU time this process spent on it. The CPU time leaves out the
    time that the process waits for a CPU. It can still grow when another process shares the physical core."""
    started = time.process_time()
    result = work()
    return result, time.process_time() - started


def test_the_time_limit_leaves_out_the_time_the_process_waits() -> None:
    assert timed(lambda: time.sleep(SLEEP_SECONDS))[1] < SLEEP_CPU_LIMIT_SECONDS


def test_no_valid_combination_of_the_facts_is_unrecognised() -> None:
    states, seconds = timed(lambda: [state_of(facts) for facts in valid_combinations()])
    assert seconds < TIME_LIMIT_SECONDS
    assert len(states) == VALID_COMBINATIONS
    assert State.UNRECOGNISED not in states
    assert set(states) == set(State) - {State.UNRECOGNISED}


#: An open backlog item whose worker ended at `GATE: done` without a PR. The worker left no lease,
#: and the branch keeps its worktree.
ENDED = SubjectFacts(
    work_item=WorkItemField.OPEN,
    pull_request=PullRequestField.NONE,
    backlog=BacklogField.ISSUE_OPEN,
    note=NoteField.NONE,
    tried_by_this_pass=Answer.NO,
    holder=HolderField.NONE,
    turn_end_line=TurnEndLineField.DONE,
    issue_waits=Answer.NO,
    ended_without_a_pr_before=Answer.NO,
    has_worktree=Answer.YES,
    worker_started=Answer.YES,
)
#: The item of `ENDED`, whose issue GitHub no longer holds.
GONE_ISSUE = replace(
    ENDED,
    backlog=BacklogField.ISSUE_GONE,
    issue_waits=Answer.NOT_READ,
    ended_without_a_pr_before=Answer.NOT_READ,
)
#: An open tier-auto PR of an ad hoc branch, whose interactive holder rests.
PULL_REQUEST = SubjectFacts(
    work_item=WorkItemField.OPEN,
    pull_request=PullRequestField.OPEN,
    backlog=BacklogField.NOT_A_BACKLOG_BRANCH,
    note=NoteField.NONE,
    tried_by_this_pass=Answer.NO,
    holder=HolderField.INTERACTIVE_AT_REST,
    rested_for=RestedFor.UNDER_60_MINUTES,
    turn_end_line=TurnEndLineField.OTHER,
    tier=TierField.AUTO,
    moved_within_3_hours=Answer.NO,
)
#: A launch note on a branch without work.
NOTE = SubjectFacts(
    work_item=WorkItemField.NONE,
    pull_request=PullRequestField.NONE,
    backlog=BacklogField.NOT_A_BACKLOG_BRANCH,
    note=NoteField.THROTTLED,
    tried_by_this_pass=Answer.NO,
    note_age=NoteAge.UNDER_24_HOURS,
    work_finished_after_note=Answer.NO,
)
WORKER = replace(
    ENDED,
    holder=HolderField.WORKER_AT_REST,
    rested_for=RestedFor.UNDER_60_MINUTES,
    wedged=Answer.NO,
    has_worktree=Answer.NOT_READ,
    worker_started=Answer.NOT_READ,
)
MERGED = replace(
    ENDED,
    pull_request=PullRequestField.MERGED,
    backlog=BacklogField.NOT_A_BACKLOG_BRANCH,
    issue_waits=Answer.NOT_READ,
    ended_without_a_pr_before=Answer.NOT_READ,
    delivery=DeliveryField.NONE,
    has_worktree=Answer.NOT_READ,
    worker_started=Answer.NOT_READ,
)


@pytest.mark.parametrize(
    ("facts", "state"),
    [
        (
            replace(
                WORKER,
                holder=HolderField.WORKER_IN_TURN,
                rested_for=RestedFor.NOT_READ,
                wedged=Answer.YES,
                turn_end_line=TurnEndLineField.DECISION_OR_HOLD,
                tried_by_this_pass=Answer.YES,
            ),
            State.WEDGED_AT_A_HUMAN_STOP,
        ),
        (replace(NOTE, tried_by_this_pass=Answer.YES), State.TRIED_BY_THE_PASS),
        (replace(MERGED, delivery=DeliveryField.STUCK), State.STUCK_DELIVERY),
        (replace(MERGED, delivery=DeliveryField.OVERDUE), State.OBSERVATION_OVERDUE),
        (replace(MERGED, delivery=DeliveryField.OBSERVATION_ISSUE_CLOSED), State.OBSERVATION_ISSUE_CLOSED),
        (replace(MERGED, delivery=DeliveryField.OWES_AN_OBSERVATION), State.DELIVERY_IN_PROGRESS),
        (MERGED, State.MERGED_ITEM_OPEN),
        (
            replace(
                ENDED,
                backlog=BacklogField.ISSUE_CLOSED,
                issue_waits=Answer.NOT_READ,
                ended_without_a_pr_before=Answer.NOT_READ,
            ),
            State.ISSUE_DROPPED_ITEM_OPEN,
        ),
        (
            replace(
                ENDED,
                pull_request=PullRequestField.CLOSED,
                has_worktree=Answer.NOT_READ,
                worker_started=Answer.NOT_READ,
            ),
            State.PR_CLOSED_ITEM_OPEN,
        ),
        (replace(ENDED, has_worktree=Answer.NO), State.NO_PR_NO_LEASE_NO_WORKTREE),
        (replace(ENDED, turn_end_line=TurnEndLineField.APPROVAL), State.WAITS_FOR_THE_HUMAN),
        (replace(NOTE, note=NoteField.CAPPED, work_finished_after_note=Answer.YES), State.CAPPED_WORK_FINISHED),
        (
            replace(ENDED, note=NoteField.CAPPED, note_age=NoteAge.UNDER_24_HOURS, work_finished_after_note=Answer.NO),
            State.CAPPED,
        ),
        (replace(ENDED, issue_waits=Answer.YES), State.BLOCKED_ISSUE),
        (GONE_ISSUE, State.ISSUE_GONE_ITEM_OPEN),
        (replace(GONE_ISSUE, has_worktree=Answer.NO), State.NO_PR_NO_LEASE_NO_WORKTREE),
        (replace(GONE_ISSUE, turn_end_line=TurnEndLineField.DECISION_OR_HOLD), State.WAITS_FOR_THE_HUMAN),
        (replace(MERGED, pull_request=PullRequestField.GONE), State.PR_GONE_ITEM_OPEN),
        (
            replace(MERGED, pull_request=PullRequestField.GONE, delivery=DeliveryField.OVERDUE),
            State.OBSERVATION_OVERDUE,
        ),
        (
            replace(
                MERGED,
                pull_request=PullRequestField.GONE,
                holder=HolderField.WORKER_IN_TURN,
                wedged=Answer.NO,
            ),
            State.MOVING,
        ),
        (replace(ENDED, worker_started=Answer.NO), State.NO_WORKER_STARTED),
        (replace(ENDED, ended_without_a_pr_before=Answer.YES), State.ENDED_WITHOUT_A_PR),
        (replace(PULL_REQUEST, rested_for=RestedFor.SIXTY_MINUTES_OR_MORE), State.IDLE_INTERACTIVE_HOLDER),
        (
            replace(PULL_REQUEST, turn_end_line=TurnEndLineField.WAITING, waited_90_minutes=Answer.YES),
            State.LONG_WAIT,
        ),
        (replace(PULL_REQUEST, turn_end_line=TurnEndLineField.WAITING, waited_90_minutes=Answer.NO), State.STALLED_PR),
        (WORKER, State.IDLE_WORK),
        (replace(NOTE, note_age=NoteAge.TWENTY_FOUR_HOURS_OR_MORE), State.THROTTLED),
        (replace(NOTE, note=NoteField.FAILED), State.FAILED_NOTE_WORK_ENDED),
        (PULL_REQUEST, State.STALLED_PR),
        (replace(PULL_REQUEST, moved_within_3_hours=Answer.YES), State.MOVING),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_each_row_holds_for_its_facts(facts: SubjectFacts, state: State) -> None:
    assert state_of(facts) == state


@pytest.mark.parametrize(
    "changes",
    [
        {"holder": HolderField.NOT_READ},
        {"tier": TierField.HUMAN},
        {"work_item": WorkItemField.NONE, "holder": HolderField.NOT_READ, "turn_end_line": TurnEndLineField.NOT_READ},
    ],
    ids=["a-field-read-but-not-there", "a-field-there-but-not-read", "no-subject"],
)
def test_facts_whose_fields_break_the_rules_of_section_3_1_are_refused(changes: dict[str, object]) -> None:
    with pytest.raises(UnreadFieldError):
        replace(ENDED, **changes)


@pytest.mark.parametrize(("starting", "holder"), [(False, HolderField.NONE), (True, HolderField.WORKER_IN_TURN)])
def test_a_lease_without_a_live_session_reads_as_a_worker_in_a_turn_only_while_its_worker_starts(
    starting: bool, holder: HolderField
) -> None:
    assert holder_without_session(starting) == holder


@pytest.mark.parametrize(
    ("kind", "by_runner", "resting", "holder"),
    [
        ("background", True, False, HolderField.WORKER_IN_TURN),
        ("background", True, True, HolderField.WORKER_AT_REST),
        ("background", False, False, HolderField.INTERACTIVE_IN_TURN),
        ("background", False, True, HolderField.INTERACTIVE_AT_REST),
        ("interactive", True, False, HolderField.INTERACTIVE_IN_TURN),
        ("interactive", True, True, HolderField.INTERACTIVE_AT_REST),
    ],
    ids=[
        "worker-in-a-turn",
        "worker-at-rest",
        "human-background-in-a-turn",
        "human-background-at-rest",
        "interactive-on-runner-lease-in-a-turn",
        "interactive-on-runner-lease-at-rest",
    ],
)
def test_a_live_session_reads_as_a_runner_worker_or_an_interactive_holder_in_a_turn_or_at_rest(  # noqa: PLR0913
    kind: SessionKind, by_runner: bool, resting: bool, holder: HolderField
) -> None:
    assert holder_of_session(kind, by_runner, at_rest=resting) == holder


@pytest.mark.parametrize(
    ("kind", "by_runner", "worker"),
    [("background", True, True), ("background", False, False), ("interactive", True, False)],
)
def test_only_a_background_session_on_a_runner_s_lease_is_a_runner_worker(
    kind: SessionKind, by_runner: bool, worker: bool
) -> None:
    assert is_runner_worker(kind, by_runner) == worker
