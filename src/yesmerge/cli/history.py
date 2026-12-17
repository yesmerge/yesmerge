"""`yesmerge history`: the work items closed in the last days, with their cost."""

from datetime import UTC, datetime, timedelta

from yesmerge.config import load_machine_config
from yesmerge.domain.display import cost_text, local_time
from yesmerge.domain.pricing import cost_of
from yesmerge.models.work import ClosedWorkItem
from yesmerge.store.connection import open_database
from yesmerge.store.work import closed_work_items


def history(days: int | None) -> int:
    """Print each work item of every project closed in the last `days`, by default the history
    window of the machine config, the earliest close first."""
    days = load_machine_config().history_days if days is None else days
    with open_database() as connection:
        items = closed_work_items(connection, datetime.now(UTC) - timedelta(days=days))
    if not items:
        print(f"no work item closed in the last {days} days")
    for item in items:
        print("  ".join(_row(item)))
    return 0


def _row(item: ClosedWorkItem) -> list[str]:
    return [
        local_time(item.closed_at),
        item.outcome,
        "no tier" if item.tier is None else f"tier {item.tier}",
        f"{item.repo} {item.branch}",
        "no PR" if item.pr_number is None else f"PR #{item.pr_number}",
        f"started {local_time(item.started_at)}",
        cost_text(None if item.usage is None else cost_of(item.usage)),
    ]
