"""`yesmerge sql --readonly <query>`: one SQL statement over the database, which SQLite refuses to
change. The command prints the stored values, so a time prints in UTC."""

from yesmerge.models import SqlValue
from yesmerge.store.read_only import read_only_query


def read_only(sql: str) -> int:
    """Print the column names, then one line per row, the values separated by tabs."""
    result = read_only_query(sql)
    if result.columns:
        print("\t".join(result.columns))
    for row in result.rows:
        print("\t".join(_cell_text(value) for value in row))
    return 0


def _cell_text(value: SqlValue) -> str:
    r"""The value on one line: a backslash, a tab and a newline print as `\\`, `\t` and `\n`."""
    if value is None:
        return "NULL"
    return str(value).replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n")
