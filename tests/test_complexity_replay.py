"""The replay of stored checkpoint rows: the ladder from `per_file` gives the numbers that the
whole-tree totals gave before. The sample holds every feature, review_round and baseline row of four
work items of the live database of 2026-10-31, three of YesMerge and one of another project, with
several merge bases each. Their rows hold no per-file line count, so the replay compares the
cognitive numbers. `test_complexity_commands.py` compares the lines on a fresh measurement. A baseline
row, a kind that YesMerge no longer records, gives only the whole-tree total at its merge base."""

import json
from pathlib import Path

import pytest

from yesmerge.domain.complexity import Ladder, ladders_at_each_checkpoint
from yesmerge.models.complexity import ComplexityCheckpoint
from yesmerge.project import ProjectConfig

SAMPLE = Path(__file__).parent / "checkpoint_samples" / "stored_rows.jsonl"
WORK_ITEMS = (273, 472, 495, 1242)


def stored_lines(work_item_id: int) -> list[dict[str, object]]:
    lines = [json.loads(line) for line in SAMPLE.read_text().splitlines()]
    return [line for line in lines if line["work_item_id"] == work_item_id]


def stored_rows(work_item_id: int) -> list[ComplexityCheckpoint]:
    lines = stored_lines(work_item_id)
    return [ComplexityCheckpoint.model_validate(line) for line in lines if line["kind"] != "baseline"]


def baseline_totals(work_item_id: int) -> dict[str, int]:
    """The source cognitive total of the whole tree at each merge base, from its baseline row."""
    lines = stored_lines(work_item_id)
    return {str(line["base_sha"]): int(str(line["cognitive_src"])) for line in lines if line["kind"] == "baseline"}


def totals_numbers(ladder: Ladder, baseline: int) -> tuple[int, int | None, int | None]:
    """Head − baseline, the feature delta and the review total from the whole-tree totals."""
    gate_rows = ladder.gate_rows
    features = [index for index, row in enumerate(gate_rows) if row.kind == "feature"]
    rounds = [row for row in gate_rows[features[-1] + 1 :] if row.kind == "review_round"] if features else []
    feature = gate_rows[features[-1]].cognitive_src if features else None
    review = None if feature is None else rounds[-1].cognitive_src - feature if rounds else 0
    return gate_rows[-1].cognitive_src - baseline, None if feature is None else feature - baseline, review


@pytest.mark.parametrize("work_item_id", WORK_ITEMS)
def test_the_ladder_from_per_file_gives_the_numbers_of_the_whole_tree_totals(work_item_id: int) -> None:
    ladders = ladders_at_each_checkpoint(stored_rows(work_item_id), ProjectConfig().test_paths)
    baselines = baseline_totals(work_item_id)
    assert len({ladder.head.base_sha for ladder in ladders}) > 1
    for ladder in ladders:
        baseline = baselines[ladder.head.base_sha]
        assert [ladder.delta(row) for row in ladder.gate_rows] == [
            row.cognitive_src - baseline for row in ladder.gate_rows
        ]
        assert (ladder.budget_operand, ladder.feature_delta, ladder.review_total) == totals_numbers(ladder, baseline)
