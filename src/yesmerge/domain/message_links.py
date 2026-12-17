"""The markdown links of a message that lead nowhere in the Claude app. The app opens a link to a
web address as it is. The app resolves a link to a file against the session's folder, the primary
checkout of the repository: a relative path below that folder, or an absolute path inside it. The
app expands no `~`, and opens no file that lies outside the session's folder. `yesmerge links
check` and the Stop hook read a message through this module."""

import re
from pathlib import Path

from yesmerge.domain.instruction_text import prose_lines
from yesmerge.models import FrozenModel

#: A markdown link or image: the text in brackets, then the target in parentheses, in angle brackets
#: or up to the first blank, with an optional title after the target.
_LINK = re.compile(r"!?\[[^\]]*\]\(\s*(?:<(?P<bracketed>[^>]*)>|(?P<bare>[^)\s]*))(?:\s+\"[^\"]*\")?\s*\)")
#: A code span, whose text the app shows as code, with no link.
_CODE_SPAN = re.compile(r"`[^`]*`")
#: A target that names a web address, a mail address or another scheme, which the app opens as it is.
_ADDRESS = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]*://|mailto:)")
#: The line number that ends the path of a target, such as `:54` of `docs/architecture.md:54`.
_LINE_SUFFIX = re.compile(r":(?P<line>\d+)$")
_HOME_PREFIX = "~"
_FRAGMENT = "#"


class DeadLink(FrozenModel):
    """One link of a message that leads nowhere in the Claude app."""

    #: The line of the message that holds the link, counted from 1.
    line: int
    #: The link as the message writes it, such as `[the plan](docs/plans/plan.md:12)`.
    link: str
    #: Why the link leads nowhere, such as "no such file in /repo".
    reason: str

    def text(self) -> str:
        """The line number, the link and the reason, as `yesmerge links check` and the Stop hook
        name the link."""
        return f"{self.line}: {self.link} leads nowhere in the Claude app: {self.reason}"


def dead_links(message: str, session_folder: Path) -> tuple[DeadLink, ...]:
    """Each link of `message` that leads nowhere when the app resolves the link against
    `session_folder`, in the order of the message. A link inside a fenced code block or a code span
    is no link, because the app shows the text as code. A code span in the text of a link stays in
    the link that the result names."""
    found = list[DeadLink]()
    for number, line in enumerate(prose_lines(message), start=1):
        masked = _CODE_SPAN.sub(lambda span: " " * len(span[0]), line)
        for match in _LINK.finditer(masked):
            target = match["bracketed"] if match["bracketed"] is not None else match["bare"]
            reason = _dead_reason(target, session_folder)
            if reason is not None:
                found.append(DeadLink(line=number, link=line[match.start() : match.end()], reason=reason))
    return tuple(found)


def _dead_reason(target: str, session_folder: Path) -> str | None:
    """Why the app opens nothing at `target`, or None when the target opens: a web address, a place in
    the message such as `#terms`, or a file inside `session_folder` that holds the line that the
    target names."""
    if not target or _ADDRESS.match(target) or target.startswith(_FRAGMENT):
        return None
    path_text = target.split(_FRAGMENT, 1)[0]
    if path_text.startswith(_HOME_PREFIX):
        return "the app does not expand ~; link the file on GitHub or by its path in the primary checkout"
    line_suffix = _LINE_SUFFIX.search(path_text)
    if line_suffix is not None:
        path_text = path_text[: line_suffix.start()]
    path = Path(session_folder, path_text).resolve()
    if not path.is_relative_to(session_folder.resolve()):
        return f"the file lies outside the session's folder {session_folder}"
    if not path.exists():
        return f"no such file in {session_folder}; a file only on a branch needs a GitHub link to the branch"
    if line_suffix is None or not path.is_file():
        return None
    return _line_reason(path, int(line_suffix["line"]))


def _line_reason(path: Path, line: int) -> str | None:
    """Why the file at `path` holds no line `line`, or None when it holds the line."""
    content = path.read_bytes()
    line_count = content.count(b"\n") + (0 if content.endswith(b"\n") or not content else 1)
    if 1 <= line <= line_count:
        return None
    return f"the file has no line {line}, because it has {line_count} lines"
