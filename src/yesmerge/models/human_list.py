"""The schema of `[tiers.human]`, the switches and the own items of the tier-human list, which the
machine config and a project's `yesmerge.toml` share."""

import re
import string
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BeforeValidator, Field, model_validator

from yesmerge.models.toml_file import ConfigTable, Text

#: The value of an item: the PR waits for the human's yes, or merges without it.
ItemValue = Literal["human", "auto"]
#: The lowest number of an own item, the number after the last built-in item.
FIRST_OWN_NUMBER = 12
#: The quotation marks that the words of an own item may not hold, because a tier line quotes the
#: words between quotation marks.
QUOTATION_MARKS = frozenset('"“”')
#: The key of an own item: a number in plain digits, without a leading zero.
_PLAIN_NUMBER = re.compile(r"[1-9][0-9]*")


def _plain_number(key: object) -> object:
    """Refuse a key that is not plain digits without a leading zero, such as `012`. Pydantic turns
    both `012` and `12` into the number 12, and the second item would then replace the first."""
    if isinstance(key, str) and not _PLAIN_NUMBER.fullmatch(key):
        raise ValueError("the number of an own item is plain digits without a leading zero")
    return key


def _is_quotable(words: str) -> bool:
    """Whether the words end with no punctuation mark, because the tier check matches whole words, and
    hold no quotation mark, because the tier line puts the words in quotation marks."""
    return words[-1] not in string.punctuation and not QUOTATION_MARKS & set(words)


def _quotable_words(words: str) -> str:
    if not _is_quotable(words):
        raise ValueError("the words of an own item end with a letter or a digit, and hold no quotation mark")
    return words


class OwnItem(ConfigTable):
    """`[tiers.human.own.<number>]`, an item that the human adds to the tier-human list. An own
    item has no value: it always holds a PR that matches it for the human's yes. It holds words,
    paths or both."""

    #: One sentence, which the agent judges. None for an item with paths only.
    words: Annotated[Text, AfterValidator(_quotable_words)] | None = None
    #: Path prefixes, relative to the repository's top folder. Without paths, the agent judges the item.
    paths: list[Text] = []

    @model_validator(mode="after")
    def _words_or_paths(self) -> Self:
        if self.words is None and not self.paths:
            raise ValueError("an own item holds words, paths or both")
        if self.words is None and not _is_quotable(self.quoted_words):
            raise ValueError(f'the paths give no words that a tier line can quote: "{self.quoted_words}"; add words')
        return self

    @property
    def quoted_words(self) -> str:
        """The words that the tier line of a PR quotes: the item's words, or for an item with paths
        only, words built from its paths, such as "a change under src/billing"."""
        if self.words is not None:
            return self.words
        return "a change under " + " or ".join(path.rstrip("/") for path in self.paths)


class HumanTiers(ConfigTable):
    """`[tiers.human]`: one switch per built-in item that has one, by the item's key, the switch of
    the trigger `contradiction` of item 10, and the own items. An unset switch leaves the value to the
    next file, or to its default."""

    ui_changes: ItemValue | None = None
    llm_prompts: ItemValue | None = None
    spend: ItemValue | None = None
    design_specs: ItemValue | None = None
    migrations: ItemValue | None = None
    destructive_operations: ItemValue | None = None
    secrets: ItemValue | None = None
    binary_files: ItemValue | None = None
    #: At `auto`, the answers `keep this choice` and `take the other choice` of the challenger at the signal
    #: `contradiction` keep the tier of the PR.
    contradictions: ItemValue | None = None
    #: The own items by their number, such as `[tiers.human.own.12]`.
    own: dict[Annotated[int, BeforeValidator(_plain_number), Field(ge=FIRST_OWN_NUMBER)], OwnItem] = {}

    def switch(self, key: str) -> ItemValue | None:
        """The value that this file sets for the switch `key`, such as the key of a built-in item.
        None when the file leaves it unset. A key without a switch raises `AttributeError`."""
        value: ItemValue | None = getattr(self, key)
        return value
