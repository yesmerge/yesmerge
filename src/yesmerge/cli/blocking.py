"""The delivery that blocks the next merge of a project: `yesmerge awaiting`, which prints it and
the deliveries owed a production check, and the one comment on the PR of a stuck delivery, which a
refusal of `yesmerge deliver` posts. Each command acts on the project whose repository holds the
current folder."""

import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from yesmerge.cli.note import project_database
from yesmerge.domain.deliveries import (
    blocking_delivery,
    is_blocking,
    is_stuck,
    owed_observations,
    probes_text,
)
from yesmerge.domain.display import local_time
from yesmerge.models import Project, YesMergeError
from yesmerge.models.deliveries import DeliveryFacts, ways_out
from yesmerge.models.work import WorkItem
from yesmerge.origins import github
from yesmerge.project import format_duration, load_project_config
from yesmerge.store.deliveries import open_deliveries_of_project

#: The first line of the comment on the PR of a stuck delivery, the record that the comment exists.
STUCK_MARKER = "<!-- yesmerge-stuck-delivery: {id} -->"


def awaiting() -> int:
    """Print the delivery that blocks the next merge, then each delivery owed a production check, the
    oldest merge first. Exit 1 only when the blocking delivery is stuck."""
    with project_database() as (connection, project):
        rows = open_deliveries_of_project(connection, project.id)
    return print_awaiting(rows, load_project_config(project.primary_checkout).deliver.time_limit())


def print_awaiting(rows: Sequence[DeliveryFacts], time_limit: timedelta) -> int:
    """Print what `yesmerge awaiting` prints of the project's delivery rows, and return its exit code.
    `time_limit` is the sum of the timeouts of the project's delivery steps."""
    now = datetime.now(UTC)
    blocking = blocking_delivery(rows)
    stuck = blocking is not None and is_stuck(blocking, now, time_limit)
    if blocking is None:
        print("nothing blocks the next merge")
    else:
        print(_blocking_line(blocking, stuck, time_limit))
        if stuck:
            print(f"  {probes_text(blocking)}\n  {ways_out(blocking.pr_number)}")
    owed = owed_observations(rows)
    if owed:
        print(f"deliveries owed a production check: {len(owed)}, the oldest merge first")
        for row in owed:
            print(f"  #{row.pr_number} merged {_merged_at(row)} as {(row.merge_sha or '')[:8]}")
        print('close each with `yesmerge complete <pr> --observed "<what you saw>"`')
    else:
        print("no delivery is owed a production check")
    return 1 if stuck else 0


def tell_the_stuck_pr(  # noqa: PLR0913
    project: Project, row: DeliveryFacts, refused: WorkItem, time_limit: timedelta, timeout: float
) -> None:
    """Post the one comment on the PR of the delivery `row`, which refused the delivery of the work
    item `refused`, when the row blocks and is stuck. The blocking PR itself is exempt. A
    marked comment on the PR means the comment exists. A failed GitHub call prints a note and never
    changes the refusal."""
    if refused.id == row.work_item_id or not is_blocking(row) or not is_stuck(row, datetime.now(UTC), time_limit):
        return
    marker = STUCK_MARKER.format(id=row.id)
    try:
        if github.comments_by_marker(project.repo, row.pr_number, marker, timeout):
            return
        github.add_comment(project.repo, row.pr_number, _stuck_comment(marker, row, refused, time_limit), timeout)
    except YesMergeError as error:
        print(f"could not comment on #{row.pr_number}, whose delivery is stuck: {error}", file=sys.stderr)
        return
    print(f"commented on #{row.pr_number} that its stuck delivery blocks the next merge")


def _blocking_line(row: DeliveryFacts, stuck: bool, time_limit: timedelta) -> str:
    state = (
        f"stuck, merged longer ago than the {format_duration(time_limit)} its commands take" if stuck else "not stuck"
    )
    return f"#{row.pr_number} blocks the next merge at step {int(row.stage)}, merged {_merged_at(row)}, {state}"


def _stuck_comment(marker: str, row: DeliveryFacts, refused: WorkItem, time_limit: timedelta) -> str:  # noqa: PLR0913
    return (
        f"{marker}\n**The delivery of this PR blocks the next merge.** It merged at {_merged_at(row)} and stands at "
        f"step {int(row.stage)}, longer than the {format_duration(time_limit)} its commands take. The delivery of "
        f"#{refused.pr_number} waits for it, and so does every other PR.\n\n"
        f"Its state: {probes_text(row)}. To end the block, {ways_out(row.pr_number)}.\n\n"
        "yesmerge posts this comment once per delivery."
    )


def _merged_at(row: DeliveryFacts) -> str:
    if row.merged_at is None:
        raise AssertionError(f"delivery {row.id} stands at step {int(row.stage)} without a merge time")
    return local_time(row.merged_at)
