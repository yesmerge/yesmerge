"""The body of the complexity summary comment of a PR, in its conversation."""

from datetime import UTC, datetime

import pytest

from yesmerge.domain.complexity import Ladder
from yesmerge.domain.complexity_comments import VISIBLE_ROWS, CommentFacts, summary_body
from yesmerge.models.complexity import CheckpointKind, ComplexityCheckpoint, FileChange, FileTotals
from yesmerge.models.tier_changes import Tier

BASE = "base0000aaaa"
HEAD = "head1111bbbb"
TEST_PATHS = ("tests/**",)


def change(base: tuple[int, int], head: tuple[int, int]) -> FileChange:
    """The totals of a changed file, each side as (cognitive, cyclomatic)."""
    return FileChange(
        base=FileTotals(cognitive=base[0], cyclomatic=base[1]), head=FileTotals(cognitive=head[0], cyclomatic=head[1])
    )


def checkpoint(kind: CheckpointKind, per_file: dict[str, FileChange]) -> ComplexityCheckpoint:
    """A row at the merge base `BASE`. The summary reads only its `per_file`, so its totals hold 0."""
    return ComplexityCheckpoint(
        id=1,
        work_item_id=1,
        kind=kind,
        label="",
        base_sha=BASE,
        head_sha=HEAD,
        recorded_at=datetime(2026, 9, 25, tzinfo=UTC),
        cognitive_src=0,
        cognitive_tests=0,
        cyclomatic_src=0,
        source_lines=None,
        source_functions=None,
        source_classes=None,
        source_parameters=None,
        per_file=per_file,
    )


def facts(
    per_file: dict[str, FileChange],
    tiers: tuple[Tier, ...] = ("auto",),
    pr_head: str = HEAD,
) -> CommentFacts:
    """The facts of a PR whose one feature row has the changes `per_file`."""
    ladder = Ladder(
        gate_rows=(checkpoint("feature", per_file),),
        test_paths=TEST_PATHS,
    )
    return CommentFacts(
        ladder=ladder,
        tiers=tiers,
        pr_head=pr_head,
        auto_budget=30,
        warnings=("⚠ a warning",),
        test_paths=TEST_PATHS,
    )


HEADER = [
    "| file | cognitive at base | now | Δ | Δ % | cyclomatic at base | now | Δ | Δ % |",
    "|---|---|---|---|---|---|---|---|---|",
]


def test_the_summary_holds_the_tier_the_commits_the_budget_the_table_and_the_warnings() -> None:
    per_file = {
        "app/kept.py": change((4, 3), (4, 3)),
        "app/small.py": change((0, 0), (1, 1)),
        "app/edited.py": change((2, 2), (7, 4)),
        "tests/test_app.py": change((1, 1), (3, 2)),
    }
    assert summary_body(facts(per_file, tiers=("auto", "auto", "human"))).splitlines() == [
        "### 🧮 Complexity & size — whole PR",
        "",
        "**Tier:** `tier:human` — path `tier:auto` → `tier:human`",
        "",
        f"Measured from merge-base `{BASE[:8]}` to head `{HEAD[:8]}`, the whole branch.",
        "",
        "**head − baseline +6 cognitive src** · tier-auto budget 30 · review fixes +0 (0%)",
        "",
        *HEADER,
        "| **PR total (source)** | **2** | **8** | **+6** | **+300%** | **2** | **5** | **+3** | **+150%** |",
        "| app/edited.py | 2 | 7 | +5 | +250% | 2 | 4 | +2 | +100% |",
        "| app/small.py | 0 | 1 | +1 | new | 0 | 1 | +1 | new |",
        "| tests subtotal | 1 | 3 | +2 | +200% | 1 | 2 | +1 | +100% |",
        "",
        "<details><summary>1 more file(s)</summary>",
        "",
        *HEADER,
        "| tests/test_app.py | 1 | 3 | +2 | +200% | 1 | 2 | +1 | +100% |",
        "",
        "</details>",
        "",
        "- ⚠ a warning",
    ]


@pytest.mark.parametrize(
    ("tiers", "line"),
    [
        ((), "**Tier:** none recorded"),
        (("human",), "**Tier:** `tier:human`"),
        (("auto", "auto"), "**Tier:** `tier:auto`"),
        (("auto", "human", "auto"), "**Tier:** `tier:auto` — path `tier:auto` → `tier:human` → `tier:auto`"),
    ],
    ids=["no-tier", "intake", "repeated", "moved-twice"],
)
def test_the_tier_line_names_the_path_only_when_the_tier_moved(tiers: tuple[Tier, ...], line: str) -> None:
    assert line in summary_body(facts({}, tiers=tiers)).splitlines()


def test_the_summary_warns_when_the_pr_moved_past_the_checkpoint() -> None:
    lines = summary_body(facts({}, pr_head="later2222cccc")).splitlines()
    assert lines[4:7] == [
        f"Measured from merge-base `{BASE[:8]}` to head `{HEAD[:8]}`, the whole branch.",
        "",
        f"⚠ **The PR's head is now `later222`.** These numbers describe the last checkpoint, `{HEAD[:8]}`; "
        "record a checkpoint at the new head to refresh them.",
    ]


def test_the_rows_past_the_open_ones_fold() -> None:
    per_file = {f"app/m{number:02}.py": change((1, 1), (2, 2)) for number in range(VISIBLE_ROWS + 2)}
    lines = summary_body(facts(per_file)).splitlines()
    table = lines[lines.index(HEADER[0]) :]
    assert table[2].startswith(f"| **PR total (source)** | **{VISIBLE_ROWS + 2}** |")
    assert table[3 : 3 + VISIBLE_ROWS] == [
        f"| app/m{number:02}.py | 1 | 2 | +1 | +100% | 1 | 2 | +1 | +100% |" for number in range(VISIBLE_ROWS)
    ]
    assert table[4 + VISIBLE_ROWS] == "<details><summary>2 more file(s)</summary>"
