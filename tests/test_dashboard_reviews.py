"""The Reviews tab of `yesmerge dashboard serve` without add-ons: the category chips, the verdict
tiles of the four newest report weeks, the project list, the links of the tabs, and the problem of a
project whose `yesmerge.toml` cannot be read. The project is `acme/widget` of `reviews_scene`."""

import html
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest
from conftest import MakeRepository
from dashboard_pages import browser_tooltips_of, dashboard_client, project_list_of
from fastapi.testclient import TestClient
from reviews_scene import write_merged_pr

from yesmerge.dashboard import server
from yesmerge.dashboard.reviews import ReviewsView, tile_cards
from yesmerge.domain.health import week_from
from yesmerge.domain.review_numbers import NOT_KEPT
from yesmerge.domain.review_tiles import TILE_WEEKS, TileFacts, TileFinding, TilePr
from yesmerge.origins import git as origin_git
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project

pytestmark = pytest.mark.usefixtures("fake_claude", "own_process_table", "machine", "claude_home")


def chips_of(page: str) -> dict[str, tuple[str, bool]]:
    """The address and the pressed state of each chip of the category row, by its words."""
    found = re.search(r'<nav id="header-chips" aria-label="Category">(.*?)</nav>', page, re.DOTALL)
    assert found is not None
    chips = re.findall(r'<a class="chip" href="([^"]*)" aria-pressed="(\w+)".*?>(.*?)</a>', found[1], re.DOTALL)
    return {
        " ".join(re.sub(r"<[^>]+>", " ", words).split()): (html.unescape(url), pressed == "true")
        for url, pressed, words in chips
    }


def tiles_of(page: str) -> dict[str, str]:
    """The figure of the weeks together of each verdict tile, by its title."""
    found = re.findall(r'<h4>(.*?)</h4>\s*<p class="tile-figure">(.*?)</p>', page)
    return {html.unescape(title): html.unescape(figure) for title, figure in found}


def test_the_chips_set_the_category_of_the_tiles_and_keep_the_project(reviews_client: TestClient) -> None:
    every = reviews_client.get("/reviews").text
    assert chips_of(every) == {
        "all 2": ("/reviews", True),
        "code 1": ("/reviews?category=code", False),
        "test code 0": ("/reviews?category=test+code", False),
        "instruction document 0": ("/reviews?category=instruction+document", False),
        "design document 0": ("/reviews?category=design+document", False),
        "other prose 1": ("/reviews?category=other+prose", False),
    }
    # No attribution row is kept, so the week of the two merges lacks their usage rows, and the cost
    # tiles cover the three other weeks.
    assert tiles_of(every) == {
        "cost of stage E per merged PR": "-",
        "cost per serious finding": "-",
        "accepted share": "50%",
        "PRs with a second round": "50%",
        "escapes per 100 merged PRs": "50.0",
    }
    assert every.count("over the 3 of 4 weeks that kept the usage rows of every PR") == 2
    assert f"by week: - · - · - · {NOT_KEPT}" in every
    code = reviews_client.get("/reviews", params={"category": "code"}).text
    assert chips_of(code)["code 1"] == ("/reviews?category=code", True)
    assert tiles_of(code)["accepted share"] == "100%"
    assert tiles_of(code)["PRs with a second round"] == "100%"
    assert tiles_of(code)["escapes per 100 merged PRs"] == "0.0"
    design = tiles_of(reviews_client.get("/reviews", params={"category": "design document"}).text)
    assert design["accepted share"] == design["escapes per 100 merged PRs"] == "-"
    assert browser_tooltips_of(every) == []
    assert '<script src="/static/hint.js' in every
    assert reviews_client.get("/api/reviews/passes").json()["passes"] >= 1
    # Without the add-on `insights`, no panel follows the tiles.
    assert 'aria-label="Triage"' not in every


@pytest.mark.usefixtures("reviews_widget")
def test_a_project_whose_configuration_fails_shows_its_problem_and_the_other_project_its_tiles(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    broken = make_repository(tmp_path / "gadget", None)
    (broken / "yesmerge.toml").write_text("[project\n")
    with open_database() as connection:
        add_project(connection, "acme/gadget", broken)
    server_with_both = dashboard_client(server.create_app())
    every = server_with_both.get("/reviews", params={"category": "code"}).text
    problems = re.findall(r'<p class="error-line">(.*?)</p>', every)
    assert [problem.split(":")[0] for problem in problems] == ["acme/gadget"]
    assert project_list_of(every) == (
        {
            "all projects": "/reviews?category=code",
            "acme/gadget": "/reviews?project=acme%2Fgadget&category=code",
            "acme/widget": "/reviews?project=acme%2Fwidget&category=code",
        },
        "all projects",
    )
    chosen = server_with_both.get("/reviews", params={"project": "acme/widget"}).text
    assert re.findall(r'<p class="error-line">', chosen) == []
    assert tiles_of(chosen)["accepted share"] == "50%"
    assert server_with_both.get("/reviews", params={"project": "acme/other"}).status_code == 404
    assert server_with_both.get("/reviews", params={"category": "poetry"}).status_code == 422


def test_a_merge_commit_that_the_checkout_lacks_after_a_fetch_shows_the_project_problem(
    reviews_widget: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched: list[tuple[Path, str]] = []

    def fetch(folder: Path, branch: str, timeout: float) -> None:
        fetched.append((folder, branch))

    monkeypatch.setattr(origin_git, "fetch", fetch)
    with open_database() as connection:
        write_merged_pr(connection, 4, "0" * 40)
    page = dashboard_client(server.create_app()).get("/reviews").text
    assert fetched == [(reviews_widget, "main")]
    assert re.findall(r'<p class="error-line">(.*?)</p>', page) == [
        "acme/widget: after a fetch, the primary checkout still lacks 1 of the 3 merge commits of the weeks"
    ]
    assert tiles_of(page)["accepted share"] == "-"


def test_a_tile_line_scales_to_its_highest_week_skips_an_empty_week_and_marks_a_filling_week() -> None:
    weeks = tuple(week_from(date(2026, 10, 4) + timedelta(weeks=n)) for n in range(TILE_WEEKS))

    def noon_of(week_number: int) -> datetime:
        return datetime.combine(weeks[week_number].first + timedelta(days=1), time(12)).astimezone()

    findings = [
        TileFinding(at=noon_of(1), category="code", decision="fixed", serious=False),
        TileFinding(at=noon_of(3), category="code", decision="escalated", serious=False),
        TileFinding(at=noon_of(3), category="code", decision="gate-1", serious=False),
    ]
    prs = [
        TilePr(merged_at=noon_of(n), categories=frozenset(), review_rounds=1, escape_classes=(), stage_e_usage={})
        for n in (0, 1)
    ]
    # Week 0 ended 15 days before the read, and week 1 ended 8 days before it, so only week 1 still fills.
    read_at = datetime.combine(weeks[0].report_day + timedelta(days=15), time(12)).astimezone()
    view = ReviewsView(weeks=weeks, projects=(), problems=(), read_at=read_at)
    cards = {card.tile.title: card for card in tile_cards(view, TileFacts(findings=findings, prs=prs), "")}
    # The share of 100% tops the line and the share of 50% sits half way; weeks 0 and 2 hold no finding.
    assert cards["accepted share"].polyline == "41.3,4.0 116.0,16.0"
    # Every value is 0%, so the line lies on the bottom.
    assert cards["PRs with a second round"].polyline == "4.0,28.0 41.3,28.0"
    assert [point.filling for point in cards["escapes per 100 merged PRs"].points] == [False, True]
    assert [point.filling for point in cards["accepted share"].points] == [False, False]
