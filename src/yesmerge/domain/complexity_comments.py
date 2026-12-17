"""The complexity summary comment of a PR, in the PR's conversation. The comment names the commits
its numbers describe."""

from collections.abc import Iterable, Sequence

from yesmerge.domain.complexity import Ladder
from yesmerge.domain.measurement import is_test_path
from yesmerge.models import FrozenModel
from yesmerge.models.complexity import FileTotals
from yesmerge.models.github import TIER_LABEL_PREFIX
from yesmerge.models.tier_changes import Tier

#: The first line of the body of the summary comment.
SUMMARY_MARKER = "<!-- complexity-summary -->"
#: The file rows the summary's table shows open. The rest fold into a details block, so that a
#: PR of 40 files still opens on its total.
VISIBLE_ROWS = 15
_TABLE_HEADER = (
    "| file | cognitive at base | now | Δ | Δ % | cyclomatic at base | now | Δ | Δ % |\n"
    "|---|---|---|---|---|---|---|---|---|"
)


class FileMove(FrozenModel):
    """One file's totals at the merge base and at the head, under its path at the head."""

    path: str
    base: FileTotals
    head: FileTotals


class CommentFacts(FrozenModel):
    """What the summary comment of a PR says about the PR as a whole."""

    ladder: Ladder
    #: Every tier of the work item, the intake first.
    tiers: tuple[Tier, ...]
    #: The PR's head on GitHub, which may be past the newest checkpoint.
    pr_head: str
    auto_budget: int
    #: The budget warning and the alarms of the newest checkpoint.
    warnings: tuple[str, ...]
    test_paths: tuple[str, ...]


def summary_body(facts: CommentFacts) -> str:
    """The summary comment without its marker: the tier, the commits, the number the gate reads,
    the table of the files and the warnings."""
    sections = [
        "### 🧮 Complexity & size — whole PR",
        _tier_line(facts.tiers),
        _head_line(facts),
        f"**head − baseline {facts.ladder.budget_operand:+d} cognitive src** · tier-auto budget "
        f"{facts.auto_budget} · review fixes {_review_fixes(facts.ladder)}",
        _table(facts),
        "\n".join(f"- {warning}" for warning in facts.warnings),
    ]
    return "\n\n".join(section for section in sections if section)


def _largest_first(moves: Iterable[FileMove]) -> list[FileMove]:
    moved = [move for move in moves if move.base != move.head]
    return sorted(moved, key=lambda move: -abs(move.head.cognitive - move.base.cognitive))


def _tier_line(tiers: Sequence[Tier]) -> str:
    """The current tier, and the path of tiers when it moved."""
    path = [
        f"`{TIER_LABEL_PREFIX}{tier}`" for index, tier in enumerate(tiers) if index == 0 or tier != tiers[index - 1]
    ]
    if not path:
        return "**Tier:** none recorded"
    return f"**Tier:** {path[-1]}" if len(path) == 1 else f"**Tier:** {path[-1]} — path {' → '.join(path)}"


def _head_line(facts: CommentFacts) -> str:
    """The commits the numbers describe, and a warning when the PR moved past the newest checkpoint."""
    base, head = facts.ladder.head.base_sha, facts.ladder.head.head_sha
    measured = f"Measured from merge-base `{base[:8]}` to head `{head[:8]}`, the whole branch."
    if facts.pr_head == head:
        return measured
    return (
        f"{measured}\n\n⚠ **The PR's head is now `{facts.pr_head[:8]}`.** These numbers describe the last "
        f"checkpoint, `{head[:8]}`; record a checkpoint at the new head to refresh them."
    )


def _review_fixes(ladder: Ladder) -> str:
    if ladder.review_total is None:
        return "unavailable"
    ratio = "n/a" if ladder.fix_ratio is None else f"{ladder.fix_ratio:.0%}"
    return f"{ladder.review_total:+d} ({ratio})"


def _table(facts: CommentFacts) -> str:
    """The sum of the source files, a row for each source file that moved, the sum of the test
    files, then a details block with the rows that did not fit and the test files."""
    moves = _largest_first(
        FileMove(path=path, base=change.base, head=change.head) for path, change in facts.ladder.head.per_file.items()
    )
    source = [move for move in moves if not is_test_path(move.path, facts.test_paths)]
    tests = [move for move in moves if is_test_path(move.path, facts.test_paths)]
    total = _sum("PR total (source)", source)
    lines = [_TABLE_HEADER, _cells(total, bold=True), *(_cells(move) for move in source[:VISIBLE_ROWS])]
    if tests:
        lines.append(_cells(_sum("tests subtotal", tests)))
    rest = [*source[VISIBLE_ROWS:], *tests]
    if not rest:
        return "\n".join(lines)
    folded = "\n".join([_TABLE_HEADER, *(_cells(move) for move in rest)])
    return "\n".join(lines) + f"\n\n<details><summary>{len(rest)} more file(s)</summary>\n\n{folded}\n\n</details>"


def _sum(label: str, moves: Sequence[FileMove]) -> FileMove:
    """A row of the table that sums `moves`, under `label` in place of a path."""
    return FileMove(
        path=label,
        base=FileTotals(
            cognitive=sum(move.base.cognitive for move in moves),
            cyclomatic=sum(move.base.cyclomatic for move in moves),
        ),
        head=FileTotals(
            cognitive=sum(move.head.cognitive for move in moves),
            cyclomatic=sum(move.head.cyclomatic for move in moves),
        ),
    )


def _cells(move: FileMove, bold: bool = False) -> str:
    mark = "**" if bold else ""
    cognitive = move.head.cognitive - move.base.cognitive
    cyclomatic = move.head.cyclomatic - move.base.cyclomatic
    values = [
        move.base.cognitive,
        move.head.cognitive,
        f"{cognitive:+d}",
        _percent(cognitive, move.base.cognitive),
        move.base.cyclomatic,
        move.head.cyclomatic,
        f"{cyclomatic:+d}",
        _percent(cyclomatic, move.base.cyclomatic),
    ]
    return f"| {mark}{move.path}{mark} | " + " | ".join(f"{mark}{value}{mark}" for value in values) + " |"


def _percent(delta: int, before: int) -> str:
    """The move as a share of the number at the merge base: `+0%` when the number did not move,
    whatever its base, and `new` when it grew from zero."""
    if delta == 0:
        return "+0%"
    if before <= 0:
        return "new"
    return f"{delta / before:+.0%}"
