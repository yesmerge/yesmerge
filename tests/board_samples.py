"""Facts of the board built in the test: a parent issue's plan, its sub-issues, the gate of an open PR,
and the approvals, the tiers and the sessions a row reads."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import cast

from yesmerge.domain.backlog import ItemText, item_body
from yesmerge.domain.kinds import backlog_branch
from yesmerge.models.approvals import Approval, Decision
from yesmerge.models.board import BoardFacts, BranchFacts, Holder, IssuePlanFacts, LastTurn, MergedTaskFacts
from yesmerge.models.deliveries import DeliveryFacts, DeliveryStep
from yesmerge.models.gate import ApprovalReason, GateCheck, GateResult
from yesmerge.models.github import (
    NO_SUB_ISSUES,
    BranchPullRequest,
    Closing,
    ListedIssue,
    OpenPullRequest,
)
from yesmerge.models.tier_changes import Tier, TierState
from yesmerge.models.work import Outcome, WorkItem

NOW = datetime(2026, 9, 26, 12, 0, tzinfo=UTC)
OPENED = NOW - timedelta(days=1)
HEAD = "c" * 40
#: The checks of the gate's table, `approval` apart.
CHECKS = (
    "tier_history",
    "intake_line",
    "checkpoint",
    "protected_paths",
    "review_clean",
    "escalations_answered",
    "evidence",
    "migrations",
    "mergeable",
    "previous_delivery",
)
RUNS = Holder(runs_as_worker=True, interactive=False)
LIVES = Holder(runs_as_worker=False, interactive=True)
LIVES_IN_A_TURN = Holder(runs_as_worker=False, interactive=True, in_turn=True)
IDLE = Holder(runs_as_worker=False, interactive=False)


def sub_issue(  # noqa: PLR0913
    number: int, *after: int, closing: Closing | None = None, opened: datetime = OPENED, closed: datetime = NOW
) -> ListedIssue:
    """Sub-issue `number` of parent #50, opened at `opened`, whose After line names `after`. A `closing`
    closes the issue at `closed`."""
    return ListedIssue(
        number=number,
        title=f"Issue {number}",
        body=item_body(ItemText(why="why", where="where", source="source", after=after)),
        labels=("backlog",),
        created_at=opened,
        repo="acme/widget",
        parent=50,
        sub_issues=NO_SUB_ISSUES,
        closed_at=None if closing is None else closed,
        closing=closing,
        author="acme",
        author_role="OWNER",
    )


def issue_plan(*sub_issues: ListedIssue, parent: int = 50) -> IssuePlanFacts:
    return IssuePlanFacts(parent=parent, name=f"#{parent} The parent", sub_issues=sub_issues)


def pull(number: int, *, merged: bool = False, closed: bool = False, draft: bool = False) -> BranchPullRequest:  # noqa: PLR0913
    return BranchPullRequest(
        number=number,
        title=f"PR {number}",
        draft=draft,
        created_at=OPENED,
        closed_at=NOW if merged or closed else None,
        merged_at=NOW if merged else None,
        author="acme",
        author_role="OWNER",
    )


def open_pull(  # noqa: PLR0913
    number: int, branch: str, *, created: datetime = OPENED, updated: datetime = NOW, draft: bool = False
) -> OpenPullRequest:
    return OpenPullRequest(
        number=number,
        title=f"PR {number}",
        head_branch=branch,
        head_sha=HEAD,
        draft=draft,
        labels=(),
        created_at=created,
        updated_at=updated,
        author="acme",
        author_role="OWNER",
    )


def gate(pr: int, *failing: str, approval: ApprovalReason = "ok", tier: Tier = "human") -> GateResult:
    """The gate of a tiered PR: each check of `failing` fails, and `approval` gives the approval's reason."""
    checks = [GateCheck(name=name, passed=name not in failing, detail="") for name in CHECKS]
    checks.append(GateCheck(name="approval", passed=approval == "ok", detail="", reason=approval))
    return GateResult(pr=pr, head=HEAD, tier=tier, passed=not failing and approval == "ok", checks=tuple(checks))


def untiered_gate(pr: int) -> GateResult:
    return GateResult(
        pr=pr, head=HEAD, tier=None, passed=False, checks=(GateCheck(name="tier_history", passed=False, detail=""),)
    )


def tier_state(tier: Tier, intake: Tier | None = None, *, cause: str = "criterion 1", reason: str = "") -> TierState:  # noqa: PLR0913
    first = intake or tier
    return TierState(pr=None, branch="", intake=first, tier=tier, path=(first, tier), cause=cause, reason=reason)


def approval(decision: Decision, said_at: datetime = OPENED) -> Approval:
    return Approval(
        id=1,
        work_item_id=1,
        decision=decision,
        said_at=said_at,
        words="yes" if decision == "yes" else "hold",
        said_in_session="session-1",
        head_sha=HEAD if decision == "yes" else None,
        recorded_at=said_at,
    )


def work_item(outcome: Outcome | None = None) -> WorkItem:
    return WorkItem(
        id=1,
        project_id=1,
        branch="",
        pr_number=None,
        started_at=OPENED,
        closed_at=NOW if outcome else None,
        outcome=outcome,
        usage=None,
    )


def turn(turn_end_line: str, at: datetime = NOW, text: str = "") -> LastTurn:
    return LastTurn(
        turn_end_line=turn_end_line, at=at, text=text or f"The brief.\n\n{turn_end_line}", last_response=True
    )


def delivery(stage: DeliveryStep, **fields: object) -> DeliveryFacts:
    """An open delivery at `stage`, whose PR merged at `OPENED`."""
    row: dict[str, object] = {
        "id": int(stage) + 1,
        "work_item_id": int(stage) + 1,
        "evaluated_head": HEAD,
        "stage": stage,
        "merge_sha": HEAD,
        "merged_at": OPENED,
        "deployed_at": OPENED,
        "verification": None,
        "note": None,
        "closed_at": None,
        "owner_pid": None,
        "owner_started_at": None,
        "migration_files": [],
        "pr_number": 100 + int(stage),
        "branch": f"delivered/{int(stage)}",
        "outcome": None,
    }
    return DeliveryFacts.model_validate(row | fields)


def merged_task(stage: DeliveryStep, **fields: object) -> MergedTaskFacts:
    """The open delivery of PR #7 at `stage`, whose owner is gone and whose PR body holds no command."""
    task = {
        "row": delivery(stage, pr_number=7),
        "owner_lives": False,
        "pr_title": "PR 7",
        "commands": (),
        "lines_above": (),
        "production_check": False,
    }
    return MergedTaskFacts.model_validate(task | fields)


def board_facts(
    branches: Mapping[str, BranchFacts], open_pulls: Sequence[OpenPullRequest] = (), **more: object
) -> BoardFacts:
    """The facts of `branches`, of the open PRs `open_pulls` and of the parent issues of
    `more["issue_plans"]`, where a sub-issue's branch that `branches` leaves out has no PR and no work."""
    issue_plans = cast(Sequence[IssuePlanFacts], more.get("issue_plans", ()))
    sub_issue_branches = [backlog_branch(issue.number) for each in issue_plans for issue in each.sub_issues]
    every = {name: BranchFacts(branch=name) for name in sub_issue_branches}
    every |= {branch: facts.model_copy(update={"branch": branch}) for branch, facts in branches.items()}
    return BoardFacts.model_validate({"now": NOW, "open_pull_requests": open_pulls, "branches": every} | more)
