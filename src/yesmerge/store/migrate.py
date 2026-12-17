"""The numbered migrations under `migrations/`, applied in order whenever a command opens the
database. `PRAGMA user_version` holds the number of the last migration applied."""

import re
import sqlite3
from collections.abc import Mapping
from functools import cache
from importlib.resources import files

from yesmerge.models import YesMergeError
from yesmerge.store.transaction import write_transaction

_MIGRATION_NAME = re.compile(r"^(?P<number>\d{4})_[a-z0-9_]+\.sql$")


def migrate(connection: sqlite3.Connection) -> None:
    """Apply every migration newer than the database, each in its own transaction."""
    migrations = _migrations()
    latest = max(migrations, default=0)
    current = schema_version(connection)
    if current > latest:
        raise YesMergeError(
            f"the database is newer than this YesMerge; update the tool (database {current}, tool {latest})"
        )
    for number in sorted(number for number in migrations if number > current):
        with write_transaction(connection):
            # Another process may have applied this migration while this one waited for the lock.
            if schema_version(connection) >= number:
                continue
            connection.executescript(migrations[number])
            connection.execute(f"PRAGMA user_version = {number}")


def schema_version(connection: sqlite3.Connection) -> int:
    (version,) = connection.execute("PRAGMA user_version").fetchone()
    return int(version)


def latest_version() -> int:
    """The number of the newest migration of this YesMerge."""
    return max(_migrations(), default=0)


@cache
def _migrations() -> Mapping[int, str]:
    """The script of each migration by its number, read once per process."""
    migrations: dict[int, str] = {}
    for entry in files("yesmerge.store").joinpath("migrations").iterdir():
        if entry.name.startswith("."):
            continue
        match = _MIGRATION_NAME.match(entry.name)
        if match is None:
            raise YesMergeError(f"{entry.name} in the migrations folder is not named NNNN_name.sql")
        number = int(match["number"])
        if number in migrations:
            raise YesMergeError(f"two migrations carry the number {number}")
        migrations[number] = entry.read_text(encoding="utf-8")
    return migrations
