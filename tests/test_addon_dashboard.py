"""The extension points of the dashboard and of the runner pass: the tabs, the routes, the static folder,
the scripts and the page slots of an add-on, the check of its paths, and its pass steps."""

import logging
import re
from collections.abc import Callable
from functools import cache
from pathlib import Path

import pytest
from dashboard_pages import dashboard_client
from fastapi.routing import APIRoute
from runner_error_lines import runner_errors
from sample_addon import POLL_PATH, SAMPLE_PASSES, SCRIPT, STEP_LINE, TAB_PATH, sample_page
from starlette.routing import Match, Mount
from starlette.types import Scope

from yesmerge import addons
from yesmerge.addons import Addon, AddonRoute, AddonTab, InstalledAddons, LoadedAddon, LoadFailure
from yesmerge.cli import main, runner_pass
from yesmerge.cli.addons import CORE_MOUNT_PATHS, CORE_ROUTE_PATHS, usable_addons
from yesmerge.cli.gate import GateRun
from yesmerge.dashboard import server

InstallSamples = Callable[..., None]
REPO = "acme/widget"
#: The address of the sample's script, as every core page loads it.
SCRIPT_URL = f"/addons/sample/static/{SCRIPT}"


def only_installed(*loaded: LoadedAddon) -> Callable[[], InstalledAddons]:
    """A search for add-ons that finds only `loaded`, with the `cache_clear` of the real search."""
    return cache(lambda: InstalledAddons(addons=loaded))


def sample_path(path: str) -> str:
    """The path of a request that the route of `path` catches: each parameter filled with a number,
    which also meets a parameter of the type `int`."""
    return re.sub(r"\{[^}]+\}", "1", path)


def without_traceback_text(lines: list[tuple[str | None, str, str]]) -> list[tuple[str | None, str, str]]:
    """The lines of the runner's error log, each DEBUG line cut to its first line, after a check that
    the rest is the traceback of the sample that raises."""
    for _, error, level in lines:
        if level == "DEBUG":
            assert error.split("\n", 1)[1].startswith("Traceback (most recent call last):\n")
            assert error.endswith("RuntimeError: the sample cannot start\n")
    return [(project, error.split("\n", 1)[0], level) for project, error, level in lines]


def request_scope(path: str) -> Scope:
    return {"type": "http", "method": "GET", "path": path, "root_path": "", "query_string": b"", "headers": []}


def test_the_core_route_paths_are_the_routes_of_the_app_without_an_addon() -> None:
    app = server.create_app()
    assert {route.path for route in app.routes if isinstance(route, APIRoute)} == CORE_ROUTE_PATHS
    assert {route.path for route in app.routes if isinstance(route, Mount)} < set(CORE_MOUNT_PATHS)


SAMPLE_REQUESTS = sorted({sample_path(path) for path in CORE_ROUTE_PATHS} | {"/static/dashboard.css"})


@pytest.mark.parametrize("path", SAMPLE_REQUESTS)
def test_an_addon_path_that_a_core_route_or_mount_catches_fails_the_addon(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The router of the app catches the sample request, so the check fails an add-on with that path."""
    assert any(route.matches(request_scope(path))[0] != Match.NONE for route in server.create_app().routes)
    loaded = LoadedAddon(name="clash", version="1", addon=Addon(routes=(AddonRoute(path=path, endpoint=dict),)))
    monkeypatch.setattr(addons, "installed_addons", only_installed(loaded))
    assert usable_addons().failures == (LoadFailure(name="clash", error=f"its path {path} is taken"),)


@pytest.mark.parametrize("path", ["/addons/clash/static/page", "/addons", "/static"])
def test_an_addon_tab_path_under_a_mount_fails_the_addon(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    addon = Addon(tabs=(AddonTab(label="Clash", path=path, hint="", endpoint=sample_page),))
    loaded = LoadedAddon(name="clash", version="1", addon=addon)
    monkeypatch.setattr(addons, "installed_addons", only_installed(loaded))
    assert usable_addons().failures == (LoadFailure(name="clash", error=f"its path {path} is taken"),)


def test_an_addon_that_passed_reserves_its_paths(installed_samples: InstallSamples) -> None:
    installed_samples(second="poll_route_addon", first="sample_addon")
    usable = usable_addons()
    assert [loaded.name for loaded in usable.addons] == ["first"]
    assert usable.failures == (LoadFailure(name="second", error=f"its path {POLL_PATH} is taken"),)


def test_an_addon_whose_static_folder_is_missing_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Path does not point to a directory"):
        Addon(static_folder=tmp_path / "lost")


def test_an_addon_with_scripts_and_no_static_folder_is_refused() -> None:
    with pytest.raises(ValueError, match="an add-on with scripts needs a static folder"):
        Addon(scripts=("lost.js",))


@pytest.mark.usefixtures("board_database")
def test_without_an_addon_the_pages_hold_no_addon_part() -> None:
    client = dashboard_client(server.create_app())
    board = client.get("/board").text
    assert 'class="addon-cell"' not in board
    assert "/addons/" not in board
    assert 'data-part="addons"' not in client.get("/api/detail/widget/T2", params={"repository": REPO}).text


@pytest.mark.usefixtures("board_database")
def test_an_addon_adds_its_tab_its_routes_its_script_and_its_page_slots(installed_samples: InstallSamples) -> None:
    installed_samples(sample="sample_addon")
    client = dashboard_client(server.create_app())
    board = client.get("/board", params={"project": REPO}).text
    tabs = re.findall(r'<a href="([^"]*)"[^>]*\n?\s*data-hint="[^"]*">(\w+)', board)
    assert [label for _, label in tabs] == ["Tasks", "Usage", "Reviews", "Sample", "Terms"]
    assert (f"{TAB_PATH}?project=acme%2Fwidget", "Sample") in tabs
    assert board.index("/static/board.js") < board.index(SCRIPT_URL)
    assert re.search(
        r'data-slot="tasks.rows">project=acme/widget week=0 category= period= rows=[^<]*acme/widget:widget/T2', board
    )
    assert '<td class="addon-cell" data-repository="acme/widget" data-branch="widget/T2"></td>' in board
    fragment = client.get("/board/fragment", params={"project": REPO}).text
    assert 'data-slot="tasks.rows"' in fragment
    pane = client.get("/api/detail/widget/T2", params={"repository": REPO}).text
    assert 'data-slot="tasks.detail">project=acme/widget week=0 category= period= rows=acme/widget:widget/T2<' in pane
    parts = re.findall(r'data-part="([^"]+)"', pane)
    assert parts[parts.index("addons") - 1] in ("ask", "state")
    assert parts.index("addons") < parts.index("times")
    assert 'data-slot="usage.below_chart">project= week=0 category= period= rows=<' in client.get("/usage").text
    reviews = client.get("/reviews", params={"category": "code"}).text
    assert 'data-slot="reviews.below_tiles">project= week=0 category=code period= rows=<' in reviews
    for path in ("/usage", "/reviews", "/terms"):
        assert SCRIPT_URL in client.get(path).text
    assert client.get(SCRIPT_URL).status_code == 200
    assert client.get("/api/sample/passes").json() == {"passes": SAMPLE_PASSES}
    assert client.post(TAB_PATH).status_code == 405


@pytest.mark.usefixtures("board_database")
def test_the_page_of_an_addon_tab_stands_in_the_frame(installed_samples: InstallSamples) -> None:
    installed_samples(sample="sample_addon")
    page = dashboard_client(server.create_app()).get(TAB_PATH, params={"week": 2}).text
    assert f'<header id="board-header" data-passes="{SAMPLE_PASSES}">' in page
    assert '<span class="sample-choice">week 2</span>' in page
    assert re.search(rf'<a href="{TAB_PATH}" aria-current="page"', page)
    assert '<div id="sample-body">the sample page of week 2</div>' in page
    assert 'class="limit-bars"' in page
    # Each test reads a database of its own, which the frame marks as a test copy.
    assert "<title>[test copy] YesMerge " in page
    assert 'id="test-copy-banner"' in page
    assert page.index("/static/poll.js") < page.index(SCRIPT_URL)


def tab_bar_of(count: Callable[[], int] | None, monkeypatch: pytest.MonkeyPatch) -> str:
    """The tab bar of the Terms tab beside one add-on whose tab has `count`."""
    tab = AddonTab(label="Counted", path="/counted", hint="", endpoint=sample_page, count=count)
    loaded = LoadedAddon(name="counted", version="1", addon=Addon(tabs=(tab,)))
    monkeypatch.setattr(addons, "installed_addons", only_installed(loaded))
    page = dashboard_client(server.create_app()).get("/terms")
    assert page.status_code == 200
    return page.text.split('<nav class="layout-switch"', 1)[1].split("</nav>", 1)[0]


@pytest.mark.usefixtures("board_database")
@pytest.mark.parametrize(
    ("count", "shown"),
    [
        (None, "Counted</a>"),
        (lambda: 0, "Counted</a>"),
        (lambda: 3, 'Counted <span class="pill tab-count">3</span></a>'),
    ],
)
def test_the_tab_bar_shows_the_count_of_an_addon_tab_above_0(
    count: Callable[[], int] | None, shown: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert shown in tab_bar_of(count, monkeypatch)


@pytest.mark.usefixtures("board_database")
def test_a_failing_count_shows_no_number_and_logs_its_traceback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> int:
        raise RuntimeError("the sample cannot count")

    with caplog.at_level(logging.ERROR, logger=server.__name__):
        assert "Counted</a>" in tab_bar_of(broken, monkeypatch)
    [record] = caplog.records
    assert record.getMessage() == "the add-on counted failed to count for the tab /counted"
    assert record.exc_info is not None


@pytest.mark.usefixtures("board_database")
def test_a_failing_renderer_shows_one_line_and_logs_its_traceback(
    installed_samples: InstallSamples, caplog: pytest.LogCaptureFixture
) -> None:
    installed_samples(failing="failing_slot_addon")
    with caplog.at_level(logging.ERROR, logger=server.__name__):
        board = dashboard_client(server.create_app()).get("/board")
    assert board.status_code == 200
    assert '<p class="error-line">the add-on failing failed to show this part</p>' in board.text
    [record] = caplog.records
    assert record.getMessage() == "the add-on failing failed to show the page slot tasks.rows"
    assert record.exc_info is not None
    assert str(record.exc_info[1]) == "the sample cannot show tasks.rows"


@pytest.mark.usefixtures("board_database")
def test_the_dashboard_logs_a_failed_addon_and_starts_without_it(installed_samples: InstallSamples) -> None:
    installed_samples(taken="taken_path_addon", raising="raising_addon", sample="sample_addon")
    app = server.create_app()
    assert without_traceback_text(runner_errors()) == [
        (None, "the add-on raising failed to load: RuntimeError: the sample cannot start", "ERROR"),
        (None, "the traceback of the add-on raising:", "DEBUG"),
        (None, "the add-on taken failed to load: its path /api/detail/sample is taken", "ERROR"),
    ]
    assert dashboard_client(app).get(TAB_PATH).status_code == 200
    assert "/api/detail/sample" not in {route.path for route in app.routes if isinstance(route, APIRoute)}


@pytest.fixture
def quiet_last_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    """The core's last steps, each replaced by a step that prints one line with its name."""

    def printer(name: str) -> Callable[..., None]:
        def step(run: GateRun, *, dry_run: bool) -> None:
            print(f"core step {name} ran")

        return step

    for name in ("monitor", "check_vendors", "check_release", "notify_reviewer_failures"):
        monkeypatch.setattr(runner_pass, name, printer(name))


@pytest.mark.usefixtures("scene", "quiet_last_steps")
@pytest.mark.parametrize("dry_run", [False, True])
def test_the_pass_runs_each_addon_step_after_the_core_steps_and_logs_a_failed_addon_once(
    installed_samples: InstallSamples, capsys: pytest.CaptureFixture[str], dry_run: bool
) -> None:
    installed_samples(sample="sample_addon", raising="raising_addon")
    capsys.readouterr()
    main(["runner", "pass", *(["--dry-run"] if dry_run else [])])
    out = capsys.readouterr().out
    step_line = STEP_LINE.format(repository=REPO, dry_run=dry_run, has_health=False)
    core_steps = [
        out.index(f"core step {name} ran")
        for name in ("monitor", "check_vendors", "check_release", "notify_reviewer_failures")
    ]
    assert [*core_steps, out.index(step_line)] == sorted([*core_steps, out.index(step_line)])
    assert "the add-ons: the add-on raising failed to load: RuntimeError: the sample cannot start" in out
    logged = (
        []
        if dry_run
        else [
            (None, "the add-on raising failed to load: RuntimeError: the sample cannot start", "ERROR"),
            (None, "the traceback of the add-on raising:", "DEBUG"),
        ]
    )
    assert without_traceback_text([line for line in runner_errors() if "add-on" in line[1]]) == logged


@pytest.mark.usefixtures("scene")
def test_a_pass_with_no_project_still_reports_a_failed_addon(
    installed_samples: InstallSamples, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_project(_connection: object) -> list[object]:
        return []

    installed_samples(raising="raising_addon")
    monkeypatch.setattr(runner_pass, "list_projects", no_project)
    capsys.readouterr()
    main(["runner", "pass", "--dry-run"])
    assert "the add-ons: the add-on raising failed to load: RuntimeError: the sample cannot start" in (
        capsys.readouterr().out
    )


@pytest.mark.usefixtures("scene", "quiet_last_steps")
def test_a_failing_addon_step_is_logged_and_fails_no_other_step(
    installed_samples: InstallSamples, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(context: addons.PassContext) -> None:
        raise RuntimeError(f"the step broke in {context.repository}")

    installed_samples(sample="sample_addon")
    sample = addons.installed_addons().addons[0]
    step = sample.addon.pass_steps[0].model_copy(update={"run": broken})
    broken_sample = sample.model_copy(update={"addon": sample.addon.model_copy(update={"pass_steps": (step,)})})
    monkeypatch.setattr(addons, "installed_addons", only_installed(broken_sample))
    capsys.readouterr()
    main(["runner", "pass"])
    assert any(
        line.endswith("RuntimeError: the step broke in acme/widget") for line in capsys.readouterr().out.splitlines()
    )
    [(project, error, _)] = [line for line in runner_errors() if "add-on" in line[1]]
    assert project == REPO
    assert error.startswith(f"the step greet of the add-on sample failed: {runner_pass.UNEXPECTED_FAILURE}:")
