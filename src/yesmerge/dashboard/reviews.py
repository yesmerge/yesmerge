"""The Reviews tab: the row of category chips and the verdict tiles of stage E over the four newest
report weeks, for the chosen project or for every project. An add-on can show more under the tiles,
in the page slot `reviews.below_tiles`. The view comes from the database and from the merge commits
in each project's primary checkout. Nothing here is stored."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from yesmerge.cli.health_process import files_of_merges, stage_e_usage
from yesmerge.config import MachineConfig
from yesmerge.dashboard.usage_chart import coordinate
from yesmerge.domain.clock import local_midnight
from yesmerge.domain.escapes import REVIEW_CLASS_NOT_RECORDED
from yesmerge.domain.file_category import FileCategory, file_category
from yesmerge.domain.health import ReportWeek
from yesmerge.domain.review_numbers import is_serious_accepted
from yesmerge.domain.review_tiles import (
    CATEGORY_CHOICES,
    SUB_CATEGORIES,
    CategoryChoice,
    Tile,
    TileFacts,
    TileFinding,
    TilePr,
    of_category,
    tile_weeks,
    verdict_tiles,
)
from yesmerge.domain.triage import triage_decision
from yesmerge.models import FrozenModel, Project, YesMergeError
from yesmerge.models.escapes import MergedPr
from yesmerge.models.process_counts import FindingFact, ProjectPeriod
from yesmerge.models.usage import UsageByModel
from yesmerge.project import ProjectConfig, load_project_config
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.escapes import merged_prs_in
from yesmerge.store.process_counts import findings_in
from yesmerge.store.projects import list_projects

#: How long the Reviews tab keeps its view. Its weeks end at the newest Sunday 06:00, so only a late
#: record, such as a new escape, moves a tile. The page fades a view that is `FADE_AFTER_SECONDS` of
#: `static/poll.js` old, 5 minutes. A build takes about 7 s, so a rebuild after 4 minutes keeps an open
#: tab's view under 5 minutes old.
REVIEWS_SECONDS = 240.0
#: The size of the line of a tile, in the units of its SVG `viewBox`.
LINE_WIDTH = 120.0
LINE_HEIGHT = 32.0
#: The room around the line's points, so a point at an edge shows whole.
_LINE_MARGIN = 4.0


class ReadProblem(FrozenModel):
    """A read outside the database that failed: a read of one project, or a line of a log that does
    not parse."""

    #: The project's repository, or the name of the log, such as `tool-runs`.
    repo: str
    text: str


@dataclass(frozen=True)
class ProjectReviews:
    """The facts of the tiles of one project."""

    repo: str
    facts: TileFacts


@dataclass(frozen=True)
class ReviewsView:
    """The weeks of the tiles, the oldest first, the facts of each project whose read succeeded, the
    failed reads, and the time of the read."""

    weeks: tuple[ReportWeek, ...]
    projects: tuple[ProjectReviews, ...]
    problems: tuple[ReadProblem, ...]
    read_at: datetime


@dataclass(frozen=True)
class LinePoint:
    """One point of a tile's line: its place in the line's `viewBox`, and whether its week still
    fills."""

    x: str
    y: str
    filling: bool


@dataclass(frozen=True)
class TileCard:
    """A tile as the page draws it: the tile, the points of its line and the polyline through them."""

    tile: Tile
    points: tuple[LinePoint, ...]
    polyline: str


@dataclass(frozen=True)
class CategoryChip:
    """One chip of the row: its choice, its words, the findings of the four weeks in its category, and
    the sub-categories that it holds beside its own."""

    choice: CategoryChoice
    words: str
    findings: int
    sub_categories: tuple[FileCategory, ...]


def reviews_view(machine: MachineConfig) -> ReviewsView:
    """The facts of every registered project over the four newest report weeks. A project whose
    `yesmerge.toml` or merge commits cannot be read shows a problem in place of its facts."""
    read_at = datetime.now(UTC)
    weeks = tuple(tile_weeks(read_at))
    with open_database() as connection:
        reads, problems = read_projects(connection, weeks, machine.call_timeout_seconds)
        usage = stage_e_usage(connection, [pr for read in reads for pr in read.merged])
    projects = tuple(ProjectReviews(repo=read.project.repo, facts=tile_facts(read, usage)) for read in reads)
    return ReviewsView(weeks=weeks, projects=projects, problems=tuple(problems), read_at=read_at)


@dataclass(frozen=True)
class ProjectRead:
    """What the view reads of one project: the project, the period of the weeks, its PRs merged in the
    weeks, the findings of the weeks, the files that each merge brought by the merge commit, and its
    `yesmerge.toml`."""

    project: Project
    period: ProjectPeriod
    merged: Sequence[MergedPr]
    findings: Sequence[FindingFact]
    files: Mapping[str, list[str]]
    config: ProjectConfig


def read_projects(
    connection: Connection, weeks: Sequence[ReportWeek], timeout: float
) -> tuple[list[ProjectRead], list[ReadProblem]]:
    """The read of each registered project over the weeks, and the problem of each project whose
    `yesmerge.toml` or merge commits cannot be read."""
    reads: list[ProjectRead] = []
    problems: list[ReadProblem] = []
    for project in list_projects(connection):
        try:
            reads.append(_read_project(connection, project, weeks, timeout))
        except YesMergeError as error:
            problems.append(ReadProblem(repo=project.repo, text=str(error)))
    return reads, problems


def _read_project(  # noqa: PLR0913 -- the weeks and the timeout are the reads' own inputs, and a bundle would serve this call alone
    connection: Connection, project: Project, weeks: Sequence[ReportWeek], timeout: float
) -> ProjectRead:
    since, until = local_midnight(weeks[0].first), local_midnight(weeks[-1].report_day)
    period = ProjectPeriod(project_id=project.id, since=since, until=until)
    merged = merged_prs_in(connection, period)
    config = load_project_config(project.primary_checkout)
    files = files_of_merges(project, config, [pr.merge_sha for pr in merged if pr.merge_sha is not None], timeout)
    return ProjectRead(
        project=project,
        period=period,
        merged=merged,
        findings=findings_in(connection, period),
        files=files,
        config=config,
    )


def tile_facts(read: ProjectRead, usage: Mapping[int, UsageByModel]) -> TileFacts:
    """The facts of the project's tiles, with the tokens of stage E of each merged PR from `usage`."""
    findings = [
        TileFinding(
            at=finding.at,
            category=None if finding.path is None else file_category(finding.path, read.config),
            decision=triage_decision(finding),
            serious=is_serious_accepted(finding),
        )
        for finding in read.findings
    ]
    prs = [
        TilePr(
            merged_at=pr.merged_at,
            categories=pr_categories(read, pr),
            review_rounds=pr.review_rounds,
            escape_classes=tuple(name or REVIEW_CLASS_NOT_RECORDED for name in pr.escape_classes),
            stage_e_usage=usage.get(pr.work_item_id),
        )
        for pr in read.merged
    ]
    return TileFacts(findings=findings, prs=prs)


def pr_categories(read: ProjectRead, pr: MergedPr) -> frozenset[FileCategory]:
    """The categories of the files that the PR's merge brought, none when the delivery holds no merge
    commit."""
    files = [] if pr.merge_sha is None else read.files.get(pr.merge_sha, [])
    return frozenset(file_category(path, read.config) for path in files)


def shown_facts(view: ReviewsView, project: str) -> TileFacts:
    """The facts of the tiles of the chosen project, or of every project for the empty choice."""
    chosen = [one.facts for one in view.projects if project in ("", one.repo)]
    return TileFacts(
        findings=[finding for facts in chosen for finding in facts.findings],
        prs=[pr for facts in chosen for pr in facts.prs],
    )


def category_chips(facts: TileFacts) -> tuple[CategoryChip, ...]:
    """One chip per choice of `CATEGORY_CHOICES`, the chip of every category first."""
    return tuple(
        CategoryChip(
            choice=choice,
            words=choice or "all",
            findings=len(of_category(facts, choice).findings),
            sub_categories=tuple(sorted(SUB_CATEGORIES.get(choice, ()))),
        )
        for choice in CATEGORY_CHOICES
    )


def tile_cards(view: ReviewsView, facts: TileFacts, choice: CategoryChoice) -> tuple[TileCard, ...]:
    """The tiles of the chosen category of the facts, each with its line of the weeks."""
    return tuple(_card(tile) for tile in verdict_tiles(view.weeks, of_category(facts, choice), view.read_at))


def _card(tile: Tile) -> TileCard:
    """The tile with its line. The line runs from 0 at the bottom to the highest value of the weeks at
    the top, and a week without a value has no point."""
    values = [point.figure.value for point in tile.points]
    top = max((value for value in values if value is not None), default=0.0) or 1.0
    step = (LINE_WIDTH - 2 * _LINE_MARGIN) / max(len(values) - 1, 1)
    plot_height = LINE_HEIGHT - 2 * _LINE_MARGIN
    points = tuple(
        LinePoint(
            x=coordinate(_LINE_MARGIN + index * step),
            y=coordinate(LINE_HEIGHT - _LINE_MARGIN - value / top * plot_height),
            filling=point.filling,
        )
        for index, (point, value) in enumerate(zip(tile.points, values, strict=True))
        if value is not None
    )
    return TileCard(tile=tile, points=points, polyline=" ".join(f"{point.x},{point.y}" for point in points))
