"""The role rule and the work-item rule: which role a session plays, and which work item spent the
tokens of an attribution row. Both read the leases, the review runs and the worktree folders when
the rows are read, so a lease written after its tokens still links to them. The work-item rule also
reads the runs of the direction check, the sessions' titles, the job folders and the Bash spans.
Also the phase rule: which part of the cycle spent a row's tokens."""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Literal

from yesmerge.domain.file_category import CODE_CATEGORIES, file_category
from yesmerge.domain.leases import RUNNER_WORKER
from yesmerge.models.github import REMOVED_STATUS, ChangedFile
from yesmerge.models.usage import BashSpan, ItemTimes, UsageAttribution
from yesmerge.models.work import BACKLOG_BRANCH_PREFIX, Lease, WorkItem
from yesmerge.project import ProjectConfig

Role = Literal["review", "worker", "human"]
Phase = Literal[
    "design",
    "design review",
    "design fixes",
    "implementation",
    "verification",
    "review",
    "fixes",
    "delivery",
    "unassigned",
]


#: The CLI names the job folder of a background session by the first 8 characters of its session
#: id, the short id that `claude stop` takes.
SHORT_ID_LENGTH = 8
#: The entry point that the CLI records in each transcript of a `claude -p` run.
HEADLESS_ENTRYPOINT = "sdk-cli"


@dataclass(frozen=True)
class SessionLinks:
    """What the work-item rule reads after the folder of a row: the runs of the direction check,
    the titles, the headless sessions and the Bash spans of the sessions, and where they ran. A
    headless session is a session of the entry point `HEADLESS_ENTRYPOINT`."""

    #: The folder of the job folders of the background sessions, each named by the short id.
    jobs_root: Path
    #: The work item of each session that a run of the direction check names.
    challenge_items: Mapping[str, int] = field(default_factory=dict[str, int])
    #: The title of each session that has one.
    titles: Mapping[str, str] = field(default_factory=dict[str, str])
    #: Each headless session that has a row, with the time of its first input record.
    headless_starts: Mapping[str, datetime] = field(default_factory=dict[str, datetime])
    bash_spans: Sequence[BashSpan] = ()
    #: The primary checkout of each project by its id.
    checkouts: Mapping[int, Path] = field(default_factory=dict[int, Path])


@dataclass(frozen=True)
class Attribution:
    """What the two rules read, kept by session, by worktree folder and by branch."""

    #: The work item of each session that a Claude review run names as its reviewer.
    reviewed_items: Mapping[str, int]
    leases_by_session: Mapping[str, Sequence[Lease]]
    #: The work items of each branch, by the branch's worktree folder.
    items_by_folder: Mapping[Path, Sequence[WorkItem]]
    links: SessionLinks
    #: The work items of each branch, by the project's id and the branch, the oldest start first.
    items_by_branch: Mapping[tuple[int, str], Sequence[WorkItem]]
    #: The project of each primary checkout and of each worktrees folder, by its id.
    projects_by_folder: Mapping[Path, int]
    #: The session of each short id, among the sessions that a lease or a Claude review run names.
    sessions_by_short_id: Mapping[str, str]
    #: The work item of each headless session whose first input record the Bash spans of exactly
    #: one work item cover.
    spanned_items: Mapping[str, int]

    @classmethod
    def of(  # noqa: PLR0913 -- one model of the five inputs would serve only this call
        cls,
        reviewed_items: Mapping[str, int],
        leases: Iterable[Lease],
        work_items: Iterable[WorkItem],
        worktrees_folders: Mapping[int, Path],
        links: SessionLinks,
    ) -> Attribution:
        """The facts of the rules from the leases, the work items, the worktrees folder of each
        project by its id, and the links of the sessions."""
        leases_by_session: defaultdict[str, list[Lease]] = defaultdict(list)
        for lease in leases:
            if lease.session_id is not None:
                leases_by_session[lease.session_id].append(lease)
        items_by_folder: defaultdict[Path, list[WorkItem]] = defaultdict(list)
        items_by_branch: defaultdict[tuple[int, str], list[WorkItem]] = defaultdict(list)
        for item in sorted(work_items, key=lambda item: item.started_at):
            items_by_folder[worktrees_folders[item.project_id] / item.branch].append(item)
            items_by_branch[item.project_id, item.branch].append(item)
        folders = [*worktrees_folders.items(), *links.checkouts.items()]
        unspanned = cls(
            reviewed_items,
            leases_by_session,
            items_by_folder,
            links,
            items_by_branch,
            projects_by_folder={folder: project for project, folder in folders},
            sessions_by_short_id={
                session[:SHORT_ID_LENGTH]: session for session in (*reviewed_items, *leases_by_session)
            },
            spanned_items={},
        )
        spans = [
            (span.started_at, span.ended_at, item)
            for span in links.bash_spans
            if (item := unspanned.item_at(span.session_id, Path(span.cwd), span.started_at)) is not None
        ]
        return replace(unspanned, spanned_items=covered_by_one_item(spans, links.headless_starts))

    def role(self, session_id: str) -> Role:
        """The role of the session: review when a Claude review run names it, worker when a lease of
        the runner names it, and human otherwise."""
        if session_id in self.reviewed_items:
            return "review"
        if any(lease.acquired_by in RUNNER_WORKER for lease in self.leases_by_session.get(session_id, ())):
            return "worker"
        return "human"

    def work_item(self, row: UsageAttribution) -> int | None:
        """The id of the work item that spent the row's tokens. The first of these rules that gives
        an item names it:

        1. the item of the review run of a review session, else of the session's lease that covers
           the row's time;
        2. the item open at that time of the branch whose worktree folder holds the row's folder;
        3. the item of the session's run of the direction check;
        4. for a session titled by the branch of a backlog issue, the newest item of that branch in
           the project of the row's folder that started by the row's time;
        5. for a headless session in the job folder of a session of rule 1, that session's item;
        6. for a headless session, the one item whose Bash spans cover its first input record.

        None for a row outside any work item."""
        return self.item_at(row.session_id, Path(row.cwd), row.at)

    def item_at(self, session_id: str, folder: Path, at: datetime) -> int | None:
        """The item of the rules of `work_item` for a row of `session_id` in `folder` at `at`."""
        rules = (
            lambda: self._item_of_agent(session_id, at),
            lambda: self._item_of_folder(folder, at),
            lambda: self.links.challenge_items.get(session_id),
            lambda: self._item_of_title(session_id, folder, at),
            lambda: self._item_of_job_folder(session_id, folder, at),
            lambda: self.spanned_items.get(session_id),
        )
        return next((item for rule in rules if (item := rule()) is not None), None)

    def _item_of_agent(self, session_id: str, at: datetime) -> int | None:
        """The item of the session's Claude review run, else of its lease that covers `at`."""
        if (reviewed := self.reviewed_items.get(session_id)) is not None:
            return reviewed
        leases = self.leases_by_session.get(session_id, ())
        covering = [lease for lease in leases if within(lease.started_at, lease.ended_at, at)]
        return max(covering, key=lambda lease: lease.started_at).work_item_id if covering else None

    def _item_of_title(self, session_id: str, folder: Path, at: datetime) -> int | None:
        """The newest item that started by `at` of the branch that titles the session, in the
        project of `folder`, when the title is the branch of a backlog issue."""
        title = self.links.titles.get(session_id, "")
        project = deepest(self.projects_by_folder, folder)
        if project is None or not title.startswith(BACKLOG_BRANCH_PREFIX):
            return None
        started = [item for item in self.items_by_branch.get((project, title), ()) if item.started_at <= at]
        return started[-1].id if started else None

    def _item_of_job_folder(self, session_id: str, folder: Path, at: datetime) -> int | None:
        """The item at `at` of the session whose job folder holds `folder`, for a headless session."""
        jobs_root = self.links.jobs_root
        if session_id not in self.links.headless_starts or not folder.is_relative_to(jobs_root):
            return None
        parts = folder.relative_to(jobs_root).parts
        owner = self.sessions_by_short_id.get(parts[0]) if parts else None
        return None if owner is None else self._item_of_agent(owner, at)

    def _item_of_folder(self, folder: Path, at: datetime) -> int | None:
        """The item open at `at` of the branch whose worktree folder is `folder` or holds it. The
        deepest worktree folder belongs to the branch with the longest name."""
        items = deepest(self.items_by_folder, folder) or ()
        return next((item.id for item in items if within(item.started_at, item.closed_at, at)), None)


def deepest[Value](by_folder: Mapping[Path, Value], folder: Path) -> Value | None:
    """The value of the deepest folder of `by_folder` that is `folder` or holds it. None when no
    folder of `by_folder` holds `folder`."""
    return next((by_folder[path] for path in (folder, *folder.parents) if path in by_folder), None)


@dataclass(frozen=True)
class Phases:
    """What the phase rule reads: the times of each work item by its id, and the ids of the design
    items, the items whose pull request `is_design_change` finds to be a design."""

    times: Mapping[int, ItemTimes]
    design_items: Set[int]

    def phase(self, attribution: Attribution, row: UsageAttribution) -> Phase:
        """The phase of the row: by the design of its item for a review row, else by the first time
        of its item that the row's time reached. Unassigned for a row outside any work item."""
        item = attribution.work_item(row)
        if item is None:
            return "unassigned"
        design = item in self.design_items
        if attribution.role(row.session_id) == "review":
            return "design review" if design else "review"
        return item_phase(self.times[item], design, row.at)


def covered_by_one_item(
    spans: Sequence[tuple[datetime, datetime, int]], starts: Mapping[str, datetime]
) -> dict[str, int]:
    """The item of each session of `starts` whose time lies in the spans of exactly one item. Each
    span runs from its first time, which it covers, to its second time, which it leaves out, and
    belongs to the item of its third value. One sweep over the times counts the open spans of each
    item."""
    edges = sorted([(start, 1, item) for start, _, item in spans] + [(end, -1, item) for _, end, item in spans])
    open_spans: Counter[int] = Counter()
    covered: dict[str, int] = {}
    position = 0
    for session, at in sorted(starts.items(), key=lambda pair: pair[1]):
        while position < len(edges) and edges[position][0] <= at:
            _, step, item = edges[position]
            open_spans[item] += step
            position += 1
        open_items = [item for item, count in open_spans.items() if count > 0]
        if len(open_items) == 1:
            covered[session] = open_items[0]
    return covered


def is_design_change(files: Sequence[ChangedFile], config: ProjectConfig) -> bool:
    """Whether the pull request of `files` adds or changes a file in `[project] specs_dir` and changes
    no file of `CODE_CATEGORIES`. A pull request that builds a design often corrects its spec too, and
    is no design."""
    changes_a_spec = any(
        file.status != REMOVED_STATUS and Path(file.path).is_relative_to(config.project.specs_dir) for file in files
    )
    return changes_a_spec and all(file_category(file.path, config) not in CODE_CATEGORIES for file in files)


def item_phase(times: ItemTimes, design: bool, at: datetime) -> Phase:
    """The phase of a worker row or a human row of the item of `times` at `at`. The first test that
    matches names the phase, in this order: delivery, unassigned after a closed delivery, design
    fixes or design for a design item, fixes, verification and implementation. A row that matches
    no test is unassigned."""
    if times.merged_at is not None and within(times.merged_at, times.delivery_closed_at, at):
        return "delivery"
    if reached(times.delivery_closed_at, at):
        return "unassigned"
    reviewed = reached(times.first_review_at, at)
    if design:
        return "design fixes" if reviewed else "design"
    if reviewed:
        return "fixes"
    if reached(times.first_tests_passed_at, at):
        return "verification"
    if reached(times.first_lease_at, at):
        return "implementation"
    return "unassigned"


def reached(moment: datetime | None, at: datetime) -> bool:
    """Whether `at` lies at or after `moment`. Never when `moment` has not happened."""
    return moment is not None and at >= moment


def within(start: datetime, end: datetime | None, at: datetime) -> bool:
    """Whether `at` lies at or after `start` and before `end`, or at any time after `start` without an end."""
    return start <= at and (end is None or at < end)
