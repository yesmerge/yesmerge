"""The rows of `work_items` and `leases`: one branch of work, and the sessions that held it. Also
what the claim function and the close of a work item take, and the refusals they
raise."""

from typing import Literal

from pydantic import AwareDatetime

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.tier_changes import Tier
from yesmerge.models.usage import UsageByModel

#: The start of the branch of the work on a backlog issue, which the issue's number ends.
BACKLOG_BRANCH_PREFIX = "backlog/"
Outcome = Literal["completed", "resolved", "abandoned", "dropped"]
AcquiredBy = Literal["runner", "human", "takeover", "resume"]


class WorkItem(FrozenModel):
    """One branch of one project, from the start of the work to its close."""

    id: int
    project_id: int
    branch: str
    pr_number: int | None
    started_at: AwareDatetime
    closed_at: AwareDatetime | None
    outcome: Outcome | None
    usage: UsageByModel | None
    """The tokens by model, then by kind, over the item's lease windows. Written once at close."""


class Lease(FrozenModel):
    """One session held one work item from one time to another. The session id is None only for
    a claim whose session has not appeared yet."""

    id: int
    work_item_id: int
    session_id: str | None
    acquired_by: AcquiredBy
    started_at: AwareDatetime
    ended_at: AwareDatetime | None
    end_reason: str | None

    @property
    def held_by(self) -> str:
        """The holder as a message names it: its session, or the claim that waits for one."""
        if self.session_id is None:
            return f"a {self.acquired_by} claim that no session has taken yet"
        return f"session {self.session_id}"


class BranchLease(Lease):
    """A lease with the project and the branch of its work item, as a command names it."""

    project_id: int
    branch: str


class Intake(FrozenModel):
    """The tier a new work item starts with, and the intake criterion that decided it."""

    tier: Tier
    criterion: str


class NewWorkItem(FrozenModel):
    """A work item to create for a branch, with the tier it starts with. A work item without an intake
    is untiered until the intake line of its PR gives the first tier."""

    project_id: int
    branch: str
    intake: Intake | None
    at: AwareDatetime


class LeaseEnd(FrozenModel):
    """An open lease, as a command read it, and the reason a claim or a close ends it."""

    lease: Lease
    reason: str


class Claim(FrozenModel):
    """What the claim function needs to open a lease on a branch. `intake` is the tier of a work
    item the claim creates, and goes unused when the branch has an open work item. With `untiered`,
    the claim creates a work item without an intake. `ends` is the open lease the claim ends first,
    in the same transaction."""

    project_id: int
    branch: str
    session_id: str | None
    acquired_by: AcquiredBy
    at: AwareDatetime
    intake: Intake | None = None
    untiered: bool = False
    ends: LeaseEnd | None = None


class Closing(FrozenModel):
    """What closes an open work item. `ends` is the item's open lease, which the
    close ends first, in the same transaction. `usage` is the sum over the item's lease windows."""

    work_item: WorkItem
    outcome: Outcome
    usage: UsageByModel
    at: AwareDatetime
    ends: LeaseEnd | None = None


class ClosedWorkItem(FrozenModel):
    """A closed work item as the history shows it, with its repository and its newest tier. An item
    that a removed import command created can have no tier."""

    id: int
    project_id: int
    repo: str
    branch: str
    pr_number: int | None
    tier: Tier | None
    outcome: Outcome
    started_at: AwareDatetime
    closed_at: AwareDatetime
    usage: UsageByModel | None


class LeaseHeldError(YesMergeError):
    """A lease was refused because `holder` is open on the same work item, or, when `of_session`
    is true, because the same session holds `holder` on another work item."""

    def __init__(self, holder: BranchLease, *, of_session: bool) -> None:
        super().__init__(f"the open lease {holder.id} of {holder.branch} is held by {holder.held_by}")
        self.holder = holder
        self.of_session = of_session


class LeaseChangedError(YesMergeError):
    """A lease ended or took a session between the command's read and its write."""

    def __init__(self, lease: Lease) -> None:
        super().__init__(f"lease {lease.id} changed since this command read it; run the command again")


class WorkItemChangedError(YesMergeError):
    """A work item closed, or a lease of it opened, between the command's read and its write."""

    def __init__(self, item: WorkItem) -> None:
        super().__init__(f"the work item of {item.branch} changed since this command read it; run the command again")


class PullRequestTakenError(YesMergeError):
    """A PR number refused for a work item, because another work item of the project holds it."""
