"""`yesmerge dashboard serve` and the checks that every tab passes: the hint bubble, the project list,
the trusted hosts, the origin of a writing route, the warm start and the refusal of a held port."""

import re
import socket
import sqlite3
import threading
from collections.abc import Generator
from datetime import datetime
from pathlib import Path

import jinja2
import pytest
from conftest import MakeRepository, git
from dashboard_pages import (
    BUILD_WAIT_SECONDS,
    TablePage,
    browser_tooltips_of,
    dashboard_client,
    join_builds,
    limit_bars_of,
    navigation,
    with_limit_bars,
)
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from yesmerge.cli import dashboard, main
from yesmerge.cli.service import DASHBOARD_LABEL, RUNNER_LABEL
from yesmerge.config import MachineConfig
from yesmerge.dashboard import board as dashboard_board
from yesmerge.dashboard import limits, server
from yesmerge.dashboard.board import ProjectBoard, project_board
from yesmerge.dashboard.reviews import ReviewsView, reviews_view
from yesmerge.dashboard.usage import UsageWeekView, usage_week_view
from yesmerge.domain.display import local_time
from yesmerge.domain.glossary import PROJECT_ARCHITECTURE, glossary
from yesmerge.domain.guard.state import DASHBOARD_APPROVE_ROUTE
from yesmerge.models import Project
from yesmerge.origins.launchd import SERVICE_NAME_VARIABLE
from yesmerge.store.connection import creation_time, open_database
from yesmerge.store.projects import add_project

#: The limit bars of every tab read the session list, the process table and the memory readings.
pytestmark = pytest.mark.usefixtures("fake_claude", "own_process_table", "machine")


def text_of(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


@pytest.fixture
def widget(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """The registered project at `origin/main`."""
    checkout = make_repository(tmp_path / "widget", None)
    (checkout / "yesmerge.toml").write_text('[project]\ndefault_branch = "main"\n')
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", "the configuration")
    git(checkout, "update-ref", "refs/remotes/origin/main", "HEAD")
    with open_database() as connection:
        add_project(connection, "acme/widget", checkout)
    return checkout


@pytest.fixture
def client(widget: Path) -> Generator[TestClient]:
    with dashboard_client(server.create_app()) as opened:
        yield with_limit_bars(opened)


def test_every_hint_shows_in_the_one_hint_bubble(client: TestClient) -> None:
    page = client.get("/board").text
    assert 'data-hint="every row of the projects shown, whatever the other filters list"' in page
    assert browser_tooltips_of(page) == []


@pytest.mark.parametrize("tab", ["/board", "/usage", "/reviews", "/terms"])
def test_every_tab_loads_the_hint_bubble(client: TestClient, tab: str) -> None:
    assert '<script src="/static/hint.js' in client.get(tab).text


@pytest.mark.parametrize("tab", ["/board", "/usage", "/reviews", "/terms"])
def test_a_dashboard_on_another_database_marks_every_tab_as_a_test_copy(
    client: TestClient, temporary_state: Path, tab: str
) -> None:
    page = client.get(tab).text
    assert re.search(r"<title>(\(\d+\) )?\[test copy\] YesMerge ", page)
    made = creation_time(temporary_state)
    shown_time = "" if made is None else f", a file made at {local_time(made)}"
    assert f"Test copy: this dashboard reads {temporary_state}{shown_time}, not the live database." in text_of(page)


@pytest.mark.usefixtures("widget")
def test_the_dashboard_on_the_live_database_shows_no_test_copy_mark(
    temporary_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("yesmerge.store.connection.DEFAULT_DATABASE_PATH", temporary_state)
    # A release, not the editable install of the test run, may open the live database.
    monkeypatch.setattr("yesmerge.store.connection._installed_record", lambda: None)
    page = with_limit_bars(dashboard_client(server.create_app())).get("/board").text
    assert re.search(r"<title>(\(\d+\) )?YesMerge board</title>", page)
    assert 'id="test-copy-banner"' not in page


def test_the_terms_tab_lists_each_entry_of_the_glossary_and_carries_the_project(
    client: TestClient, widget: Path, gadget: Path
) -> None:
    for checkout, line in ((widget, "- lease: a record.\n"), (gadget, "- gizmo: a part.\n")):
        (checkout / PROJECT_ARCHITECTURE).parent.mkdir(exist_ok=True)
        (checkout / PROJECT_ARCHITECTURE).write_text(f"## Terms\n\n{line}")
    page = client.get("/terms", params={"project": "acme/widget"}).text
    rows = [row.cells for row in TablePage(page, "term-row").rows]
    projects = [("acme/gadget", gadget), ("acme/widget", widget)]
    assert rows == [[entry.term, entry.meaning, entry.document] for entry in glossary(projects)]
    assert ["lease", "a record.", "acme/widget: docs/architecture.md"] in rows
    assert ["gizmo", "a part.", "acme/gadget: docs/architecture.md"] in rows
    assert [row.cells for row in TablePage(client.get("/terms").text, "term-row").rows] == rows
    assert navigation(page, "Tabs")["Tasks"] == "/board?project=acme%2Fwidget"
    assert 'aria-label="Project"' not in page
    assert [label for _, label, _ in limit_bars_of(page)][-1] == "daily start cap acme/widget"


@pytest.mark.usefixtures("gadget")
def test_a_chosen_project_carries_into_every_tab_link_and_the_limit_bars(client: TestClient) -> None:
    usage = client.get("/usage", params={"project": "acme/widget"}).text
    assert navigation(usage, "Tabs") == {
        "Tasks": "/board?project=acme%2Fwidget",
        "Usage": "/usage?project=acme%2Fwidget",
        "Reviews": "/reviews?project=acme%2Fwidget",
        "Terms": "/terms?project=acme%2Fwidget",
    }
    assert 'aria-label="Project"' not in usage
    assert [label for _, label, _ in limit_bars_of(usage)] == [
        "used memory",
        "weekly AI usage",
        "daily start cap acme/widget",
    ]


@pytest.mark.usefixtures("widget")
def test_a_page_shows_no_limit_bar_until_the_first_build_of_the_bars_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first build of the bars waits until the test lets it end. The page answers before that,
    without a bar, and the page after the build shows the bars."""
    build_may_end = threading.Event()

    def held_bars(machine: MachineConfig, now: datetime) -> limits.LimitBars:
        assert build_may_end.wait(timeout=BUILD_WAIT_SECONDS)
        return limits.limit_bars(machine, now)

    monkeypatch.setattr(server, "limit_bars", held_bars)
    with dashboard_client(server.create_app()) as opened:
        assert limit_bars_of(opened.get("/terms").text) == []
        build_may_end.set()
        join_builds()
        assert [label for _, label, _ in limit_bars_of(opened.get("/terms").text)] == [
            "used memory",
            "weekly AI usage",
            "daily start cap acme/widget",
        ]


def test_one_project_and_one_week_have_no_list_and_an_unregistered_project_is_not_found(client: TestClient) -> None:
    usage = client.get("/usage").text
    assert 'aria-label="Project"' not in usage
    assert 'aria-label="Week"' not in usage
    assert client.get("/usage", params={"project": "acme/other"}).status_code == 404
    assert client.get("/terms", params={"project": "acme/other"}).status_code == 404


@pytest.mark.parametrize(
    ("host", "unhide_status", "board_status"),
    [("evil.example:8010", 400, 400), ("127.0.0.1:8010", 404, 200), ("localhost:8010", 404, 200)],
)
def test_only_a_trusted_host_reaches_a_route(  # noqa: PLR0913
    client: TestClient, host: str, unhide_status: int, board_status: int
) -> None:
    """A trusted host reaches the route, which finds no such repository. Any other host gets 400."""
    unhide = {"repository": "acme/unregistered", "key": "pr:9"}
    assert client.post("/api/items/unhide", json=unhide, headers={"Host": host}).status_code == unhide_status
    assert client.get("/board", headers={"Host": host}).status_code == board_status


def _writing_routes() -> list[str]:
    """The path of each route of the app that takes a POST."""
    return [
        route.path for route in server.create_app().routes if isinstance(route, APIRoute) and route.methods == {"POST"}
    ]


def test_the_writing_routes_hold_the_route_of_the_yes() -> None:
    """The refusal test below runs on each writing route, so an empty list would pass it unseen."""
    assert DASHBOARD_APPROVE_ROUTE in _writing_routes()


@pytest.mark.parametrize("path", _writing_routes())
@pytest.mark.parametrize(
    "origin",
    [None, "null", "http://evil.example", "http://evil.example:8010", "https://127.0.0.1", "http://localhost"],
)
def test_a_writing_route_refuses_a_request_from_no_dashboard_page(
    client: TestClient, path: str, origin: str | None
) -> None:
    """The client's host is `http://127.0.0.1`, so each origin here names another site or none."""
    client.headers.pop("Origin")
    headers = {} if origin is None else {"Origin": origin}
    answer = client.post(path, json={}, headers=headers)
    assert (answer.status_code, answer.json()) == (403, {"detail": server.FOREIGN_ORIGIN})


@pytest.mark.parametrize("host", ["127.0.0.1:8010", "localhost:8010"])
def test_a_writing_route_takes_a_request_from_a_dashboard_page(client: TestClient, host: str) -> None:
    """A page of either trusted host passes the check and reaches the route, which refuses the path."""
    answer = client.post("/api/reveal", json={"path": "/"}, headers={"Host": host, "Origin": f"http://{host}"})
    assert answer.json() == {"detail": "the path lies under no project's primary checkout or worktrees folder"}


#: A board build that a loaded machine slows past the old 5-second wait. A full run at a load
#: average near 30 took over 5 seconds for one build.
LOADED_BUILD_SECONDS = 10.0


def test_the_tests_wait_for_a_build_that_a_loaded_machine_slows() -> None:
    assert BUILD_WAIT_SECONDS >= LOADED_BUILD_SECONDS


def test_a_warm_app_builds_the_board_the_usage_week_and_the_reviews_before_any_request(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[str] = []

    def counted_board(connection: sqlite3.Connection, project: Project, *, saved_only: bool = False) -> ProjectBoard:
        board = project_board(connection, project, saved_only=saved_only)
        built.append("saved board" if saved_only else "board")
        return board

    def counted_usage(config: MachineConfig, offset: int) -> UsageWeekView:
        view = usage_week_view(config, offset)
        built.append("usage")
        return view

    def counted_reviews(config: MachineConfig) -> ReviewsView:
        view = reviews_view(config)
        built.append("reviews")
        return view

    monkeypatch.setattr(dashboard_board, "project_board", counted_board)
    monkeypatch.setattr(server, "usage_week_view", counted_usage)
    monkeypatch.setattr(server, "reviews_view", counted_reviews)
    app = dashboard_client(server.create_app(warm=True))
    join_builds()
    assert set(built) == {"saved board", "board", "reviews", "usage"}
    count = len(built)
    app.get("/usage")
    app.get("/board")
    app.get("/reviews")
    assert len(built) == count


@pytest.mark.parametrize("holder_address", [dashboard.HOST, "0.0.0.0"])
def test_serve_refuses_a_port_that_another_process_holds(
    capsys: pytest.CaptureFixture[str], holder_address: str
) -> None:
    with socket.socket() as holder:
        holder.bind((holder_address, 0))
        holder.listen()
        port = holder.getsockname()[1]
        assert main(["dashboard", "serve", "--port", str(port)]) == 1
    assert capsys.readouterr().err == f"yesmerge: port {port} is held by another process\n"


def test_bound_socket_reads_a_probe_timeout_as_a_free_port(monkeypatch: pytest.MonkeyPatch) -> None:
    def silent_port(address: tuple[str, int], timeout: float) -> socket.socket:
        raise TimeoutError

    with socket.socket() as probe:
        probe.bind((dashboard.HOST, 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(socket, "create_connection", silent_port)
    with dashboard.bound_socket(port) as listener:
        assert listener.getsockname() == (dashboard.HOST, port)


@pytest.mark.parametrize(
    ("service_name", "watchdog_count"),
    [(DASHBOARD_LABEL, 1), (RUNNER_LABEL, 0), (None, 0)],
    ids=["dashboard-job", "other-job", "no-job"],
)
def test_serve_runs_the_server_on_the_bound_port_and_the_watchdog_only_in_the_dashboard_job(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], service_name: str | None, watchdog_count: int
) -> None:
    if service_name is None:
        monkeypatch.delenv(SERVICE_NAME_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(SERVICE_NAME_VARIABLE, service_name)
    with socket.socket() as probe:
        probe.bind((dashboard.HOST, 0))
        port = probe.getsockname()[1]
    served: list[tuple[str, int]] = []

    def run(listener: socket.socket) -> None:
        served.append(listener.getsockname())
        listener.close()

    watchdogs: list[None] = []
    monkeypatch.setattr(server, "run", run)
    monkeypatch.setattr(dashboard, "start_watchdog", lambda: watchdogs.append(None))
    assert main(["dashboard", "serve", "--port", str(port)]) == 0
    assert served == [(dashboard.HOST, port)]
    assert len(watchdogs) == watchdog_count
    assert capsys.readouterr().out == f"serving the dashboard on http://{dashboard.HOST}:{port}/\n"


TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(Path(server.__file__).parent / "templates"), autoescape=True
)
"""The templates of the dashboard, for a test that renders one macro alone."""


@pytest.mark.parametrize(("tier", "has_hand"), [("human", True), ("auto", False)], ids=["human", "auto"])
def test_the_hand_after_a_pr_number_holds_no_words(tier: str, has_hand: bool) -> None:
    mark_template = '{% from "_tier_mark.html" import tier_mark %}{{ tier_mark(tier, word=False) }}'
    rendered = TEMPLATES.from_string(mark_template).render(tier=tier)
    assert text_of(rendered) == ""
    assert ("<svg" in rendered) == has_hand
