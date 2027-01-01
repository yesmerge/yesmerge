"""The scene of the website's demo still gives the states that `website/index.html` explains."""

import re
from pathlib import Path

import pytest
import website_demo
from starlette.testclient import TestClient

from yesmerge.dashboard import server


@pytest.fixture
def demo_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("YESMERGE_DB", str(tmp_path / "demo.db"))
    for name, fake in website_demo.prepare(tmp_path).items():
        monkeypatch.setattr(server, name, fake)
    return TestClient(server.create_app(), base_url="http://127.0.0.1")


def test_the_plan_of_the_demo_shows_the_five_states_of_the_page(demo_client: TestClient) -> None:
    page = demo_client.get("/board?group_by=plan").text
    row = r'<tr class="task-row.*?data-branch="backlog/(\d+)".*?class="status status-[\w-]+"[^>]*>([^<]+)<'
    rows = re.findall(row, page, re.DOTALL)
    states = {
        "121": "Done",
        "122": "Merged · checking",
        "123": "Approve",
        "124": "Running",
        "125": "Blocked",
        "126": "Blocked",
    }
    assert dict(rows).items() >= states.items()


def test_the_usage_tab_of_the_demo_shows_a_chart(demo_client: TestClient) -> None:
    assert 'class="usage-chart"' in demo_client.get("/usage").text
