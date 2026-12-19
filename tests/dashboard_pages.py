"""What the tests of every dashboard tab share: the wait for the threads that build a kept view, the
wait for the first build of the limit bars, the limit bars read at a chosen moment, the first line of a tab, which names the moment of the tab's
oldest data, the readers of the header's limit bars and choice list, the parser of a page's table rows,
the readers of the Tasks tab's rows and the waits for a build of the board."""

import html
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from typing import get_args

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from yesmerge.cli.dashboard import HOST
from yesmerge.config import MachineConfig
from yesmerge.dashboard import kept_view, limits, server
from yesmerge.dashboard.statuses import StatusLabel

#: The longest a test waits for a thread that builds a kept view to end. A thread that ends at once
#: never waits this long, and a full run beside other workers took over 5 seconds for one build.
BUILD_WAIT_SECONDS = 60.0


def dashboard_client(app: FastAPI) -> TestClient:
    """A test client of the app that names the dashboard's own host, which the server trusts, and
    sends the origin of a dashboard page, as a browser does on each POST of the page."""
    return TestClient(app, base_url=f"http://{HOST}", headers={"Origin": f"http://{HOST}"})


def join_builds() -> None:
    """Wait until each thread that builds a kept view ends."""
    for thread in threading.enumerate():
        if thread.name.startswith(kept_view.BUILD_THREAD_PREFIX):
            thread.join(timeout=BUILD_WAIT_SECONDS)
            assert not thread.is_alive(), f"{thread.name} did not end in {BUILD_WAIT_SECONDS} seconds"


def with_limit_bars(client: TestClient) -> TestClient:
    """`client`, after the first build of the limit bars ended. The first page of a new app starts the
    build and shows no bar, so a test that reads the bars of its first page opens one page before."""
    assert client.get("/terms").status_code == 200
    join_builds()
    return client


def limit_bars_read_at(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    """Make the server read the limit bars as of `moment`."""

    def read_at_moment(machine: MachineConfig, now: datetime) -> limits.LimitBars:
        return limits.limit_bars(machine, moment)

    monkeypatch.setattr(server, "limit_bars", read_at_moment)


def computed_line_of(page: str) -> str:
    """The words of the page's computed line, which ends the choice list's row: after the machine's limit
    bars, and before the daily-cap bars under the row."""
    found = re.search(r'<p class="computed-line"[^>]*>(.*?)</p>', page)
    assert found is not None
    assert page.index('class="limit-bars"') < found.start() < page.rindex('class="limit-bars"')
    return html.unescape(found[1])


def text_of(page: str) -> str:
    """The words of the page without its tags."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())


def limit_bars_of(page: str) -> list[tuple[str, str, str]]:
    """The level, the words of the label and the figures of each limit bar of the page, in the page's order."""
    bars = re.findall(
        r'<div class="limit-bar level-(\w+)".*?<span class="limit-label">(.*?)</span>\s*'
        r'<span class="limit-figures">(.*?)</span>',
        page,
        re.DOTALL,
    )
    return [(level, text_of(label), text_of(re.sub(r"</?button[^>]*>", "", figures))) for level, label, figures in bars]


def limit_switches_of(page: str) -> list[str]:
    """The words of each switch that is off on the daily-cap bars of the page, in the page's order."""
    return [text_of(words) for words in re.findall(r'<span class="switch-off">(.*?)</span>', page, re.DOTALL)]


def limit_hints_of(page: str) -> list[str]:
    """The hint of each limit bar of the page, in the page's order, from the bar's `data-hint`."""
    return [text_of(hint) for hint in re.findall(r'<div class="limit-bar[^>]*\sdata-hint="([^"]*)"', page)]


def limit_descriptions_of(page: str) -> list[str]:
    """The words that a screen reader reads for each limit bar of the page: the hidden span that the
    bar's `aria-describedby` names."""
    descriptions: list[str] = []
    for described_by in re.findall(r'<div class="limit-bar[^>]*\saria-describedby="([^"]+)"', page):
        described = re.search(rf'<span class="limit-hint" id="{described_by}" hidden>(.*?)</span>', page, re.DOTALL)
        assert described is not None
        descriptions.append(text_of(described[1]))
    return descriptions


def browser_tooltips_of(page: str) -> list[str]:
    """Each `title` attribute and each <title> element of the page outside its <head>. Each would show
    the browser's own tooltip in place of the hint bubble of `hint.js`."""
    body = re.sub(r"<head>.*?</head>", "", page, flags=re.DOTALL)
    return re.findall(r'<[^>]*\stitle="[^"]*"|<title>.*?</title>', body, re.DOTALL)


def project_list_of(page: str) -> tuple[dict[str, str], str]:
    """The choices of the Project list of the Tasks or History tab, as `choice_list_of` gives them."""
    return choice_list_of(page, "Project")


def choice_list_of(page: str, label: str) -> tuple[dict[str, str], str]:
    """The address of each choice of the page's choice list that `label` names, by the choice's words,
    and the words of the chosen choice. The choice list comes first, with the machine's limit bars and
    the computed line after it and the daily-cap bars under them, all above the tabs."""
    found = re.search(rf'<select aria-label="{label}"[^>]*>(.*?)</select>', page, re.DOTALL)
    assert found is not None
    assert found.start() < page.index('class="limit-bars"') < page.index('class="computed-line"')
    assert page.rindex('class="limit-bars"') < page.index('class="layout-switch"')
    options = re.findall(r'<option value="([^"]*)"( selected)?>([^<]*)</option>', found[1])
    (chosen,) = [html.unescape(words) for _, selected, words in options if selected]
    return {html.unescape(words): html.unescape(url) for url, _, words in options}, chosen


@dataclass
class Row:
    """A row of a table: the attributes of its <tr> and the text of each cell."""

    attributes: dict[str, str]
    cells: list[str] = field(default_factory=list[str])


HAND = "✋"
"""The text that a cell gets for the hand of tier human, which shows no words in the page."""


class TablePage(HTMLParser):
    """The rows of a class, each with its attributes and the text of each cell, and the text of each
    element of another class. A cell reads the hand of tier human as `HAND`."""

    def __init__(self, html: str, row_class: str, text_class: str = "error-line") -> None:
        super().__init__()
        self.row_class, self.text_class = row_class, text_class
        self.rows: list[Row] = []
        self.texts: list[str] = []
        self._cell: list[str] | None = None
        self._text_depth = 0
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        classes = attributes.get("class", "").split()
        if tag == "tr" and self.row_class in classes:
            self.rows.append(Row(attributes))
        elif tag == "td" and self.rows and self._cell is None:
            self._cell = []
        elif self._cell is not None and "hand-only" in classes:
            self._cell.append(HAND)
        if self.text_class in classes:
            self.texts.append("")
            self._text_depth = 1
        elif self._text_depth:
            self._text_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._cell is not None:
            self.rows[-1].cells.append(" ".join(" ".join(self._cell).split()))
            self._cell = None
        if tag == "tr":
            self._cell = None
        self._text_depth = max(0, self._text_depth - 1)

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)
        if self._text_depth:
            self.texts[-1] += data


#: The cells of a row without an add-on: the checkbox, ID, title, status, depends on, unblocks, PR, last
#: activity.
ID_CELL, TITLE_CELL, STATUS_CELL, DEPENDS_CELL, UNBLOCKS_CELL, PR_CELL, ACTIVITY_CELL = range(1, 8)


def board_rows(client: TestClient, **filters: str) -> list[Row]:
    return TablePage(client.get("/board", params=filters).text, "task-row").rows


def by_branch(rows: list[Row]) -> dict[str, Row]:
    return {row.attributes["data-branch"]: row for row in rows}


def open_session_of(row: Row) -> tuple[str, str]:
    """The branch and the words of the row's control that opens the branch's session."""
    return row.attributes["data-session-branch"], row.attributes["data-open-session"]


def backlog(client: TestClient) -> list[Row]:
    """The rows of the backlog issues that no other row stands for: the issues of the backlog line in
    its order, then the others, the oldest first."""
    return [row for row in board_rows(client) if row.attributes["data-number"]]


def status_detail(row: Row) -> str:
    """The detail line of the row's status, without its label."""
    cell = row.cells[STATUS_CELL]
    label = max((label for label in get_args(StatusLabel) if cell.startswith(label)), key=len)
    return cell.removeprefix(label).strip()


def by_number(rows: list[Row]) -> dict[int, Row]:
    return {int(row.attributes["data-number"]): row for row in rows}


def build_again(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Start a build of the board, as an open page does once the kept board is old, and wait for it."""
    passes = client.get("/api/passes").json()["passes"]
    kept_seconds = server.VIEW_SECONDS
    monkeypatch.setattr(server, "VIEW_SECONDS", 0.0)
    client.get("/api/passes")
    monkeypatch.setattr(server, "VIEW_SECONDS", kept_seconds)
    passes_reach(client, passes + 1)


def read_github_again(client: TestClient, database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    """Forget the cached GitHub copies, so the next build of the board asks GitHub, and run that build."""
    database.execute("DELETE FROM obs_github")
    build_again(client, monkeypatch)


def passes_reach(client: TestClient, count: int) -> None:
    """Wait until the board's count of builds reaches `count`, which a build in the background moves."""
    for _ in range(50):
        if client.get("/api/passes").json()["passes"] >= count:
            return
        time.sleep(0.1)
    raise AssertionError(f"the board's builds never reached {count}")


def navigation(page: str, label: str) -> dict[str, str]:
    """The address of each link of the navigation that `label` names, by its words."""
    found = re.search(rf'<nav [^>]*aria-label="{label}">(.*?)</nav>', page, re.DOTALL)
    assert found is not None
    return {
        html.unescape(words): html.unescape(url) for url, words in re.findall(r'href="([^"]*)"[^>]*>([^<]*)<', found[1])
    }
