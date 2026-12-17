"""The verdict tiles of the Reviews tab of the dashboard: five numbers of stage E over the four newest
report weeks, each for the four weeks together and for each week, for every category or for one
category of `FileCategory`. A finding counts in the category of its file. A merged PR counts in each
category of the files that its merge brought, so one PR can count in two categories."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

from yesmerge.domain.display import cost_text
from yesmerge.domain.file_category import FileCategory
from yesmerge.domain.health import ReportWeek, report_week, report_weeks, week_index
from yesmerge.domain.review_numbers import (
    FILLING_AGE,
    NO_VALUE,
    NOT_KEPT,
    cost_per,
    is_filling,
)
from yesmerge.domain.triage import ACCEPTED_DECISIONS, TriageDecision
from yesmerge.models.reviews import SERIOUS_SCORE
from yesmerge.models.usage import UsageByModel

#: The report weeks that the tiles show.
TILE_WEEKS = 4
#: The choice of the chip that shows every category.
EVERY_CATEGORY = ""
#: A chip's choice: one category, or `EVERY_CATEGORY`.
CategoryChoice = Literal[FileCategory, ""]
#: The choices of the chips, in the order of the row.
CATEGORY_CHOICES: tuple[CategoryChoice, ...] = (EVERY_CATEGORY, *get_args(FileCategory))
#: The categories that a choice holds beside itself: test code is the sub-category of code.
SUB_CATEGORIES: dict[CategoryChoice, frozenset[FileCategory]] = {"code": frozenset({"test code"})}
_PER_HUNDRED = 100


@dataclass(frozen=True)
class TileFinding:
    """One finding of a reviewer run at stage E, as the tiles count it: the time of its run, the
    category of its file, its triage decision, and whether it is serious. A serious finding passed
    every gate and scored `SERIOUS_SCORE` or higher. The category is None for a finding that was
    recorded before migration 0025, which lacks its file."""

    at: datetime
    category: FileCategory | None
    decision: TriageDecision
    serious: bool

    @property
    def accepted(self) -> bool:
        """Whether the finding passed every gate of triage."""
        return self.decision in ACCEPTED_DECISIONS


@dataclass(frozen=True)
class TilePr:
    """One merged PR, as the tiles count it: the time of its merge, the categories of the files that
    its merge brought, empty when the checkout holds no merge commit, its review rounds, the review
    class of each escape that names it, and the tokens of its stage E, None when the prune removed its
    usage rows. The review class of an escape recorded before the class is `REVIEW_CLASS_NOT_RECORDED`."""

    merged_at: datetime
    categories: frozenset[FileCategory]
    review_rounds: int
    escape_classes: tuple[str, ...]
    stage_e_usage: UsageByModel | None


@dataclass(frozen=True)
class TileFacts:
    """The findings and the merged PRs that the tiles count."""

    findings: Sequence[TileFinding]
    prs: Sequence[TilePr]


@dataclass(frozen=True)
class Figure:
    """One number of a tile: the value that the line plots, None when the span holds nothing to divide
    or lacks the usage rows of a PR, its text, and whether the span kept the usage rows of every PR."""

    value: float | None
    text: str
    usage_kept: bool = True


@dataclass(frozen=True)
class TilePoint:
    """The figure of one week of a tile, and whether the week still fills, as `is_filling` says."""

    week: ReportWeek
    figure: Figure
    filling: bool


@dataclass(frozen=True)
class Tile:
    """One verdict tile: its title, the sentence that says what it counts, its figure over the weeks
    together, one point per week, the oldest first, and the weeks that the total covers, fewer than
    the points when a week lacks the usage rows of a PR."""

    title: str
    hint: str
    total: Figure
    points: tuple[TilePoint, ...]
    covered_weeks: int


@dataclass(frozen=True)
class _TileKind:
    """What one tile counts: its title, its hint, its figure of a span's facts, and whether its weeks
    can still fill."""

    title: str
    hint: str
    figure: Callable[[TileFacts], Figure]
    fills: bool = False


_NO_FIGURE = Figure(None, NO_VALUE)


def tile_weeks(now: datetime) -> list[ReportWeek]:
    """The `TILE_WEEKS` newest weeks whose weekly health report is due at `now`, the oldest first."""
    return report_weeks(report_week(now))[-TILE_WEEKS:]


def of_category(facts: TileFacts, choice: CategoryChoice) -> TileFacts:
    """The findings on a file of the chosen category, and the merged PRs that brought such a file.
    `EVERY_CATEGORY` keeps every finding and every PR."""
    if choice == EVERY_CATEGORY:
        return facts
    return TileFacts(
        findings=[finding for finding in facts.findings if in_choice({finding.category}, choice)],
        prs=[pr for pr in facts.prs if in_choice(pr.categories, choice)],
    )


def in_choice(categories: Collection[FileCategory | None], choice: CategoryChoice) -> bool:
    """Whether one of the categories counts under the chosen chip. `EVERY_CATEGORY` holds every
    category, also no category, and a category holds its sub-categories."""
    if choice == EVERY_CATEGORY:
        return True
    held = held_categories(choice)
    return any(category in held for category in categories)


def held_categories(choice: FileCategory) -> frozenset[FileCategory]:
    """The category of a chip and its sub-categories."""
    return frozenset({choice, *SUB_CATEGORIES.get(choice, frozenset())})


def verdict_tiles(weeks: Sequence[ReportWeek], facts: TileFacts, read_at: datetime) -> tuple[Tile, ...]:
    """The five tiles of the facts of the weeks, read at `read_at`."""
    tiles: list[Tile] = []
    for kind in _TILE_KINDS:
        points = tuple(
            TilePoint(week, kind.figure(in_weeks(facts, [week])), kind.fills and is_filling(week, read_at))
            for week in weeks
        )
        kept = [point.week for point in points if point.figure.usage_kept]
        total = kind.figure(in_weeks(facts, kept)) if kept else Figure(None, NOT_KEPT, usage_kept=False)
        tiles.append(Tile(kind.title, kind.hint, total, points, covered_weeks=len(kept)))
    return tuple(tiles)


def in_weeks(facts: TileFacts, weeks: Sequence[ReportWeek]) -> TileFacts:
    """The findings whose run, and the PRs whose merge, fall on a local day of one of the weeks."""
    return TileFacts(
        findings=[
            finding for finding in facts.findings if week_index(weeks, finding.at.astimezone().date()) is not None
        ],
        prs=[pr for pr in facts.prs if week_index(weeks, pr.merged_at.astimezone().date()) is not None],
    )


def _stage_e_cost(facts: TileFacts, count: int) -> Figure:
    """The cost of stage E of the PRs divided by `count`, `NOT_KEPT` when a PR lacks its usage rows."""
    usages = [pr.stage_e_usage for pr in facts.prs if pr.stage_e_usage is not None]
    if len(usages) < len(facts.prs):
        return Figure(None, NOT_KEPT, usage_kept=False)
    cost = cost_per(usages, count)
    return _NO_FIGURE if cost is None else Figure(cost.dollars, cost_text(cost))


def _share(passed: int, total: int) -> Figure:
    return Figure(passed / total, f"{passed / total:.0%}") if total else _NO_FIGURE


def _cost_per_pr(facts: TileFacts) -> Figure:
    return _stage_e_cost(facts, len(facts.prs))


def _cost_per_serious(facts: TileFacts) -> Figure:
    return _stage_e_cost(facts, sum(finding.serious for finding in facts.findings))


def _accepted_share(facts: TileFacts) -> Figure:
    return _share(sum(finding.accepted for finding in facts.findings), len(facts.findings))


def _second_round_share(facts: TileFacts) -> Figure:
    reviewed = [pr for pr in facts.prs if pr.review_rounds]
    return _share(sum(pr.review_rounds > 1 for pr in reviewed), len(reviewed))


def escapes_per_hundred(prs: Sequence[TilePr], escapes: int) -> Figure:
    """The escapes per 100 of the merged PRs, `NO_VALUE` when no PR merged."""
    if not prs:
        return _NO_FIGURE
    rate = _PER_HUNDRED * escapes / len(prs)
    return Figure(rate, f"{rate:.1f}")


def _escapes_per_hundred(facts: TileFacts) -> Figure:
    return escapes_per_hundred(facts.prs, sum(len(pr.escape_classes) for pr in facts.prs))


_TILE_KINDS = (
    _TileKind(
        "cost of stage E per merged PR",
        "the list price of the Claude tokens of each merged PR's reviewer sessions and of its sessions after "
        "its first review, up to its merge, divided by the merged PRs; the tokens of a Codex reviewer are left out",
        _cost_per_pr,
    ),
    _TileKind(
        "cost per serious finding",
        "the cost of stage E of the merged PRs, divided by the findings that passed every gate and scored "
        f"{SERIOUS_SCORE} or higher, by the week of the finding's run",
        _cost_per_serious,
    ),
    _TileKind(
        "accepted share",
        "the share of the findings that passed every gate of triage, by the week of the finding's run",
        _accepted_share,
    ),
    _TileKind(
        "PRs with a second round",
        "the share of the merged PRs with a review round that had a second round",
        _second_round_share,
    ),
    _TileKind(
        "escapes per 100 merged PRs",
        "the escapes recorded so far that name a PR merged in the week; a hollow point marks a week whose "
        f"report fell due less than {FILLING_AGE.days} days ago, whose PRs can still gain escapes",
        _escapes_per_hundred,
        fills=True,
    ),
)
