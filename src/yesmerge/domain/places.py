"""A place of a process document of this release that a message to the human links: the document
itself, a heading, a stage, a step of a stage, a paragraph with a bold lead, a row of a table or an
entry of a *Terms* section. `yesmerge standards link` prints the markdown link of each place that a
name names. `process_documents` is the one list of the process documents that the places and the
checks of the documents read."""

import re
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from yesmerge.domain.glossary import DOCUMENT_FOLDERS, PACKAGE, package_documents, term_entries
from yesmerge.domain.instruction_text import HEADING, normalized_title, prose_lines
from yesmerge.models import FrozenModel
from yesmerge.names import TOOL_NAME

#: The package's folder below a checkout of YesMerge's repository.
PACKAGE_BELOW_CHECKOUT = Path("src") / TOOL_NAME
#: The folder below a checkout of YesMerge's repository that holds the skills. The package's folder
#: `skills` is a link to it, which git and GitHub show as one file.
SKILLS_BELOW_CHECKOUT = Path("plugin") / "skills"
#: The pattern of each prompt of each add-on below a checkout of the maintainer's private repository,
#: whose checks run `scripts/check_sentence_words.py` on these prompts.
ADDON_PROMPTS_BELOW_CHECKOUT = "addons/*/src/*/prompts/**/*.md"
#: The ref of a GitHub file URL that names the repository's default branch.
DEFAULT_BRANCH_REF = "HEAD"
_SKILL_FILE = "SKILL.md"
_STAGE_NAME = re.compile(r"^stage ([A-G])(?: step (\d+))?$", re.IGNORECASE)
_STEP = re.compile(r"^(\d+)\.\s")
_BOLD_LEAD = re.compile(r"^(?:[-*]\s+|\d+\.\s+)?\*\*(.+?)\*\*")
#: The first cell of a table row other than the separator row below the header.
_ROW = re.compile(r"^\|\s*([^|\s:-][^|]*?)\s*\|")
_MARKUP = re.compile(r"\*")
#: Each kind of line that a name names, with the pattern whose first group is the line's name and the
#: form of the link's text.
_LINE_KINDS: tuple[tuple[re.Pattern[str], Callable[[str], str]], ...] = (
    (HEADING, lambda title: f"*{_MARKUP.sub('', title)}*"),
    (_BOLD_LEAD, lambda lead: f"**{lead}**"),
    (_ROW, lambda cell: cell),
)


class Place(FrozenModel):
    """One place of a document that a name names."""

    #: The link's text, in the form that *Terms and names* of the writing standard gives the place's
    #: kind: `*Title*` for a heading, `stage B step 6` for a step, `**Promotion.**` for a paragraph, the
    #: first cell of a row, or the term of an entry.
    text: str
    #: The document's path below a checkout of YesMerge's repository, such as
    #: `src/yesmerge/standards/writing-standards.md`.
    document: str
    #: The number of the place's line, counted from 1.
    line: int


class RemoteDocuments(FrozenModel):
    """The documents on GitHub that a link names."""

    #: The repository, as `<owner>/<name>`.
    repository: str
    #: The ref at which the link opens the file, such as the commit of the installed release, whose
    #: lines the places hold, `DEFAULT_BRANCH_REF`, or the branch of a checkout.
    ref: str


def process_documents(package: Path = PACKAGE) -> list[Path]:
    """Each document of `package_documents` below `package`, then each prompt of each add-on, in reading
    order. The add-on prompts are those of the checkout of YesMerge's repository that holds `package`.
    A package outside such a checkout, such as the installed package of a release, adds no prompt."""
    checkout = _checkout_of(package)
    addon_prompts = [] if checkout is None else sorted(checkout.glob(ADDON_PROMPTS_BELOW_CHECKOUT))
    return [*package_documents(package), *addon_prompts]


def _checkout_of(package: Path) -> Path | None:
    """The top folder of the checkout of YesMerge's repository whose package folder is `package`; None
    when `package` lies in no such checkout."""
    if package.parts[-len(PACKAGE_BELOW_CHECKOUT.parts) :] != PACKAGE_BELOW_CHECKOUT.parts:
        return None
    return package.parents[len(PACKAGE_BELOW_CHECKOUT.parts) - 1]


def _document_below_checkout(path: Path, package: Path) -> str:
    """The path below a checkout of YesMerge's repository of the process document at `path`, a document of
    `process_documents(package)`."""
    if path.is_relative_to(package):
        return path_below_checkout(path.relative_to(package).as_posix()).as_posix()
    checkout = _checkout_of(package)
    if checkout is None:
        raise ValueError(f"{path} lies outside the package {package}, which lies in no checkout")
    return path.relative_to(checkout).as_posix()


def places(name: str, package: Path = PACKAGE) -> tuple[Place, ...]:
    """Each place of the process documents of `package` that `name` names, in reading order: the first line
    of a document whose file name, or whose skill's folder name, is `name`, a heading whose title is
    `name`, the section of a stage that a name of the form `stage B` names, the step of a stage that
    a name of the form `stage B step 6` names, a paragraph whose bold lead is `name`, a row of a table
    whose first cell is `name`, or an entry of a *Terms* section whose term is `name`. A title, a
    lead, a cell and a term match `name` as `normalized_title` reads both: without markup, the stage
    letter, a trailing parenthesis, the closing period and case. A term also matches `name` without a
    leading "the "."""
    found = list[Place]()
    for path in process_documents(package):
        document = _document_below_checkout(path, package)
        if text := _file_text(path, name):
            found.append(Place(text=text, document=document, line=1))
        lines = prose_lines(path.read_text(encoding="utf-8"))
        found += [Place(text=text, document=document, line=line) for text, line in _places_of(lines, name)]
    return tuple(found)


def _file_text(path: Path, name: str) -> str | None:
    """The link's text when `name` names the document at `path`: the skill's name as the writing
    standard names a skill when the document is a skill's `SKILL.md`, else the file's name in a code
    span; None when `name` names another file."""
    if path.name == _SKILL_FILE and name == path.parent.name:
        return f"the `{name}` skill"
    return f"`{name}`" if name == path.name else None


def _places_of(lines: Sequence[str], name: str) -> Iterator[tuple[str, int]]:
    """The text and the line of each place of the document of `lines` that `name` names."""
    if stage := _STAGE_NAME.match(name):
        step = stage.group(2)
        yield from _stage_places(lines, stage.group(1).upper(), None if step is None else int(step))
        return
    wanted = normalized_title(name)
    for number, line in enumerate(lines, start=1):
        for pattern, text in _LINE_KINDS:
            if (match := pattern.match(line)) and normalized_title(match.group(1)) == wanted:
                yield text(match.group(1)), number
    for entry in term_entries(lines):
        if normalized_title(entry.term) == wanted.removeprefix("the "):
            yield entry.term, entry.line


def _stage_places(lines: Sequence[str], stage: str, step: int | None) -> Iterator[tuple[str, int]]:
    """The text and the line of each section of `lines` whose heading starts with the letter of `stage`
    and a period, or, with `step`, of step `step` of each such section. A section ends at the next
    heading."""
    inside = False
    for number, line in enumerate(lines, start=1):
        if heading := HEADING.match(line):
            inside = heading.group(1).startswith(f"{stage}. ")
            if inside and step is None:
                yield f"stage {stage}", number
        elif inside and step is not None and (item := _STEP.match(line)) and int(item.group(1)) == step:
            yield f"stage {stage} step {step}", number


def path_below_checkout(document: str) -> Path:
    """The path below a checkout of YesMerge's repository of `document`, a path below the package's
    folder, such as `plugin/skills/escape-line/SKILL.md` for `skills/escape-line/SKILL.md`."""
    folder, _, below = document.partition("/")
    return SKILLS_BELOW_CHECKOUT / below if folder == "skills" else PACKAGE_BELOW_CHECKOUT / document


def checkout_package(checkout: Path | None) -> Path | None:
    """The package folder below `checkout`, a checkout of YesMerge's repository, when the folder holds
    the documents of the package; None for no checkout and for a checkout of another repository."""
    if checkout is None:
        return None
    package = checkout / PACKAGE_BELOW_CHECKOUT
    return package if all((package / folder).is_dir() for folder in DOCUMENT_FOLDERS) else None


class Checkout(FrozenModel):
    """A checkout of YesMerge's repository, such as a worktree, whose documents hold the places."""

    #: The checkout's top folder.
    top_folder: Path
    #: The top folder of the primary checkout, from which the desktop app opens a relative link.
    primary_checkout: Path
    #: The checkout's documents on GitHub: the repository at the checkout's branch, or at its commit
    #: when the checkout's HEAD is detached.
    on_github: RemoteDocuments


def markdown_link(place: Place, checkout: Checkout | None, release: RemoteDocuments) -> str:
    """The markdown link of `place`, read from the documents of `checkout`. When the primary checkout
    holds the same document, the link holds the document's path below the checkout and the line, which
    the desktop app opens. When the primary checkout holds another text of the document or lacks the
    document, the link holds the document of the checkout's branch on GitHub. Without a checkout, the
    link holds the document of `release` on GitHub."""
    path = place.document
    if checkout is None:
        return _github_link(place, path, release)
    if _primary_checkout_differs(checkout, path):
        return _github_link(place, path, checkout.on_github)
    return f"[{place.text}]({path}:{place.line})"


def _primary_checkout_differs(checkout: Checkout, path: str) -> bool:
    """Whether the file at `path` below the primary checkout is missing or holds other bytes than the
    file at `path` below `checkout`."""
    opened = checkout.primary_checkout / path
    return not opened.is_file() or opened.read_bytes() != (checkout.top_folder / path).read_bytes()


def _github_link(place: Place, path: str, documents: RemoteDocuments) -> str:
    """The markdown link of `place` to the file at `path` of `documents` on GitHub."""
    return f"[{place.text}](https://github.com/{documents.repository}/blob/{documents.ref}/{path}#L{place.line})"
