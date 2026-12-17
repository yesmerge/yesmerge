"""The rule of the reviewer step of the runner pass: a reviewer vendor fails often when more than
`FAILED_SHARE_LIMIT` of its runs of stage E in the last `FAILURE_WINDOW` failed, out of at least
`MINIMUM_RUNS` runs."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from yesmerge.models.process_counts import ReviewerRunFact

#: The hours before the pass whose reviewer runs the step counts.
FAILURE_WINDOW_HOURS = 24
FAILURE_WINDOW = timedelta(hours=FAILURE_WINDOW_HOURS)
#: A vendor fails often when the failed share of its runs is larger than this share.
FAILED_SHARE_LIMIT = 0.25
#: The fewest runs of a vendor in the window for which the step judges the share, so that a failed run
#: on a quiet day, such as 1 failed run of 2, sends no notice.
MINIMUM_RUNS = 4
#: The status of a reviewer run that succeeded. Every other status counts as a failed run.
_SUCCEEDED = "ok"


@dataclass(frozen=True)
class VendorFailures:
    """The runs of one vendor in the window, and the count of its failed runs by status, such as
    `quota`."""

    vendor: str
    runs: int
    failed_by_status: dict[str, int]

    @property
    def failed(self) -> int:
        return sum(self.failed_by_status.values())


def failing_vendors(runs: Sequence[ReviewerRunFact]) -> list[VendorFailures]:
    """Each vendor of the runs that failed often, by the name of the vendor."""
    totals = Counter(run.vendor for run in runs)
    failing: list[VendorFailures] = []
    for vendor in sorted(totals):
        statuses = Counter(run.status for run in runs if run.vendor == vendor and run.status != _SUCCEEDED)
        failures = VendorFailures(vendor, totals[vendor], dict(sorted(statuses.items())))
        if failures.runs >= MINIMUM_RUNS and failures.failed / failures.runs > FAILED_SHARE_LIMIT:
            failing.append(failures)
    return failing
