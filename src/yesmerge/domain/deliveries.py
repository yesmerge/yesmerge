"""The delivery rules: the opening of a delivery, the row that blocks the next merge, the rows owed
a production check and the titles of their production-check issue, the stuck row, the probes text of a
blocking row, and the authorisation of a production migration apply."""

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from yesmerge.models.checkout import CheckoutState
from yesmerge.models.deliveries import (
    Delivery,
    DeliveryFacts,
    DeliveryStep,
    JudgedDelivery,
    MigrationApplyFacts,
    OpeningPlan,
    OpeningRefusal,
    OpeningRefusedError,
)

#: How long after its merge a delivery authorises the production apply of its migrations.
APPLY_HOURS = 2
APPLY_WINDOW = timedelta(hours=APPLY_HOURS)
#: How long after its merge a delivery may owe a production check before the supervisor step files its
#: production-check issue. No delivery that closed took longer.
OBSERVATION_HOURS = 24
OBSERVATION_DEADLINE = timedelta(hours=OBSERVATION_HOURS)
#: The sort key of a row without a merge time, which sorts before every merge.
_NEVER = datetime.min.replace(tzinfo=UTC)


def plan_opening(work_item_id: int, pr: int, judged: Sequence[JudgedDelivery]) -> OpeningPlan:
    """What the opening of a delivery of the PR does with the project's open rows.
    A row whose owner lives refuses. A step-0 row whose PR did not merge at its head is closed.
    The PR's own row resumes, and another PR's merged row refuses until it passes its probes."""
    closes: list[DeliveryFacts] = []
    resume: DeliveryFacts | None = None
    for entry in judged:
        row = entry.row
        own = row.work_item_id == work_item_id
        if entry.owner_alive:
            raise OpeningRefusedError(row, OpeningRefusal.OWNER_LIVES)
        if row.stage == DeliveryStep.PREPARED and not entry.merged_at_head:
            closes.append(row)
        elif own:
            resume = row
        elif row.stage == DeliveryStep.PREPARED:
            raise OpeningRefusedError(row, OpeningRefusal.MERGED_UNFINISHED)
        elif is_blocking(row):
            raise OpeningRefusedError(row, OpeningRefusal.BLOCKS)
    return OpeningPlan(
        judged=tuple(entry.row for entry in judged),
        closes=tuple(closes),
        close_note=f"closed at the opening of a delivery of #{pr}: its owner was gone, and its PR had not merged at its head",
        resume=resume,
    )


def is_blocking(row: DeliveryFacts) -> bool:
    """Whether the row blocks the next merge of its project: open, merged, and its probes not passed."""
    return row.closed_at is None and DeliveryStep.MERGED <= row.stage < DeliveryStep.VERIFIED


def probes_text(row: DeliveryFacts) -> str:
    """What the probes of a delivery below step 4 said: that none ran, or which came back red."""
    if row.verification is None:
        return "no probe has run"
    red = [f"{probe.name}: {probe.detail}" for probe in row.verification.probes if not probe.passed]
    return f"its probes came back red: {'; '.join(red)}" if red else "its verify step reported no probe"


def owes_migration(row: Delivery) -> bool:
    """Whether the open row carries migration files that production has not had applied."""
    return row.closed_at is None and row.stage < DeliveryStep.MIGRATED and bool(row.migration_files)


def blocking_delivery(rows: Sequence[DeliveryFacts]) -> DeliveryFacts | None:
    """The one row of the project that blocks the next merge, or None."""
    found = [row for row in rows if is_blocking(row)]
    if len(found) > 1:
        raise AssertionError(f"deliveries {', '.join(str(row.id) for row in found)} all block the next merge")
    return found[0] if found else None


def owed_observations(rows: Sequence[DeliveryFacts]) -> list[DeliveryFacts]:
    """The open rows whose probes passed and whose observation nobody wrote, the oldest merge first."""
    owed = [row for row in rows if row.closed_at is None and row.stage == DeliveryStep.VERIFIED]
    return sorted(owed, key=lambda row: row.merged_at or _NEVER)


def open_after_the_merge(rows: Sequence[DeliveryFacts]) -> list[DeliveryFacts]:
    """The open rows whose PR merged, in the order of `rows`."""
    return [row for row in rows if row.closed_at is None and row.stage >= DeliveryStep.MERGED]


def is_stuck(row: DeliveryFacts, now: datetime, time_limit: timedelta) -> bool:
    """Whether the row merged further back than `time_limit`. For the blocking row, the limit is the
    sum of the timeouts of the project's delivery steps. For a row owed an observation, the limit is
    `OBSERVATION_DEADLINE`."""
    return row.merged_at is not None and now - row.merged_at > time_limit


#: The Source line of a production-check issue that the supervisor step files.
OBSERVATION_SOURCE = "the supervisor step"
#: The words that open the title of every production-check issue.
PRODUCTION_CHECK_TITLE_START = "Check the delivery of #"
#: The words that close the title of every production-check issue.
_PRODUCTION_CHECK_TITLE_END = " in production"
#: The whole title of a production-check issue, with the number of its PR as the one group.
_PRODUCTION_CHECK_TITLE = re.compile(
    rf"{re.escape(PRODUCTION_CHECK_TITLE_START)}([0-9]+){re.escape(_PRODUCTION_CHECK_TITLE_END)}"
)


def production_check_title(pr: int) -> str:
    """The title of the production-check issue of PR `pr`, which the `production-check-issue` skill
    tells the session at stage G to write."""
    return f"{PRODUCTION_CHECK_TITLE_START}{pr}{_PRODUCTION_CHECK_TITLE_END}"


def is_production_check_title(title: str) -> bool:
    """Whether `title` is the title of a production-check issue."""
    return title.startswith(PRODUCTION_CHECK_TITLE_START)


def production_check_pr(title: str) -> int | None:
    """The PR whose production check the issue of title `title` holds, or None when `title` is no
    whole production-check title."""
    found = _PRODUCTION_CHECK_TITLE.fullmatch(title)
    return None if found is None else int(found.group(1))


def migration_apply_problem(facts: MigrationApplyFacts) -> str | None:
    """Why the delivery does not authorise a production apply of its migrations, or None when it
    does. `yesmerge deliver` asks before its own apply. The
    apply is authorised before step 3, within `APPLY_WINDOW` of the merge, while the gate's check
    `approval` passes at the PR's tier, and only from the
    primary checkout on the default branch at the merge commit, as `origin` has it, with every
    migration file of the delivery present and no other change to a migration file."""
    delivery = facts.delivery
    if delivery.stage >= DeliveryStep.MIGRATED:
        return f"the delivery of #{facts.pr} applied its migrations already, and the authorisation ends with the apply"
    if delivery.merged_at is None or delivery.merge_sha is None:
        return f"#{facts.pr} has not merged"
    if facts.now - delivery.merged_at > APPLY_WINDOW:
        return f"the merge of #{facts.pr} at {delivery.merged_at.astimezone():%Y-%m-%d %H:%M} is more than {APPLY_HOURS} hours old"
    if not facts.approval.passed:
        return f"the gate's check approval of #{facts.pr} fails: {facts.approval.detail}"
    return _checkout_problem(facts.checkout, facts.default_branch, delivery.merge_sha)


def _checkout_problem(checkout: CheckoutState, default_branch: str, merge_sha: str) -> str | None:
    if checkout.branch != default_branch:
        return f"the primary checkout is on {checkout.branch or 'a detached head'}, not {default_branch}"
    if checkout.head != checkout.origin_head:
        return f"HEAD {checkout.head[:8]} is not origin/{default_branch} {checkout.origin_head[:8]}"
    if checkout.head != merge_sha:
        return (
            f"origin/{default_branch} {checkout.head[:8]} is not the merge commit {merge_sha[:8]}; the branch moved on"
        )
    if checkout.changed_migrations:
        return f"migration files are changed or untracked in the primary checkout: {', '.join(checkout.changed_migrations)}"
    if checkout.missing_migrations:
        return f"the merged migration files are missing: {', '.join(checkout.missing_migrations)}"
    return None
