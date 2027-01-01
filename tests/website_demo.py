"""The dashboard of the demo on `website/index.html`: the real server and its real pages over the invented
project `acme/shop`, which gets gift cards. The pictures in `website/demo/` are screenshots of it.

Take the pictures again after a change of the dashboard's look:

    uv run --with playwright==1.58.0 python tests/website_demo.py

The command needs Chromium, by `uvx playwright==1.58.0 install chromium`, and the program `cwebp`. It
reads and writes no database of the machine, and asks GitHub nothing."""

import importlib
import os
import socket
import subprocess
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import board_samples as samples
import uvicorn
from sample_rows import insert

from yesmerge.cli.dashboard import HOST
from yesmerge.dashboard import board as dashboard_board
from yesmerge.dashboard import server
from yesmerge.dashboard.limits import DAILY_CAP, MEMORY, PACE, LimitBar, LimitBars
from yesmerge.domain.backlog import ItemText, item_body
from yesmerge.domain.kinds import backlog_branch
from yesmerge.models import Project, ProjectSettings
from yesmerge.models.board import BranchFacts, IssuePlanFacts, LastTurn, MergedTaskFacts
from yesmerge.models.deliveries import DeliveryStep
from yesmerge.models.github import BacklogIssue, ListedIssue, SubIssueCount
from yesmerge.models.tier_changes import Tier
from yesmerge.project.settings import change_settings_of
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.projects import add_project
from yesmerge.store.rows import utc_text

REPO = "acme/shop"
PICTURES = Path(__file__).parents[1] / "website" / "demo"
NOW = datetime.now(UTC)
MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)
GOAL = 120
GOAL_TITLE = "Gift cards: buy one, and pay with it"
WEEK_START = NOW - timedelta(days=4, hours=9)
#: How far each busy hour raises the week's percentage, and the busy hours at the end of each 24 hours
#: before now, so that the chart always ends in a busy hour.
PERCENT_PER_BUSY_HOUR = 0.8
BUSY_HOURS = 15


class Task(NamedTuple):
    """A sub-issue of the goal: its number, its title, the sub-issues that it waits for and its tier."""

    number: int
    title: str
    after: tuple[int, ...]
    tier: Tier


STORE = Task(121, "Store gift cards and their balance", (), "human")
SELL = Task(122, "Sell a gift card in the shop", (121,), "human")
PAY = Task(123, "Pay with a gift card at the checkout", (121,), "human")
EMAIL = Task(124, "Email the gift card to its receiver", (121,), "auto")
BALANCE = Task(125, "Show the balance in the customer's account", (123,), "human")
REFUND = Task(126, "Refund an order to its gift card", (122, 123), "auto")
TASKS = (STORE, SELL, PAY, EMAIL, BALANCE, REFUND)
#: The backlog issues outside the goal, which wait for the next passes of the runner.
TIME_ZONE = Task(118, "Receipts show the wrong time zone", (), "auto")
UPGRADE = Task(119, "Upgrade the payment library", (), "auto")


def _listed(task: Task, *, done: bool) -> ListedIssue:
    opened = NOW - 2 * DAY
    issue = samples.sub_issue(
        task.number, *task.after, closing="closed as completed" if done else None, opened=opened, closed=NOW - 20 * HOUR
    )
    return issue.model_copy(update={"title": task.title, "repo": REPO, "parent": GOAL})


def _backlog_issue(task: Task, parent: int | None) -> BacklogIssue:
    return BacklogIssue(
        number=task.number,
        title=task.title,
        body=item_body(ItemText(why="why", where="where", source="source", after=task.after)),
        labels=("backlog",),
        created_at=NOW - 2 * DAY,
        parent=parent,
        sub_issues=samples.NO_SUB_ISSUES,
        author="acme",
        author_role="OWNER",
    )


def _facts(task: Task, acted: timedelta, **more: object) -> BranchFacts:
    """The facts of a task whose session last acted `acted` ago."""
    item = samples.work_item().model_copy(update={"branch": backlog_branch(task.number)})
    fields: dict[str, object] = {
        "branch": backlog_branch(task.number),
        "pushed": True,
        "work_item": item,
        "tier": samples.tier_state(task.tier),
        "session": f"session-{task.number}",
        "acted_at": NOW - acted,
        "held_since": NOW - 3 * HOUR,
    }
    return BranchFacts.model_validate(fields | more)


def _merged(task: Task, pr: int) -> BranchFacts:
    """A task whose PR merged and deployed, and whose production check is left."""
    row = samples.delivery(DeliveryStep.VERIFIED, pr_number=pr, branch=backlog_branch(task.number))
    row = row.model_copy(update={"merged_at": NOW - 25 * MINUTE, "deployed_at": NOW - 20 * MINUTE})
    delivery = MergedTaskFacts(
        row=row, owner_lives=False, pr_title=task.title, commands=(), lines_above=(), production_check=None
    )
    pulls = (samples.pull(pr, merged=True).model_copy(update={"title": task.title}),)
    return _facts(task, 18 * MINUTE, pull_requests=pulls, delivery=delivery)


def shop_board(project: Project) -> dashboard_board.ProjectBoard:
    """The board of the shop: one task of the goal is done, one is merged, one waits for the yes, one runs
    and two are blocked."""
    asked = LastTurn(
        turn_end_line="GATE: approval #131",
        at=NOW - 12 * MINUTE,
        text="The approval request.\n\nGATE: approval #131",
        last_response=True,
    )
    branches = {
        STORE: _facts(STORE, 20 * HOUR, pull_requests=(samples.pull(128, merged=True),)),
        SELL: _merged(SELL, 130),
        PAY: _facts(
            PAY,
            12 * MINUTE,
            pull_requests=(samples.pull(131).model_copy(update={"title": PAY.title}),),
            gate=samples.gate(131, approval="want-of-yes"),
            clean_review=True,
            holder=samples.IDLE,
            last_turn=asked,
        ),
        EMAIL: _facts(
            EMAIL, MINUTE, pull_requests=(samples.pull(132),), holder=samples.RUNS, worker_activity="working"
        ),
    }
    pulls = tuple(
        samples.open_pull(
            number, backlog_branch(task.number), created=NOW - 2 * HOUR, updated=NOW - 12 * MINUTE
        ).model_copy(update={"title": task.title})
        for number, task in ((131, PAY), (132, EMAIL))
    )
    goal = IssuePlanFacts(
        parent=GOAL,
        name=f"#{GOAL} {GOAL_TITLE}",
        sub_issues=tuple(_listed(task, done=task is STORE) for task in TASKS),
    )
    facts = samples.board_facts(
        {backlog_branch(task.number): found for task, found in branches.items()}, pulls, issue_plans=(goal,)
    ).model_copy(update={"now": NOW})
    parent = _backlog_issue(Task(GOAL, GOAL_TITLE, (), "human"), None).model_copy(
        update={"sub_issues": SubIssueCount(total=len(TASKS), closed=1)}
    )
    issues = [
        parent,
        *(_backlog_issue(task, GOAL) for task in TASKS if task is not STORE),
        *(_backlog_issue(task, None) for task in (TIME_ZONE, UPGRADE)),
    ]
    built = dashboard_board._board(project, facts, issues, {})  # pyright: ignore[reportPrivateUsage]
    return built.model_copy(
        update={"backlog_line": (TIME_ZONE.number, UPGRADE.number), "blocking_named_items": frozenset({122, 123})}
    )


def shop_limits() -> LimitBars:
    bar = LimitBar(label=MEMORY, figures="21.4/29.0 GB", share=0.74, hint="")
    week = LimitBar(label=PACE, figures="52.0/92.3%", share=0.56, hint="")
    cap = LimitBar(
        label=DAILY_CAP,
        scope=REPO,
        figures="5/30",
        share=0.17,
        hint="",
        settings=ProjectSettings(runner_enabled=True, backlog_auto_start=True),
    )
    return LimitBars(computed_at=NOW, machine_bars=(bar, week), daily_cap_bars=(cap,))


def write_usage(connection: Connection) -> None:
    """A sample per hour of the week so far, which rises in the busy hours of each day, the price of each
    busy hour, and the merges of the week."""
    percent, hour = 0.0, WEEK_START
    reset = utc_text(WEEK_START + timedelta(days=7))
    while hour <= NOW:
        sample = {"vendor": "claude", "at": utc_text(hour), "failed": 0, "seven_day_percent": round(percent)}
        sample |= {"seven_day_resets_at": reset, "window_started_at": utc_text(WEEK_START)}
        insert(
            connection,
            "usage_samples",
            sample | {"five_hour_percent": 20.0, "five_hour_resets_at": utc_text(NOW + HOUR)},
        )
        if (NOW - hour) % DAY < BUSY_HOURS * HOUR:
            percent += PERCENT_PER_BUSY_HOUR
            row = {"message_id": f"m{hour}", "session_id": "s", "file_created_at": utc_text(WEEK_START), "cwd": "/shop"}
            row |= {"at": utc_text(hour + 30 * MINUTE), "model": "claude-opus-5-5", "input": 1_000_000, "output": 0}
            insert(connection, "usage_attributions", row | {"cache_write": 0, "cache_read": 0})
        hour += HOUR
    for number, hours in enumerate((6, 9, 26, 31, 33, 50, 54, 57, 74, 79, 82, 98, 102), start=101):
        merged = utc_text(WEEK_START + hours * HOUR)
        item = {"id": number, "project_id": 1, "branch": f"backlog/{number - 20}", "pr_number": number}
        insert(connection, "work_items", item | {"started_at": merged, "closed_at": merged, "outcome": "completed"})
        delivery = {"work_item_id": number, "evaluated_head": "h", "stage": 4, "merge_sha": "m", "merged_at": merged}
        insert(connection, "deliveries", delivery | {"closed_at": merged})


def prepare(folder: Path) -> dict[str, object]:
    """Write the rows of the shop into the database that `YESMERGE_DB` names, and return what the server
    gets in place of its own reads of GitHub and of the machine, by the name in the module `server`."""
    with open_database() as connection:
        project, _ = add_project(connection, REPO, folder)
        change_settings_of(connection, project, {"runner_enabled": True, "backlog_auto_start": True})
        write_usage(connection)
    return {
        "every_project_board": lambda saved_only=False: (shop_board(project),),
        "limit_bars": _limits_of_the_shop,
        # The banner of a test copy names a folder of this machine.
        "_test_copy": lambda: None,
    }


def _limits_of_the_shop(machine: object, now: object) -> LimitBars:  # noqa: ARG001 -- the parameters of `limit_bars`
    return shop_limits()


def serve(folder: Path) -> str:
    """Serve the demo's dashboard over a new database in `folder`, and return its address."""
    os.environ["YESMERGE_DB"] = str(folder / "demo.db")
    for name, fake in prepare(folder).items():
        setattr(server, name, fake)
    listener = socket.socket()
    listener.bind((HOST, 0))
    running = uvicorn.Server(uvicorn.Config(server.create_app(warm=True), log_level="warning"))
    threading.Thread(target=running.run, kwargs={"sockets": [listener]}, daemon=True).start()
    return f"http://{HOST}:{listener.getsockname()[1]}"


class Picture(NamedTuple):
    """A screenshot of a page: its name, its address, the page's width, the elements at its top and at its
    bottom, and the extra styles of the page."""

    name: str
    path: str
    width: int
    top: str
    bottom: str
    styles: str = ""


TABLE = ".task-table-scroll"
CHART = ".usage-chart > svg"
#: A phone cannot show the nine columns of the table in a readable size, so its pictures keep three.
NARROW = """
  .task-table { min-width: 0 !important; }
  .task-table col:not(.col-id, .col-title, .col-status), .tasks tr > :is(:nth-child(1), :nth-child(n + 5)) { display: none; }
  col.col-id { width: 52px !important; }
  col.col-status { width: 172px !important; }
"""
#: The chart scales with the page, so a phone needs larger words.
LARGE_WORDS = ".usage-chart > svg text { font-size: 20px !important; }"
#: What stands above the first element and below the last element of each picture.
HIDE_THE_REST = """
  #board-header > :not(nav, #header-chips),
  details[data-group=up-next] ~ *, details:has(> .plan-heading) ~ *, .usage-chart > :not(svg) { display: none !important; }
"""
#: The numbers that the page explains below the picture of the plan, by the issue of the row.
MARKERS = {str(task.number): marker for marker, task in enumerate((STORE, SELL, PAY, EMAIL, BALANCE), start=1)}
MARKER_STYLES = """
  .demo-marker { display: inline-block; width: 19px; height: 19px; margin-left: 7px; border-radius: 50%; text-align: center;
    background: #cf222e; color: #fff; font-size: 12px; font-weight: 700; line-height: 19px; vertical-align: middle; }
"""
ADD_MARKERS = """(markers) => {
  for (const [issue, number] of Object.entries(markers)) {
    const marker = Object.assign(document.createElement("span"), { className: "demo-marker", textContent: number });
    document.querySelector(`.task-row[data-branch="backlog/${issue}"] .status`).after(marker);
  }
}"""
#: The space around the element that a picture shows.
PADDING = 10
PICTURES_OF_THE_DEMO = (
    Picture("board", "/board?group_by=next", 1120, "nav", "details[data-group=up-next]"),
    Picture("board-phone", "/board?group_by=next", 430, TABLE, "details[data-group=up-next]", NARROW),
    Picture("plan", "/board?group_by=plan", 1120, TABLE, "details.task-group"),
    Picture("plan-phone", "/board?group_by=plan", 430, TABLE, "details.task-group", NARROW),
    Picture("usage", "/usage", 1120, CHART, CHART),
    Picture("usage-phone", "/usage", 1120, CHART, CHART, LARGE_WORDS),
)


def _write(page: Any, picture: Picture, taken: Path) -> None:
    """Write the picture from the top of its first element to the bottom of its last one, as the file `taken`
    and as a `.webp` file of the same name in `PICTURES`."""
    top = page.locator(picture.top).first.bounding_box()
    bottom = page.locator(picture.bottom).first.bounding_box()
    clip = {
        "x": top["x"] - PADDING,
        "y": top["y"] - PADDING,
        "width": top["width"] + 2 * PADDING,
        "height": bottom["y"] + bottom["height"] - top["y"] + 2 * PADDING,
    }
    page.screenshot(path=taken, clip=clip, full_page=True)
    written = PICTURES / f"{taken.stem}.webp"
    subprocess.run(["cwebp", "-quiet", "-q", "86", str(taken), "-o", str(written)], check=True)


def take_pictures(address: str, folder: Path) -> None:
    """Write each picture in the light and in the dark look, as `<name>-<look>.webp`."""
    playwright: Any = importlib.import_module("playwright.sync_api")
    PICTURES.mkdir(exist_ok=True)
    with playwright.sync_playwright() as started:
        browser = started.chromium.launch()
        for look in ("light", "dark"):
            for picture in PICTURES_OF_THE_DEMO:
                size = {"width": picture.width, "height": 800}
                page = browser.new_page(viewport=size, color_scheme=look, device_scale_factor=2)
                # The server builds the limit bars after the first page that asks for them.
                page.goto(address + "/terms")
                page.goto(address + picture.path, wait_until="networkidle")
                page.add_style_tag(content=HIDE_THE_REST + MARKER_STYLES + picture.styles)
                if "group_by=plan" in picture.path:
                    page.locator(".merged-toggle").first.click()
                    page.evaluate(ADD_MARKERS, MARKERS)
                _write(page, picture, folder / f"{picture.name}-{look}.png")
                page.close()
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as made:
        take_pictures(serve(Path(made)), Path(made))
