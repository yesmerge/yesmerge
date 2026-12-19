"""The markdown of `yesmerge inbox --tree`: the waiting tasks under their projects and plans, each with
a number by which the human picks it, also on a phone. And the text of `yesmerge inbox show`."""

import sys
from collections.abc import Iterable
from io import TextIOWrapper
from itertools import count
from textwrap import shorten
from typing import BinaryIO, cast

from yesmerge.cli.inbox import InboxJson, InboxProblem, WaitingTask

#: How much of a title a line shows, so that the line takes about two lines on a phone.
_TITLE_WIDTH = 60
_NO_PLAN = "No plan"


def inbox_tree(shown: InboxJson) -> str:
    """The tree of the tasks, then the problems. A project and a plan stand where their first task
    stands in `shown`."""
    numbers = count(1)
    blocks = [
        "\n".join((f"**{repo}**", "", *_plan_lines(tasks, numbers))) for repo, tasks in _by_project(shown.tasks).items()
    ]
    if not blocks:
        blocks = ["No task waits for you."]
    return "\n\n".join((*blocks, *_problem_blocks("The list can lack tasks:", shown.problems)))


def task_text(shown: InboxJson) -> str:
    """The line of the one task of `shown`, its Remote Control link and its whole ask, then the problems."""
    (task,) = shown.tasks
    link = f"Remote Control link: {task.phone_link or 'none'}"
    problems = _problem_blocks("The text above can lack a part:", shown.problems)
    return "\n\n".join((_task_words(task), link, task.whole_ask, *problems))


def _problem_blocks(lead: str, problems: Iterable[InboxProblem]) -> tuple[str, ...]:
    """One block that lists the problems below `lead`, or no block without a problem."""
    lines = [f"- {problem.repo}: {problem.problem}" for problem in problems]
    return ("\n".join((lead, "", *lines)),) if lines else ()


def print_markdown(text: str) -> None:
    """Print `text` in UTF-8, because a pipe on Windows takes a code page that lacks the phone symbol
    and letters of some titles."""
    if isinstance(sys.stdout, TextIOWrapper):
        cast("TextIOWrapper[BinaryIO]", sys.stdout).reconfigure(encoding="utf-8")
    print(text)


def _by_project(tasks: Iterable[WaitingTask]) -> dict[str, dict[str, list[WaitingTask]]]:
    """The tasks by project, then by plan, in the order of their first tasks."""
    projects: dict[str, dict[str, list[WaitingTask]]] = {}
    for task in tasks:
        projects.setdefault(task.row.repo, {}).setdefault(task.row.plan, []).append(task)
    return projects


def _plan_lines(plans: dict[str, list[WaitingTask]], numbers: Iterable[int]) -> Iterable[str]:
    for plan, tasks in plans.items():
        yield f"- {_plan_heading(plan, tasks[0].row.plan_url)}"
        # The tasks come first, because `zip` takes a number before it finds that no task is left.
        for task, number in zip(tasks, numbers, strict=False):
            yield f"  - `{number}` {_task_words(task)}{_phone_words(task)}"


def _plan_heading(plan: str, url: str) -> str:
    if not plan:
        return f"**{_NO_PLAN}**"
    number, _, title = plan.partition(" ")
    return f"**{_link(number, url)} {_short(title)}**"


def _task_words(task: WaitingTask) -> str:
    """The task's number or branch, its title, its status and how many tasks wait for it."""
    row = task.row
    name = task.task.removeprefix(row.repo).removeprefix(":")
    held = ", on hold" if any(ask.item.held for ask in row.asks) else ""
    words = [f"{_link(name, row.status_url)} {_short(row.title)}", f"{row.status.label}{held}"]
    if row.unblocks:
        waiting = len(row.unblocks)
        words.append(f"**{waiting} {'waits' if waiting == 1 else 'wait'}**")
    return " · ".join(words)


def _phone_words(task: WaitingTask) -> str:
    return "" if task.phone_link is None else f" · {_link('📱 open', task.phone_link)}"


def _link(words: str, url: str) -> str:
    return f"[{words}]({url})" if url else words


def _short(title: str) -> str:
    return shorten(title, _TITLE_WIDTH, placeholder="…")
