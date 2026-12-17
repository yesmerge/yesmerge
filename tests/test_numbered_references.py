"""Each reference by number, such as "stage C step 2" or "item 8 of the tier-human list", names the
target that `numbered_references.txt` records for the reference. A target is a numbered step of a
stage or a built-in item of the tier-human list, and the lock file holds its first words. The words
of a built-in item come from `BUILT_IN_ITEMS` of `yesmerge.domain.human_list`.

A step or an item inserted above a target gives the reference a new target. The test then fails with
the old and the new target side by side, and with each place that names the reference. The writer
checks each of those places, and then writes the new targets into the lock file by hand in the same
PR. Only the forms "stage X step N" and "item N" of the tier-human list are read."""

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pytest
from test_instruction_documents import Document, documents, sentences

from yesmerge.domain.human_list import BUILT_IN_ITEMS
from yesmerge.domain.instruction_text import prose_lines

SOURCE = Path(__file__).parent.parent / "src" / "yesmerge"
LOCK = Path(__file__).parent / "numbered_references.txt"
# The number of words of a target that the lock file holds.
TARGET_WORDS = 8
CYCLE_STANDARD = SOURCE / "standards" / "cycle-standards.md"
# The section of the cycle standard in which "item N" names an item of the tier-human list.
TIER_SECTION_HEADING = "## Task tiers"
TIER_LIST_NAME = "tier-human list"

_STAGE_STEP = re.compile(r"\bstage ([A-G]) step (\d+)(?:\.(\d+))?\b", re.IGNORECASE)
_ITEM = re.compile(r"\bitem (\d+)\b", re.IGNORECASE)
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_NUMBERED = re.compile(r"^(\s*)(\d+)\.\s+(.*)$")
_LIST_MARKER = re.compile(r"^\s*(?:[-*]|\d+\.)\s")


@dataclass(frozen=True)
class Reference:
    key: str
    # The stage of a step, and None for an item of the tier-human list.
    stage: str | None
    numbers: tuple[int, ...]
    place: str


class UnresolvedReferenceError(LookupError):
    """A reference names a step or an item that its document does not hold."""


# --- Targets -----------------------------------------------------------------------------------------


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _first_list(lines: Sequence[str]) -> list[list[str]]:
    """Each item of the first numbered list of `lines`, in order, as the item's lines. A list whose
    numbers do not run 1, 2, 3 in order raises, because an item's number and its place disagree."""
    opening = next((index for index, line in enumerate(lines) if _NUMBERED.match(line)), None)
    if opening is None:
        return []
    indent = _indent(lines[opening])
    items = list[list[str]]()
    current = list[str]()
    for line in lines[opening:]:
        match = _NUMBERED.match(line)
        if match and len(match.group(1)) == indent:
            if int(match.group(2)) != len(items) + 1:
                raise UnresolvedReferenceError(f"item {len(items) + 1} of the list is numbered {match.group(2)}")
            current = [match.group(3)]
            items.append(current)
        elif line.strip() and _indent(line) <= indent:
            break
        else:
            current.append(line)
    return items


def numbered_item(lines: Sequence[str], numbers: tuple[int, ...]) -> str:
    """The first words of the item that `numbers` names in the first numbered list of `lines`, such as
    (2,) for item 2, and (2, 1) for item 1 of the first list nested in item 2."""
    items = _first_list(lines)
    if not 1 <= numbers[0] <= len(items):
        raise UnresolvedReferenceError(f"the list holds no item {numbers[0]}")
    item = items[numbers[0] - 1]
    if len(numbers) > 1:
        return numbered_item(item[1:], numbers[1:])
    own = [item[0]]
    for line in item[1:]:
        if not line.strip() or _LIST_MARKER.match(line):
            break
        own.append(line)
    return " ".join(" ".join(own).split()[:TARGET_WORDS])


def _section(document: Document, heading: str) -> list[str]:
    """The lines of `document` below the heading line `heading`, up to the next heading."""
    lines = list(document.lines)
    start = lines.index(heading) + 1
    end = next((index for index in range(start, len(lines)) if _HEADING.match(lines[index])), len(lines))
    return lines[start:end]


@cache
def stage_steps(stage: str) -> list[str]:
    """The lines of the section that holds the numbered steps of `stage`, such as *C. Implementation* of
    the cycle standard, or *B. The steps of stage B* of the `writing-design-specs` skill. A section of
    the stage that holds no numbered step, such as *B. Design spec and plan* of the cycle standard, owns
    no step."""
    owners = [
        (document, line)
        for document in documents()
        for line in document.lines
        if (match := _HEADING.match(line))
        and match.group(1).startswith(f"{stage}. ")
        and any(_NUMBERED.match(step) for step in _section(document, line))
    ]
    if len(owners) != 1:
        raise UnresolvedReferenceError(f"stage {stage} has {len(owners)} sections")
    document, heading = owners[0]
    return _section(document, heading)


def built_in_item(numbers: tuple[int, ...]) -> str:
    """The first words of the built-in item of the tier-human list that `numbers` names, such as (2,)."""
    item = next((row for row in BUILT_IN_ITEMS if (row.number,) == numbers), None)
    if item is None:
        raise UnresolvedReferenceError(f"the tier-human list holds no built-in item {numbers[0]}")
    return " ".join(item.words.split()[:TARGET_WORDS])


def target(reference: Reference) -> str:
    if reference.stage is None:
        return built_in_item(reference.numbers)
    return numbered_item(stage_steps(reference.stage), reference.numbers)


def resolve(found: dict[str, list[Reference]]) -> tuple[dict[str, str], list[str]]:
    """The target of each reference of `found`, and one line for each reference that names no target,
    with the places that name the reference."""
    targets = dict[str, str]()
    unresolved = list[str]()
    for key, named in found.items():
        try:
            targets[key] = target(named[0])
        except UnresolvedReferenceError as error:
            unresolved.append(f"{key}: {error}; named at {', '.join(reference.place for reference in named)}")
    return targets, unresolved


# --- References --------------------------------------------------------------------------------------


def _tier_section_lines(document: Document) -> range:
    """The line numbers of *Task tiers* when `document` is the cycle standard, and no line otherwise."""
    if document.path != CYCLE_STANDARD:
        return range(0)
    start = document.lines.index(TIER_SECTION_HEADING) + 1
    return range(start, start + len(_section(document, TIER_SECTION_HEADING)) + 1)


def references(document: Document) -> list[Reference]:
    """Each "stage X step N" of `document`, and each "item N" that names an item of the tier-human
    list. An "item N" names that list when its sentence says "tier-human list" or stands in *Task
    tiers* of the cycle standard. Any other "item N" raises, because no lock knows its list."""
    found = list[Reference]()
    for sentence in sentences(document):
        place = document.place(sentence.line)
        for match in _STAGE_STEP.finditer(sentence.text):
            numbers = tuple(int(number) for number in match.groups()[1:] if number)
            step = ".".join(str(number) for number in numbers)
            stage = match.group(1).upper()
            found.append(Reference(f"stage {stage} step {step}", stage, numbers, place))
        for match in _ITEM.finditer(sentence.text):
            if TIER_LIST_NAME not in sentence.text.casefold() and sentence.line not in _tier_section_lines(document):
                raise UnresolvedReferenceError(f"{place}: item {match.group(1)} names no known list")
            found.append(
                Reference(f"item {match.group(1)} of the {TIER_LIST_NAME}", None, (int(match.group(1)),), place)
            )
    return found


@cache
def all_references() -> dict[str, list[Reference]]:
    by_key = defaultdict[str, list[Reference]](list)
    for document in documents():
        for reference in references(document):
            by_key[reference.key].append(reference)
    return dict(by_key)


# --- The lock file -----------------------------------------------------------------------------------


def lock_text(targets: dict[str, str]) -> str:
    return "".join(f"{key}: {targets[key]}\n" for key in sorted(targets))


def _read_lock() -> dict[str, str]:
    return {key: target for key, _, target in (line.partition(": ") for line in LOCK.read_text().splitlines())}


def lock_changes(locked: dict[str, str], current: dict[str, str], places: dict[str, list[str]]) -> list[str]:
    """One line per reference whose target differs between `locked` and `current`, with the places that
    name the reference."""
    changes = list[str]()
    for key in sorted(locked.keys() | current.keys()):
        old, new = locked.get(key), current.get(key)
        if old == new:
            continue
        where = ", ".join(places.get(key, [])) or "no place any more"
        changes.append(f"{key}: was {old!r}, is now {new!r}; named at {where}")
    return changes


# --- Tests -------------------------------------------------------------------------------------------


def test_each_numbered_reference_names_its_locked_target() -> None:
    found = all_references()
    current, unresolved = resolve(found)
    assert not unresolved, (
        "Each reference below names no target, for the reason after its key. When the reason names the list "
        "or the sections of a stage, fix that list or those headings. Otherwise fix each place that names the "
        "reference:\n" + "\n".join(unresolved)
    )
    expected = lock_text(current)
    changes = lock_changes(
        _read_lock(), current, {key: [reference.place for reference in named] for key, named in found.items()}
    )
    assert LOCK.read_text() == expected, (
        "Check that each place below still means its new target, and fix each place that does not. Then "
        f"replace the text of {LOCK.name} with the text after the blank line:\n"
        + "\n".join(changes)
        + "\n\n"
        + expected
    )


def _synthetic(text: str) -> Document:
    return Document(SOURCE / "synthetic.md", prose_lines(text))


STEPS = """\
1. Develop in the worktree,
   as the standards say.
2. Review the local diff:
   1. Fix each defect.
   2. File each other defect.
3. Open a PR.

   Never skip it.
"""


@pytest.mark.parametrize(
    ("numbers", "expected"),
    [
        ((1,), "Develop in the worktree, as the standards say."),
        ((2,), "Review the local diff:"),
        ((2, 2), "File each other defect."),
        ((3,), "Open a PR."),
    ],
)
def test_a_numbered_item_reads_its_own_first_words(numbers: tuple[int, ...], expected: str) -> None:
    assert numbered_item(STEPS.splitlines(), numbers) == expected


@pytest.mark.parametrize("numbers", [(4,), (1, 1), (2, 3)])
def test_a_missing_item_raises(numbers: tuple[int, ...]) -> None:
    with pytest.raises(UnresolvedReferenceError):
        numbered_item(STEPS.splitlines(), numbers)


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        (["1. One.", "1. Two."], "item 2 of the list is numbered 1"),
        (["1. One.", "3. Three."], "item 2 of the list is numbered 3"),
    ],
)
def test_a_list_numbered_out_of_order_raises(lines: list[str], message: str) -> None:
    with pytest.raises(UnresolvedReferenceError, match=message):
        numbered_item(lines, (1,))


def test_a_stage_without_a_section_raises() -> None:
    with pytest.raises(UnresolvedReferenceError, match="stage Z has 0 sections"):
        stage_steps("Z")


def test_a_deleted_target_names_the_reason_and_the_places() -> None:
    named = [Reference("stage C step 99", "C", (99,), "a.md:1"), Reference("stage C step 99", "C", (99,), "b.md:2")]
    assert resolve({"stage C step 99": named}) == (
        {},
        ["stage C step 99: the list holds no item 99; named at a.md:1, b.md:2"],
    )


@pytest.mark.parametrize(
    ("text", "unresolved"),
    [
        ("## Task tiers\n\nSee item 2.\n\n## Next\n\nText.\n", False),
        ("## Task tiers\n\nText.\n\n## Next\n\nSee item 2.\n", True),
    ],
)
def test_an_item_of_task_tiers_names_the_tier_human_list(text: str, unresolved: bool) -> None:
    document = Document(CYCLE_STANDARD, prose_lines(text))
    if unresolved:
        with pytest.raises(UnresolvedReferenceError, match="item 2 names no known list"):
            references(document)
    else:
        assert [reference.key for reference in references(document)] == ["item 2 of the tier-human list"]


def test_the_first_words_stop_at_eight() -> None:
    assert numbered_item(["1. one two three four five six seven eight nine"], (1,)) == (
        "one two three four five six seven eight"
    )


def test_a_reference_reads_across_a_line_break_and_in_any_case() -> None:
    text = "# Real\n\nAs Stage b\nstep 4 says.\n\nAs stage C step 2.1 says, and item 3 of the tier-human list.\n"
    assert [(reference.key, reference.numbers, reference.place) for reference in references(_synthetic(text))] == [
        ("stage B step 4", (4,), "src/yesmerge/synthetic.md:3"),
        ("stage C step 2.1", (2, 1), "src/yesmerge/synthetic.md:6"),
        ("item 3 of the tier-human list", (3,), "src/yesmerge/synthetic.md:6"),
    ]


def test_an_item_of_an_unknown_list_raises() -> None:
    with pytest.raises(UnresolvedReferenceError, match="item 2 names no known list"):
        references(_synthetic("# Real\n\nSee item 2 of the checklist.\n"))


def test_a_changed_target_shows_old_new_and_places() -> None:
    changes = lock_changes(
        {"stage C step 2": "Review the diff", "stage C step 9": "Gone"},
        {"stage C step 2": "Open a PR", "stage C step 3": "Review the diff"},
        {"stage C step 2": ["a.md:3", "b.md:7"], "stage C step 3": ["c.md:1"]},
    )
    assert changes == [
        "stage C step 2: was 'Review the diff', is now 'Open a PR'; named at a.md:3, b.md:7",
        "stage C step 3: was None, is now 'Review the diff'; named at c.md:1",
        "stage C step 9: was 'Gone', is now None; named at no place any more",
    ]
