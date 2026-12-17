import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from tasklist.cli import main
from tasklist.store import Task, add_task, finish_task, open_store, open_tasks, summary


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(open_store(tmp_path / "tasks.db")) as opened:
        yield opened


def test_a_finished_task_leaves_the_open_tasks(connection: sqlite3.Connection) -> None:
    first = add_task(connection, "Buy milk", "home")
    second = add_task(connection, "Write the report", None)
    finish_task(connection, first)
    assert open_tasks(connection) == [Task(id=second, title="Write the report", tag=None)]


def test_an_unknown_task_cannot_be_finished(connection: sqlite3.Connection) -> None:
    with pytest.raises(LookupError, match="no task has the id 7"):
        finish_task(connection, 7)


def test_a_second_open_keeps_the_tasks(tmp_path: Path) -> None:
    with closing(open_store(tmp_path / "tasks.db")) as first:
        add_task(first, "Buy milk", None)
    with closing(open_store(tmp_path / "tasks.db")) as second:
        assert [task.title for task in open_tasks(second)] == ["Buy milk"]


@pytest.mark.parametrize(("count", "line"), [(0, "0 tasks open"), (2, "2 tasks open")])
def test_the_summary_counts_the_open_tasks(count: int, line: str) -> None:
    assert summary([Task(id=number, title="A task", tag=None) for number in range(count)]) == line


def test_the_command_adds_finishes_and_lists_the_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["add", "Buy milk", "--tag", "home"]) == 0
    assert main(["add", "Write the report"]) == 0
    assert main(["add", "Call the bank"]) == 0
    assert main(["done", "2"]) == 0
    assert main(["list"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "added task 1",
        "added task 2",
        "added task 3",
        "finished task 2",
        "1. Buy milk [home]",
        "3. Call the bank",
        "2 tasks open",
    ]
