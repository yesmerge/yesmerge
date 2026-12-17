"""The reviewer step of the runner pass, for every project whose `[runner]` is enabled. The step counts
the project's reviewer runs of stage E that `yesmerge review record` recorded in the last 24 hours, per
vendor. For each vendor that failed often, as `yesmerge.domain.reviewer_failures` says, the step sends
the human one notice per local day. A dry run prints each notice that the step would send, and sends
nothing."""

from yesmerge.cli.gate import GateRun
from yesmerge.domain.display import local_day, pass_line
from yesmerge.domain.reviewer_failures import (
    FAILURE_WINDOW,
    FAILURE_WINDOW_HOURS,
    VendorFailures,
    failing_vendors,
)
from yesmerge.models.notices import Notice, NoticeClass
from yesmerge.models.process_counts import ProjectPeriod
from yesmerge.notices import send_notice
from yesmerge.store.notice_clocks import find_notice_clock
from yesmerge.store.process_counts import reviewer_runs_in

#: The name that starts each line that the step prints.
REVIEWER_STEP = "reviewers"
#: The subject of the step's logged failure.
REVIEWER_SOURCE = "the reviewer step"
#: The start of the key of each notice of the step, before the vendor and the local day.
NOTICE_KEY_PREFIX = "reviewer-failures"


def notify_reviewer_failures(run: GateRun, *, dry_run: bool) -> None:
    """Send the notice of each vendor that failed often, once per vendor and local day."""
    period = ProjectPeriod(project_id=run.project.id, since=run.now - FAILURE_WINDOW, until=run.now)
    for failures in failing_vendors(reviewer_runs_in(run.connection, period)):
        text = notice_text(run.project.repo, failures)
        item_key = f"{NOTICE_KEY_PREFIX}:{failures.vendor}:{local_day(run.now)}"
        if not dry_run:
            notice = Notice(item_key=item_key, text=text, notice_class=NoticeClass.WATCH)
            send_notice(run.connection, run.project, notice, run.timeout)
        elif not _went_out(run, item_key):
            pass_line(REVIEWER_STEP, f"would send: {text}")


def _went_out(run: GateRun, item_key: str) -> bool:
    """Whether the notice of the key went out already, so that `send_notice` sends it no more."""
    clock = find_notice_clock(run.connection, run.project.id, item_key)
    return clock is not None and clock.notified_at is not None


def notice_text(repo: str, failures: VendorFailures) -> str:
    """The notice of one vendor, with the count of each status of a failed run."""
    statuses = ", ".join(f"{count} {status}" for status, count in failures.failed_by_status.items())
    return (
        f"{REVIEWER_STEP}: {repo}: the reviewer vendor {failures.vendor} failed on {failures.failed} of its "
        f"{failures.runs} runs in the last {FAILURE_WINDOW_HOURS} hours: {statuses}"
    )
