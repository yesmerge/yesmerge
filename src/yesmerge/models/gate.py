"""The gate's outcome for a PR: each check's pass or fail and its detail, and the whole gate's
verdict."""

from typing import Literal

from yesmerge.models import FrozenModel
from yesmerge.models.tier_changes import Tier

#: Why `approval` passed or failed. Every other check leaves it empty.
ApprovalReason = Literal["", "ok", "want-of-yes", "held"]


class CheckOutcome(FrozenModel):
    passed: bool
    #: Why the check passed or failed, in one line of the gate's table.
    detail: str
    reason: ApprovalReason = ""


class GateCheck(CheckOutcome):
    """One named check of the gate's table."""

    name: str


class GateResult(FrozenModel):
    """The gate at the PR's head. `tier` is None for a PR without a tier, which runs no check after
    `tier_history`. `head` is empty when GitHub could not give the PR."""

    pr: int
    head: str
    tier: Tier | None
    passed: bool
    checks: tuple[GateCheck, ...]
