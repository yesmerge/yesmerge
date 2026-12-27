"""The two tables of `yesmerge weekly-report numbers` that name the subjects of repeated problems over the
five weeks together: the hot files per category, and the "keep" answers of the challenger whose PR
later escaped. The weekly report reads them for its repeated problems. Also the problems on each
file that the signal `repeated-problems` counts."""

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import groupby, islice
from typing import get_args

from yesmerge.domain.backlog import numbers_text
from yesmerge.domain.direction import FileFiring, defect_roots
from yesmerge.domain.file_category import FileCategory, file_category
from yesmerge.domain.markdown import markdown_table
from yesmerge.domain.review_numbers import is_serious_accepted
from yesmerge.models.challenges import PullRequestSignal
from yesmerge.models.escapes import ListedEscape
from yesmerge.models.process_counts import FindingFact, KeepAnswerFact
from yesmerge.project import ProjectConfig

#: The escape repairs that make a file hot. Section 2.7 of the dated report
#: `2026-11-14-review-improvement.md` in the maintainer's private repository measured the escapes of a
#: PR that touches a file with this many earlier repairs.
HOT_FILE_REPAIRS = 2
#: The rows of one category in the table of the hot files, so that the table stays one screen long.
HOT_FILES_PER_CATEGORY = 5
NO_HOT_FILE = f"No file was changed by {HOT_FILE_REPAIRS} or more escape repairs of the five weeks."
NO_KEEP_ANSWER = "No challenger answered keep on a PR in the five weeks."
#: The categories of the files that the signal `repeated-problems` counts. A test file, a design
#: document and other prose change with the code or the instruction document whose problem they record.
MEASURED_CATEGORIES: frozenset[FileCategory] = frozenset({"code", "instruction document"})


@dataclass(frozen=True)
class FileProblem:
    """One problem on one file: the file, the time of the problem, and the number of the escape repair
    PR, or None for an escalated defect on the file."""

    path: str
    at: datetime
    repair_pr: int | None


def file_problems(
    escapes: Sequence[ListedEscape], repair_files: Mapping[int, Sequence[str]], findings: Sequence[FindingFact]
) -> list[FileProblem]:
    """The problems on each file: each repair PR of the `escapes` whose merge changed the file, once
    per PR, at the repair's merge, and each escalated defect on the file. `repair_files` maps the
    number of each repair PR to the files of its merge. A repair PR without files changed no file."""
    repairs = {
        FileProblem(path=path, at=escape.merged_at, repair_pr=escape.repair_pr)
        for escape in escapes
        for path in repair_files.get(escape.repair_pr, ())
    }
    return [*sorted(repairs, key=lambda problem: (problem.path, problem.at)), *_escalated_defects(findings)]


def _escalated_defects(findings: Sequence[FindingFact]) -> list[FileProblem]:
    """One problem per escalated defect on each file, at the time of the defect's first escalated finding
    on the file. The findings of one work item hold one defect when `defect_roots` joins their dedup keys,
    as at the signal `escalation`. A finding without a file counts nothing."""
    links: defaultdict[int, list[tuple[str, str]]] = defaultdict(list)
    for finding in findings:
        if finding.same_defect_as is not None:
            links[finding.work_item_id].append((finding.dedup_key, finding.same_defect_as))
    roots = {work_item_id: defect_roots(item_links) for work_item_id, item_links in links.items()}
    first_at: dict[tuple[str, int, str], datetime] = {}
    for finding in findings:
        if finding.path is None or finding.fix_disposition != "escalated":
            continue
        defect = roots.get(finding.work_item_id, {}).get(finding.dedup_key, finding.dedup_key)
        place = (finding.path, finding.work_item_id, defect)
        first_at[place] = min(first_at.get(place, finding.at), finding.at)
    return [FileProblem(path=path, at=at, repair_pr=None) for (path, _, _), at in first_at.items()]


def hot_files_table(
    repair_files: Mapping[int, Sequence[str]], findings: Sequence[FindingFact], config: ProjectConfig
) -> str:
    """The hot files of each category, the files that `HOT_FILE_REPAIRS` or more of the repairs
    changed. `repair_files` maps the number of each repair PR to the files of its merge. A row holds
    the repairs, and the findings of the five weeks on the file with the serious accepted ones among
    them. The table keeps the `HOT_FILES_PER_CATEGORY` files of each category with the most repairs."""
    repairs_of: defaultdict[str, list[int]] = defaultdict(list)
    for repair, path in sorted({(repair, path) for repair, paths in repair_files.items() for path in paths}):
        repairs_of[path].append(repair)
    hot = [path for path, repairs in repairs_of.items() if len(repairs) >= HOT_FILE_REPAIRS]
    category_of = {path: file_category(path, config) for path in hot}
    order = get_args(FileCategory)
    ranked = sorted(hot, key=lambda path: (order.index(category_of[path]), -len(repairs_of[path]), path))
    found = Counter(finding.path for finding in findings)
    serious = Counter(finding.path for finding in findings if is_serious_accepted(finding))
    rows = [
        [category, path, len(repairs_of[path]), numbers_text(repairs_of[path]), found[path], serious[path]]
        for category, paths in groupby(ranked, key=category_of.__getitem__)
        for path in islice(paths, HOT_FILES_PER_CATEGORY)
    ]
    header = ["category", "file", "escape repairs", "repair PRs", "findings", "serious accepted findings"]
    return markdown_table(header, rows) if rows else NO_HOT_FILE


def kept_escapes_table(answers: Sequence[KeepAnswerFact]) -> str:
    """One row per signal of a "keep" answer: the answers, the PRs that they kept, the PRs among them
    with a repair that merged after a "keep" answer of the signal, and each such PR with its repairs."""
    answers_of = Counter(answer.signal for answer in answers)
    repairs_of: defaultdict[str, defaultdict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
    for answer in answers:
        repairs_of[answer.signal][answer.pr].update(answer.later_repairs)
    rows = [
        _kept_row(signal, answers_of[signal], repairs_of[signal])
        for signal in get_args(PullRequestSignal)
        if signal in answers_of
    ]
    header = ["signal", "keep answers", "PRs kept", "PRs that later escaped", "the PRs and their repairs"]
    return markdown_table(header, rows) if rows else NO_KEEP_ANSWER


def _kept_row(signal: str, answer_count: int, repairs_of: Mapping[int, set[int]]) -> list[object]:
    """The row of the signal, from the count of its answers and the later repairs of each PR it kept."""
    escaped = sorted(pr for pr, repairs in repairs_of.items() if repairs)
    named = "; ".join(f"#{pr} (repairs {numbers_text(sorted(repairs_of[pr]))})" for pr in escaped)
    return [signal, answer_count, len(repairs_of), len(escaped), named]


def repeated_problems_firing(  # noqa: PLR0913 -- a bundle of the counts' start and the threshold would serve this call alone
    path: str, problems: Sequence[FileProblem], since: datetime, needed: int
) -> FileFiring | None:
    """The signal `repeated-problems` on `path`: `needed` problems or more of `problems` on the file at
    `since` or later."""
    counted = [problem for problem in problems if problem.path == path and problem.at >= since]
    if len(counted) < needed:
        return None
    repairs = numbers_text(sorted({problem.repair_pr for problem in counted if problem.repair_pr is not None}))
    escalated = sum(problem.repair_pr is None for problem in counted)
    defects = "defect" if escalated == 1 else "defects"
    line = (
        f"{len(counted)} problems on {path} since {since.astimezone(UTC):%Y-%m-%d %H:%M} UTC: the escape repairs "
        f"{repairs or 'none'}, and {escalated} escalated {defects}"
    )
    return FileFiring(path=path, signal="repeated-problems", line=line)
