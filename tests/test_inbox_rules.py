"""The inbox and the items that ask the human, over facts built in the test."""

from datetime import datetime, timedelta

import pytest
from board_samples import (
    LIVES,
    LIVES_IN_A_TURN,
    NOW,
    OPENED,
    RUNS,
    approval,
    board_facts,
    delivery,
    gate,
    issue_plan,
    merged_task,
    open_pull,
    pull,
    sub_issue,
    tier_state,
    turn,
    work_item,
)

from yesmerge.domain.board import board
from yesmerge.domain.inbox import inbox, is_stale, needs_you
from yesmerge.domain.tiers import SPEC_ITEM
from yesmerge.models.answers import HumanAnswer
from yesmerge.models.board import BoardFacts, BranchFacts, NeedsYouRow
from yesmerge.models.deliveries import DeliveryStep
from yesmerge.models.tier_changes import Tier

#: The reason that the checkpoint writes when the checkpoint demotes a PR on a protected path, which
#: quotes no item of the tier-human list.
CHECKPOINT_DEMOTION_REASON = "yesmerge complexity checkpoint: protected paths need tier human: AGENTS.md"

#: The parent issue's plan whose sub-issue #41 blocks #42, and whose sub-issue #41 carries PR #31.
PLAN = issue_plan(sub_issue(41), sub_issue(42, 41))


def branch(**fields: object) -> BranchFacts:
    return BranchFacts.model_validate({"branch": ""} | fields)


def tiered(tier: Tier, **fields: object) -> BranchFacts:
    return branch(tier=tier_state(tier), **fields)


def key_of(item: NeedsYouRow) -> str:
    """The item's name in the expected lists: `pr:<n>` of a PR item, `decision:<branch>` of a decision."""
    return f"decision:{item.branch}" if item.pr is None else f"pr:{item.pr}"


def facts_of(branches: dict[str, BranchFacts], **more: object) -> BoardFacts:
    """The facts of `PLAN` and of an open PR on each branch of `branches`, numbered by its last part."""
    pulls = [
        open_pull(int(name.rsplit("/", 1)[1]), name, created=OPENED + timedelta(minutes=int(name.rsplit("/", 1)[1])))
        for name in branches
        if name.startswith("pr/")
    ]
    return board_facts(branches, pulls, issue_plans=[PLAN], **more)


def test_the_inbox_lists_each_open_pr_by_what_it_waits_for() -> None:
    four_hours_ago = NOW - timedelta(hours=4)
    facts = board_facts(
        {
            "backlog/41": tiered("human", pull_requests=(pull(31),)),
            "pr/21": branch(),
            "pr/22": tiered("human"),
            "pr/23": tiered("human", approvals=(approval("yes"), approval("hold"))),
            "pr/24": tiered("human", approvals=(approval("yes", NOW - timedelta(minutes=30)),)),
            "pr/25": tiered("human", approvals=(approval("yes", NOW - timedelta(hours=2)),)),
            "pr/26": tiered("auto"),
            "pr/27": tiered("auto", gate=gate(27, "previous_delivery", tier="auto")),
            "pr/28": tiered("auto"),
            "pr/30": tiered("human"),
        },
        [
            open_pull(31, "backlog/41", created=NOW),
            open_pull(21, "pr/21"),
            open_pull(22, "pr/22", created=OPENED + timedelta(minutes=1)),
            open_pull(23, "pr/23"),
            open_pull(24, "pr/24"),
            open_pull(25, "pr/25"),
            open_pull(26, "pr/26", updated=four_hours_ago),
            open_pull(27, "pr/27", updated=four_hours_ago),
            open_pull(28, "pr/28", updated=NOW - timedelta(hours=1)),
            open_pull(30, "pr/30", draft=True),
        ],
        issue_plans=[PLAN],
        deliveries=[delivery(DeliveryStep.MERGED), delivery(DeliveryStep.VERIFIED)],
    )
    listed = inbox(facts, board(facts))
    assert [(row.pr, row.on_hold, row.blocks) for row in listed.waiting_for_human] == [
        (31, False, 1),
        (23, True, 0),
        (22, False, 0),
    ]
    assert [(row.pr, row.tier) for row in listed.untiered] == [(21, None)]
    assert [(row.pr, row.waiting_since) for row in listed.approved_undelivered] == [(25, NOW - timedelta(hours=2))]
    assert [(row.pr, row.waiting_since) for row in listed.stalled_autonomous] == [(26, four_hours_ago)]
    assert [row.pr_number for row in listed.observations_owed] == [104]


def test_a_pr_that_a_holder_works_on_waits_for_no_yes_unless_the_pr_is_held() -> None:
    facts = facts_of(
        {
            "pr/1": tiered("human", holder=RUNS),
            "pr/2": tiered("human", holder=LIVES_IN_A_TURN),
            "pr/3": tiered("human", holder=RUNS, approvals=(approval("hold"),)),
            "pr/4": tiered("human", holder=LIVES, last_turn=turn("GATE: approval #4")),
            "pr/5": tiered("human"),
            "pr/6": tiered("human", holder=LIVES, last_turn=turn("GATE: approval #9")),
        }
    )
    assert [row.pr for row in inbox(facts, board(facts)).waiting_for_human] == [3, 5, 4]


def test_an_interactive_session_between_turns_asks_no_yes_before_it_asks_for_the_yes() -> None:
    """Escape test: spec PR #135 of acme/clinic-bot failed `review_clean` and
    `evidence`, and its interactive session paused between turns of stage E. The dashboard showed
    Approve the spec."""
    stage_e = {"gate": gate(0, "review_clean", "evidence", approval="want-of-yes", tier="human")}
    facts = facts_of(
        {
            "pr/1": tiered("human", holder=LIVES, **stage_e),
            "pr/2": tiered("human", holder=LIVES, last_turn=turn("GATE: reply"), **stage_e),
            "pr/3": tiered("human", holder=LIVES, last_turn=turn("GATE: approval #3"), **stage_e),
        }
    )
    assert [row.pr for row in inbox(facts, board(facts)).waiting_for_human] == [3]
    assert [key_of(item) for item in items_of(facts)] == ["pr:3"]


def test_a_pr_that_wants_only_the_yes_asks_no_yes_while_its_session_still_works() -> None:
    """Escape test: PR 261 of acme/clinic-bot wanted only the yes while its
    interactive session, last ended at `GATE: waiting`, still answered review round 2. The dashboard
    showed Approve the implementation."""
    wants_the_yes = {"gate": gate(0, approval="want-of-yes", tier="human"), "clean_review": True}
    facts = board_facts(
        {
            "backlog/41": tiered("human", pull_requests=(pull(31),), holder=LIVES_IN_A_TURN, **wants_the_yes),
            "pr/2": tiered("human", holder=RUNS, **wants_the_yes),
            "pr/3": tiered(
                "human", holder=LIVES, last_turn=turn("GATE: waiting review round 2 of #3"), **wants_the_yes
            ),
            "pr/4": tiered("human", holder=LIVES, last_turn=turn("GATE: approval #4"), **wants_the_yes),
            "pr/5": tiered("human", holder=LIVES, last_turn=turn("GATE: reply"), **wants_the_yes),
            "pr/6": tiered("human", last_turn=turn("GATE: waiting review round 2 of #6"), **wants_the_yes),
        },
        [open_pull(31, "backlog/41"), *(open_pull(number, f"pr/{number}") for number in range(2, 7))],
        issue_plans=[PLAN],
    )
    assert {row.pr for row in inbox(facts, board(facts)).waiting_for_human} == {4, 5, 6}
    assert {key_of(item) for item in items_of(facts)} == {"pr:4", "pr:5", "pr:6"}


def test_a_pr_whose_live_session_gave_its_lease_back_asks_no_yes_before_it_is_ready_or_asked_for() -> None:
    """Escape test: one session built PR 390 and a PR of another repository, and a session holds one lease.
    So the session gave back the lease of PR 390. The dashboard showed Approve the implementation before
    the first review round."""
    stage_e = {"gate": gate(0, "ci_jobs", approval="want-of-yes", tier="human"), "given_back": True}
    ready = {"gate": gate(0, approval="want-of-yes", tier="human"), "clean_review": True, "given_back": True}
    facts = facts_of(
        {
            "pr/1": tiered("human", last_turn=turn("GATE: waiting review round 1 of #1"), **stage_e),
            "pr/2": tiered("human", **stage_e),
            "pr/3": tiered("human", last_turn=turn("GATE: approval #9"), **stage_e),
            "pr/4": tiered("human", last_turn=turn("GATE: approval #4"), **stage_e),
            "pr/5": tiered("human", last_turn=turn("GATE: approval #9"), **ready),
            "pr/6": tiered("human", approvals=(approval("hold"),), **stage_e),
            "pr/7": tiered("human", **(stage_e | {"given_back": False})),
        }
    )
    assert {row.pr for row in inbox(facts, board(facts)).waiting_for_human} == {4, 5, 6, 7}
    assert {key_of(item) for item in items_of(facts)} == {"pr:4", "pr:5", "pr:6", "pr:7"}


def test_a_later_pr_that_wants_only_the_yes_asks_for_it_while_its_row_shows_the_open_delivery() -> None:
    """The row of each branch shows the delivery of #7, which waits for its production check. A live
    session keeps `pr/9` and `pr/11` after a turn that ended at `GATE: done`, and drives `pr/10`. The
    gate of `pr/11` is the gate of another PR of the same head branch."""
    later = {"gate": gate(0, approval="want-of-yes", tier="human"), "clean_review": True}
    delivered = {"delivery": merged_task(DeliveryStep.VERIFIED), "last_turn": turn("GATE: done"), **later}
    own = {name: {"gate": gate(int(name[3:]), approval="want-of-yes", tier="human")} for name in ("pr/9", "pr/10")}
    facts = facts_of(
        {
            "pr/9": tiered("human", holder=LIVES, **(delivered | own["pr/9"])),
            "pr/10": tiered("human", holder=LIVES_IN_A_TURN, **(delivered | own["pr/10"])),
            "pr/11": tiered("human", holder=LIVES, **delivered),
        }
    )
    whole = board(facts)
    assert [(row.branch, row.pr, row.delivery_wait) for row in whole.unplanned] == [
        ("pr/9", 7, "checking"),
        ("pr/10", 7, "checking"),
        ("pr/11", 7, "checking"),
    ]
    assert [row.pr for row in inbox(facts, whole).waiting_for_human] == [9]
    assert [key_of(item) for item in items_of(facts)] == ["pr:9"]


def test_a_merged_task_keeps_its_decision_item_beside_the_ask_of_a_later_pr() -> None:
    """The row of `pr/9` shows the delivery of #7, whose worker asked a decision after the merge. The
    later #9 of the branch wants only the yes."""
    asked = turn("GATE: decision", NOW - timedelta(hours=1), text="Run it now?\n\nGATE: decision")
    facts = facts_of(
        {
            "pr/9": tiered(
                "human",
                delivery=merged_task(DeliveryStep.VERIFIED),
                last_turn=asked,
                gate=gate(9, approval="want-of-yes", tier="human"),
                clean_review=True,
            )
        }
    )
    assert [(row.pr, row.delivery_wait) for row in board(facts).unplanned] == [(7, "your decision")]
    assert [(key_of(item), item.ask) for item in items_of(facts)] == [
        ("pr:9", "Approve the implementation"),
        ("decision:pr/9", "Decide"),
    ]


def test_a_waiting_row_waits_from_the_workers_ask_for_the_yes() -> None:
    asked = NOW - timedelta(minutes=5)
    facts = facts_of(
        {
            "pr/1": tiered("human", last_turn=turn("GATE: approval #1", asked)),
            "pr/2": tiered("human", last_turn=turn("GATE: approval #9", asked)),
        }
    )
    assert [(row.pr, row.waiting_since) for row in inbox(facts, board(facts)).waiting_for_human] == [
        (2, OPENED + timedelta(minutes=2)),
        (1, asked),
    ]


def test_a_tier_auto_pr_that_approve_every_pr_holds_waits_for_the_human_s_yes() -> None:
    """While `approve_every_pr` is true, the gate fails a tier-auto PR without its own yes for want of a yes."""
    held_for_the_yes = {"gate": gate(0, approval="want-of-yes", tier="auto"), "clean_review": True}
    facts = facts_of(
        {
            "pr/1": tiered("auto", **held_for_the_yes),
            "pr/2": tiered("auto", holder=RUNS, **held_for_the_yes),
            "pr/3": tiered("auto", gate=gate(0, tier="auto"), clean_review=True),
        }
    )
    listed = inbox(facts, board(facts))
    assert [(row.pr, row.tier) for row in listed.waiting_for_human] == [(1, "auto")]
    assert [key_of(item) for item in items_of(facts)] == ["pr:1"]


def test_a_row_waiting_two_days_is_stale() -> None:
    assert (is_stale(NOW - timedelta(days=2), NOW), is_stale(NOW - timedelta(hours=47), NOW)) == (True, False)


def items_of(facts: BoardFacts) -> list[NeedsYouRow]:
    derived = board(facts)
    return list(needs_you(facts, derived, inbox(facts, derived)))


def test_a_pr_item_that_a_holder_works_on_asks_nothing_unless_the_pr_is_held() -> None:
    facts = facts_of(
        {
            "pr/1": tiered("human", holder=RUNS),
            "pr/2": tiered("human", holder=LIVES_IN_A_TURN),
            "pr/3": tiered("human", holder=RUNS, approvals=(approval("hold"),)),
            "pr/4": branch(holder=RUNS),
            "pr/5": tiered("human"),
            "pr/6": tiered("human", holder=LIVES, last_turn=turn("GATE: approval #6")),
            "pr/7": tiered("human", holder=LIVES),
        }
    )
    assert [(key_of(item), item.held) for item in items_of(facts)] == [("pr:3", True), ("pr:5", False), ("pr:6", False)]


def test_a_decision_item_stands_for_an_unmerged_sub_issue_without_a_pr_item() -> None:
    decision = turn("GATE: decision", NOW - timedelta(hours=1), text="Pick one.\n\nGATE: decision")
    facts = board_facts(
        {
            "backlog/41": branch(worktree=True, last_turn=decision),
            "backlog/42": tiered("human", pull_requests=(pull(32),), last_turn=decision),
            "backlog/43": branch(pull_requests=(pull(33, merged=True),), last_turn=decision),
            "backlog/44": branch(worktree=True, last_turn=turn("GATE: waiting #9")),
        },
        [open_pull(32, "backlog/42")],
        issue_plans=[issue_plan(sub_issue(41), sub_issue(42), sub_issue(43), sub_issue(44))],
    )
    assert [(key_of(item), item.kind, item.ask, item.text) for item in items_of(facts)] == [
        ("pr:32", "waiting", "Approve the implementation", ""),
        ("decision:backlog/41", "decision", "Decide", "Pick one.\n\nGATE: decision"),
    ]


def test_a_merged_task_lists_the_decision_that_its_worker_asked_after_the_merge() -> None:
    """The delivery of each merged task is open, and each PR merged at `OPENED`. #42 asked before the merge,
    and the session of #43 works again."""
    asked = turn("GATE: decision", NOW - timedelta(hours=1), text="Run it now?\n\nGATE: decision")
    earlier = turn("GATE: decision", OPENED - timedelta(hours=1))
    task = merged_task(DeliveryStep.VERIFIED)
    facts = board_facts(
        {
            "backlog/41": branch(pull_requests=(pull(7, merged=True),), last_turn=asked, delivery=task),
            "backlog/42": branch(pull_requests=(pull(7, merged=True),), last_turn=earlier, delivery=task),
            "backlog/43": branch(
                pull_requests=(pull(7, merged=True),), last_turn=asked, delivery=task, holder=LIVES_IN_A_TURN
            ),
            "fix/typo": branch(last_turn=asked, delivery=task),
        },
        issue_plans=[issue_plan(sub_issue(41), sub_issue(42), sub_issue(43))],
    )
    assert [(key_of(item), item.ask, item.text) for item in items_of(facts)] == [
        ("decision:backlog/41", "Decide", "Run it now?\n\nGATE: decision"),
        ("decision:fix/typo", "Decide", "Run it now?\n\nGATE: decision"),
    ]


@pytest.mark.parametrize(
    ("facts", "ask"),
    [
        (tiered("human"), "Approve the implementation"),
        (branch(tier=tier_state("human", intake="auto")), "Decide a demoted PR"),
        (branch(tier=tier_state("human", intake="auto"), tier_signal="protected-change"), "Approve the implementation"),
        (branch(tier=tier_state("human", intake="auto"), tier_signal="complexity"), "Decide a demoted PR"),
        (
            branch(tier=tier_state("human", "auto", cause="list-item", reason=f'"{SPEC_ITEM}": a new store')),
            "Approve the spec",
        ),
        (
            branch(
                tier=tier_state(
                    "human",
                    "auto",
                    cause="list-item",
                    reason='"the value of a secret sent to a new place": a new token',
                )
            ),
            "Approve the implementation",
        ),
        (
            branch(tier=tier_state("human", "auto", cause="list-item", reason=CHECKPOINT_DEMOTION_REASON)),
            "Approve the implementation",
        ),
        (tiered("human", intake_line=f'Tier: human — list: "{SPEC_ITEM}"'), "Approve the implementation"),
        (
            tiered("human", intake_line='Tier: human — list: "the value of a secret sent to a new place"'),
            "Approve the implementation",
        ),
        (branch(), "Approve the implementation"),
    ],
    ids=[
        "tier-human",
        "escalation",
        "protected-change",
        "other-signal",
        "demoted-spec",
        "demoted-other-item",
        "demoted-by-checkpoint",
        "spec-at-intake",
        "secrets",
        "untiered",
    ],
)
def test_the_ask_follows_the_tier_and_the_intake_line(facts: BranchFacts, ask: str) -> None:
    assert [item.ask for item in items_of(facts_of({"pr/1": facts}))] == [ask]


def test_a_stalled_tier_auto_pr_asks_to_be_looked_at() -> None:
    facts = board_facts({"pr/1": tiered("auto")}, [open_pull(1, "pr/1", updated=NOW - timedelta(hours=5))])
    assert [(item.kind, item.ask) for item in items_of(facts)] == [("stalled", "Look — nobody is driving it")]


def test_a_branch_that_a_live_holder_drives_asks_no_decision() -> None:
    decision = turn("GATE: decision", NOW - timedelta(hours=1))
    facts = facts_of(
        {
            "pr/1": tiered("human", holder=RUNS, last_turn=decision),
            "pr/2": tiered("auto", holder=RUNS, last_turn=decision),
            "pr/3": tiered("auto", holder=LIVES, last_turn=decision),
        }
    )
    assert [key_of(item) for item in items_of(facts)] == ["decision:pr/3"]


def test_a_branch_whose_ask_the_human_answered_in_another_session_sends_the_human_there() -> None:
    """The answer on the branches `pr/1` and `pr/2` is newer than the worker's ask, so their PR item and
    their decision item wait from the answer in its session. `pr/3` keeps its ask."""
    answered = HumanAnswer(
        id=1,
        project_id=1,
        number=1,
        comment_id=1,
        said_at=NOW,
        words="Leave it.",
        said_in_session="session-answer",
        body="The human answered with this message:\n\n> Leave it.",
        recorded_at=NOW,
    )
    decision = turn("GATE: decision", NOW - timedelta(hours=1))
    facts = facts_of(
        {
            "pr/1": tiered("human", newer_answer=answered),
            "pr/2": tiered("auto", last_turn=decision, newer_answer=answered),
            "pr/3": tiered("auto", last_turn=decision),
        }
    )
    assert [(key_of(item), item.kind, item.ask, item.waiting_since) for item in items_of(facts)] == [
        ("decision:pr/3", "decision", "Decide", NOW - timedelta(hours=1)),
        ("pr:1", "answered", "Look — you answered it in another session", NOW),
        ("decision:pr/2", "answered", "Look — you answered it in another session", NOW),
    ]


def test_a_tier_auto_pr_on_no_plan_whose_worker_asks_a_decision_asks_the_decision() -> None:
    decision = turn("GATE: decision", NOW - timedelta(hours=4), text="Close it?\n\nGATE: decision")
    facts = board_facts(
        {"pr/1": tiered("auto", last_turn=decision)},
        [open_pull(1, "pr/1", updated=NOW - timedelta(hours=5))],
    )
    assert inbox(facts, board(facts)).stalled_autonomous == ()
    assert [(key_of(item), item.kind, item.ask, item.text) for item in items_of(facts)] == [
        ("decision:pr/1", "decision", "Decide", "Close it?\n\nGATE: decision")
    ]


def test_a_worker_that_asks_before_a_pull_request_asks_the_decision_and_waits_for_you() -> None:
    decision = turn("GATE: decision", NOW - timedelta(hours=1), text="Edit it?\n\nGATE: decision")
    asking = branch(work_item=work_item(), worktree=True, last_turn=decision)
    facts = board_facts(
        {
            "backlog/41": branch(worktree=True, last_turn=decision),
            "backlog/60": asking,
            "backlog/61": asking.model_copy(update={"holder": RUNS}),
        },
        issue_plans=[PLAN],
    )
    assert [(key_of(item), item.kind, item.pr, item.text) for item in items_of(facts)] == [
        ("decision:backlog/41", "decision", None, "Edit it?\n\nGATE: decision"),
        ("decision:backlog/60", "decision", None, "Edit it?\n\nGATE: decision"),
    ]


def test_the_items_rank_by_blocks_then_by_age() -> None:
    facts = board_facts(
        {"backlog/41": tiered("human", pull_requests=(pull(31),)), "pr/5": tiered("human"), "pr/6": branch()},
        [
            open_pull(31, "backlog/41", created=NOW),
            open_pull(5, "pr/5", created=OPENED + timedelta(hours=1)),
            open_pull(6, "pr/6", created=OPENED),
        ],
        issue_plans=[PLAN],
    )
    ranked: list[tuple[str, int, datetime]] = [
        (key_of(item), item.blocks, item.waiting_since) for item in items_of(facts)
    ]
    assert ranked == [("pr:31", 1, NOW), ("pr:6", 0, OPENED), ("pr:5", 0, OPENED + timedelta(hours=1))]


def test_a_sub_issues_pr_ranks_by_the_sub_issues_it_blocks_and_asks_once() -> None:
    """The PR of sub-issue #51 is a row of the parent's plan and a row on no plan. Its item counts the
    two sub-issues downstream, and the PR and its decision rank once."""
    parent = issue_plan(sub_issue(51), sub_issue(52, 51), sub_issue(53, 52))
    facts = board_facts(
        {
            "backlog/51": tiered("human", pull_requests=(pull(8),)),
            "pr/5": tiered("human"),
            "backlog/53": branch(worktree=True, work_item=work_item(), last_turn=turn("GATE: decision")),
        },
        [open_pull(8, "backlog/51", created=NOW), open_pull(5, "pr/5")],
        issue_plans=[parent],
    )
    listed = inbox(facts, board(facts))
    assert [(row.pr, row.blocks) for row in listed.waiting_for_human] == [(8, 2), (5, 0)]
    assert [(key_of(item), item.blocks) for item in items_of(facts)] == [
        ("pr:8", 2),
        ("pr:5", 0),
        ("decision:backlog/53", 0),
    ]


def test_the_gate_s_last_run_shows_a_hold_or_a_yes_of_an_issue_above_the_pr() -> None:
    facts = facts_of(
        {
            "pr/1": tiered(
                "human",
                approvals=(approval("yes", NOW - timedelta(hours=2)),),
                gate=gate(1, "approval", approval="held"),
            ),
            "pr/2": tiered("human", gate=gate(2)),
            "pr/3": tiered("human", approvals=(approval("hold"),), gate=gate(3)),
        }
    )
    listed = inbox(facts, board(facts))
    assert [(row.pr, row.on_hold) for row in listed.waiting_for_human] == [(1, True), (3, True)]
    assert listed.approved_undelivered == ()
