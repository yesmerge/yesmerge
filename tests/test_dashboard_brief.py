"""The markdown of a brief, a turn-end line and a plain line, as the dashboard renders them."""

from datetime import UTC, datetime

import pytest

from yesmerge.cli.board import _inbox_text  # pyright: ignore[reportPrivateUsage]
from yesmerge.dashboard.brief import brief_html, linked_text
from yesmerge.domain.markdown import plain_line
from yesmerge.models.board import InboxRow, NeedsYouRow


def test_a_brief_renders_markdown_with_raw_html_escaped_and_unsafe_targets_dropped() -> None:
    html = str(brief_html("**Decide.** See [the page](https://example.com), [x](javascript:alert(1)) and <b>raw</b>."))
    assert "<strong>Decide.</strong>" in html
    assert '<a href="https://example.com" rel="noopener" target="_blank">the page</a>' in html
    assert "<a>x</a>" in html
    assert "javascript" not in html
    assert "&lt;b&gt;raw&lt;/b&gt;" in html


@pytest.mark.parametrize(
    ("markdown", "html"),
    [
        (
            "**Options:**\n1. **Keep.** A.\n2. Change.",
            "<p><strong>Options:</strong></p>\n<ol>\n<li><strong>Keep.</strong> A.</li>",
        ),
        ("It carries:\n- a page\n- a plan", "<p>It carries:</p>\n<ul>\n<li>a page</li>\n<li>a plan</li>\n</ul>"),
        ("- one\n  more\n- two", "<ul>\n<li>one\n  more</li>\n<li>two</li>\n</ul>"),
        ("```\ntext\n- not a list\n```", "<pre><code>text\n- not a list\n</code></pre>"),
    ],
)
def test_a_list_right_under_a_line_of_text_renders_as_a_list(markdown: str, html: str) -> None:
    assert html in str(brief_html(markdown))


_APPROVED_ROW = InboxRow(
    pr=7, branch="add-page", title="Add a page", tier="human", head="abc", waiting_since=datetime.now(UTC)
)


_DECISION_ITEM = NeedsYouRow(
    kind="decision",
    ask="Decide",
    branch="backlog/8",
    pr=None,
    tier=None,
    held=False,
    blocks=0,
    waiting_since=datetime.now(UTC),
    text="Pick A or B.",
)


@pytest.mark.parametrize(
    ("asks", "approved"), [((), ()), ((), (_APPROVED_ROW,)), ((_DECISION_ITEM,), ())], ids=["empty", "approved", "ask"]
)
def test_a_brief_drops_the_output_of_yesmerge_inbox(
    asks: tuple[NeedsYouRow, ...], approved: tuple[InboxRow, ...]
) -> None:
    inbox = _inbox_text("acme/widget", asks, approved, datetime.now(UTC))
    evidence = "```\nacme/widget: 9 PR(s) waiting for your yes\n```"
    brief = f"**Evidence:**\n\n{evidence}\n\n**Read-back:** I merge.\n\n```\n{inbox}\n```\n\nGATE: decision"
    html = str(brief_html(brief))
    assert inbox.splitlines()[0] not in html
    assert "acme/widget: 9 PR(s) waiting for your yes" in html
    assert "<strong>Read-back:</strong> I merge." in html
    assert "GATE: decision" in html


@pytest.mark.parametrize(
    "address", ["[https://a.example/9](https://a.example/9)", "<https://a.example/9>", "https://a.example/9"]
)
def test_each_form_of_an_address_makes_one_link(address: str) -> None:
    assert str(brief_html(f"see {address}")).count("<a ") == 1


@pytest.mark.parametrize(
    ("text", "linked"),
    [
        (
            "GATE: waiting for https://github.com/a/b/pull/9.",
            'GATE: waiting for <a href="https://github.com/a/b/pull/9" target="_blank" rel="noopener">https://github.com/a/b/pull/9</a>.',
        ),
        ("a <b> tag", "a &lt;b&gt; tag"),
    ],
)
def test_a_turn_end_line_links_each_bare_address(text: str, linked: str) -> None:
    assert str(linked_text(text)) == linked


@pytest.mark.parametrize(
    ("markdown", "line"),
    [
        ("## Decide\n\n**Pick** [A](https://a.example) or `B`.", "Decide Pick A or B."),
        ("word " * 40, f"{'word ' * 31}word…"),
    ],
)
def test_a_plain_line_keeps_the_words_of_markdown(markdown: str, line: str) -> None:
    assert plain_line(markdown) == line
