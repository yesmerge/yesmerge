"""The feature reference `docs/features.md` gives each feature the same five parts, names only commands that
exist, and holds each section to which the README, the website and the reference itself link."""

import re
from pathlib import Path

import pytest
from test_setup_guide import command_defects, guide_commands

CHECKOUT = Path(__file__).parents[1]
FEATURES = CHECKOUT / "docs" / "features.md"
MANUAL = CHECKOUT / "docs" / "manual.md"
#: The parts of a feature's section, in their order.
PARTS = ["Why", "How it works", "You control", "Limits", "More"]
_HEADING = re.compile(r"^#{1,6} (.+)$", re.MULTILINE)
_PART = re.compile(r"^- \*\*(.+?)\*\*:", re.MULTILINE)
#: The section name after `features.md#` in a link of the README or of the website.
_LINK_TO_FEATURE = re.compile(r"docs/features\.md#([\w-]+)")
_LINK_INSIDE = re.compile(r"\]\(#([\w-]+)\)")
_LINK_TO_MANUAL = re.compile(r"\]\(manual\.md#([\w-]+)\)")


def anchor(heading: str) -> str:
    """The anchor that GitHub gives `heading`, such as `strangers-text` for `Strangers' text`."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


def anchors(document: Path) -> set[str]:
    return {anchor(heading) for heading in _HEADING.findall(document.read_text(encoding="utf-8"))}


def feature_sections() -> dict[str, str]:
    """The text of each feature's section by its heading."""
    sections = re.split(r"^### (.+)$", FEATURES.read_text(encoding="utf-8"), flags=re.MULTILINE)
    return dict(zip(sections[1::2], sections[2::2], strict=True))


@pytest.mark.parametrize(
    ("heading", "expected"),
    [("Gate", "gate"), ("Protection against strangers' text", "protection-against-strangers-text")],
)
def test_anchor_follows_github(heading: str, expected: str) -> None:
    assert anchor(heading) == expected


def test_each_feature_holds_the_five_parts() -> None:
    parts = {feature: _PART.findall(text) for feature, text in feature_sections().items()}
    assert parts and {feature: found for feature, found in parts.items() if found != PARTS} == {}


@pytest.mark.parametrize(
    ("source", "link", "target"),
    [
        ("README.md", _LINK_TO_FEATURE, FEATURES),
        ("website/index.html", _LINK_TO_FEATURE, FEATURES),
        ("docs/features.md", _LINK_INSIDE, FEATURES),
        ("docs/features.md", _LINK_TO_MANUAL, MANUAL),
    ],
)
def test_each_link_names_a_section(source: str, link: re.Pattern[str], target: Path) -> None:
    linked = set(link.findall((CHECKOUT / source).read_text(encoding="utf-8")))
    assert linked and linked - anchors(target) == set()


def test_the_table_of_stages_links_each_feature() -> None:
    table = FEATURES.read_text(encoding="utf-8").split("\n## ", 1)[0]
    assert {anchor(feature) for feature in feature_sections()} - set(_LINK_INSIDE.findall(table)) == set()


def test_each_command_of_the_reference_exists_in_the_parser() -> None:
    commands = guide_commands(FEATURES.read_text(encoding="utf-8"))
    assert commands and [defect for words in commands for defect in command_defects(words)] == []
