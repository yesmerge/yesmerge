"""`yesmerge complexity checkpoint|fix|delta|report|summary|lines`: the complexity measurements of a
work item, and the lines of the worktree's Python source per code line. `checkpoint` and `fix` fetch
the default branch of `origin`, measure the worktree of the current folder from the merge base of
its branch with that default branch, and write to the open work item of the branch. `delta`,
`report` and `summary` read the stored rows of the work item of a PR, at the merge base of its
newest feature or review_round row, and fetch no branch. `lines` reads no work item and fetches no
branch. A feature or review_round checkpoint of a work item with a PR, and `summary`, bring the PR's
complexity summary comment on GitHub up to date. A feature or review_round checkpoint runs the
challenger on each event of the direction check that holds no answer, such as a tier-auto PR's markdown change to a protected path
over the limits of a small change. The same checkpoint of a tier-auto PR demotes the PR when no
small change covers one of its protected changes. The same checkpoint of a tier-human PR prints the
tier check, which compares the tier with what the PR changes. A feature or review_round checkpoint
of a work item with a standing yes prints the net source lines since the approved head, and whether
stage E reruns."""

import re
import sys
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime
from pathlib import Path

from yesmerge.cli.challenge import challenge_unanswered_events
from yesmerge.cli.complexity_comments import (
    CommentTarget,
    complexity_section,
    records_of_pr,
    refresh_complexity_summary,
    refresh_summary,
)
from yesmerge.cli.direction_events import PULL_REQUEST_SIGNALS, PullRequestRecords, forecast_of_branch
from yesmerge.cli.measure import Meters, measure
from yesmerge.cli.tier_check import Worktree, compare_the_tier_with_the_diff
from yesmerge.cli.work_items import work_item_of_branch, work_item_of_pr
from yesmerge.config import load_machine_config
from yesmerge.domain.approvals import standing_yes
from yesmerge.domain.complexity import (
    Ladder,
    alarms,
    budget_warning,
    cohort,
    current_tier,
    escalation_line,
    fix_growth,
    forecast_note,
    high_risk_line,
    simplification_pass_line,
    stage_e_rerun_lines,
)
from yesmerge.domain.measurement import EMPTY_MEASUREMENT, file_changes, is_test_path, line_split
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.complexity import (
    GATE_KINDS,
    CheckpointDelta,
    CheckpointKind,
    ComplexityCheckpoint,
    FileChange,
    Measurement,
    NewCheckpoint,
    Totals,
)
from yesmerge.models.github import Issue
from yesmerge.models.tier_changes import Tier
from yesmerge.origins import git
from yesmerge.project import ComplexitySection, default_branch_of, load_project_config
from yesmerge.store.approvals import approvals_of
from yesmerge.store.complexity import add_checkpoint, checkpoints_of, put_fix
from yesmerge.store.connection import open_database
from yesmerge.store.projects import registered_project
from yesmerge.store.tier_changes import tiers_of

#: The PR number in the URL of a review comment.
_PULL_URL = re.compile(r"/pull/(?P<pr>\d+)(?:[/#]|$)")


class _Site(Worktree):
    """The worktree a command measures, and what the command reads about it."""

    checkout: Path
    branch: str
    complexity: ComplexitySection

    @property
    def meters(self) -> Meters:
        """The measuring commands, which run in `tree`."""
        return Meters(section=self.complexity, test_paths=self.config.test_paths, folder=self.tree)

    def comment_target(self, repo: str, pr: int) -> CommentTarget:
        return CommentTarget(
            repo=repo,
            pr=pr,
            complexity=self.complexity,
            test_paths=tuple(self.config.test_paths),
            tiers=self.config.tiers,
            timeout=self.timeout,
        )


class _Measured(FrozenModel):
    """One tree measured for a checkpoint row."""

    base_sha: str
    head_sha: str
    totals: Totals
    per_file: dict[str, FileChange]
    other_line_growth: int

    def row(self, work_item_id: int, kind: CheckpointKind, label: str) -> NewCheckpoint:
        return NewCheckpoint(
            **self.totals.model_dump(),
            work_item_id=work_item_id,
            kind=kind,
            label=label,
            base_sha=self.base_sha,
            head_sha=self.head_sha,
            recorded_at=datetime.now(UTC),
            per_file=self.per_file,
            other_line_growth=self.other_line_growth,
        )


#: The kind that a `[setup]` step of a project's `yesmerge.toml` may still pass. The checkpoint records
#: no row of it since 2026-10-31.
RETIRED_KIND = "baseline"


def retired_kind() -> int:
    """Answer a checkpoint of the retired kind with a notice, and succeed, so that a `[setup]` step that
    still passes the kind does not stop the setup of a worktree."""
    print(
        f"the kind {RETIRED_KIND} records nothing: a feature or review_round checkpoint measures each changed "
        f"file at the merge base; remove the step that passes --kind {RETIRED_KIND} from [setup] of yesmerge.toml"
    )
    return 0


def checkpoint(kind: CheckpointKind, label: str, pr: int | None = None) -> int:
    """Measure the head, which must be a commit off the default branch, and print the delta, the
    forecast note, the alarms, whether a simplification pass over the review fixes is due and the mark of
    a high-risk PR. Then run the challenger on each event that holds no answer, and
    exit 1 when a challenge exits 1. A rerun at the same head measures nothing again. With `pr`, the
    work item of that PR first gets the PR number, because a work item without one gets no challenge."""
    if kind == "review_round" and not label:
        raise YesMergeError("a review_round checkpoint needs --label, such as round1")
    site = _site()
    if not git.is_clean(site.tree, site.timeout):
        raise YesMergeError(f"a {kind} checkpoint describes a commit; commit or stash every change in {site.tree}")
    if site.head_sha == site.base_sha:
        raise YesMergeError(
            f"the head {site.head_sha[:8]} of {site.branch} is already on the default branch, so its PR has "
            f"merged or the branch has no commit; a {kind} checkpoint there would rewrite the PR's complexity to +0"
        )
    with open_database() as connection:
        project = registered_project(connection, site.checkout)
        if pr is not None:
            work_item_of_pr(connection, project, pr, site.timeout)
        item = work_item_of_branch(connection, project, site.branch)
        rows = checkpoints_of(connection, item.id)
        named = " ".join(filter(None, [kind, label]))
        if _is_recorded(rows, (site.head_sha, kind, label)):
            print(f"{named} not recorded: a checkpoint already measured {site.branch} at {site.head_sha[:8]}")
        else:
            add_checkpoint(connection, _measure_head(site).row(item.id, kind, label))
            print(f"{named} recorded for {site.branch} at {site.head_sha[:8]}")
        rows = checkpoints_of(connection, item.id)
        tiers = tiers_of(connection, item.id)
        records = PullRequestRecords(connection, project, item, site.tree, site.timeout)
        _print_gate_lines(site, records.issue, Ladder.of(rows, site.config.test_paths), current_tier(tiers))
        yes = standing_yes(approvals_of(connection, item.id))
        if yes is not None and yes.head_sha is not None:
            print(stage_e_rerun_lines(rows, yes.head_sha, site.config.test_paths))
        if item.pr_number is None:
            print(f"the work item of {site.branch} has no PR yet, so no complexity summary")
        else:
            print(refresh_summary(site.comment_target(project.repo, item.pr_number), rows, tiers).changes)
            compare_the_tier_with_the_diff(site, records, item.pr_number)
    return 0 if item.pr_number is None else challenge_unanswered_events(item.pr_number, PULL_REQUEST_SIGNALS)


def fix(comment: str) -> int:
    """Measure one review fix alone, while it is still uncommitted, against the newest row that is
    not this fix's own, and write it as the review_fix row of the review comment. A fix measured
    again replaces its row. Print the growth of the fix, and whether the fix's finding is escalated."""
    site = _site()
    if git.is_clean(site.tree, site.timeout):
        raise YesMergeError(f"{site.tree} has no change; measure a fix before you commit it")
    with open_database() as connection:
        item = work_item_of_branch(connection, registered_project(connection, site.checkout), site.branch)
        named = _PULL_URL.search(comment)
        if named is not None and item.pr_number is not None and int(named["pr"]) != item.pr_number:
            raise YesMergeError(f"the comment names PR #{named['pr']}, but {site.branch} is PR #{item.pr_number}")
        rows = cohort(checkpoints_of(connection, item.id))
        if rows[-1].base_sha != site.base_sha:
            raise YesMergeError(
                f"the checkpoints are at the merge base {rows[-1].base_sha[:8]} and the worktree at "
                f"{site.base_sha[:8]}; stash the fix, record a feature checkpoint, then apply and measure the fix"
            )
        previous = [row for row in rows if not (row.kind == "review_fix" and row.label == comment)][-1]
        measured = put_fix(connection, _measure_head(site).row(item.id, "review_fix", comment))
    test_paths = site.config.test_paths
    print(f"fix measured for {comment}: {fix_growth(previous, measured, test_paths)}")
    escalation = escalation_line(previous, measured, test_paths)
    if escalation is not None:
        print(escalation)
    return 0


def delta(pr: int, as_json: bool) -> int:
    """Print the newest feature or review_round row of the PR, with its merge base and its delta
    against the baseline there. Without such a row, print that there is none, or `null` in JSON."""
    records = records_of_pr(pr)
    if not any(row.kind in GATE_KINDS for row in records.rows):
        print("null" if as_json else f"#{pr} has no feature or review_round checkpoint")
        return 0
    ladder = Ladder.of(records.rows, records.config.test_paths)
    head = ladder.head
    if as_json:
        found = CheckpointDelta(
            pr=pr,
            kind=head.kind,
            label=head.label,
            head_sha=head.head_sha,
            base_sha=head.base_sha,
            recorded_at=head.recorded_at,
            delta=ladder.budget_operand,
        )
        print(found.model_dump_json())
    else:
        print(
            f"#{pr}: head − baseline {ladder.budget_operand:+d} cognitive (src), {head.kind} at "
            f"{head.head_sha[:8]}, merge base {head.base_sha[:8]}"
        )
    return 0


def report(pr: int) -> int:
    """Print the PR's ladder: the feature's cost, the review fixes' cost, each round, and the whole."""
    records = records_of_pr(pr)
    ladder = Ladder.of(records.rows, records.config.test_paths)
    ratio = "n/a" if ladder.fix_ratio is None else f"{ladder.fix_ratio:.0%}"
    rounds = ladder.round_deltas
    print(f"Complexity for #{pr}")
    print(f"  feature          {_signed(ladder.feature_delta)} cognitive (src)")
    print(f"  review fixes     {_signed(ladder.review_total)}  ({ratio} of the feature)")
    print(f"  rounds           {'unavailable' if rounds is None else rounds or '—'}")
    print(f"  head − baseline  {ladder.budget_operand:+d}")
    return 0


def summary(pr: int) -> int:
    """Print the summary of the PR's complexity, and bring the PR's summary comment up to date."""
    refreshed = refresh_complexity_summary(pr)
    print(refreshed.summary)
    print(refreshed.changes, file=sys.stderr)
    return 0


def lines() -> int:
    """Print the lines of the worktree's Python source files, the lines among them that hold code, and
    the lines per code line. A writer of a size forecast multiplies a count of code lines by the
    ratio, so that the forecast counts the docstrings, the comments and the blank lines too."""
    timeout = load_machine_config().call_timeout_seconds
    tree = git.top_folder(Path.cwd(), timeout)
    test_paths = load_project_config(git.primary_checkout(tree, timeout)).test_paths
    sources = [path for path in git.python_files(tree, timeout) if not is_test_path(path, test_paths)]
    split = line_split({path: (tree / path).read_bytes() for path in sources})
    print(
        f"{split.lines} lines in {len(sources)} Python source files, {split.code_lines} of them code: "
        f"{split.lines_per_code_line:.2f} lines per code line"
    )
    return 0


def _site() -> _Site:
    timeout = load_machine_config().call_timeout_seconds
    tree = git.top_folder(Path.cwd(), timeout)
    checkout = git.primary_checkout(tree, timeout)
    config = load_project_config(checkout)
    complexity = complexity_section(config, checkout)
    branch = git.current_branch(tree, timeout)
    if branch is None:
        raise YesMergeError(f"{tree} has a detached HEAD; check out the branch of the work item")
    default_branch = default_branch_of(config.project, checkout, timeout)
    git.fetch(tree, default_branch, timeout)
    return _Site(
        tree=tree,
        checkout=checkout,
        branch=branch,
        base_sha=git.merge_base(tree, f"origin/{default_branch}", "HEAD", timeout),
        head_sha=git.head_commit(tree, timeout),
        config=config,
        complexity=complexity,
        timeout=timeout,
    )


def _measure_head(site: _Site) -> _Measured:
    """Every Python file of the worktree outside `docs/history/`, and each changed file at the merge
    base too, and the line growth of the files other than Python since the merge base."""
    head = measure(site.tree, git.python_files(site.tree, site.timeout), site.meters)
    changed = git.changed_python_files(site.tree, site.base_sha, site.timeout)
    base = _measure_at_base(site, set(changed)) if changed else EMPTY_MEASUREMENT
    return _Measured(
        base_sha=site.base_sha,
        head_sha=site.head_sha,
        totals=head.totals,
        per_file=file_changes(base.per_file, head.per_file, changed),
        other_line_growth=git.other_line_growth(site.tree, site.base_sha, site.timeout),
    )


def _measure_at_base(site: _Site, only: Collection[str]) -> Measurement:
    """The Python files of `only` at the merge base, in a detached worktree."""
    with git.detached_worktree(site.tree, site.base_sha, site.timeout) as worktree:
        files = git.python_files(worktree, site.timeout)
        return measure(worktree, [path for path in files if path in only], site.meters)


def _print_gate_lines(site: _Site, read_issue: Callable[[int], Issue], ladder: Ladder, tier: Tier | None) -> None:  # noqa: PLR0913
    print(f"head − baseline {ladder.budget_operand:+d} cognitive (src)")
    forecast = forecast_of_branch(site.branch, read_issue)
    if forecast is not None:
        print(forecast_note(ladder, forecast, site.config.tiers.forecast_overrun_multiple))
    if tier is None:
        print("note: the work item has no tier, so the budget warning and the size smell are skipped")
    warning = budget_warning(ladder, tier, site.config.tiers.auto_max_cognitive_delta)
    if warning is not None:
        print(warning)
    for alarm in alarms(ladder, tier, site.complexity):
        print(alarm)
    simplification = simplification_pass_line(ladder, site.complexity)
    if simplification is not None:
        print(simplification)
    high_risk = high_risk_line(ladder)
    if high_risk is not None:
        print(high_risk)


def _is_recorded(rows: Sequence[ComplexityCheckpoint], key: tuple[str, CheckpointKind, str]) -> bool:
    """Whether a row has the head, the kind and the label of `key`, the unique key within a work item. A
    review_round row at the head stands for a feature row there too, because a new feature row would hide
    every review round before it from the ladder."""
    head_sha, kind, _ = key
    return any(
        (row.head_sha, row.kind, row.label) == key
        or (kind == "feature" and (row.head_sha, row.kind) == (head_sha, "review_round"))
        for row in rows
    )


def _signed(value: int | None) -> str:
    return "unavailable" if value is None else f"{value:+d}"
