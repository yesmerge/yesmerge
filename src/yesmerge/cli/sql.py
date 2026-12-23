"""`yesmerge sql --readonly <query>`: one SQL statement over the database, which SQLite refuses to
change. The command prints the stored values, so a time prints in UTC. A blind agent run, such as
the judge of the designs, starts with the tables that it must not read in `HIDDEN_TABLES_VARIABLE`,
and the command refuses a read of them."""

import os
from collections.abc import Iterable

from yesmerge.models import SqlValue
from yesmerge.store.read_only import read_only_query

#: The environment variable that names the tables that `yesmerge sql` refuses to read, separated by
#: commas.
HIDDEN_TABLES_VARIABLE = "YESMERGE_HIDDEN_TABLES"
_TABLE_SEPARATOR = ","


def read_only(sql: str) -> int:
    """Print the column names, then one line per row, the values separated by tabs."""
    result = read_only_query(sql, hidden_tables())
    if result.columns:
        print("\t".join(result.columns))
    for row in result.rows:
        print("\t".join(_cell_text(value) for value in row))
    return 0


def hidden_tables() -> frozenset[str]:
    """The tables that the environment variable `HIDDEN_TABLES_VARIABLE` names, or none without it."""
    named = os.environ.get(HIDDEN_TABLES_VARIABLE, "").split(_TABLE_SEPARATOR)
    return frozenset(table.strip() for table in named if table.strip())


def hidden_tables_environment(tables: Iterable[str]) -> dict[str, str]:
    """The environment variable that hides `tables` from `yesmerge sql` in an agent run."""
    return {HIDDEN_TABLES_VARIABLE: _TABLE_SEPARATOR.join(tables)}


def _cell_text(value: SqlValue) -> str:
    r"""The value on one line: a backslash, a tab and a newline print as `\\`, `\t` and `\n`."""
    if value is None:
        return "NULL"
    return str(value).replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n")
