"""The text of a brief as the detail pane shows it. A brief is the model response that ended with a
session's last turn-end line, written in markdown for a reader. The pane renders the markdown with
raw HTML escaped and unsafe link targets dropped, and makes a link of every bare address, in a brief
and in a turn-end line alike. A list right under a line of text renders as a list, as it does in the
terminal, and a brief written before stop messages stopped ending with the output of `yesmerge
inbox` shows without that output."""

import re
from xml.etree.ElementTree import Element

import markdown
from markdown.inlinepatterns import InlineProcessor
from markdown.preprocessors import Preprocessor
from markdown.treeprocessors import Treeprocessor
from markupsafe import Markup, escape

#: The link and image targets a rendered brief keeps. A target with any other scheme, such as
#: `javascript:`, is dropped.
_SAFE_TARGETS = ("http://", "https://", "mailto:", "#", "/")
#: The most characters of a brief's one-line summary. The detail pane holds the whole text.
_LINE_LENGTH = 160
_MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MARKDOWN_MARKS = re.compile(r"(\*\*|__|`+|^#{1,6}\s+|^>\s+)", re.MULTILINE)
#: A bare http or https address, up to the first space, quote or closing bracket. The address never
#: ends in punctuation, so a comma or a full stop after it stays in the sentence.
_BARE_ADDRESS = r"https?://[^\s<>\"'`)\]]*[^\s<>\"'`)\].,;:!?]"
#: The line that opens a bullet or a numbered item.
_LIST_LINE = re.compile(r"^(?:[-*+]|\d+[.)])\s")
#: The fenced block of `yesmerge inbox` output at the end of a brief, before the turn-end line. The output
#: opens with `<owner>/<repo>: `. A block that quotes the same output earlier in a brief stays.
_INBOX_BLOCK = re.compile(
    r"^```[^\n]*\n[\w.-]+/[\w.-]+: (?:\d+ (?:PR|item)\(s\) |nothing waits for you)(?:[^`]|`(?!``))*^```[ \t]*\n?"
    r"(?=\s*(?:^GATE:[^\n]*\s*)?\Z)",
    re.MULTILINE,
)
#: The priority that runs a preprocessor after the fenced blocks are set aside, so a code block stays as it is.
_AFTER_FENCED_BLOCKS = 15


def brief_html(text: str) -> Markup:
    renderer = markdown.Markdown(extensions=["fenced_code", "tables", "sane_lists"])
    renderer.preprocessors.deregister("html_block")
    renderer.preprocessors.register(_BlankLineBeforeList(renderer), "blank_line_before_list", _AFTER_FENCED_BLOCKS)
    renderer.inlinePatterns.deregister("html")
    renderer.inlinePatterns.register(_BareAddressLink(_BARE_ADDRESS, renderer), "bare_address_link", 5)
    renderer.treeprocessors.register(_DropUnsafeTargets(renderer), "drop_unsafe_targets", 0)
    return Markup(renderer.convert(_INBOX_BLOCK.sub("", text)))  # noqa: S704 -- raw HTML is escaped and unsafe targets dropped above


def linked_text(text: str) -> Markup:
    """Plain text, escaped, with every bare http or https address made a link."""
    return Markup(  # noqa: S704 -- the text is escaped first, and the address admits no quote or bracket
        re.sub(_BARE_ADDRESS, lambda match: _link(match[0]), str(escape(text)))
    )


def plain_line(text: str) -> str:
    """One line of readable text from markdown: a link keeps its words, the marks of bold, code, a
    heading and a quote go, the spaces collapse, and a long line stops at a word."""
    flat = " ".join(_MARKDOWN_MARKS.sub("", _MARKDOWN_LINK.sub(r"\1", text)).split())
    return flat if len(flat) <= _LINE_LENGTH else f"{flat[:_LINE_LENGTH].rsplit(' ', 1)[0]}…"


def _link(address: str) -> str:
    return f'<a href="{address}" target="_blank" rel="noopener">{address}</a>'


class _BlankLineBeforeList(Preprocessor):
    """Puts a blank line between a line of text and the list right under it. Markdown starts a list only
    after a blank line, and without one the items join the text above them in one paragraph."""

    def run(self, lines: list[str]) -> list[str]:
        spaced: list[str] = []
        for line in lines:
            if spaced and _LIST_LINE.match(line) and _is_text_line(spaced[-1]):
                spaced.append("")
            spaced.append(line)
        return spaced


def _is_text_line(line: str) -> bool:
    """A line of a paragraph at the left margin. An indented line may continue a list item."""
    return bool(line) and not line[0].isspace() and not _LIST_LINE.match(line)


class _DropUnsafeTargets(Treeprocessor):
    """Drops each link and image target outside `_SAFE_TARGETS`, and opens every kept link in a new tab,
    so the board stays where it was."""

    def run(self, root: Element) -> None:
        for element in root.iter():
            for attribute in ("href", "src"):
                target = element.get(attribute)
                if target is not None and not target.strip().lower().startswith(_SAFE_TARGETS):
                    del element.attrib[attribute]
            if element.tag == "a" and element.get("href"):
                element.set("target", "_blank")
                element.set("rel", "noopener")


class _BareAddressLink(InlineProcessor):
    """A bare address becomes a link. An address inside a code span or a link stays as it is."""

    #: Markdown runs a pattern again inside the link an earlier pattern built, unless it names `a` here.
    ANCESTOR_EXCLUDES = ("a",)

    def handleMatch(self, m: re.Match[str], data: str) -> tuple[Element, int, int]:  # noqa: N802 -- markdown's name
        del data
        link = Element("a", {"href": m[0]})
        link.text = m[0]
        return link, m.start(0), m.end(0)
