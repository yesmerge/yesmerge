"""The command `tasklist`: add a task, finish a task, and list the open tasks."""

import argparse
from contextlib import closing
from pathlib import Path

from tasklist.store import add_task, finish_task, open_store, open_tasks, summary

#: The database of the tasks, in the current folder.
DATABASE = Path("tasks.db")


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tasklist", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add_parser = commands.add_parser("add", help="add a task")
    add_parser.add_argument("title")
    add_parser.add_argument("--tag", help="one word that groups the task, such as home")
    done_parser = commands.add_parser("done", help="mark a task done")
    done_parser.add_argument("id", type=int)
    commands.add_parser("list", help="print the open tasks and their count")
    parsed = parser.parse_args(arguments)
    with closing(open_store(DATABASE)) as connection:
        if parsed.command == "add":
            print(f"added task {add_task(connection, parsed.title, parsed.tag)}")
        elif parsed.command == "done":
            finish_task(connection, parsed.id)
            print(f"finished task {parsed.id}")
        else:
            tasks = open_tasks(connection)
            for task in tasks:
                tag = f" [{task.tag}]" if task.tag else ""
                print(f"{task.id}. {task.title}{tag}")
            print(summary(tasks))
    return 0
