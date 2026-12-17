"""The review numbers of `yesmerge weekly-report numbers` that are no count of events: the shares per week,
the escapes per 100 merged PRs, the cost of stage E per merged PR, and the table *Reviewers*. Each
row is a list of cells, its label first."""

import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from yesmerge.domain.display import cost_text
from yesmerge.domain.health import ReportWeek, report_week, week_sums
from yesmerge.domain.markdown import markdown_table
from yesmerge.domain.pricing import Cost, cost_of, summed_usage
from yesmerge.domain.triage import ACCEPTED_DECISIONS, triage_decision
from yesmerge.models.escapes import MergedPr
from yesmerge.models.process_counts import FindingFact, ReviewerRunFact
from yesmerge.models.reviews import SERIOUS_SCORE
from yesmerge.models.usage import UsageByModel

#: The cell of a week that holds nothing to divide.
NO_VALUE = "-"
#: The cell of the cost of stage E of a week with a PR whose usage rows the prune removed.
NOT_KEPT = "usage not kept"
#: The mark of a week whose report fell due less than `FILLING_AGE` before the read. Its PRs can
#: still gain escapes, as the repairs of their defects merge.
FILLING_MARK = "filling"
FILLING_AGE = timedelta(days=14)
_SECONDS_PER_MINUTE = 60
_PER_HUNDRED = 100

type Row = list[object]


@dataclass(frozen=True)
class Outcome:
    """One event of a share: its time, the name of the row under the share's title that counts it, or
    the empty name, and whether it counts toward the share."""

    at: datetime
    name: str
    passed: bool


def is_accepted(finding: FindingFact) -> bool:
    """Whether the finding passed every gate of triage."""
    return triage_decision(finding) in ACCEPTED_DECISIONS


def is_serious_accepted(finding: FindingFact) -> bool:
    """Whether the finding passed every gate and scored `SERIOUS_SCORE` or higher."""
    return is_accepted(finding) and finding.score >= SERIOUS_SCORE


def share_row(weeks: Sequence[ReportWeek], title: str, outcomes: Sequence[Outcome]) -> Row:
    """The row of the title. A cell holds the share of the week's outcomes that passed."""
    return [title, *_week_shares(weeks, outcomes)]


def named_share_rows(weeks: Sequence[ReportWeek], title: str, outcomes: Sequence[Outcome]) -> list[Row]:
    """One `share_row` per name that the outcomes carry, the names sorted, each labeled with the title
    and the name."""
    names = sorted({outcome.name for outcome in outcomes if outcome.name})
    return [
        share_row(weeks, f"{title}, {name}", [outcome for outcome in outcomes if outcome.name == name])
        for name in names
    ]


def _week_shares(weeks: Sequence[ReportWeek], outcomes: Sequence[Outcome]) -> list[str]:
    totals = week_sums(weeks, ((outcome.at.astimezone().date(), 1) for outcome in outcomes))
    passed = week_sums(weeks, ((outcome.at.astimezone().date(), int(outcome.passed)) for outcome in outcomes))
    return [f"{count / total:.0%}" if total else NO_VALUE for count, total in zip(passed, totals, strict=True)]


def escapes_per_hundred_row(weeks: Sequence[ReportWeek], merged: Sequence[MergedPr], read_at: datetime) -> Row:
    """The escapes per 100 PRs merged in each week, by the week of the causing merge, with the mark
    `FILLING_MARK` on a week whose report fell due less than `FILLING_AGE` before `read_at`."""
    cells = [_escapes_per_hundred(_merged_in(week, merged)) for week in weeks]
    marked = [
        f"{cell}, {FILLING_MARK}" if is_filling(week, read_at) else cell
        for week, cell in zip(weeks, cells, strict=True)
    ]
    return ["escapes per 100 merged PRs, by the week of the merge", *marked]


def is_filling(week: ReportWeek, read_at: datetime) -> bool:
    """Whether the week's report day lies less than `FILLING_AGE` before the report day of the newest
    week whose report is due at `read_at`. The rule counts calendar days, so it marks the two newest
    such weeks also across a change of the clock's offset."""
    return week.report_day > report_week(read_at).report_day - FILLING_AGE


def _escapes_per_hundred(prs: Sequence[MergedPr]) -> str:
    return f"{_PER_HUNDRED * sum(pr.escape_count for pr in prs) / len(prs):.1f}" if prs else NO_VALUE


def _merged_in(week: ReportWeek, merged: Sequence[MergedPr]) -> list[MergedPr]:
    """The PRs merged on a local day of the week."""
    return [pr for pr in merged if week.first <= pr.merged_at.astimezone().date() <= week.last]


def stage_e_cost_row(weeks: Sequence[ReportWeek], merged: Sequence[MergedPr], usage: Mapping[int, UsageByModel]) -> Row:
    """The cost of stage E per PR merged in each week, from the tokens of stage E of each merged PR
    by its work item's id. A week with a PR that `usage` leaves out shows `NOT_KEPT`."""
    cells: list[object] = []
    for prs in (_merged_in(week, merged) for week in weeks):
        if not all(pr.work_item_id in usage for pr in prs):
            cells.append(NOT_KEPT)
            continue
        usages = [usage[pr.work_item_id] for pr in prs]
        cost = cost_per(usages, len(usages))
        cells.append(NO_VALUE if cost is None else cost_text(cost))
    return ["cost of stage E per merged PR", *cells]


def cost_per(usages: Sequence[UsageByModel], count: int) -> Cost | None:
    """The cost of the usages, each priced and each unpriced count divided by `count`, such as the
    number of PRs, or None when `count` is 0."""
    if not count:
        return None
    total = cost_of(summed_usage(usages))
    unpriced = {model: round(tokens / count) for model, tokens in total.unpriced_tokens.items()}
    return Cost(dollars=total.dollars / count, unpriced_tokens=unpriced)


def reviewers_table(runs: Sequence[ReviewerRunFact], findings: Sequence[FindingFact]) -> str:
    """One row per vendor and model of a reviewer run of the five weeks together: its runs, its failed
    runs, its findings, the accepted findings and the serious ones among them, and the median minutes
    of a run that succeeded and recorded its seconds."""
    runs_of: defaultdict[tuple[str, str], list[ReviewerRunFact]] = defaultdict(list)
    for run in runs:
        runs_of[run.vendor, run.model].append(run)
    findings_of: defaultdict[tuple[str, str], list[FindingFact]] = defaultdict(list)
    for finding in findings:
        findings_of[finding.vendor, finding.model].append(finding)
    rows = [
        [vendor, model, *_reviewer_cells(runs_of[vendor, model], findings_of[vendor, model])]
        for vendor, model in sorted(runs_of)
    ]
    header = ["vendor", "model", "runs", "failed runs", "findings", "accepted", "serious accepted", "median minutes"]
    return markdown_table(header, rows) if rows else "No reviewer ran in the five weeks."


def _reviewer_cells(runs: Sequence[ReviewerRunFact], findings: Sequence[FindingFact]) -> list[object]:
    succeeded = [run for run in runs if run.status == "ok"]
    minutes = median_minutes([run.duration_s for run in succeeded if run.duration_s is not None])
    accepted = [finding for finding in findings if is_accepted(finding)]
    serious = sum(1 for finding in accepted if is_serious_accepted(finding))
    return [len(runs), len(runs) - len(succeeded), len(findings), len(accepted), serious, minutes]


def median_minutes(seconds: Sequence[float]) -> str:
    """The median of the seconds, in minutes with one decimal, `NO_VALUE` for no seconds."""
    return f"{statistics.median(seconds) / _SECONDS_PER_MINUTE:.1f}" if seconds else NO_VALUE
