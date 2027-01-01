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
from yesmerge.dashboard.limits import LimitBars
from yesmerge.domain.backlog import ItemText, item_body
from yesmerge.domain.kinds import backlog_branch
from yesmerge.models import Project
from yesmerge.models.board import BranchFacts, IssuePlanFacts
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


CODES = Task(121, "Create gift card codes that nobody can guess", (), "auto")
STORE = Task(122, "Store gift cards and their balance", (121,), "human")
SELL = Task(123, "Sell a gift card in the shop", (122,), "human")
PAY = Task(124, "Pay with a gift card at the checkout", (122,), "human")
EMAIL = Task(125, "Email the gift card to its receiver", (122,), "auto")
BALANCE = Task(126, "Show the balance in the customer's account", (122,), "human")
REFUND = Task(127, "Refund an order to its gift card", (124,), "auto")
TASKS = (CODES, STORE, SELL, PAY, EMAIL, BALANCE, REFUND)
#: The merged tasks of the goal, each with its PR and the time since its merge.
DONE = {CODES: (128, 6 * HOUR), STORE: (129, 3 * HOUR)}
#: The tasks on which an agent works now, each with its PR.
RUNNING = {EMAIL: 132, BALANCE: 133}
#: The backlog issue outside the goal, which waits for the next pass of the runner.
TIME_ZONE = Task(119, "Receipts show the wrong time zone", (), "auto")
#: The time since the plan was filed.
FILED = 8 * HOUR


def _listed(task: Task) -> ListedIssue:
    _, merged = DONE.get(task, (0, timedelta()))
    closing = "closed as completed" if task in DONE else None
    issue = samples.sub_issue(task.number, *task.after, closing=closing, opened=NOW - FILED, closed=NOW - merged)
    return issue.model_copy(update={"title": task.title, "repo": REPO, "parent": GOAL})


def _backlog_issue(task: Task, parent: int | None) -> BacklogIssue:
    return BacklogIssue(
        number=task.number,
        title=task.title,
        body=item_body(ItemText(why="why", where="where", source="source", after=task.after)),
        labels=("backlog",),
        created_at=NOW - FILED,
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
    delivery = samples.merged_task(DeliveryStep.VERIFIED, row=row, pr_title=task.title)
    pulls = (samples.pull(pr, merged=True).model_copy(update={"title": task.title}),)
    return _facts(task, 18 * MINUTE, pull_requests=pulls, delivery=delivery)


def shop_board(project: Project) -> dashboard_board.ProjectBoard:
    """The board of the shop: two tasks of the goal are done, one is merged, one waits for the yes, two run
    and one is blocked."""
    branches = {
        task: _facts(task, merged, pull_requests=(samples.pull(pr, merged=True),))
        for task, (pr, merged) in DONE.items()
    }
    branches |= {
        task: _facts(task, MINUTE, pull_requests=(samples.pull(pr),), holder=samples.RUNS, worker_activity="working")
        for task, pr in RUNNING.items()
    }
    branches |= {
        SELL: _merged(SELL, 130),
        PAY: _facts(
            PAY,
            12 * MINUTE,
            pull_requests=(samples.pull(131).model_copy(update={"title": PAY.title}),),
            gate=samples.gate(131, approval="want-of-yes"),
            clean_review=True,
            holder=samples.IDLE,
            last_turn=samples.turn("GATE: approval #131", at=NOW - 12 * MINUTE),
        ),
    }
    pulls = tuple(
        samples.open_pull(
            number, backlog_branch(task.number), created=NOW - 2 * HOUR, updated=NOW - 12 * MINUTE
        ).model_copy(update={"title": task.title})
        for task, number in ((PAY, 131), *RUNNING.items())
    )
    goal = IssuePlanFacts(
        parent=GOAL,
        name=f"#{GOAL} {GOAL_TITLE}",
        sub_issues=tuple(_listed(task) for task in TASKS),
    )
    facts = samples.board_facts(
        {backlog_branch(task.number): found for task, found in branches.items()}, pulls, issue_plans=(goal,)
    ).model_copy(update={"now": NOW})
    parent = _backlog_issue(Task(GOAL, GOAL_TITLE, (), "human"), None).model_copy(
        update={"sub_issues": SubIssueCount(total=len(TASKS), closed=len(DONE))}
    )
    issues = [
        parent,
        *(_backlog_issue(task, GOAL) for task in TASKS if task not in DONE),
        _backlog_issue(TIME_ZONE, None),
    ]
    built = dashboard_board._board(project, facts, issues, {})  # pyright: ignore[reportPrivateUsage]
    return built.model_copy(
        update={"backlog_line": (TIME_ZONE.number,), "blocking_named_items": frozenset({SELL.number, PAY.number})}
    )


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
        "limit_bars": _no_limits,
        # The banner of a test copy names a folder of this machine.
        "_test_copy": lambda: None,
    }


def _no_limits(machine: object, now: object) -> LimitBars:  # noqa: ARG001 -- the parameters of `limit_bars`
    return LimitBars(computed_at=NOW, machine_bars=(), daily_cap_bars=())


def serve(folder: Path) -> str:
    """Serve the demo's dashboard over a new database in `folder`, and return its address."""
    os.environ["YESMERGE_DB"] = str(folder / "demo.db")
    for name, fake in prepare(folder).items():
        setattr(server, name, fake)
    listener = socket.socket()
    listener.bind((HOST, 0))
    # From here on a request waits in the queue until the server runs.
    listener.listen()
    running = uvicorn.Server(uvicorn.Config(server.create_app(warm=True), log_level="warning"))
    threading.Thread(target=running.run, kwargs={"sockets": [listener]}, daemon=True).start()
    return f"http://{HOST}:{listener.getsockname()[1]}"


class Callout(NamedTuple):
    """A bubble in a picture, with a dashed arrow to the first element of `target`. `right` and `down` give the
    place of the bubble's top left corner, from the center of that element."""

    text: str
    target: str
    right: int
    down: int


class Picture(NamedTuple):
    """A screenshot of a page: its name, its address, the page's width, the elements at its top and at its
    bottom, the extra styles of the page and the bubbles."""

    name: str
    path: str
    width: int
    top: str
    bottom: str
    styles: str = ""
    callouts: tuple[Callout, ...] = ()


TABLE = ".task-table-scroll"
CHART = ".usage-chart > svg"
BAND = ".graph-band"
PLAN = "details.task-group"
#: A phone cannot show the nine columns of the table in a readable size, so its pictures keep three.
NARROW = """
  .task-table { min-width: 0 !important; }
  .task-table col:not(.col-id, .col-title, .col-status), .tasks tr > :is(:nth-child(1), :nth-child(n + 5)) { display: none; }
  col.col-id { width: 52px !important; }
  col.col-status { width: 172px !important; }
  .task-group[data-group=up-next] ~ .task-group { display: none; }
"""
#: The chart scales with the page, so a phone needs larger words. The word "now" stays small enough to stand
#: above the red line.
LARGE_WORDS = """
  .usage-chart > svg text { font-size: 20px !important; }
  .usage-chart > svg text.now-label { font-size: 15px !important; }
"""
#: The picture of the graph shows the button that opens the graph, and no other filter.
ONLY_THE_VIEW_SWITCH = """
  #filters-form > :not(.view-switch) { display: none !important; }
"""
#: What stands above the first element and below the last element of each picture.
HIDE_THE_REST = """
  #board-header > :not(nav, #header-chips), .graph-legend,
  details:has(> .plan-heading) ~ *, .graph-band ~ .graph-band, .usage-chart > :not(svg) { display: none !important; }
"""
#: The numbers that the page explains below the picture of the plan, by the issue of the row.
MARKERS = {str(task.number): marker for marker, task in enumerate((CODES, SELL, PAY, EMAIL, REFUND), start=1)}
ANNOTATION_STYLES = """
  .demo-marker { display: inline-block; width: 19px; height: 19px; margin-left: 7px; border-radius: 50%; text-align: center;
    background: #cf222e; color: #fff; font-size: 12px; font-weight: 700; line-height: 19px; vertical-align: middle; }
  .demo-callout { position: absolute; z-index: 5; padding: 3px 9px; border: 1px solid var(--grey); border-radius: 8px;
    background: var(--bg); font-size: 12.5px; line-height: 1.35; white-space: pre; }
  .demo-arrows { position: absolute; z-index: 5; left: 0; top: 0; overflow: visible; pointer-events: none; }
  .demo-arrows path { fill: none; stroke: var(--grey); stroke-width: 1.25; }
  .demo-arrows .line { stroke-dasharray: 4 3; }
"""
#: Put the number of each marker behind the status of its row.
ADD_MARKERS = """(markers) => {
  for (const [issue, number] of Object.entries(markers)) {
    const marker = Object.assign(document.createElement("span"), { className: "demo-marker", textContent: number });
    document.querySelector(`.task-row[data-branch="backlog/${issue}"] .status`).after(marker);
  }
}"""
#: Draw each bubble, and its arrow from the point of the bubble that is nearest to the target.
ADD_CALLOUTS = """(callouts) => {
  const nearest = (value, low, high) => Math.min(Math.max(value, low), high);
  document.body.insertAdjacentHTML("beforeend", '<svg class="demo-arrows" width="1" height="1"></svg>');
  const arrows = document.querySelector(".demo-arrows");
  for (const [text, selector, right, down] of callouts) {
    const found = document.querySelector(selector).getBoundingClientRect();
    const target = { x: found.x + scrollX + found.width / 2, y: found.y + scrollY + found.height / 2 };
    const bubble = Object.assign(document.createElement("span"), { className: "demo-callout", textContent: text });
    bubble.style.left = `${target.x + right}px`;
    bubble.style.top = `${target.y + down}px`;
    document.body.append(bubble);
    const from = {
      x: nearest(target.x, target.x + right, target.x + right + bubble.offsetWidth),
      y: nearest(target.y, target.y + down, target.y + down + bubble.offsetHeight),
    };
    const gap = 3;
    const to = {
      x: nearest(from.x, target.x - found.width / 2 - gap, target.x + found.width / 2 + gap),
      y: nearest(from.y, target.y - found.height / 2 - gap, target.y + found.height / 2 + gap),
    };
    const angle = Math.atan2(to.y - from.y, to.x - from.x);
    const wing = (turn) => `${to.x - 7 * Math.cos(angle + turn)},${to.y - 7 * Math.sin(angle + turn)}`;
    arrows.insertAdjacentHTML("beforeend", `<path class="line" d="M${from.x},${from.y} L${to.x},${to.y}"/>
      <path d="M${wing(0.45)} L${to.x},${to.y} L${wing(-0.45)}"/>`);
  }
}"""
ROW = '.task-row[data-branch="backlog/{}"]'
BOARD_CALLOUTS = (
    Callout(
        "Click Approve: the agent's Claude Code session opens, and you answer there.",
        f"{ROW.format(PAY.number)} .status",
        60,
        -113,
    ),
    Callout("Click a PR number: the PR opens on GitHub.", f"{ROW.format(EMAIL.number)} td:nth-child(7) a", -330, -59),
    Callout("Click an issue number: the issue opens on GitHub.", f"{ROW.format(TIME_ZONE.number)} .row-id a", 262, -61),
)
GRAPH_CALLOUTS = (
    Callout("Click Graph: the same tasks show as a dependency graph.", ".view-switch a[data-value=graph]", 75, -14),
    Callout(
        "In bold: the critical path, the longest\nchain of tasks that are not done yet.",
        f'.graph-card[data-branch="{backlog_branch(REFUND.number)}"]',
        -105,
        110,
    ),
)
#: The space around the element that a picture shows.
PADDING = 10
PICTURES_OF_THE_DEMO = (
    Picture("board", "/board?group_by=next", 1120, "nav", "details[data-group=done]", callouts=BOARD_CALLOUTS),
    Picture("board-phone", "/board?group_by=next", 430, TABLE, "details[data-group=up-next]", NARROW),
    Picture("plan", "/board?group_by=plan", 1120, TABLE, PLAN),
    Picture("plan-phone", "/board?group_by=plan", 430, TABLE, PLAN, NARROW),
    Picture("graph", "/board?view=graph&done=true", 1000, ".view-switch", BAND, ONLY_THE_VIEW_SWITCH, GRAPH_CALLOUTS),
    Picture("usage", "/usage", 1120, CHART, CHART),
    Picture("usage-phone", "/usage", 1120, CHART, CHART, LARGE_WORDS),
)


def _write(page: Any, picture: Picture, taken: Path) -> None:
    """Write the picture from the top of its first element to the bottom of its last one, as the file `taken`
    and as a `.webp` file of the same name in `PICTURES`."""
    top = page.locator(picture.top).first.bounding_box()
    bottom = page.locator(picture.bottom).first.bounding_box()
    clip = {
        "x": bottom["x"] - PADDING,
        "y": top["y"] - PADDING,
        "width": bottom["width"] + 2 * PADDING,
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
                page.goto(address + picture.path, wait_until="networkidle")
                page.add_style_tag(content=HIDE_THE_REST + ANNOTATION_STYLES + picture.styles)
                if "group_by=next" in picture.path:
                    page.locator("details[data-group=done]").evaluate("(group) => { group.open = true; }")
                if "group_by=plan" in picture.path:
                    page.locator(".merged-toggle").first.click()
                    page.evaluate(ADD_MARKERS, MARKERS)
                page.evaluate(ADD_CALLOUTS, picture.callouts)
                _write(page, picture, folder / f"{picture.name}-{look}.png")
                page.close()
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as made:
        take_pictures(serve(Path(made)), Path(made))
