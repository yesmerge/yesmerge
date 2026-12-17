"""The task list: one SQLite file, whose schema the migrations of `MIGRATIONS` build."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

#: The migrations of the schema, in order. The database's `user_version` counts the applied migrations.
MIGRATIONS = (
    "CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT NOT NULL, tag TEXT, done INTEGER NOT NULL DEFAULT 0)",
)


@dataclass(frozen=True)
class Task:
    """An open task."""

    id: int
    title: str
    tag: str | None


def open_store(path: Path) -> sqlite3.Connection:
    """Open the database at `path`, and apply each migration that the database lacks."""
    connection = sqlite3.connect(path)
    applied: int = connection.execute("PRAGMA user_version").fetchone()[0]
    for number, migration in enumerate(MIGRATIONS[applied:], start=applied + 1):
        with connection:
            connection.execute(migration)
            connection.execute(f"PRAGMA user_version = {number}")
    return connection


def add_task(connection: sqlite3.Connection, title: str, tag: str | None) -> int:
    """Add an open task, and return its id."""
    with connection:
        task_id = connection.execute("INSERT INTO tasks (title, tag) VALUES (?, ?)", (title, tag)).lastrowid
    if task_id is None:
        raise RuntimeError(f"SQLite gave no id to the new task {title!r}")
    return task_id


def finish_task(connection: sqlite3.Connection, task_id: int) -> None:
    """Mark the task done. An unknown id raises `LookupError`."""
    with connection:
        changed = connection.execute("UPDATE tasks SET done = 1 WHERE id = ?", (task_id,)).rowcount
    if changed == 0:
        raise LookupError(f"no task has the id {task_id}")


def open_tasks(connection: sqlite3.Connection) -> list[Task]:
    """The open tasks, oldest first."""
    rows = connection.execute("SELECT id, title, tag FROM tasks WHERE done = 0 ORDER BY id").fetchall()
    return [Task(id=row[0], title=row[1], tag=row[2]) for row in rows]


def summary(tasks: list[Task]) -> str:
    """The last line of `tasklist list`, such as "2 tasks open"."""
    return f"{len(tasks)} tasks open"
