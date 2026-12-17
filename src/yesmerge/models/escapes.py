"""The escape line of a repair PR and the row of the table `escapes`."""

import re
from typing import Annotated, Literal, get_args

from pydantic import AwareDatetime, StringConstraints

from yesmerge.models import FrozenModel
from yesmerge.models.tier_changes import Tier

#: The step of the process that had the gap, in the order the agent asks the questions.
Cause = Literal["requirement", "environment", "failure-path", "no-test", "weak-test", "other"]
CAUSES: tuple[Cause, ...] = get_args(Cause)
#: The cause whose line carries a text.
OTHER_CAUSE: Cause = "other"
#: A stage of the development cycle.
StageLetter = Literal["A", "B", "C", "D", "E", "F", "G"]
STAGE_LETTERS: tuple[StageLetter, ...] = get_args(StageLetter)
#: How the review of stage E met the defect, in the order the agent asks the questions.
ReviewClass = Literal["none", "declined", "fix-incomplete", "fix-caused", "unseen", "missed"]
REVIEW_CLASSES: tuple[ReviewClass, ...] = get_args(ReviewClass)
#: The review classes whose line carries the URL of the finding that named the defect.
FINDING_CLASSES: tuple[ReviewClass, ...] = ("declined", "fix-incomplete")
#: A PR of another repository, `<owner>/<repo>#<n>`.
OTHER_REPO_PR = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[1-9][0-9]*")
#: The URL of a comment on a GitHub PR, such as a review comment `#discussion_r<id>`.
FINDING_URL = re.compile(
    r"https://github\.com/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(?P<pr>[1-9][0-9]*)"
    r"#(?:discussion_r|issuecomment-|pullrequestreview-)[0-9]+"
)


class EscapeLine(FrozenModel):
    """A parsed escape line. The form `Escape. None.` leaves every field empty. A causing PR fills
    `introduced_pr` when the PR is of the same repository, and `introduced_other_repo_pr` with
    `<owner>/<repo>#<n>` when the PR is of another repository. A row recorded before the review
    class leaves `review_class` empty."""

    introduced_pr: int | None = None
    introduced_other_repo_pr: Annotated[str, StringConstraints(pattern=rf"^{OTHER_REPO_PR.pattern}$")] | None = None
    stage: StageLetter | None = None
    cause: Cause | None = None
    cause_note: str | None = None
    review_class: ReviewClass | None = None
    #: The finding that named the defect, for a review class of `FINDING_CLASSES`.
    finding_url: Annotated[str, StringConstraints(pattern=rf"^{FINDING_URL.pattern}$")] | None = None


class NewEscape(EscapeLine):
    """A row of the table `escapes`: the escape line of a repair PR's work item."""

    work_item_id: int


class ListedEscape(NewEscape):
    """A row of the table `escapes` with the number of its repair PR and the time of the repair's merge."""

    repair_pr: int
    merged_at: AwareDatetime


class MergedPr(FrozenModel):
    """The work item of a PR that merged, its current tier, the time and the commit of its merge, the
    review class of each escape that names the PR as the causing PR, and the count of its review
    rounds at stage E."""

    work_item_id: int
    #: None when the work item holds no tier.
    tier: Tier | None
    merged_at: AwareDatetime
    #: The commit that `yesmerge deliver` recorded for the merge, None when the delivery holds none.
    merge_sha: str | None
    #: One review class per escape, in no order. None marks an escape recorded before the review class.
    escape_classes: tuple[ReviewClass | None, ...]
    review_rounds: int

    @property
    def escape_count(self) -> int:
        """The count of the escapes that name the PR as the causing PR."""
        return len(self.escape_classes)
