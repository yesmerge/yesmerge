"""The row of `tier_changes`: the intake tier of a work item and every later move. Also the tier of
a work item as `yesmerge tier show` prints it, and the causes a new move may carry."""

from typing import Literal, get_args

from pydantic import AwareDatetime

from yesmerge.models import FrozenModel

#: The tiers in order of the human's attention: auto merges without the human, human waits for the
#: human's yes.
Tier = Literal["auto", "human"]
#: The tier of a PR whose work item holds no tier, or that has no work item of the project.
UNKNOWN_TIER = "unknown"
#: The tiers in the order in which a report lists them.
TIER_ORDER = (*get_args(Tier), UNKNOWN_TIER)
#: The demotion triggers of `yesmerge tier demote`. The command refuses `contradiction`, and prints the
#: `yesmerge challenge pr` command that settles the contradiction.
AgentDemotionTrigger = Literal["list-item", "contradiction"]
#: The triggers with which `yesmerge challenge pr` moves a pull request itself: one trigger for each of
#: the signals `escalation`, `forecast` and `failed-fixes`, and `challenge` at every other signal.
ChallengeDemotionTrigger = Literal["escalation", "forecast-overrun", "failed-fixes", "challenge"]
#: The trigger of a demotion for an item of the human list found during the work.
LIST_ITEM_TRIGGER: AgentDemotionTrigger = "list-item"
#: The trigger of a demotion for a PR of another session that makes the opposite choice.
CONTRADICTION_TRIGGER: AgentDemotionTrigger = "contradiction"
#: The promotion grounds of the development-cycle standard, the cause of a `yesmerge tier promote`.
PromotionGround = Literal["misread-list", "scope-reduced"]
#: The ground of a promotion of a PR that no longer touches the listed item.
SCOPE_REDUCED_GROUND: PromotionGround = "scope-reduced"
#: How `yesmerge tier` moves a tier: a demotion, a promotion, or the human's set in any direction.
TierMoveKind = Literal["demote", "promote", "set"]


class NewTierChange(FrozenModel):
    """One tier of a work item and its cause: the intake criterion, the demotion trigger or the
    promotion ground."""

    work_item_id: int
    tier: Tier
    cause: str
    reason: str
    at: AwareDatetime


class TierChange(NewTierChange):
    """One recorded tier. The first row of a work item is its intake, the newest its tier."""

    id: int


class WorkItemTierChange(TierChange):
    """A recorded tier with the branch and the PR number of its work item."""

    branch: str
    pr_number: int | None


class TierState(FrozenModel):
    """The tier of one work item, as `yesmerge tier show` prints it."""

    pr: int | None
    branch: str
    intake: Tier
    tier: Tier
    #: Every tier the work item has held, the intake first.
    path: tuple[Tier, ...]
    #: The cause and the reason of the newest row.
    cause: str
    reason: str
