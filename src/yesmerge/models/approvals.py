"""The rows of `approvals`: what one message of the human allowed or stopped. Also a message as
the transcript records it, which the quote check reads, and the approval state that
`yesmerge approval show` prints."""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BeforeValidator, model_validator

from yesmerge.models import FrozenModel
from yesmerge.models.github import IssueReference

WORDS_LIMIT = 200

Decision = Literal["yes", "hold"]
#: Where a yes or a hold on an issue came from: a YesMerge command in a session or a terminal, or the
#: dashboard.
IssueSource = Literal["command", "dashboard"]
#: What decides a PR's approval, in the order that `approval_resolution` tries them.
ResolutionKind = Literal["hold", "own yes", "issue yes", "none"]
ApprovalStateName = Literal["none", "approved", "held"]


def _cut(words: str) -> str:
    return words[:WORDS_LIMIT]


class HumanMessage(FrozenModel):
    """One message the human typed into a session, as the session's transcript records it."""

    words: str
    at: AwareDatetime
    session_id: str
    #: The folder the session ran in when the human typed.
    folder: Path
    #: The transcript's own `sessionKind`, such as `bg` for a background session. None for an
    #: interactive session.
    session_kind: str | None
    #: The sessions whose transcripts hold the message: the session of the message, and each session
    #: forked from it, whose transcript copies the message. Empty in a message read from one line of a
    #: transcript, which does not name the file.
    held_by: frozenset[str] = frozenset()


class QuotedMessages(FrozenModel):
    """The messages of the human that a quote matches, split by whether their place counts."""

    counted: tuple[HumanMessage, ...]
    #: The messages of another session in a folder outside every checkout of the command's projects.
    elsewhere: tuple[HumanMessage, ...]


class HumanWords(FrozenModel):
    """One message of the human. The time it was said and its words, cut to `WORDS_LIMIT`
    characters, identify the message in the transcript of its session. A hold that no message
    matched carries empty words, and a hold typed outside any session an empty session."""

    said_at: AwareDatetime
    words: Annotated[str, AfterValidator(_cut)]
    said_in_session: str


class ApprovedHead(FrozenModel):
    """The work item of a PR that a yes approves, and the PR's head at the time of recording."""

    work_item_id: int
    #: The repository that holds the PR, such as `msoikis/devcycle`.
    repo: str
    pr: int
    head_sha: str


class NewYes(FrozenModel):
    """One command's yes: one message of the human about one or more PRs."""

    message: HumanWords
    heads: tuple[ApprovedHead, ...]
    recorded_at: AwareDatetime


class NewHold(FrozenModel):
    """One command's hold of one or more work items. The hold carries the human's words when the
    quote check found one message. Otherwise it carries the session that ran the command, empty
    outside any session, and the time of the command."""

    message: HumanWords | None
    caller_session: str
    work_item_ids: tuple[int, ...]
    recorded_at: AwareDatetime


class ApprovalRecord(HumanWords):
    """One yes or one hold of the human for one work item, as it is written."""

    work_item_id: int
    decision: Decision
    head_sha: str | None
    recorded_at: AwareDatetime


class Approval(ApprovalRecord):
    """One stored yes or hold. No row changes after it is written."""

    id: int


class WorkItemApproval(Approval):
    """An approval row with the PR number of its work item, and the repository of its project."""

    pr_number: int
    repo: str


def _items_from_text(value: object) -> object:
    """The items of a stored row, which the store keeps as numbers joined by commas."""
    if isinstance(value, str):
        return tuple(int(item) for item in value.split(",") if item)
    return value


class IssueApprovalRecord(HumanWords):
    """One yes or one hold of the human on one issue, as it is written. A yes names the items of the
    tier-human list that it covers, and a hold names none."""

    project_id: int
    issue_number: int
    decision: Decision
    items: Annotated[tuple[int, ...], BeforeValidator(_items_from_text)]
    source: IssueSource
    recorded_at: AwareDatetime


class IssueApproval(IssueApprovalRecord):
    """One stored yes or hold on an issue. No row changes after it is written."""

    id: int


class NewIssueDecision(FrozenModel):
    """One command's or one request's yes or hold on one or more issues of one project. A hold
    carries no items."""

    message: HumanWords
    project_id: int
    issue_numbers: tuple[int, ...]
    decision: Decision
    items: tuple[int, ...]
    source: IssueSource
    recorded_at: AwareDatetime


class ApprovalResolution(FrozenModel):
    """What decides a PR's approval: the hold of the PR or of an issue above it, the PR's own yes, the
    nearest issue's yes, or nothing. `row` is the row that decides, and `issue` the issue that holds
    it, or None for the PR's own row."""

    kind: ResolutionKind
    row: ApprovalRecord | IssueApprovalRecord | None
    issue: IssueReference | None

    @model_validator(mode="after")
    def _row_fits_the_kind(self) -> ApprovalResolution:
        """Every kind but `none` carries its deciding row: an own yes a row of the PR, an issue yes a row
        of the issue that `issue` names, and a hold a row of the PR or of `issue`."""
        fits = {
            "none": self.row is None and self.issue is None,
            "own yes": isinstance(self.row, ApprovalRecord) and self.issue is None,
            "issue yes": isinstance(self.row, IssueApprovalRecord) and self.issue is not None,
            "hold": isinstance(self.row, IssueApprovalRecord if self.issue is not None else ApprovalRecord),
        }
        if not fits[self.kind]:
            raise ValueError(f"a resolution of the kind {self.kind} carries the row {self.row!r} of {self.issue}")
        return self

    @property
    def items(self) -> tuple[int, ...]:
        """The items that an issue's yes covers, and none for every other resolution."""
        return self.row.items if isinstance(self.row, IssueApprovalRecord) else ()


class ApprovalState(FrozenModel):
    """Whether a PR's yes stands, from its newest row, with its newest yes and its newest hold. The
    approval of one PR also carries its resolution, which reads the issues above the PR."""

    pr: int
    state: ApprovalStateName
    yes: ApprovalRecord | None
    hold: ApprovalRecord | None
    resolution: ApprovalResolution | None = None
