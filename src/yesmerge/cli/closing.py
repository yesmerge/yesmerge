"""How a work item closes: the usage of its lease windows and of its review runs,
and the lines that report the close. The supervisor step of `supervisor.py` closes a work item whose
state calls for a close."""

from datetime import datetime

from yesmerge.cli.vendor_origins import VENDOR_ORIGINS
from yesmerge.domain.leases import COMPLETE
from yesmerge.domain.pricing import summed_usage
from yesmerge.models.reviews import ReviewRun
from yesmerge.models.usage import UsageByModel
from yesmerge.models.work import Closing, LeaseEnd, Outcome, WorkItem
from yesmerge.origins import transcripts
from yesmerge.store.connection import Connection
from yesmerge.store.reviews import review_runs_of
from yesmerge.store.work import leases_of


def work_item_usage(connection: Connection, item: WorkItem, until: datetime) -> UsageByModel:
    """The tokens of the item's lease windows and of its review runs, summed by model, requirement
    V4. An open lease's window ends at `until`. A runner's claim that no session took spent nothing."""
    usages = [
        transcripts.usage_by_model(lease.session_id, lease.started_at, lease.ended_at or until)
        for lease in leases_of(connection, item.id)
        if lease.session_id is not None
    ]
    reviewers: dict[str, ReviewRun] = {}
    for run in review_runs_of(connection, item.id):
        if run.reviewer_session_id is not None:
            reviewers.setdefault(run.reviewer_session_id, run)
    usages += [
        VENDOR_ORIGINS[run.vendor].usage_by_model(session_id, run, until) for session_id, run in reviewers.items()
    ]
    return summed_usage(usages)


def work_item_closing(connection: Connection, item: WorkItem, outcome: Outcome, at: datetime) -> Closing:  # noqa: PLR0913
    """The close of the work item with `outcome` at `at`, which ends its open lease with `complete`
    and counts the usage of every lease window and review run."""
    lease = next((lease for lease in leases_of(connection, item.id) if lease.ended_at is None), None)
    ends = None if lease is None else LeaseEnd(lease=lease, reason=COMPLETE)
    return Closing(work_item=item, outcome=outcome, usage=work_item_usage(connection, item, at), at=at, ends=ends)


def closing_lines(closing: Closing) -> list[str]:
    """The lines that name the lease the close of a work item ended, and the outcome it closed with."""
    branch = closing.work_item.branch
    ended = [] if closing.ends is None else [f"ended lease {closing.ends.lease.id} of {branch}: {closing.ends.reason}"]
    return [*ended, f"closed the work item of {branch} as {closing.outcome}"]


def print_closing(closing: Closing) -> None:
    print("\n".join(closing_lines(closing)))
