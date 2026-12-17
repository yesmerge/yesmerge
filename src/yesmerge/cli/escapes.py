"""`yesmerge escapes`: the repairs and the escaped defects of the last days, with the counts per
cause, per stage, per review class and per tier of the causing PR, and the escape rate per tier of
the PRs that merged in the period."""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta

from yesmerge.cli.note import project_database
from yesmerge.domain.complexity import current_tier
from yesmerge.domain.display import local_day
from yesmerge.domain.escapes import (
    REVIEW_CLASS_NOT_RECORDED,
    causing_pr_name,
    escape_rates,
    recorded_review_class,
    review_class_words,
)
from yesmerge.models.escapes import CAUSES, OTHER_CAUSE, REVIEW_CLASSES, STAGE_LETTERS, ListedEscape, MergedPr
from yesmerge.models.process_counts import ProjectPeriod
from yesmerge.models.tier_changes import TIER_ORDER, UNKNOWN_TIER
from yesmerge.store.connection import Connection
from yesmerge.store.escapes import escapes_since, merged_prs_in
from yesmerge.store.tier_changes import tiers_of
from yesmerge.store.work import find_work_item_of_pr

#: The period of the command when `--days` names none.
DEFAULT_DAYS = 28


def escapes(days: int) -> int:
    """Print the repairs of the project of the current checkout that merged in the last `days`."""
    now = datetime.now(UTC)
    since = now - timedelta(days=days)
    with project_database() as (connection, project):
        rows = escapes_since(connection, project.id, since)
        caused = [row for row in rows if row.cause is not None]
        tier_of_repair = {row.work_item_id: _tier_of_pr(connection, project.id, row.introduced_pr) for row in caused}
        merged = merged_prs_in(connection, ProjectPeriod(project_id=project.id, since=since, until=now))
    print(f"{project.repo}, {local_day(since)} to {local_day(now)}")
    print(f"repairs {len(rows)}, escapes {len(caused)}, no escape {len(rows) - len(caused)}")
    if merged:
        _print_rates(merged)
    if caused:
        _print_escapes(caused, tier_of_repair)
    return 0


def _print_escapes(caused: Sequence[ListedEscape], tier_of_repair: Mapping[int, str]) -> None:
    """The counts per cause, per stage, per review class and per tier, then one line per escape.
    `tier_of_repair` holds the tier of each row's causing PR by the work item of the row's repair PR."""
    causes = [row.cause for row in caused]
    # The sort is stable, so causes of one count keep their order in `CAUSES`.
    print(_counts_line("by cause", sorted(CAUSES, key=lambda cause: -causes.count(cause)), causes))
    print(_counts_line("by stage", STAGE_LETTERS, [row.stage for row in caused]))
    review_classes = [recorded_review_class(row) for row in caused]
    print(_counts_line("by review class", (*REVIEW_CLASSES, REVIEW_CLASS_NOT_RECORDED), review_classes))
    print(_counts_line("by tier", TIER_ORDER, tier_of_repair.values()))
    for row in caused:
        print("  ".join(_escape_columns(row, tier_of_repair[row.work_item_id])))


def _print_rates(merged: Sequence[MergedPr]) -> None:
    """One line per tier of the PRs that merged in the period: the count of the PRs, the count of
    the escapes that name one of the PRs as the causing PR, the count of the PRs that at least one
    escape names, and that count's share of the PRs."""
    print("escape rate per tier, the share of the PRs merged in the period that caused an escape:")
    for rate in escape_rates(merged):
        print(
            f"  {rate.tier}: PRs {rate.prs}, escapes {rate.escapes}, "
            f"PRs with an escape {rate.causing_prs}, rate {rate.rate:.1%}"
        )


def _tier_of_pr(connection: Connection, project_id: int, pr: int | None) -> str:
    """The effective tier of the work item of the project that carries PR `pr`. A causing PR of
    another repository, `pr` None, has no work item of the project."""
    item = None if pr is None else find_work_item_of_pr(connection, project_id, pr)
    tier = None if item is None else current_tier(tiers_of(connection, item.id))
    return tier or UNKNOWN_TIER


def _counts_line(title: str, order: Iterable[str], values: Iterable[str | None]) -> str:
    """The title and each name of `order` with the count of its `values`, the names with a count of
    0 left out."""
    counts = Counter(values)
    return f"{title}: " + ", ".join(f"{name} {counts[name]}" for name in order if counts[name] > 0)


def _escape_columns(row: ListedEscape, tier: str) -> Sequence[str]:
    cause = f"{row.cause}: {row.cause_note}" if row.cause == OTHER_CAUSE else str(row.cause)
    return (
        f"#{row.repair_pr}",
        f"introduced by {causing_pr_name(row)}",
        f"stage {row.stage}",
        f"cause {cause}",
        f"review {review_class_words(row)}",
        f"tier {tier}",
        f"merged {local_day(row.merged_at)}",
    )
