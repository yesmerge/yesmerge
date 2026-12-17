"""The table *Inventors* of `yesmerge weekly-report numbers`: how the reports of each inventor model, and of
the challenger, fared against the human's choice of the judge's list, by the category of the path.
Each row is a list of cells, its run first."""

import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from yesmerge.domain.display import cost_text
from yesmerge.domain.file_category import file_category
from yesmerge.domain.markdown import markdown_table
from yesmerge.domain.review_numbers import NO_VALUE, Row, cost_per
from yesmerge.models.challenges import Challenge, FailedChallengeRun, JudgedReportFact, RankedChoice
from yesmerge.models.usage import UsageByModel
from yesmerge.project import ProjectConfig

#: The category cell of a row that counts the paths of every category.
EVERY_CATEGORY = "every category"
NO_INVENTOR = "No inventor ran up to the end of the report's week."
_SECONDS_PER_MINUTE = 60
INVENTOR_HEADER = (
    "run",
    "category",
    "reports",
    "held the human's choice",
    "first choice was the human's choice",
    "alone held the human's choice",
    "entries untested",
    "claims wrong",
    "mean minutes",
    "mean dollars",
    "failed runs",
)
DEFINITIONS = (
    "The table *Inventors* counts every run that ended before the end of the report's week. A report is "
    "the answer of an inventor, or of the challenger of a file whose direction issue an inventor answered. "
    "The three shares of the human's choice count the reports whose judge's list holds a recorded choice of "
    "the human. The human's choice of no entry counts as a miss. The share of the first choice counts "
    "only the reports that gave their designs an order. The shares of the untested entries and of the "
    "wrong claims count the reports that a judge read. Each share counts a report once for each judge "
    "that read it, such as a challenger's report that two runs of the judge read. The mean dollars count "
    "the runs whose tokens are stored. A failed run of the challenger is a failed run of a challenger of a file."
)


@dataclass(frozen=True)
class InventorFacts:
    """What the table counts, read up to the end of the report's week."""

    #: The rows of the reports of the inventors and of the challengers.
    reports: Sequence[Challenge]
    #: Each report that a judge read.
    judged: Sequence[JudgedReportFact]
    #: The human's choice of each judge's list.
    choices: Sequence[RankedChoice]
    #: The failed runs of the inventors and of the challengers of a file.
    failed: Sequence[FailedChallengeRun]
    #: The tokens of each report whose tokens are stored, by the report's row.
    usage: Mapping[int, UsageByModel]
    #: The `yesmerge.toml` of each project of the runs, by the project's id, which gives the category
    #: of a path.
    configs: Mapping[int, ProjectConfig]


#: The row of a run: its cell `run`, such as `inventor claude-fable-5-1`, and the category of its path.
type _RowKey = tuple[str, str]
_CHALLENGER: _RowKey = ("challenger", EVERY_CATEGORY)


@dataclass(frozen=True)
class _Seat:
    """The runs of one row: its reports, the reports that a judge read, and its failed runs."""

    reports: Sequence[Challenge]
    judged: Sequence[JudgedReportFact]
    failed: Sequence[FailedChallengeRun]


def inventors_table(facts: InventorFacts) -> str:
    """The rows of `inventor_rows`, then the line of the judge's first entry and the definitions."""
    rows = inventor_rows(facts)
    if not rows:
        return NO_INVENTOR
    return f"{markdown_table(INVENTOR_HEADER, rows)}\n\n{judge_line(facts.choices)}\n\n{DEFINITIONS}"


def inventor_rows(facts: InventorFacts) -> list[Row]:
    """One row per inventor model over every category, then one per category of its paths, then the
    row of the challenger. No row when no inventor ran."""
    if not any(run.kind == "inventor" for run in [*facts.reports, *facts.failed]):
        return []
    keys = {report.id: _row_keys(report, facts.configs) for report in facts.reports}
    reports = _grouped(facts.reports, lambda report: keys[report.id])
    judged = _grouped(facts.judged, lambda fact: keys[fact.report_id])
    failed = _grouped(facts.failed, lambda run: _row_keys(run, facts.configs))
    return [
        [*key, *_cells(_Seat(reports[key], judged[key], failed[key]), facts.usage)]
        for key in sorted({_CHALLENGER, *reports, *failed}, key=_row_order)
    ]


def _row_keys(run: Challenge | FailedChallengeRun, configs: Mapping[int, ProjectConfig]) -> list[_RowKey]:
    """The rows that count the run: the challenger's row for a challenger of a file, and else the
    rows of its inventor model over every category and over the category of its path."""
    if run.kind == "file":
        return [_CHALLENGER]
    if run.path is None:
        raise ValueError(f"the inventor's run {run.id} names no path")
    seat = run_name(run)
    return [(seat, EVERY_CATEGORY), (seat, file_category(run.path, configs[run.project_id]))]


def run_name(run: Challenge | FailedChallengeRun) -> str:
    """The cell `run` of the run's rows: `challenger` for a challenger of a file, and else its inventor
    model, such as `inventor claude-fable-5-1`."""
    return _CHALLENGER[0] if run.kind == "file" else f"inventor {run.model}"


def _grouped[Item](items: Sequence[Item], keys_of: Callable[[Item], list[_RowKey]]) -> defaultdict[_RowKey, list[Item]]:
    """The items of each row."""
    groups: defaultdict[_RowKey, list[Item]] = defaultdict(list)
    for item in items:
        for key in keys_of(item):
            groups[key].append(item)
    return groups


def _row_order(key: _RowKey) -> tuple[bool, str, bool, str]:
    """The inventor models in order, each over every category first, and the challenger last."""
    seat, category = key
    return (key == _CHALLENGER, seat, category != EVERY_CATEGORY, category)


def _cells(seat: _Seat, usage: Mapping[int, UsageByModel]) -> Row:
    totals = Counter[str]()
    for fact in seat.judged:
        # An update of an empty Counter copies the values, so a lone flag would stay a bool.
        for name, value in fact.model_dump(exclude={"report_id"}).items():
            totals[name] += value
    claims = totals["claims_confirmed"] + totals["claims_wrong"] + totals["claims_not_checkable"]
    seconds = [(report.ended_at - report.started_at).total_seconds() for report in seat.reports]
    return [
        len(seat.reports),
        _ratio(totals["held_chosen"], totals["chosen"]),
        _ratio(totals["first_choice"], totals["ordered_chosen"]),
        _ratio(totals["alone_held"], totals["chosen"]),
        _ratio(totals["untested_entries"], totals["entries"]),
        _ratio(totals["claims_wrong"], claims),
        _mean_minutes(seconds),
        _mean_dollars([usage[report.id] for report in seat.reports if report.id in usage], len(seat.reports)),
        len(seat.failed),
    ]


def _mean_minutes(seconds: Sequence[float]) -> str:
    return f"{statistics.mean(seconds) / _SECONDS_PER_MINUTE:.1f}" if seconds else NO_VALUE


def _ratio(count: int, total: int) -> str:
    """The share with its total, such as `50% of 4`, or `NO_VALUE` for nothing to divide."""
    return f"{count / total:.0%} of {total}" if total else NO_VALUE


def _mean_dollars(usages: Sequence[UsageByModel], report_count: int) -> str:
    """The mean cost of the runs whose tokens are stored, and how many runs stored no tokens."""
    cost = cost_per(usages, len(usages))
    text = NO_VALUE if cost is None else cost_text(cost)
    missing = report_count - len(usages)
    return f"{text}, {missing} not counted" if missing else text


def judge_line(choices: Sequence[RankedChoice]) -> str:
    """The share of the runs with a recorded choice in which the judge's first entry was the human's
    choice."""
    if not choices:
        return "No judge's list holds a recorded choice of the human yet."
    first = sum(1 for choice in choices if choice.rank == 1)
    return (
        f"The judge's first entry was the human's choice in {first} of the {len(choices)} runs "
        f"with a recorded choice, {first / len(choices):.0%}."
    )
