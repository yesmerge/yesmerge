"""The lines of `yesmerge escapes trace`: the rounds of stage E of the PR that brought an escape, its
findings, and which commit wrote each line that the repair PR removes or changes."""

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from itertools import groupby

from yesmerge.domain.direction import FindingPlace
from yesmerge.models.reviews import ReviewRun

#: The length of a commit id as the trace prints it.
SHORT_SHA_LENGTH = 8
#: The place of a finding whose comment stands in the conversation of the PR, not on a file.
CONVERSATION_PLACE = "conversation"


@dataclass(frozen=True)
class CausingCommits:
    """The commits that the causing PR brought to the default branch, and those of them that the
    head of its newest round 1 holds."""

    pr: int
    written: Set[str]
    read_by_round_1: Set[str]

    def origin(self, commit: str) -> str:
        """Where the commit that wrote a line stands against the causing PR and its round 1."""
        if commit not in self.written:
            return f"not by #{self.pr}"
        return "round 1 or before" if commit in self.read_by_round_1 else "after round 1"


def round_lines(runs: Sequence[ReviewRun]) -> list[str]:
    """One line per round of stage E, oldest first: the round's number, its head, and the vendor, the
    role and the status of each run. `runs` is ordered oldest first, and a round is the runs in a row
    with one review number and one head."""
    return [
        f"round {number} at {head[:SHORT_SHA_LENGTH]}: "
        + ", ".join(f"{run.vendor} {run.role} {run.status}" for run in group)
        for (number, head), group in groupby(runs, key=lambda run: (run.review_number, run.head_sha))
    ]


def finding_line(place: FindingPlace, run: ReviewRun) -> str:
    """The round, the vendor and the place of one finding, its score, its gate, its fix and its URL."""
    finding = place.finding
    where = CONVERSATION_PLACE if place.path is None else f"{place.path}:{place.line or 'file'}"
    gate = "accepted" if finding.gate_failed == "none" else f"failed gate {finding.gate_failed}"
    return (
        f"round {run.review_number}, {run.vendor}, {where}, score {finding.score}, {gate}, "
        f"fix {finding.fix_disposition}, {finding.comment_url}"
    )


def blamed_lines(path: str, commit_of_line: Mapping[int, str], causing: CausingCommits) -> list[str]:
    """One line per run of consecutive lines of `path` that one commit wrote: the lines, the origin of
    the commit and the commit. Two lines fall in one run when they share the commit and the gap between
    their numbers equals the gap between their places in the sorted lines."""
    runs = groupby(enumerate(sorted(commit_of_line)), key=lambda pair: (commit_of_line[pair[1]], pair[1] - pair[0]))
    return [
        f"{path}:{_span([number for _, number in run])}: {causing.origin(commit)}, {commit[:SHORT_SHA_LENGTH]}"
        for (commit, _), run in runs
    ]


def _span(numbers: Sequence[int]) -> str:
    """The one number of a run, or its first and its last number."""
    return str(numbers[0]) if len(numbers) == 1 else f"{numbers[0]}-{numbers[-1]}"
