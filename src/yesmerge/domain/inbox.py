"""The inbox and the items that ask the human: the four inbox lists with the deliveries owed an
observation, and the needs-you rows with their asks and ranks. The functions read one `BoardFacts`
and the board that `domain.board` derives from it."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Literal

from yesmerge.domain import board as board_rules
from yesmerge.domain.approvals import is_held, standing_yes
from yesmerge.domain.deliveries import owed_observations
from yesmerge.domain.direction import PROTECTED_CHANGE
from yesmerge.domain.tiers import SPEC_ITEM, attention, quotes
from yesmerge.domain.turn_end import DECISION_TURN_END_LINE, approval_pr
from yesmerge.models.approvals import Approval
from yesmerge.models.board import (
    FINISHED_STATES,
    AskWords,
    Board,
    BoardFacts,
    BoardRow,
    BranchFacts,
    Inbox,
    InboxRow,
    ItemKind,
    NeedsYouRow,
)
from yesmerge.models.github import OpenPullRequest
from yesmerge.models.tier_changes import LIST_ITEM_TRIGGER

#: A row that has waited this long is stale.
STALE_AFTER = timedelta(days=2)
#: A tier-auto PR untouched this long, while nothing holds every merge, has stalled.
STALLED_AFTER = timedelta(hours=3)
#: A standing approval joins the approved-and-undelivered list at this age, question Q1.
UNDELIVERED_AFTER = timedelta(hours=1)

#: The ask of an item whose worker's ask the human answered in another session.
ANSWERED_ASK: AskWords = "Look — you answered it in another session"

_InboxList = Literal["waiting_for_human", "untiered", "approved_undelivered", "stalled_autonomous"]


def inbox(facts: BoardFacts, board: Board) -> Inbox:
    """The inbox of the project's open PRs that are not drafts."""
    board_rows = _rows_by_branch(board)
    lists: dict[_InboxList, list[InboxRow]] = {
        "waiting_for_human": [],
        "untiered": [],
        "approved_undelivered": [],
        "stalled_autonomous": [],
    }
    for pull in facts.open_pull_requests:
        entry = None if pull.draft else _entry(pull, facts, board_rows.get(pull.head_branch))
        if entry is not None:
            lists[entry[0]].append(entry[1])
    return Inbox(
        waiting_for_human=_ranked(lists["waiting_for_human"]),
        untiered=_ranked(lists["untiered"]),
        approved_undelivered=_ranked(lists["approved_undelivered"]),
        stalled_autonomous=_ranked(lists["stalled_autonomous"]),
        observations_owed=tuple(owed_observations(facts.deliveries)),
    )


def needs_you(facts: BoardFacts, board: Board, listed: Inbox) -> tuple[NeedsYouRow, ...]:
    """The items that ask the human, ranked by `blocks`, then by age. A PR item whose PR a holder works
    on is left out, unless the PR is held or its board row waits for the human. A row whose PR is on an
    inbox list gets no decision item. A row that shows the open delivery of its branch keeps its decision
    item beside the item of a later PR of the branch. The item of a branch with a `newer_answer` sends the
    human to the session of the answer, as `_after_the_answer` says."""
    board_rows = _rows_by_branch(board)
    kinds: tuple[tuple[ItemKind, tuple[InboxRow, ...]], ...] = (
        ("waiting", listed.waiting_for_human),
        ("untiered", listed.untiered),
        ("stalled", listed.stalled_autonomous),
    )
    items = [
        _pr_item(kind, row, facts)
        for kind, rows in kinds
        for row in rows
        if row.on_hold or not _worked_short_of_the_yes(facts.branches[row.branch], board_rows.get(row.branch), row.pr)
    ]
    listed_rows = (
        *listed.waiting_for_human,
        *listed.untiered,
        *listed.approved_undelivered,
        *listed.stalled_autonomous,
    )
    items += _decision_items(facts, board, {row.pr for row in listed_rows})
    return _ranked(_after_the_answer(item, facts.branches[item.branch]) for item in items)


def awaiting_the_human(listed: Inbox) -> frozenset[int]:
    """The PRs that the inbox lists as waiting for a yes or a tier."""
    return frozenset(row.pr for row in (*listed.waiting_for_human, *listed.untiered))


def waits_for_you(row: BoardRow, branch: BranchFacts, awaiting: frozenset[int]) -> bool:
    """Whether the board shows the row as `waiting for you`: the row waits for the human, or no holder
    drives it while it is in review and its PR is among `awaiting`, or while it is in review or working
    and its worker asked a decision."""
    if row.state == "waiting for the human":
        return True
    if branch.driven:
        return False
    if branch.last_turn_end_line == DECISION_TURN_END_LINE:
        return row.state in ("in review", "working")
    return row.state == "in review" and row.pr in awaiting


def is_within_the_hour(yes: Approval, now: datetime) -> bool:
    """Whether a standing yes is too young for the approved-and-undelivered list, question Q1."""
    return now - yes.said_at < UNDELIVERED_AFTER


def is_stale(waiting_since: datetime, now: datetime) -> bool:
    return now - waiting_since >= STALE_AFTER


def _entry(pull: OpenPullRequest, facts: BoardFacts, board_row: BoardRow | None) -> tuple[_InboxList, InboxRow] | None:
    """The list that holds the PR, with its row. Tier human waits for the human's yes once no holder
    works on the PR, while the PR is held, or once the PR's `board_row` waits for the human. Tier
    auto needs no yes, unless the gate's last run found that `approve_every_pr` holds the PR for the
    human's yes. A row waits from the worker's ask for the yes, the PR's
    opening when no worker asked, the yes, or the PR's last change."""
    branch = facts.branches[pull.head_branch]
    tier = None if branch.tier is None else branch.tier.tier
    row = InboxRow(
        pr=pull.number,
        branch=pull.head_branch,
        title=pull.title,
        tier=tier,
        head=pull.head_sha,
        waiting_since=pull.created_at,
        blocks=0 if board_row is None else board_row.blocks,
    )
    if tier is None:
        return "untiered", row
    reason = board_rules.approval_reason(branch.gate)
    if tier == "auto" and reason != "want-of-yes":
        # A worker that ended at `GATE: decision` waits for the human, so its decision item stands for the PR.
        asks = branch.last_turn_end_line == DECISION_TURN_END_LINE
        stalled = (
            not asks and not board_rules.holds_every_merge(branch.gate) and facts.now - pull.updated_at >= STALLED_AFTER
        )
        return ("stalled_autonomous", row.model_copy(update={"waiting_since": pull.updated_at})) if stalled else None
    yes = standing_yes(branch.approvals)
    held = is_held(branch.approvals) or reason == "held"
    if not held and yes is None and reason == "ok":
        # The yes on an issue above the PR approves it, as the gate's last run found, and its worker
        # carries the PR to the merge.
        return None
    if held or yes is None:
        if _worked_short_of_the_yes(branch, board_row, pull.number) and not held:
            return None
        asked_at = _asked_for_the_yes_at(branch, pull.number) or pull.created_at
        return "waiting_for_human", row.model_copy(update={"on_hold": held, "waiting_since": asked_at})
    if is_within_the_hour(yes, facts.now):
        return None
    return "approved_undelivered", row.model_copy(update={"waiting_since": yes.said_at})


def _pr_item(kind: ItemKind, row: InboxRow, facts: BoardFacts) -> NeedsYouRow:
    """The item of a listed PR."""
    branch = facts.branches[row.branch]
    return NeedsYouRow(
        kind=kind,
        ask=_ask(kind, branch),
        branch=row.branch,
        pr=row.pr,
        tier=row.tier,
        held=row.on_hold,
        blocks=row.blocks,
        waiting_since=row.waiting_since,
        text="",
    )


def _asked_for_the_yes_at(branch: BranchFacts, pr: int) -> datetime | None:
    """The time of the worker's last turn when that turn ended with `GATE: approval` for the PR."""
    turn = branch.last_turn
    return turn.at if turn is not None and approval_pr(turn.turn_end_line) == pr else None


def _decision_items(facts: BoardFacts, board: Board, listed_prs: set[int]) -> list[NeedsYouRow]:
    """An item for each unfinished sub-issue of a parent issue and each row on no plan whose PR is on
    no inbox list, that no live holder drives, and whose worker `asks_a_decision`. The item's text is the
    model response that asks the decision."""
    items: list[NeedsYouRow] = []
    for row in board.rows:
        branch = facts.branches[row.branch]
        turn = branch.last_turn
        if row.state in FINISHED_STATES or row.pr in listed_prs or branch.driven or turn is None:
            continue
        if board_rules.asks_a_decision(branch):
            items.append(
                NeedsYouRow(
                    kind="decision",
                    ask="Decide",
                    branch=row.branch,
                    pr=None,
                    tier=None,
                    held=False,
                    blocks=row.blocks,
                    waiting_since=turn.at,
                    text=turn.text,
                )
            )
    return items


def _after_the_answer(item: NeedsYouRow, branch: BranchFacts) -> NeedsYouRow:
    """The item, or for a branch with a `newer_answer` an item of the kind `answered` from the moment
    of the answer. The human answered the worker's ask in another session, and that session may ask
    a newer question."""
    answer = branch.newer_answer
    if answer is None:
        return item
    return item.model_copy(update={"kind": "answered", "ask": ANSWERED_ASK, "waiting_since": answer.said_at})


#: What each kind of item that asks the human waits for.
WAIT_PHRASES: dict[ItemKind, str] = {
    "waiting": "waits for your yes",
    "untiered": "has no tier",
    "stalled": "has not moved",
    "decision": "waits for your decision",
    "answered": "waits in the session where you answered",
}


def _ask(kind: ItemKind, facts: BranchFacts) -> AskWords:
    """What a PR item asks of the human. A tier more attended than the intake tier asks for the
    spec's approval when a list item demotion quotes the spec item. Every other list item demotion,
    such as the checkpoint's demotion on a protected path, asks for the implementation's approval.
    A move by the answer of the small-change check also asks for the
    implementation's approval. Any other move asks the human to decide a demoted PR."""
    tier = facts.tier
    if kind == "stalled":
        return "Look — nobody is driving it"
    if tier is not None and attention(tier.tier) > attention(tier.intake):
        if tier.cause == LIST_ITEM_TRIGGER and quotes(tier.reason, SPEC_ITEM):
            return "Approve the spec"
        if tier.cause == LIST_ITEM_TRIGGER or facts.tier_signal == PROTECTED_CHANGE:
            return "Approve the implementation"
        return "Decide a demoted PR"
    return "Approve the implementation"


def _worked_short_of_the_yes(facts: BranchFacts, board_row: BoardRow | None, pr: int) -> bool:
    """Whether a holder works on PR `pr` while the PR's `board_row` does not wait for the human. A
    holder works on the PR when it drives the branch. An interactive session also works on the
    PR between its turns, while its last turn ended with no `GATE: approval` of the PR. So does a
    session that works on the PR without a lease, such as a session that builds a second PR. A row that
    waits for the human wants only the yes, and its session no longer works on it. A row that shows
    another PR, such as the open delivery of the branch, leaves the test to the PR's own facts, when the
    branch's gate is the PR's gate."""
    if board_row is not None and board_row.state == "waiting for the human":
        return False
    own_gate = facts.gate is not None and facts.gate.pr == pr
    if board_row is not None and board_row.pr != pr and own_gate and board_rules.wants_only_the_yes(facts):
        return False
    return facts.driven or facts.works_without_lease or (facts.kept and _asked_for_the_yes_at(facts, pr) is None)


def _rows_by_branch(board: Board) -> dict[str, BoardRow]:
    return {row.branch: row for row in board.rows}


def _ranked[Row: (InboxRow, NeedsYouRow)](rows: Iterable[Row]) -> tuple[Row, ...]:
    return tuple(sorted(rows, key=lambda row: (-row.blocks, row.waiting_since)))
