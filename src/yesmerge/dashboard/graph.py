"""The Graph view of the Tasks tab: one band per plan of a parent issue and one band for the backlogs of the projects, each
open row as a card, and an arrow from each row to each row that waits on it. While the filter `done` is on,
each merged or closed row has a card too. The cards of a band stand in columns, left to right in the order
of the dependencies, and the cards of the rows with no dependency stand in a box at the side of the band.
The head of a plan's band stands for the plan's parent issue, so the band draws no card of the parent
while the parent only waits for its sub-issues. The card of a parent issue that the graph draws, such as
one in the band of the plan that holds it, looks like a stack of cards.
`board.js` draws the arrows over the cards. An arrow that skips a column of its band runs in a lane of its
own under the band's cards, so that it passes behind no card."""

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from itertools import pairwise
from typing import Literal

from yesmerge.dashboard.board import IssuePlan, ProjectBoard
from yesmerge.dashboard.tasks import Filters, ProjectRows, TaskRow, and_list, listed
from yesmerge.domain.backlog import backlog_wait
from yesmerge.domain.board import PARENT_WAIT_PREFIX
from yesmerge.domain.kinds import backlog_branch
from yesmerge.models import FrozenModel

#: An arrow of a dependency, of a dependency on the critical path of a plan, of the hold of a direction
#: issue, or from a not-before time to its issue.
EdgeKind = Literal["dependency", "critical", "hold", "not-before"]
_NOT_BEFORE: EdgeKind = "not-before"
#: The words on the arrow of a hold: a direction issue holds an issue back while both name one file.
_HOLD_WORDS = "same file"
_BACKLOG_SUBTITLE = "the PRs on no plan and the backlog issues"


class Card(FrozenModel):
    """A card of the graph: the card of a row, or the card of a not-before time before its issue."""

    #: The card's key on the page, which the arrows name.
    node: str
    #: The row of the card. None for the card of a not-before time.
    row: TaskRow | None = None
    #: The not-before time of the card of a not-before time.
    text: str = ""
    #: The row is on the critical path of its plan.
    critical: bool = False
    #: The short name of the row's project, on a card of a backlog band of several projects whose project
    #: is not the band's first. Two projects may each have an issue of one number.
    project: str = ""
    #: The progress of the plan that the row's issue heads, such as `2 of 4 done`. Empty on the card
    #: of a row that heads no plan.
    plan_progress: str = ""

    @property
    def waits_on_sub_issues(self) -> bool:
        """The row of the card waits only for the sub-issues of its plan."""
        return self.row is not None and self.row.status.detail.startswith(PARENT_WAIT_PREFIX)


class Edge(FrozenModel):
    """An arrow from the card that a row waits on to the card of the row, with the words on the arrow."""

    source: str
    target: str
    kind: EdgeKind
    label: str = ""
    #: The lane under the cards of the band in which the arrow runs, when the arrow skips a column of its
    #: band. None for an arrow between two neighbouring columns or between two bands.
    lane: int | None = None


class Band(FrozenModel):
    """The cards of one plan, or of the projects' backlogs: the columns of the cards of the rows with a
    dependency, and the cards of the rows with none."""

    key: str
    title: str
    subtitle: str
    #: The IDs of the plan's merged tasks, in plan order.
    merged: tuple[str, ...] = ()
    columns: tuple[tuple[Card, ...], ...]
    loose: tuple[Card, ...]
    #: The number of lanes under the band's cards, one per arrow that skips a column of the band.
    lanes: int = 0


class Graph(FrozenModel):
    bands: tuple[Band, ...]
    edges: tuple[Edge, ...]

    @property
    def edges_json(self) -> str:
        """The arrows as `board.js` reads them from the page."""
        return json.dumps([edge.model_dump() for edge in self.edges])


def task_graph(every: ProjectRows, filters: Filters) -> Graph:
    """The graph of the rows of `every` that the filters list, each merged or closed row only while the
    filter `done` is on: the band of each plan, then one band of every project's backlog. An arrow joins
    two cards of the page only. The head of a plan's band lists the plan's merged tasks only while the
    band draws no card of them."""
    now = datetime.now(UTC)
    plans: list[Band] = []
    backlogs: list[tuple[str, Band]] = []
    edges: list[Edge] = []
    for board, rows in every:
        shown = [row for row in listed(rows, filters) if filters.done or row.status.group != "done"]
        project = _ProjectGraph(board, shown, now)
        edges += project.edges
        merged_in_head = () if filters.done else rows
        plans += [band for band in project.plan_bands(merged_in_head) if _drawn(band)]
        backlog = project.backlog_band()
        if _drawn(backlog):
            backlogs.append((board.project.repo, backlog))
    bands, laned = in_lanes((*plans, *joined_backlog(backlogs)), edges)
    return Graph(bands=bands, edges=laned)


def _drawn(band: Band) -> bool:
    """The band holds a card, so the graph draws it."""
    return bool(band.columns or band.loose)


def joined_backlog(backlogs: Sequence[tuple[str, Band]]) -> list[Band]:
    """One band for the backlog bands of several projects: each column holds that column's cards of every
    project, and each card of the second project on names its project."""
    if len(backlogs) <= 1:
        return [band for _, band in backlogs]
    first, _ = backlogs[0]
    named = [
        band.model_copy(
            update={
                "columns": tuple(tuple(_named(card, repo, first) for card in column) for column in band.columns),
                "loose": tuple(_named(card, repo, first) for card in band.loose),
            }
        )
        for repo, band in backlogs
    ]
    width = max(len(band.columns) for band in named)
    repos = [repo for repo, _ in backlogs]
    return [
        Band(
            key=f"backlog:{'+'.join(repos)}",
            title=f"Backlog of {and_list(repos)}",
            subtitle=_BACKLOG_SUBTITLE,
            columns=tuple(
                tuple(card for band in named if column < len(band.columns) for card in band.columns[column])
                for column in range(width)
            ),
            loose=tuple(card for band in named for card in band.loose),
        )
    ]


def _named(card: Card, repo: str, first: str) -> Card:
    """The card with the short name of its project, unless the project is the band's first."""
    return card if repo == first else card.model_copy(update={"project": repo.rsplit("/", 1)[-1]})


def _node_of(repo: str, branch: str) -> str:
    return f"{repo}|{branch}"


class _ProjectGraph:
    """The cards and the arrows of one project's open rows that the page lists."""

    def __init__(self, board: ProjectBoard, shown: Sequence[TaskRow], now: datetime) -> None:
        self.board, self.repo = board, board.project.repo
        self.critical = {(plan.name, task_id) for plan in board.issue_plans for task_id in plan.critical_path}
        #: Each pair of neighbours on the critical path of a plan: the plan, the task, and the next task.
        self.critical_steps = {
            (plan.name, *step) for plan in board.issue_plans for step in pairwise(plan.critical_path)
        }
        self.plans = {plan.number: plan for plan in board.issue_plans}
        cards = [(row, self._card(row)) for row in shown]
        #: The plans whose band draws a card that does not repeat the head of the band.
        drawn = {row.plan for row, card in cards if not self._repeats_band(card)}
        self.cards = {card.node: card for row, card in cards if not (self._repeats_band(card) and row.plan in drawn)}
        self.not_before = self._not_before_cards(shown, now)
        self.edges = (*self._dependency_edges(shown), *self._hold_edges(shown), *self._not_before_edges())
        #: The cards that an arrow leaves or enters, and the cards of the rows with a dependency whose
        #: other end the filters hide, which stand in the columns too.
        self.linked = {node for edge in self.edges for node in (edge.source, edge.target)} | {
            node for node, card in self.cards.items() if card.row is not None and self._has_dependency(card.row)
        }

    def _card(self, row: TaskRow) -> Card:
        """The card of the row, with the progress of the plan that the row's issue heads."""
        headed = None if row.issue is None else self.plans.get(row.issue)
        return Card(
            node=_node_of(self.repo, row.branch),
            row=row,
            critical=(row.plan, row.id) in self.critical,
            plan_progress="" if headed is None else headed.progress,
        )

    def _repeats_band(self, card: Card) -> bool:
        """The card is the card of a parent issue in the band of its own plan, waits only for the plan's
        sub-issues and has no arrow, so the head of the band already says all that the card says. The band
        draws such a card only when the band draws no other card."""
        row = card.row
        headed = None if row is None or row.issue is None else self.plans.get(row.issue)
        return (
            headed is not None
            and row is not None
            and row.plan == headed.name
            and card.waits_on_sub_issues
            and not self._has_dependency(row)
        )

    def plan_bands(self, rows: Sequence[TaskRow]) -> list[Band]:
        """A band per plan of a parent issue, whose head lists the plan's merged sub-issues among `rows`,
        whatever the filters list."""
        return [self._plan_band(plan, rows) for plan in self.board.issue_plans]

    def _plan_band(self, plan: IssuePlan, rows: Sequence[TaskRow]) -> Band:
        columns, loose = self._placed(plan.name)
        return Band(
            key=plan.key(self.repo),
            title=plan.name,
            subtitle=plan.subtitle(self.repo),
            merged=tuple(row.id for row in rows if row.plan == plan.name and row.status.label == "Merged"),
            columns=columns,
            loose=loose,
        )

    def backlog_band(self) -> Band:
        """The band of the project's backlog issues and PRs on no plan."""
        columns, loose = self._placed("")
        return Band(
            key=f"backlog:{self.repo}",
            title=f"Backlog of {self.repo}",
            subtitle=_BACKLOG_SUBTITLE,
            columns=columns,
            loose=loose,
        )

    def _placed(self, plan: str) -> tuple[tuple[tuple[Card, ...], ...], tuple[Card, ...]]:
        """The columns and the loose cards of the rows of the plan, or of the rows on no plan for an empty
        `plan`, each card of a not-before time just before its issue's card."""
        picked = [card for card in self.cards.values() if card.row is not None and card.row.plan == plan]
        cards = [one for card in picked for one in (*self._before(card), card)]
        return (
            in_columns([card for card in cards if card.node in self.linked], self.edges),
            tuple(card for card in cards if card.node not in self.linked),
        )

    def _has_dependency(self, row: TaskRow) -> bool:
        """The row waits on an open item, an open row waits on it, or a direction issue holds it back or
        is held back by it."""
        held = self.board.held_by
        return bool(row.depends_on or row.unblocks) or row.issue in held or row.issue in held.values()

    def _before(self, card: Card) -> tuple[Card, ...]:
        found = self.not_before.get(card.node)
        return () if found is None else (found,)

    def _dependency_edges(self, shown: Sequence[TaskRow]) -> list[Edge]:
        """An arrow from each dependency that the page shows to the row that waits on it, bold when the
        dependency comes right before the row on the critical path of the row's plan. An arrow between two
        cards of the critical path that skips a task of the path stays thin, because the path does not
        run along it. A dependency is an open item that the row waits on. A sibling that the row's After
        line names is a dependency too, when the row or the sibling is merged or closed."""
        edges: list[Edge] = []
        for row in shown:
            target = _node_of(self.repo, row.branch)
            for source in self._dependency_nodes(row):
                waited = self.cards.get(source)
                if waited is not None and waited.row is not None:
                    step = (row.plan, waited.row.id, row.id) in self.critical_steps
                    edges.append(Edge(source=waited.node, target=target, kind="critical" if step else "dependency"))
        return edges

    def _dependency_nodes(self, row: TaskRow) -> list[str]:
        """The nodes of the row's dependencies: each open item that the row waits on, then each sibling
        that the row's After line names, when the row or the sibling is merged or closed. Without a done
        card on the page, the open items alone give the arrows."""
        open_items = [_node_of(self.repo, one.branch) for one in row.depends_on if one.branch is not None]
        row_done = row.status.group == "done"
        siblings = [
            node
            for node in (_node_of(self.repo, branch) for branch in row.after)
            if row_done or _is_done(self.cards.get(node))
        ]
        return list(dict.fromkeys((*open_items, *siblings)))

    def _hold_edges(self, shown: Sequence[TaskRow]) -> list[Edge]:
        """A dashed arrow from the open direction issue that holds a backlog issue back to that issue."""
        edges: list[Edge] = []
        for row in shown:
            holder = None if row.issue is None else self.board.held_by.get(row.issue)
            source = None if holder is None else _node_of(self.repo, backlog_branch(holder))
            if source in self.cards:
                edges.append(
                    Edge(source=source, target=_node_of(self.repo, row.branch), kind="hold", label=_HOLD_WORDS)
                )
        return edges

    def _not_before_cards(self, shown: Sequence[TaskRow], now: datetime) -> dict[str, Card]:
        """The card of the not-before time of each backlog issue that waits for that time, as `backlog_wait`
        says, by its issue's card."""
        items = {item.issue.number: item for item in self.board.backlog}
        cards: dict[str, Card] = {}
        for row in shown:
            item = None if row.issue is None else items.get(row.issue)
            wait = None if item is None else backlog_wait(item.issue, item.body, self.board.blocking_named_items, now)
            if wait is not None and wait.kind == "not before":
                node = _node_of(self.repo, row.branch)
                cards[node] = Card(node=f"{node}|{_NOT_BEFORE}", text=wait.reason)
        return cards

    def _not_before_edges(self) -> list[Edge]:
        return [Edge(source=card.node, target=target, kind=_NOT_BEFORE) for target, card in self.not_before.items()]


def _is_done(card: Card | None) -> bool:
    return card is not None and card.row is not None and card.row.status.group == "done"


def in_lanes(bands: Sequence[Band], edges: Iterable[Edge]) -> tuple[tuple[Band, ...], tuple[Edge, ...]]:
    """The bands with their number of lanes, and the arrows with the lane of each arrow that skips a column
    of its band. Such an arrow joins two cards of one band whose columns stand two or more apart. The
    lanes of a band count from 0 in the order of `edges`."""
    places = {
        card.node: (band.key, column) for band in bands for column, cards in enumerate(band.columns) for card in cards
    }
    lanes: dict[str, int] = defaultdict(int)
    laned: list[Edge] = []
    for edge in edges:
        source, target = places.get(edge.source), places.get(edge.target)
        if source is not None and target is not None and source[0] == target[0] and target[1] - source[1] > 1:
            laned.append(edge.model_copy(update={"lane": lanes[source[0]]}))
            lanes[source[0]] += 1
        else:
            laned.append(edge)
    return tuple(band.model_copy(update={"lanes": lanes[band.key]}) for band in bands), tuple(laned)


def in_columns(cards: Sequence[Card], edges: Iterable[Edge]) -> tuple[tuple[Card, ...], ...]:
    """The cards in columns: a card stands one column right of the rightmost card that it waits on.
    Only the arrows between two of `cards` place a card. Each column keeps the order of `cards`."""
    depths = _depths([card.node for card in cards], edges)
    width = max(depths.values(), default=-1) + 1
    return tuple(tuple(card for card in cards if depths[card.node] == column) for column in range(width))


def _depths(nodes: Sequence[str], edges: Iterable[Edge]) -> dict[str, int]:
    """The length of the longest chain of arrows that ends at each node. An arrow back into the chain
    being followed counts for nothing, so a loop of `after` lines still draws."""
    inside = set(nodes)
    sources: Mapping[str, list[str]] = defaultdict(list)
    for edge in edges:
        if edge.source in inside and edge.target in inside:
            sources[edge.target].append(edge.source)
    depths: dict[str, int] = {}

    def depth(node: str, chain: frozenset[str]) -> int:
        if node not in depths:
            followed = chain | {node}
            depths[node] = max((depth(one, followed) + 1 for one in sources[node] if one not in followed), default=0)
        return depths[node]

    for node in nodes:
        depth(node, frozenset())
    return depths
