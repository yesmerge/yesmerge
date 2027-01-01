"""The scene of the website's demo still gives the states that `website/index.html` explains."""

from pathlib import Path

import pytest
import website_demo
from dashboard_pages import STATUS_CELL, board_rows, by_branch, dashboard_client
from starlette.testclient import TestClient

from yesmerge.dashboard import server


@pytest.fixture
def demo_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("YESMERGE_DB", str(tmp_path / "demo.db"))
    for name, fake in website_demo.prepare(tmp_path).items():
        monkeypatch.setattr(server, name, fake)
    return dashboard_client(server.create_app())


@pytest.mark.parametrize(
    ("number", "status"),
    [
        (121, "Done"),
        (122, "Done"),
        (123, "Merged · checking"),
        (124, "Approve"),
        (125, "Running"),
        (126, "Running"),
        (127, "Blocked"),
    ],
)
def test_the_plan_of_the_demo_shows_the_states_of_the_page(demo_client: TestClient, number: int, status: str) -> None:
    rows = by_branch(board_rows(demo_client, group_by="plan"))
    assert rows[f"backlog/{number}"].cells[STATUS_CELL].startswith(status)


def test_the_usage_tab_of_the_demo_shows_a_chart(demo_client: TestClient) -> None:
    assert 'class="projection"' in demo_client.get("/usage").text
