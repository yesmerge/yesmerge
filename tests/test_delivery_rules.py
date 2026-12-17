"""The delivery rules: the opening, which keeps one delivery of a project open at a time and lets a
failed delivery block until its resolution or its remedy, and the blocking, owed and stuck rows."""

from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.domain.deliveries import (
    blocking_delivery,
    is_stuck,
    migration_apply_problem,
    owed_observations,
    plan_opening,
    production_check_pr,
    production_check_title,
)
from yesmerge.models.checkout import CheckoutState
from yesmerge.models.deliveries import (
    DeliveryFacts,
    DeliveryStep,
    JudgedDelivery,
    MigrationApplyFacts,
    OpeningRefusal,
    OpeningRefusedError,
    ways_out,
)
from yesmerge.models.gate import CheckOutcome

#: The work item and the PR that ask to open a delivery.
OWN_ITEM = 1
OWN_PR = 701
MERGED = datetime(2026, 9, 26, 9, 0, tzinfo=UTC)


def facts(row_id: int, stage: DeliveryStep, **changes: object) -> DeliveryFacts:
    """An open row of the other work item 2, PR #702, unless `changes` says otherwise."""
    return DeliveryFacts.model_validate(
        {
            "id": row_id,
            "work_item_id": 2,
            "evaluated_head": "a" * 40,
            "stage": stage,
            "merge_sha": None if stage == DeliveryStep.PREPARED else "b" * 40,
            "merged_at": None if stage == DeliveryStep.PREPARED else MERGED,
            "deployed_at": None,
            "verification": None,
            "note": None,
            "closed_at": None,
            "owner_pid": 4242,
            "owner_started_at": MERGED,
            "migration_files": [],
            "pr_number": 702,
            "branch": "other",
            "outcome": None,
        }
        | changes
    )


def own(stage: DeliveryStep) -> DeliveryFacts:
    return facts(1, stage, work_item_id=OWN_ITEM, pr_number=OWN_PR, branch="own")


@pytest.mark.parametrize(
    ("row", "alive", "merged_at_head", "refusal"),
    [
        (facts(1, DeliveryStep.DEPLOYED), True, False, OpeningRefusal.OWNER_LIVES),
        (own(DeliveryStep.MERGED), True, False, OpeningRefusal.OWNER_LIVES),
        (facts(1, DeliveryStep.VERIFIED), True, False, OpeningRefusal.OWNER_LIVES),
        (facts(1, DeliveryStep.PREPARED), False, True, OpeningRefusal.MERGED_UNFINISHED),
        (facts(1, DeliveryStep.DEPLOYED), False, False, OpeningRefusal.BLOCKS),
    ],
    ids=[
        "another-owner-lives",
        "own-owner-lives",
        "owed-owner-lives",
        "another-merged-at-its-head",
        "another-blocks",
    ],
)
def test_the_opening_refuses_for_an_open_row(  # noqa: PLR0913
    row: DeliveryFacts, alive: bool, merged_at_head: bool, refusal: OpeningRefusal
) -> None:
    with pytest.raises(OpeningRefusedError) as refused:
        plan_opening(OWN_ITEM, OWN_PR, [JudgedDelivery(row=row, owner_alive=alive, merged_at_head=merged_at_head)])
    assert (refused.value.refusal, refused.value.row) == (refusal, row)


@pytest.mark.parametrize(
    ("row", "merged_at_head", "closes", "resumes"),
    [
        (facts(1, DeliveryStep.PREPARED), False, True, False),
        (own(DeliveryStep.PREPARED), False, True, False),
        (own(DeliveryStep.PREPARED), True, False, True),
        (facts(1, DeliveryStep.VERIFIED), False, False, False),
        (own(DeliveryStep.MIGRATED), False, False, True),
        (own(DeliveryStep.VERIFIED), False, False, True),
    ],
    ids=[
        "another-stranded-before-its-merge",
        "own-stranded-before-its-merge",
        "own-merged-at-its-head",
        "another-owed-an-observation",
        "own-blocks",
        "own-owed-an-observation",
    ],
)
def test_the_opening_closes_resumes_or_passes_an_open_row_whose_owner_is_gone(  # noqa: PLR0913
    row: DeliveryFacts, merged_at_head: bool, closes: bool, resumes: bool
) -> None:
    plan = plan_opening(OWN_ITEM, OWN_PR, [JudgedDelivery(row=row, owner_alive=False, merged_at_head=merged_at_head)])
    assert (plan.judged, plan.closes, plan.resume) == ((row,), (row,) if closes else (), row if resumes else None)


def test_a_refusal_names_the_pr_and_what_to_run() -> None:
    with pytest.raises(OpeningRefusedError, match=r"^the delivery of #702 runs in process 4242, started 2026-09-26T"):
        plan_opening(
            OWN_ITEM,
            OWN_PR,
            [JudgedDelivery(row=facts(1, DeliveryStep.MERGED), owner_alive=True, merged_at_head=False)],
        )
    blocking = facts(1, DeliveryStep.DEPLOYED)
    with pytest.raises(OpeningRefusedError, match=r"the delivery of #702 blocks at step 2; finish it with `yesmerge"):
        plan_opening(OWN_ITEM, OWN_PR, [JudgedDelivery(row=blocking, owner_alive=False, merged_at_head=False)])


def test_the_ways_out_name_the_blocking_pr() -> None:
    assert ways_out(702) == (
        'finish it with `yesmerge deliver 702`, or resolve it with `yesmerge resolve 702 --reason "<why>"`'
    )


def test_the_closed_rows_carry_a_note_that_names_the_opening_pr() -> None:
    plan = plan_opening(
        OWN_ITEM, OWN_PR, [JudgedDelivery(row=facts(1, DeliveryStep.PREPARED), owner_alive=False, merged_at_head=False)]
    )
    assert plan.close_note.startswith("closed at the opening of a delivery of #701: its owner was gone")


@pytest.mark.parametrize(
    ("stage", "closed", "blocks"),
    [
        (DeliveryStep.PREPARED, False, False),
        (DeliveryStep.MERGED, False, True),
        (DeliveryStep.MIGRATED, False, True),
        (DeliveryStep.MIGRATED, True, False),
        (DeliveryStep.VERIFIED, False, False),
    ],
)
def test_a_delivery_blocks_from_its_merge_until_its_probes_pass(
    stage: DeliveryStep, closed: bool, blocks: bool
) -> None:
    row = facts(1, stage, closed_at=MERGED if closed else None)
    assert blocking_delivery([row]) == (row if blocks else None)


def test_two_blocking_rows_are_a_bug() -> None:
    with pytest.raises(AssertionError, match="deliveries 1, 2 all block the next merge"):
        blocking_delivery([facts(1, DeliveryStep.MERGED), facts(2, DeliveryStep.DEPLOYED)])


def test_the_rows_owed_an_observation_are_the_open_verified_rows_oldest_merge_first() -> None:
    later = facts(1, DeliveryStep.VERIFIED, merged_at=MERGED + timedelta(hours=1))
    earlier = facts(2, DeliveryStep.VERIFIED)
    rows = [later, earlier, facts(3, DeliveryStep.VERIFIED, closed_at=MERGED), facts(4, DeliveryStep.MIGRATED)]
    assert owed_observations(rows) == [earlier, later]


@pytest.mark.parametrize(("since_merge", "stuck"), [(timedelta(minutes=22), False), (timedelta(minutes=23), True)])
def test_a_blocking_row_is_stuck_once_its_merge_lies_further_back_than_the_time_limit(
    since_merge: timedelta, stuck: bool
) -> None:
    assert is_stuck(facts(1, DeliveryStep.DEPLOYED), MERGED + since_merge, timedelta(minutes=22)) == stuck


MERGE_SHA = "b" * 40
AUTHORISED_CHECKOUT = CheckoutState(
    branch="main", head=MERGE_SHA, origin_head=MERGE_SHA, changed_migrations=(), missing_migrations=()
)


#: The outcome of the gate's check `approval` that lets a delivery apply its migrations.
APPROVED = CheckOutcome(passed=True, detail="approved at 2026-09-26T12:00+00:00, head then cccccccc", reason="ok")


def apply_facts(
    stage: DeliveryStep = DeliveryStep.DEPLOYED,
    since_merge: timedelta = timedelta(minutes=5),
    approval: CheckOutcome = APPROVED,
    **checkout: object,
) -> MigrationApplyFacts:
    return MigrationApplyFacts(
        delivery=facts(1, stage, migration_files=["db/migrations/0002_widget.py"]),
        pr=702,
        approval=approval,
        default_branch="main",
        checkout=AUTHORISED_CHECKOUT.model_copy(update=checkout),
        now=MERGED + since_merge,
    )


@pytest.mark.parametrize(
    ("facts_of_the_apply", "problem"),
    [
        (apply_facts(), None),
        (apply_facts(since_merge=timedelta(hours=2)), None),
        (apply_facts(since_merge=-timedelta(seconds=3)), None),
        (apply_facts(stage=DeliveryStep.MIGRATED), "the delivery of #702 applied its migrations already"),
        (apply_facts(stage=DeliveryStep.PREPARED), "#702 has not merged"),
        (apply_facts(since_merge=timedelta(hours=2, seconds=1)), "the merge of #702 at "),
        (
            apply_facts(approval=CheckOutcome(passed=False, detail="no yes recorded for #702", reason="want-of-yes")),
            "the gate's check approval of #702 fails: no yes recorded for #702",
        ),
        (apply_facts(approval=CheckOutcome(passed=True, detail="tier auto needs no yes", reason="ok")), None),
        (apply_facts(branch=None), "the primary checkout is on a detached head, not main"),
        (apply_facts(head="c" * 40), "HEAD cccccccc is not origin/main bbbbbbbb"),
        (
            apply_facts(head="c" * 40, origin_head="c" * 40),
            "origin/main cccccccc is not the merge commit bbbbbbbb; the branch moved on",
        ),
        (
            apply_facts(changed_migrations=("db/migrations/0003_stray.py",)),
            "migration files are changed or untracked in the primary checkout: db/migrations/0003_stray.py",
        ),
        (
            apply_facts(missing_migrations=("db/migrations/0002_widget.py",)),
            "the merged migration files are missing: db/migrations/0002_widget.py",
        ),
    ],
    ids=[
        "authorised",
        "two-hours-after-the-merge",
        "merge-time-ahead-of-the-clock",
        "applied",
        "not-merged",
        "more-than-two-hours",
        "approval-fails",
        "tier-auto",
        "detached",
        "behind-origin",
        "origin-moved-on",
        "stray-migration",
        "missing-migration",
    ],
)
def test_a_migration_apply_is_authorised_only_while_every_condition_holds(
    facts_of_the_apply: MigrationApplyFacts, problem: str | None
) -> None:
    found = migration_apply_problem(facts_of_the_apply)
    assert (found is None) == (problem is None)
    assert (found or "").startswith(problem or "")


@pytest.mark.parametrize(
    ("title", "pr"),
    [
        (production_check_title(2531), 2531),
        ("Check the delivery of #12 in production, again", None),
        ("Check the delivery of #x in production", None),
        ("Raise the gap", None),
    ],
    ids=["written-by-the-skill", "more-words", "no-number", "other-title"],
)
def test_the_production_check_pr_reads_only_a_whole_production_check_title(title: str, pr: int | None) -> None:
    assert production_check_pr(title) == pr
