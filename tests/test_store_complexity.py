import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.models.complexity import CheckpointKind, FileChange, FileTotals, NewCheckpoint
from yesmerge.store.complexity import add_checkpoint, checkpoints_of, put_fix

AT = datetime(2026, 9, 25, 12, tzinfo=UTC)


def new_row(kind: CheckpointKind, cognitive: int, label: str = "", at: datetime = AT) -> NewCheckpoint:  # noqa: PLR0913
    return NewCheckpoint(
        work_item_id=1,
        kind=kind,
        label=label,
        base_sha="base",
        head_sha="head",
        recorded_at=at,
        cognitive_src=cognitive,
        cognitive_tests=1,
        cyclomatic_src=2,
        source_lines=7,
        source_functions=8,
        source_classes=9,
        source_parameters=10,
        per_file={"app/a.py": FileChange(base=FileTotals(cognitive=1), head=FileTotals(cognitive=3, cyclomatic=2))},
        other_line_growth=11,
    )


def test_a_checkpoint_reads_back_as_it_was_written(connection: sqlite3.Connection) -> None:
    written = add_checkpoint(connection, new_row("feature", 20))
    assert checkpoints_of(connection, 1) == [written]
    assert written.model_dump(exclude={"id"}) == new_row("feature", 20).model_dump()


def test_a_second_checkpoint_of_the_same_head_kind_and_label_is_refused(connection: sqlite3.Connection) -> None:
    add_checkpoint(connection, new_row("feature", 20))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        add_checkpoint(connection, new_row("feature", 21))
    assert [row.cognitive_src for row in checkpoints_of(connection, 1)] == [20]


def test_a_fix_measured_again_replaces_its_row(connection: sqlite3.Connection) -> None:
    url = "https://github.com/acme/widget/pull/7#discussion_r1"
    first = put_fix(connection, new_row("review_fix", 20, label=url))
    again = put_fix(connection, new_row("review_fix", 18, label=url, at=AT + timedelta(minutes=5)))
    assert again.id == first.id
    assert [(row.cognitive_src, row.recorded_at) for row in checkpoints_of(connection, 1)] == [
        (18, AT + timedelta(minutes=5))
    ]


def test_only_a_fix_row_is_replaced(connection: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="only a review_fix row is replaced"):
        put_fix(connection, new_row("feature", 20))
