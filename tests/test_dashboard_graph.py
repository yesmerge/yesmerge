"""The columns of a band of the Graph view, by the arrows between its cards, the lanes of the arrows that
skip a column, and the one backlog band of several projects."""

import pytest

from yesmerge.dashboard.graph import Band, Card, Edge, in_columns, in_lanes, joined_backlog


def backlog_band(repo: str, columns: list[list[str]], loose: list[str]) -> Band:
    return Band(
        key=f"backlog:{repo}",
        title=f"Backlog of {repo}",
        subtitle="",
        columns=tuple(tuple(Card(node=node) for node in column) for column in columns),
        loose=tuple(Card(node=node) for node in loose),
    )


def test_the_backlogs_of_two_projects_share_one_band_and_each_card_of_the_second_names_its_project() -> None:
    first = backlog_band("acme/widget", [["a1"], ["a2"]], ["a3"])
    second = backlog_band("acme/gadget", [["b1"]], ["b2"])
    (band,) = joined_backlog([("acme/widget", first), ("acme/gadget", second)])
    assert band.title == "Backlog of acme/widget and acme/gadget"
    assert [[(card.node, card.project) for card in column] for column in band.columns] == [
        [("a1", ""), ("b1", "gadget")],
        [("a2", "")],
    ]
    assert [(card.node, card.project) for card in band.loose] == [("a3", ""), ("b2", "gadget")]
    assert joined_backlog([("acme/widget", first)]) == [first]


@pytest.mark.parametrize(
    ("arrows", "expected"),
    [
        pytest.param([("a", "b"), ("b", "c")], [["a", "d"], ["b"], ["c"]], id="a-chain"),
        pytest.param([("a", "c"), ("b", "c"), ("a", "b")], [["a", "d"], ["b"], ["c"]], id="the-longest-chain-places"),
        pytest.param([("a", "b"), ("b", "a")], [["b", "c", "d"], ["a"]], id="a-loop-still-draws"),
        pytest.param([("x", "b")], [["a", "b", "c", "d"]], id="an-arrow-from-another-band-places-nothing"),
    ],
)
def test_a_card_stands_one_column_right_of_the_rightmost_card_it_waits_on(
    arrows: list[tuple[str, str]], expected: list[list[str]]
) -> None:
    cards = [Card(node=node) for node in "abcd"]
    edges = [Edge(source=source, target=target, kind="dependency") for source, target in arrows]
    assert [[card.node for card in column] for column in in_columns(cards, edges)] == expected


@pytest.mark.parametrize(
    ("arrows", "expected_lanes"),
    [
        pytest.param([("a", "b"), ("b", "c")], [None, None], id="neighbouring-columns-need-no-lane"),
        pytest.param([("a", "b"), ("b", "c"), ("a", "c")], [None, None, 0], id="an-arrow-that-skips-a-column"),
        pytest.param([("a", "c"), ("a", "d"), ("b", "d")], [0, 1, 2], id="each-skip-of-a-band-has-its-own-lane"),
        pytest.param([("c", "a"), ("a", "x")], [None, None], id="a-backward-arrow-or-another-band-needs-no-lane"),
    ],
)
def test_an_arrow_that_skips_a_column_of_its_band_runs_in_a_lane_of_its_own(
    arrows: list[tuple[str, str]], expected_lanes: list[int | None]
) -> None:
    """Band one holds the columns a, b, c and d, and band two the columns x and y. Each lane of band one
    holds one arrow, so the band has as many lanes as it has arrows with a lane."""
    one = backlog_band("acme/one", [["a"], ["b"], ["c"], ["d"]], [])
    two = backlog_band("acme/two", [["x"], ["y"]], [])
    edges = [Edge(source=source, target=target, kind="dependency") for source, target in arrows]
    bands, laned = in_lanes([one, two], edges)
    assert [edge.lane for edge in laned] == expected_lanes
    assert [band.lanes for band in bands] == [sum(lane is not None for lane in expected_lanes), 0]
