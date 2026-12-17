"""The intake line of a PR body: its first non-blank line, which names the PR's intake tier, and at
tier human the item of the human list that decided the tier. At tier auto a note after the tier is
optional."""

import re

from yesmerge.domain.human_list import EffectiveList
from yesmerge.domain.tiers import numbered_quote, quoted_item, quotes, worded_items
from yesmerge.models import YesMergeError
from yesmerge.models.tier_changes import Tier
from yesmerge.models.work import Intake

#: `Tier: X` anywhere on the line, so a `[Claude]` prefix or emphasis around it is fine.
_TIER_ON_LINE = re.compile(r"\btier:\s*(auto|human)\b", re.IGNORECASE)
#: The tier that each word of `_TIER_ON_LINE` names, in lower case.
_TIER_OF_WORD: dict[str, Tier] = {"auto": "auto", "human": "human"}
_NAMES_NO_TIER = "the first line of the PR body names no tier; it opens `Tier: auto` or `Tier: human — …`"
#: What stands between the tier of an intake line and the rest of the line: the dash, and emphasis.
_AFTER_THE_TIER = " *`—–-:"


def first_line(body: str) -> str:
    """The first non-blank line of a PR body, stripped: the intake line."""
    return next((text.strip() for text in body.splitlines() if text.strip()), "")


def intake_of_line(line: str, human_list: EffectiveList) -> Intake:
    """The intake that the intake line of a PR body gives: the tier that the line names, and the rest
    of the line as the criterion. Refuses a line that the gate's check `intake_line` fails at that
    tier, with the effective list `human_list`."""
    named = _TIER_ON_LINE.search(line)
    if named is None:
        raise YesMergeError(_NAMES_NO_TIER)
    tier = _tier_of(named)
    after_the_tier = line[named.end() :]
    problem = _list_item_problem(after_the_tier, tier, human_list)
    if problem is not None:
        raise YesMergeError(problem)
    return Intake(tier=tier, criterion=after_the_tier.lstrip(_AFTER_THE_TIER))


def intake_problem(line: str, intake: Tier, human_list: EffectiveList) -> str | None:
    """Why the intake line fails for a PR of the intake tier, or None when the line names that tier,
    and at tier human its item of the effective list `human_list`, at any value of the item."""
    named = _TIER_ON_LINE.search(line)
    if named is None:
        return _NAMES_NO_TIER
    if _tier_of(named) != intake:
        return (
            f"the first line says tier {_tier_of(named)}, and the work item's first tier is {intake}; fix the PR body, or "
            "move the tier with `yesmerge tier demote` or `yesmerge tier promote`"
        )
    return _list_item_problem(line[named.end() :], intake, human_list)


def _tier_of(named: re.Match[str]) -> Tier:
    """The tier of a match of `_TIER_ON_LINE`."""
    return _TIER_OF_WORD[named[1].lower()]


def _list_item_problem(after_the_tier: str, tier: Tier, human_list: EffectiveList) -> str | None:
    """Why the rest of the line after the tier lacks the list item of a tier-human PR, or None. A
    tier-auto PR needs nothing after the tier."""
    if tier == "auto":
        return None
    if quoted_item(after_the_tier, human_list) is None:
        return (
            "a tier-human PR's first line names the item of the tier-human list that decided it as "
            f'`list item N: "<the item>"`: one of {"; ".join(item.words for item in human_list.items)}'
        )
    return _number_and_quote_problem(after_the_tier, human_list)


def _number_and_quote_problem(after_the_tier: str, human_list: EffectiveList) -> str | None:
    """Why the quote right after `list item N` does not hold the words of item N, or None. The gate
    counts the number, and the human reads the quote."""
    cited = numbered_quote(after_the_tier)
    if cited is None:
        return None
    item = human_list.item(cited.number)
    if item is not None and quotes(cited.words, item.words):
        return None
    numbered = "which the list does not hold" if item is None else f'"{item.words}"'
    worded = " and ".join(f'item {found.number}, "{found.words}"' for found in worded_items(cited.words, human_list))
    return (
        f'a tier-human PR\'s first line names list item {cited.number}, {numbered}, and quotes "{cited.words}", '
        f'the words of {worded or "no item"}. Quote the words of the numbered item: `list item N: "<the item>"`'
    )
