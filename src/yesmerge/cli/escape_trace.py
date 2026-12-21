"""`yesmerge escapes trace`: the rounds of stage E of the PR that brought an escape, its findings on
the files of the repair PR, and the commit that wrote each line that the repair removes or changes.
The worker of an escape PR reads the trace to choose the review class of the escape."""

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from yesmerge.cli.direction_events import comments_by_id, finding_place
from yesmerge.cli.note import project_database
from yesmerge.config import load_machine_config
from yesmerge.domain.direction import FilePaths, FindingPlace, HunkLines, first_round_head, hunks_by_file
from yesmerge.domain.escape_trace import (
    SHORT_SHA_LENGTH,
    CausingCommits,
    blamed_lines,
    finding_line,
    round_lines,
)
from yesmerge.models import YesMergeError
from yesmerge.models.github import PullRequest
from yesmerge.models.reviews import ReviewRun
from yesmerge.origins import git, github
from yesmerge.store.reviews import stage_e_findings_of_work_item, stage_e_runs_of
from yesmerge.store.work import find_work_item_of_pr

#: The path that a diff in git's form gives the missing side of an added or a deleted file.
NO_FILE = "/dev/null"


@dataclass(frozen=True)
class _Checkout:
    """The checkout whose git reads the commits, and the time limit of each git call."""

    folder: Path
    timeout: float


@dataclass(frozen=True)
class _RepairDiff:
    """The diff of the repair PR from its merge base to its head."""

    base: str
    diff: str

    @cached_property
    def files(self) -> dict[FilePaths, HunkLines]:
        """The removed and the added lines of each file that the repair changes."""
        return hunks_by_file(self.diff)

    @cached_property
    def touched(self) -> set[str]:
        """The path of each file that the repair changes, at the base and at the head."""
        return {path for paths in self.files for path in (paths.old, paths.new)} - {NO_FILE}


def trace(causing_pr: int, repair_pr: int) -> int:
    """Print the rounds of stage E of the merged PR `causing_pr`, its findings on the files that PR
    `repair_pr` changes and in its conversation, and the commit that wrote each line that the repair
    removes or changes, with where that commit stands against round 1."""
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (connection, project):
        item = find_work_item_of_pr(connection, project.id, causing_pr)
        runs = [] if item is None else stage_e_runs_of(connection, item.id)
        findings = [] if item is None else stage_e_findings_of_work_item(connection, item.id)
    checkout = _Checkout(project.primary_checkout, timeout)
    commits = _causing_commits(checkout, github.pull_request(project.repo, causing_pr, timeout), first_round_head(runs))
    repair = _repair_diff(checkout, github.pull_request(project.repo, repair_pr, timeout))
    print(f"#{causing_pr}, the causing PR, and #{repair_pr}, the repair")
    _print_rounds(causing_pr, runs)
    on_diff = comments_by_id(github.diff_comments(project.repo, causing_pr, timeout))
    run_of = {run.id: run for run in runs}
    places = [finding_place(finding, run_of[finding.run_id].head_sha, on_diff) for finding in findings]
    _print_findings(run_of, places, repair.touched)
    _print_blame(checkout, repair, commits)
    return 0


def _print_rounds(causing_pr: int, runs: Sequence[ReviewRun]) -> None:
    if not runs:
        print(f"#{causing_pr} has no review run of stage E")
        return
    print(f"the rounds of stage E of #{causing_pr}:")
    for line in round_lines(runs):
        print(f"  {line}")


def _print_findings(run_of: Mapping[int, ReviewRun], places: Sequence[FindingPlace], touched: Set[str]) -> None:
    """Each finding on a file of `touched` or in the conversation, after the count of all findings.
    `run_of` holds the run of each finding by the run's id."""
    shown = [place for place in places if place.path is None or place.path in touched]
    print(f"the findings on the files of the repair or in the conversation, {len(shown)} of {len(places)}:")
    for place in shown:
        print(f"  {finding_line(place, run_of[place.finding.run_id])}")


def _print_blame(checkout: _Checkout, repair: _RepairDiff, commits: CausingCommits) -> None:
    """The commit that wrote each line that the repair removes or changes, by the file's path at the
    repair's merge base, and one line for each file to which the repair only adds lines."""
    print(
        f"the lines that the repair removes or changes, by the commit that wrote each at {repair.base[:SHORT_SHA_LENGTH]}:"
    )
    for paths, hunk in sorted(repair.files.items()):
        if not hunk.removed:
            print(f"  {paths.new}: only added lines")
            continue
        commit_of_line = git.blame(checkout.folder, repair.base, paths.old, hunk.removed, checkout.timeout)
        for line in blamed_lines(paths.old, commit_of_line, commits):
            print(f"  {line}")


def _repair_diff(checkout: _Checkout, repair: PullRequest) -> _RepairDiff:
    """The diff of the repair PR from its merge base. The base of a merged repair is the merge base
    with the first parent of its merge commit, and of an open repair the merge base with its base
    branch at `origin`."""
    folder, timeout = checkout.folder, checkout.timeout
    git.fetch_commit(folder, repair.head_sha, timeout)
    if repair.merge_sha is None:
        git.fetch(folder, repair.base_branch, timeout)
        target = f"origin/{repair.base_branch}"
    else:
        git.fetch_commit(folder, repair.merge_sha, timeout)
        target = f"{repair.merge_sha}^1"
    base = git.merge_base(folder, target, repair.head_sha, timeout)
    return _RepairDiff(base=base, diff=git.diff(folder, base, repair.head_sha, timeout))


def _causing_commits(checkout: _Checkout, causing: PullRequest, round_1_head: str | None) -> CausingCommits:
    """The commits that the merge of the causing PR brought to its base branch, and those of them that
    the head of its newest round 1 holds. Without a finished round 1, round 1 holds none of them. A
    causing PR that has not merged is refused, because it brought no escape."""
    if causing.merge_sha is None:
        raise YesMergeError(f"#{causing.number} has not merged, so it brought no escape to trace")
    folder, timeout = checkout.folder, checkout.timeout
    git.fetch_commit(folder, causing.merge_sha, timeout)
    before_merge = [f"{causing.merge_sha}^1"]
    written = git.commits_of(folder, causing.merge_sha, before_merge, timeout)
    read: set[str] = set()
    if round_1_head is not None:
        git.fetch_commit(folder, round_1_head, timeout)
        read = git.commits_of(folder, round_1_head, before_merge, timeout)
    return CausingCommits(pr=causing.number, written=written, read_by_round_1=read)
