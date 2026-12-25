"""What every store module shares: the stored text of a time, and the model of a fetched row."""

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from pydantic import BaseModel, TypeAdapter

from yesmerge.models.usage import UsageByModel

#: The values of a statement's `?` placeholders in order, or of its `:name` placeholders by name.
type Parameters = Sequence[object] | Mapping[str, object]
#: The columns that hold JSON text. A fetched row carries their decoded value.
JSON_COLUMNS = frozenset(
    {
        "usage",
        "per_file",
        "verification",
        "payload",
        "migration_files",
        "samples",
        "escape_classes",
        "later_repairs",
        "answered",
        "called",
        "smells",
    }
)
_USAGE = TypeAdapter(UsageByModel)


def usage_text(usage: UsageByModel | None) -> str | None:
    """The JSON text of the tokens of a headless run, or None for a run whose tokens the usage records
    of Claude Code hold or YesMerge could not read."""
    return None if usage is None else _USAGE.dump_json(usage).decode()


def utc_text(moment: datetime) -> str:
    """A time as the store keeps it: ISO-8601 in UTC with its offset. The fixed width makes the text
    sort as the time does."""
    if moment.tzinfo is None:
        raise ValueError(f"{moment} carries no time zone; the store keeps every time in UTC with its offset")
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


# Every store module binds a time as the `datetime` itself, and sqlite3 stores the text of
# `utc_text`. Every module that binds a time imports this module.
sqlite3.register_adapter(datetime, utc_text)


def fetch_all[Row: BaseModel](  # noqa: PLR0913
    connection: sqlite3.Connection, model: type[Row], sql: str, parameters: Parameters = ()
) -> list[Row]:
    """Every row `sql` returns, each as `model`, whose fields are named after the columns."""
    cursor = connection.execute(sql, parameters)
    names = [column[0] for column in cursor.description]
    rows: list[Sequence[object]] = cursor.fetchall()
    return [model.model_validate(_decoded(dict(zip(names, row, strict=True)))) for row in rows]


def fetch_one[Row: BaseModel](  # noqa: PLR0913
    connection: sqlite3.Connection, model: type[Row], sql: str, parameters: Parameters = ()
) -> Row | None:
    """The one row `sql` returns as `model`, or None when it returns none."""
    rows = fetch_all(connection, model, sql, parameters)
    if len(rows) > 1:
        raise AssertionError(f"expected at most one row, got {len(rows)}: {sql}")
    return rows[0] if rows else None


def insert_returning[Row: BaseModel](  # noqa: PLR0913
    connection: sqlite3.Connection, model: type[Row], sql: str, parameters: Parameters
) -> Row:
    """The row an `INSERT ... RETURNING *` statement wrote, as `model`."""
    row = fetch_one(connection, model, sql, parameters)
    if row is None:
        raise AssertionError(f"no row came back from: {sql}")
    return row


def _decoded(row: dict[str, object]) -> dict[str, object]:
    return {
        name: json.loads(value) if name in JSON_COLUMNS and isinstance(value, str) else value
        for name, value in row.items()
    }
