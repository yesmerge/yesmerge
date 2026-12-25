"""The built-in items of the tier-human list: one row per item, which every other place reads. The
effective list of one project, from the rows, the machine config and the project's `yesmerge.toml`."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from yesmerge.models import YesMergeError
from yesmerge.models.human_list import FIRST_OWN_NUMBER, HumanTiers, ItemValue
from yesmerge.project import TiersSection

#: What a yes on an issue does with an item: covers it when the yes names no item, covers it only
#: when the yes names it, or never covers it.
IssueCoverage = Literal["by default", "when named", "never"]


@dataclass(frozen=True)
class ListItem:
    """One built-in item of the tier-human list. `words` are the words that a tier line quotes,
    `switch` says whether a project may set the item to `auto`, and `default` is its value when no
    file sets it."""

    number: int
    key: str
    words: str
    switch: bool
    default: ItemValue
    issue_coverage: IssueCoverage


BUILT_IN_ITEMS: tuple[ListItem, ...] = (
    ListItem(1, "ui_changes", "significant changes in the UI", True, "human", "by default"),
    ListItem(2, "llm_prompts", "LLM prompts and model choices", True, "human", "by default"),
    ListItem(3, "spend", "spend", True, "human", "by default"),
    ListItem(
        4,
        "design_specs",
        "a design spec that meets a condition of the stop for the human at stage B",
        True,
        "human",
        "never",
    ),
    ListItem(
        5,
        "migrations",
        "schema migrations, backfills and other one-off writes to production data",
        True,
        "human",
        "by default",
    ),
    ListItem(6, "destructive_operations", "destructive or irreversible operations", True, "human", "when named"),
    ListItem(7, "secrets", "the value of a secret sent to a new place", True, "human", "when named"),
    ListItem(8, "process_documents", "the process documents", False, "human", "by default"),
    ListItem(
        9,
        "disagreements",
        "a disagreement between two sources that survives verification",
        False,
        "human",
        "never",
    ),
    ListItem(10, "demotions", "anything demoted out of auto", False, "human", "never"),
    ListItem(11, "binary_files", "a binary file", True, "human", "by default"),
)
_ITEM_OF_KEY = {item.key: item for item in BUILT_IN_ITEMS}
#: The trigger `contradiction` of item 10 as a row, so that its switch reads as the switch of an item
#: does. The row is no item of the list: no tier line quotes its words.
CONTRADICTIONS = ListItem(
    _ITEM_OF_KEY["demotions"].number,
    "contradictions",
    "a PR of another session that makes the opposite choice",
    True,
    "human",
    _ITEM_OF_KEY["demotions"].issue_coverage,
)


def built_in_item(key: str) -> ListItem:
    """The built-in item of `key`. An unknown key raises `KeyError`."""
    return _ITEM_OF_KEY[key]


#: Where the value of an item of the effective list comes from.
ValueSource = Literal["built-in", "your file", "yesmerge.toml"]


@dataclass(frozen=True)
class EffectiveItem:
    """One item of the effective list. `source` says which file set the value, or, for an own item,
    which file holds the item. `has_words` is False only for an own item with paths only, whose words
    YesMerge builds from the paths, so that no agent judges them. `issue_coverage` is None for an own
    item, which every yes on an issue that covers an item covers."""

    number: int
    words: str
    value: ItemValue
    source: ValueSource
    switch: bool
    paths: tuple[str, ...]
    has_words: bool
    issue_coverage: IssueCoverage | None

    @property
    def own(self) -> bool:
        return self.number >= FIRST_OWN_NUMBER


@dataclass(frozen=True)
class EffectiveList:
    """The items of the tier-human list with their values for one project, ordered by number, and
    the value of the trigger `contradiction` of item 10."""

    items: tuple[EffectiveItem, ...]
    contradictions: EffectiveItem

    def item(self, number: int) -> EffectiveItem | None:
        """The item of `number`. None when the list holds no such item."""
        return next((item for item in self.items if item.number == number), None)

    def at_human(self, key: str) -> bool:
        """Whether the built-in item of `key` is at `human`. An unknown key raises `KeyError`."""
        item = self.item(built_in_item(key).number)
        return item is not None and item.value == "human"

    def human_items(self) -> tuple[EffectiveItem, ...]:
        """The items at `human`, which hold a PR that matches them for the human's yes."""
        return tuple(item for item in self.items if item.value == "human")

    def path_items(self) -> tuple[EffectiveItem, ...]:
        """The own items with paths, which the gate checks against the changed files of a PR."""
        return tuple(item for item in self.items if item.paths)


def effective_list(machine: HumanTiers, project: TiersSection) -> EffectiveList:
    """The effective list of a project. The project's switch wins over the machine's switch, which
    wins over the row's default. An own number that both files define raises `YesMergeError`,
    because a choice of one of the two items would drop the stop of the other."""
    both = sorted(machine.own.keys() & project.human.own.keys())
    if both:
        numbers = ", ".join(map(str, both))
        raise YesMergeError(
            f"the machine config and yesmerge.toml both define the own tier-human items {numbers}; "
            "give each own item a number that one file only uses"
        )
    own = [*_own_items(machine, "your file"), *_own_items(project.human, "yesmerge.toml")]
    built_in = [_built_in(row, machine, project.human) for row in BUILT_IN_ITEMS]
    return EffectiveList(
        tuple(sorted([*built_in, *own], key=lambda item: item.number)),
        _built_in(CONTRADICTIONS, machine, project.human),
    )


def _built_in(row: ListItem, machine: HumanTiers, project: HumanTiers) -> EffectiveItem:
    """The item of a built-in row, at the value of the first file that sets its switch."""
    value, source = _switch_value(row, machine, project)
    return EffectiveItem(row.number, row.words, value, source, row.switch, (), True, row.issue_coverage)


def _switch_value(row: ListItem, machine: HumanTiers, project: HumanTiers) -> tuple[ItemValue, ValueSource]:
    """The value of a built-in row and the file that sets it: the project's switch, then the
    machine's switch, then the row's default. A row without a switch always takes its default."""
    if not row.switch:
        return row.default, "built-in"
    files: tuple[tuple[HumanTiers, ValueSource], ...] = ((project, "yesmerge.toml"), (machine, "your file"))
    for tiers, source in files:
        value = tiers.switch(row.key)
        if value is not None:
            return value, source
    return row.default, "built-in"


def _own_items(tiers: HumanTiers, source: ValueSource) -> Iterator[EffectiveItem]:
    for number, own in tiers.own.items():
        has_words = own.words is not None
        yield EffectiveItem(number, own.quoted_words, "human", source, False, tuple(own.paths), has_words, None)
