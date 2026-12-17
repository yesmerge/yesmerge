"""The review summary of a work item that the detail panes of the Tasks tab and the History tab show:
one square per finding of stage E, coloured by its triage decision, one row per reviewer run, and one
line per later round on why the round ran."""

from collections import Counter
from collections.abc import Sequence
from datetime import timedelta
from typing import get_args

from yesmerge.domain.direction import FIRST_ROUND, MERGING_ANSWERS, SECOND_ROUND, newest_cycle
from yesmerge.domain.triage import DECISION_WORDS, TriageDecision, triage_decision
from yesmerge.models import FrozenModel
from yesmerge.models.challenges import Challenge, second_review_key
from yesmerge.models.reviews import (
    SERIOUS_SCORE,
    ReviewFinding,
    ReviewRun,
    RunRole,
    Vendor,
    run_end_words,
)
from yesmerge.store.challenges import challenges_of_work_item
from yesmerge.store.connection import Connection
from yesmerge.store.reviews import stage_e_findings_of_work_item, stage_e_runs_of

#: The length of the start of a commit id that the table of runs shows.
_SHORT_SHA_LENGTH = 7
#: The round that the round policy starts on the challenger's answer at the signal `second-review`.
_THIRD_ROUND = SECOND_ROUND + 1
#: The reason of a round after round 3, which no rule of the round policy starts.
_NO_LATER_RULE = f"no stored rule started it, because the round policy ends at round {_THIRD_ROUND}"


class FindingSquare(FrozenModel):
    """One finding: its decision, whether it scored `SERIOUS_SCORE` or more, its hint and its comment."""

    decision: TriageDecision
    serious: bool
    hint: str
    comment_url: str | None


class DecisionCount(FrozenModel):
    """The count of the squares of one decision, with the words of the decision."""

    decision: TriageDecision
    words: str
    count: int


class RunLine(FrozenModel):
    """One reviewer run of stage E, with the count of its findings. `head` is the start of the reviewed
    commit id, which tells apart the round-1 runs of two cycles of stage E."""

    review_number: int
    head: str
    vendor: Vendor
    role: RunRole
    model: str
    #: The run's end, with the skip reason of a run that round 1 skipped, as `run_end_words` gives it.
    end: str
    took: timedelta | None
    finding_count: int


class RoundReason(FrozenModel):
    """Why a round after round 1 of one cycle of stage E ran. `round_1_head` is the start of the commit
    id of the cycle's round 1."""

    review_number: int
    round_1_head: str
    text: str


class ReviewPanel(FrozenModel):
    squares: tuple[FindingSquare, ...]
    #: Each decision that a square holds, in the order of `TriageDecision`.
    decision_counts: tuple[DecisionCount, ...]
    runs: tuple[RunLine, ...]
    reasons: tuple[RoundReason, ...]
    #: The score from which a square carries a ring.
    serious_score: int = SERIOUS_SCORE


def review_panel(connection: Connection, work_item_id: int) -> ReviewPanel | None:
    """The review summary of the work item's runs of stage E. None when the work item has no such run."""
    runs = stage_e_runs_of(connection, work_item_id)
    if not runs:
        return None
    findings = stage_e_findings_of_work_item(connection, work_item_id)
    round_of_run = {run.id: run.review_number for run in runs}
    findings_of_run = Counter(finding.run_id for finding in findings)
    squares = tuple(_square(finding, round_of_run[finding.run_id]) for finding in findings)
    counts = Counter(square.decision for square in squares)
    return ReviewPanel(
        squares=squares,
        decision_counts=tuple(
            DecisionCount(decision=decision, words=DECISION_WORDS[decision], count=counts[decision])
            for decision in get_args(TriageDecision)
            if counts[decision]
        ),
        runs=tuple(_run_line(run, findings_of_run[run.id]) for run in runs),
        reasons=_round_reasons(runs, findings, challenges_of_work_item(connection, work_item_id)),
    )


def _square(finding: ReviewFinding, review_number: int) -> FindingSquare:
    place = "" if finding.path is None else f", {finding.path}" + ("" if finding.line is None else f":{finding.line}")
    decision = triage_decision(finding)
    return FindingSquare(
        decision=decision,
        serious=finding.score >= SERIOUS_SCORE,
        hint=f"{finding.dedup_key}, round {review_number}, score {finding.score}{place}: {DECISION_WORDS[decision]}",
        comment_url=finding.comment_url,
    )


def _run_line(run: ReviewRun, finding_count: int) -> RunLine:
    return RunLine(
        review_number=run.review_number,
        head=run.head_sha[:_SHORT_SHA_LENGTH],
        vendor=run.vendor,
        role=run.role,
        model=run.model,
        end=run_end_words(run),
        took=None if run.duration_s is None else timedelta(seconds=run.duration_s),
        finding_count=finding_count,
    )


def _round_reasons(
    runs: Sequence[ReviewRun], findings: Sequence[ReviewFinding], challenges: Sequence[Challenge]
) -> tuple[RoundReason, ...]:
    """One reason per round after round 1 of the newest cycle of stage E: the rule of the round policy
    that starts the round, or why no stored record names the rule. An earlier cycle gets no reason."""
    cycle = newest_cycle(runs)
    if not cycle:
        return ()
    round_1_head = cycle[0].head_sha
    texts = {
        SECOND_ROUND: _second_round_reason(runs, findings, round_1_head),
        _THIRD_ROUND: _third_round_reason(challenges, round_1_head),
    }
    later = sorted({run.review_number for run in cycle if run.review_number > FIRST_ROUND})
    return tuple(
        RoundReason(
            review_number=number, round_1_head=round_1_head[:_SHORT_SHA_LENGTH], text=texts.get(number, _NO_LATER_RULE)
        )
        for number in later
    )


def _second_round_reason(runs: Sequence[ReviewRun], findings: Sequence[ReviewFinding], round_1_head: str) -> str:
    """The accepted findings of round 1 at `round_1_head`, which start round 2: one that scored
    `SERIOUS_SCORE` or more, or any one on a high-risk PR."""
    round_1 = {run.id for run in runs if run.review_number == FIRST_ROUND and run.head_sha == round_1_head}
    scores = [finding.score for finding in findings if finding.run_id in round_1 and finding.gate_failed == "none"]
    if not scores:
        return "no stored rule started it, because round 1 holds no accepted finding"
    findings_word = "finding" if len(scores) == 1 else "findings"
    serious = sum(score >= SERIOUS_SCORE for score in scores)
    return f"round 1 holds {len(scores)} accepted {findings_word}, {serious} of them scored {SERIOUS_SCORE} or more"


def _third_round_reason(challenges: Sequence[Challenge], round_1_head: str) -> str:
    key = second_review_key(round_1_head)
    answers = [
        challenge.answer
        for challenge in challenges
        if challenge.names_event("second-review", key) and challenge.answer in MERGING_ANSWERS["second-review"]
    ]
    if not answers:
        return "no stored rule started it, because no challenger answered keep or change-rewrite at the signal second-review"
    return f"the challenger answered {answers[-1]} at the signal second-review"
