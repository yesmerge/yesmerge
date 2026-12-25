"""The tier rules: the tier each label shows, the intake that a tier label gives, the moves that
`yesmerge tier` refuses, and what a PR's tier labels show beside the work item's tier. Also the
human list and the documentation-only rule of the development-cycle standard, which the gate
reads."""

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from itertools import groupby
from pathlib import PurePosixPath
from typing import Literal, get_args

from yesmerge.domain.direction import (
    CHALLENGER,
    CONTRADICTION,
    PROTECTED_CHANGE,
    SMALL_CHANGE_CHECK,
    answer_words,
    run_name,
    stored_list_item,
)
from yesmerge.domain.guard.paths import has_path_prefix
from yesmerge.domain.human_list import EffectiveItem, EffectiveList, ListItem, built_in_item
from yesmerge.domain.protected_paths import ProtectedChanges
from yesmerge.models.challenges import Answer, Challenge, PullRequestSignal, protected_key
from yesmerge.models.github import TIER_LABEL_PREFIX, ChangedFile
from yesmerge.models.tier_changes import (
    LIST_ITEM_TRIGGER,
    Tier,
    TierChange,
    TierMoveKind,
    TierState,
    WorkItemTierChange,
)
from yesmerge.models.work import Intake
from yesmerge.project import ChecksSection

TIER_OF_LABEL: dict[str, Tier] = {f"{TIER_LABEL_PREFIX}{tier}": tier for tier in get_args(Tier)}
#: The cause of an intake copied from a tier label, as the sweep's adoption writes it, followed by
#: the PR or the issue that carried the label.
COPIED_INTAKE = "imported from the tier label of "
#: What a PR's tier labels show beside the work item's tier: that tier alone, or else a more
#: attended tier, or else only less attended tiers or none.
LabelsShow = Literal["the tier", "more attention", "less attention"]


#: The item of the human list that the reason of a spec PR's demotion quotes.
SPEC_ITEM = built_in_item("design_specs").words
#: The item of the human list that holds a PR with a migration file, which the tier check names.
_MIGRATIONS = built_in_item("migrations")
#: The item of the human list that holds a PR with a binary file, which the gate's checkpoint names.
BINARY_ITEM = built_in_item("binary_files").words
#: The item of the human list that holds a PR with a protected path, which `tier_reason` gives for
#: the checkpoint's demotion.
_PROCESS_DOCUMENTS = built_in_item("process_documents")
#: The item of the human list, a disagreement between two sources that survives verification, on which
#: the answer `ask the human` of the challenger at the signal `contradiction` demotes the PR.
_DISAGREEMENTS = built_in_item("disagreements")
#: The start of the reason of each demotion that `yesmerge complexity checkpoint` makes on a protected
#: path that no small change covers.
CHECKPOINT_REASON_PREFIX = "yesmerge complexity checkpoint: "
#: A documentation-only PR adds, modifies or removes only `.md` files under this folder.
DOCUMENTATION_FOLDER = PurePosixPath("docs")
#: The folders of YesMerge's checkout that hold the standards and the skills. A PR that adds, modifies
#: or removes only `.md` files under them changes instruction text, which skips stage D.
INSTRUCTION_TEXT_FOLDERS = (PurePosixPath("src/yesmerge/standards"), PurePosixPath("plugin/skills"))
_DOCUMENTATION_STATUSES = frozenset({"added", "modified", "removed"})


class UntieredError(Exception):
    """Why a branch or a PR has no intake tier."""


def tier_label(tier: Tier) -> str:
    return f"{TIER_LABEL_PREFIX}{tier}"


#: An item of the human list cited by its number, such as `list item 8`.
_NUMBERED_ITEM = re.compile(r"\blist item\s*(\d+)\b", re.IGNORECASE)


def quoted_item(text: str, human_list: EffectiveList) -> EffectiveItem | None:
    """The item of the effective list `human_list` that `text` cites by its number or holds as whole
    words, or None. Case, emphasis and spacing are not words."""
    numbered = _NUMBERED_ITEM.search(text)
    cited = None if numbered is None else human_list.item(int(numbered[1]))
    return cited or next(iter(worded_items(text, human_list)), None)


#: `list item N` and the quote right after it, such as `list item 8: "the process documents"`. The
#: quote may open with two marks, such as "`spend`".
_NUMBERED_QUOTE = re.compile(r"\blist item\s*(\d+)[\s:*—–-]*[\"“`]+([^\"”`]+)[\"”`]", re.IGNORECASE)


@dataclass(frozen=True)
class NumberedQuote:
    """The number that `list item N` cites and the words of the quote right after it."""

    number: int
    words: str


def numbered_quote(text: str) -> NumberedQuote | None:
    """The number and the quote of `list item N: "<the item>"` in `text`, or None when no quote follows
    the number."""
    found = _NUMBERED_QUOTE.search(text)
    return None if found is None else NumberedQuote(number=int(found[1]), words=found[2])


def worded_items(text: str, human_list: EffectiveList) -> tuple[EffectiveItem, ...]:
    """The items of the effective list `human_list` that `text` holds as whole words, in the list's order."""
    return tuple(item for item in human_list.items if quotes(text, item.words))


#: The item of the human list on which a stored answer at a signal demotes the PR: `not small` at
#: the signal `protected-change`, and `ask the human` at the signal `contradiction`.
_ITEM_OF_ANSWER: dict[tuple[PullRequestSignal, Answer], ListItem] = {
    (PROTECTED_CHANGE, "change"): _PROCESS_DOCUMENTS,
    (CONTRADICTION, "change"): _DISAGREEMENTS,
}
#: The start of the reason of each tier move that `yesmerge challenge pr` makes.
CHALLENGE_REASON_PREFIX = "yesmerge challenge pr: "
#: The reason of a tier move that a stored answer of the challenger or of the small-change check
#: made, with the answer's id, and the item of the human list that the move names, if any. A row from
#: before 2026-11-20 names the small-change check "the challenger".
_ANSWER_REASON = re.compile(
    rf"^{re.escape(CHALLENGE_REASON_PREFIX)}(?:{re.escape(CHALLENGER)}|{re.escape(SMALL_CHANGE_CHECK)}) answered .+, "
    r"answer (\d+)(?:, list item \d+: \".+\")?$"
)


def answer_reason_words(signal: PullRequestSignal, answer: Answer, answer_id: int) -> str:
    """The words after the prefix of a tier move that the stored answer `answer_id` made at `signal`.
    The words quote the item of `_ITEM_OF_ANSWER` as a tier line does when the answer demotes the PR
    on an item."""
    words = f"{run_name(signal)} answered {answer_words(signal, answer)}, answer {answer_id}"
    item = _ITEM_OF_ANSWER.get((signal, answer))
    return words if item is None else f'{words}, list item {item.number}: "{item.words}"'


def moving_answer(reason: str) -> int | None:
    """The id of the stored answer that made the tier move of `reason`, or None when no stored answer
    made the move, such as a demotion by an agent or a challenger that did not run."""
    found = _ANSWER_REASON.match(reason)
    return None if found is None else int(found.group(1))


def quotes(text: str, item: str) -> bool:
    """Whether `text` holds the item as whole words. Case, emphasis and spacing are not words."""
    return re.search(rf"\b{re.escape(_words(item))}\b", _words(text)) is not None


def _words(text: str) -> str:
    return " ".join(text.replace("*", "").replace("`", "").split()).casefold()


def labelled_tiers(labels: Iterable[str]) -> set[Tier]:
    """The tiers that the tier labels among `labels` show."""
    return {TIER_OF_LABEL[label] for label in labels if label in TIER_OF_LABEL}


def labelled_auto(labels: Iterable[str]) -> bool:
    """Whether the one tier label among `labels` is auto."""
    return labelled_tiers(labels) == {"auto"}


def tier_labels_text(labels: Iterable[str]) -> str:
    """The tier labels among `labels`, sorted and separated by commas, or `no tier label`."""
    return ", ".join(map(tier_label, sorted(labelled_tiers(labels)))) or "no tier label"


def intake_of_labels(labels: Iterable[str], source: str) -> Intake:
    """The intake that the one tier label of `source`, a PR or an issue, gives."""
    tiers = labelled_tiers(labels)
    if len(tiers) != 1:
        raise UntieredError(f"{source} carries {tier_labels_text(labels)}")
    (tier,) = tiers
    return Intake(tier=tier, criterion=f"{COPIED_INTAKE}{source}")


def attention(tier: Tier) -> int:
    """How much of the human's attention a tier asks for: auto the least, human the most."""
    return get_args(Tier).index(tier)


def labels_show(labels: Iterable[str], tier: Tier) -> LabelsShow:
    """What the tier labels among `labels` show beside `tier`."""
    shown = labelled_tiers(labels)
    if shown == {tier}:
        return "the tier"
    if any(attention(shown_tier) > attention(tier) for shown_tier in shown):
        return "more attention"
    return "less attention"


def tier_state(pr: int | None, branch: str, rows: Sequence[TierChange]) -> TierState:
    """The tier of a work item from its rows, the intake first."""
    newest = rows[-1]
    return TierState(
        pr=pr,
        branch=branch,
        intake=rows[0].tier,
        tier=newest.tier,
        path=tuple(row.tier for row in rows),
        cause=newest.cause,
        reason=newest.reason,
    )


def tier_states(rows: Sequence[WorkItemTierChange]) -> list[TierState]:
    """The tier of each work item, from the rows of every work item, grouped by work item."""
    return [
        tier_state(item_rows[0].pr_number, item_rows[0].branch, item_rows)
        for item_rows in (list(group) for _, group in groupby(rows, key=lambda row: row.work_item_id))
    ]


def move_refusal(kind: TierMoveKind, path: Sequence[Tier], target: Tier) -> str | None:
    """Why `yesmerge tier` refuses to move a work item whose tiers were `path` to `target`, or None.
    A demotion moves toward more attention, and a promotion toward less. The human's set moves in
    any direction."""
    current = path[-1]
    if target == current:
        return f"the tier is {tier_label(current)} already"
    if kind == "demote" and attention(target) < attention(current):
        return f"{tier_label(target)} asks for less attention than {tier_label(current)}; a demotion asks for more"
    if kind == "promote" and attention(target) > attention(current):
        return f"{tier_label(target)} asks for more attention than {tier_label(current)}; a promotion asks for less"
    return None


@dataclass(frozen=True)
class PromotionFacts:
    """What a promotion reads beside the tier rows: whether the human's newest ruling on the PR is a
    hold, and the ids of the rows of a demotion by the small-change check that the head clears, as
    `cleared_demotions` finds them."""

    held: bool
    cleared: frozenset[int] = frozenset()


def cleared_demotions(
    rows: Sequence[TierChange],
    answer_of: Callable[[int], Challenge],
    measure_head: Callable[[], ProtectedChanges | None],
) -> frozenset[int]:
    """The ids of the demotions among `rows` since the newest promotion that an answer of the
    small-change check made, and that the head clears. The head clears such a row when
    every protected change of the head is within the limits of a small change, and the head's
    protected texts differ from the texts that the answer read. `answer_of` reads a stored answer by
    its id. `measure_head` measures the head's protected changes, and runs only when `rows` hold such
    a row. A measure of None clears no row. The head never clears a row whose stored report names an
    item on its `ITEM:` line, because that item holds the PR at tier human at any size of the change.
    The reason of every such row from 2026-11-20 on quotes the item, so the rule reads
    the stored report."""
    answered_keys: dict[int, str | None] = {}
    for row in _demotions_since_the_newest_promotion(rows):
        answer_id = moving_answer(row.reason)
        answer = None if answer_id is None else answer_of(answer_id)
        if answer is not None and answer.signal == PROTECTED_CHANGE and stored_list_item(answer.report) is None:
            answered_keys[row.id] = answer.event_key
    if not answered_keys:
        return frozenset()
    head = measure_head()
    if head is None or head.large:
        return frozenset()
    head_key = protected_key(head.fingerprint)
    return frozenset(row_id for row_id, key in answered_keys.items() if key != head_key)


def promotion_refusal(rows: Sequence[TierChange], target: Tier, facts: PromotionFacts) -> str | None:
    """Why `yesmerge tier promote` refuses to move a work item whose tier rows are `rows`, the intake
    first, to `target`, or None. A promotion passes a demotion with the trigger `list-item` by an
    agent, because the PR's diff shows whether the item still holds. A promotion also passes each demotion that
    `facts` names as cleared by the head. The diff says nothing of a hold, of a demotion for
    `SPEC_ITEM`, which no path shows, or of a demotion on another trigger, such as a contradiction,
    another move by `yesmerge challenge pr` or the human's set. Only a demotion after the newest move
    toward less attention counts, because no promotion passed an older one."""
    refusal = move_refusal("promote", [row.tier for row in rows], target)
    if refusal is not None:
        return refusal
    if facts.held:
        return "the human holds the PR, and a promotion never passes the human's hold"
    blocker = next(
        (row.cause for row in _demotions_since_the_newest_promotion(rows) if not _the_diff_clears(row, facts.cleared)),
        None,
    )
    if blocker is not None:
        return (
            f"the tier was demoted by `{blocker}`, which the PR's diff cannot clear; a promotion past it is the "
            "human's, with `yesmerge tier set`"
        )
    return None


def _demotions_since_the_newest_promotion(rows: Sequence[TierChange]) -> Sequence[TierChange]:
    """The rows after the newest move toward less attention, or after the intake when no row moved
    that way. No promotion passed one of them."""
    newest = max(
        (index for index in range(1, len(rows)) if attention(rows[index].tier) < attention(rows[index - 1].tier)),
        default=0,
    )
    return rows[newest + 1 :]


def _the_diff_clears(demotion: TierChange, cleared: frozenset[int]) -> bool:
    """Whether the PR's diff can clear `demotion`: a demotion among `cleared`, or a demotion with the
    trigger `list-item` for an item other than `SPEC_ITEM` whose reason names no stored answer. Only
    the head clears the `not small` of the small-change check."""
    if demotion.id in cleared:
        return True
    by_agent = moving_answer(demotion.reason) is None
    return demotion.cause == LIST_ITEM_TRIGGER and by_agent and not quotes(demotion.reason, SPEC_ITEM)


@dataclass(frozen=True)
class DiffOnTheHumanList:
    """What a checkpoint finds in a PR's diff that may fall on the human list: the protected paths
    whose change is not small, as the gate describes them, or None, and the migration files while
    the item of migrations is at `human`."""

    protected: str | None
    migrations: Sequence[str]


@dataclass(frozen=True)
class TierReason:
    """What holds a PR at tier human: `source`, the PR's intake line, the reason of its newest
    demotion or the stored report of the small-change check, and the item of the effective list that
    `source` quotes, or None."""

    source: str
    item: EffectiveItem | None


def tier_reason(  # noqa: PLR0913 -- one model of the four would serve only this function
    newest: TierChange, intake_line: str, human_list: EffectiveList, cleared: frozenset[int] = frozenset()
) -> TierReason:
    """What holds a tier-human PR at tier human, with the item of the effective list `human_list`.
    When the work item's newest row `newest` is among the rows `cleared` that the head clears, the
    source is the stored report of the small-change check, whose `ITEM:` line names no item.
    When `newest` is the checkpoint's demotion on a protected path, the source is that demotion, on the
    own item whose number the reason cites, or else on the item of the process documents. When
    `newest` is any other `list-item` demotion, the source is the reason of the demotion. Otherwise the
    source is the PR's intake line `intake_line`."""
    if newest.id in cleared:
        return TierReason(f"the report of {run_name(PROTECTED_CHANGE)}", None)
    if newest.cause == LIST_ITEM_TRIGGER and newest.reason.startswith(CHECKPOINT_REASON_PREFIX):
        numbered = _NUMBERED_ITEM.search(newest.reason)
        number = _PROCESS_DOCUMENTS.number if numbered is None else int(numbered[1])
        return TierReason("the checkpoint's demotion on a protected path", human_list.item(number))
    if newest.cause == LIST_ITEM_TRIGGER:
        return TierReason("the reason of the demotion", quoted_item(newest.reason, human_list))
    return TierReason("the tier line", quoted_item(intake_line, human_list))


def tier_check(pr: int, reason: TierReason, diff: DiffOnTheHumanList) -> str:
    """What the tier check of tier-human PR `pr` prints: the item of the human list that `reason`
    quotes, then what `diff` holds. Tier human stands on a protected path, and the text asks for no
    comment. Otherwise the text asks the worker to name
    what matches the human list, the migration files among it, gives the promotion to run when the
    worker can name nothing, and forbids a second comment while the PR's diff still holds what the
    first comment names."""
    quoted = "quotes no item of the tier-human list" if reason.item is None else f'quotes "{reason.item.words}"'
    opening = f"tier check of #{pr}: {reason.source} {quoted}"
    if diff.protected is not None:
        return f"{opening}, and tier human stands: {diff.protected}\nWrite no `Tier check:` comment."
    lines = [f"{opening}, and YesMerge finds in the PR's diff no protected path that needs tier human"]
    if diff.migrations:
        lines.append(
            f"The PR carries the migration files {', '.join(diff.migrations)}. Item {_MIGRATIONS.number} of the "
            f'tier-human list, "{_MIGRATIONS.words}", matches each schema migration.'
        )
    lines.append(
        "Name in one PR comment that starts with `Tier check:` the file or the command of the PR's diff that matches "
        f"an item of the tier-human list. When you can name none, run: yesmerge tier promote {pr} --ground "
        'scope-reduced --reason "<what the diff changes, and why it matches no item of the tier-human list>". Write no '
        "second `Tier check:` comment while the PR's diff still holds the file or the command that the first one "
        "names."
    )
    return "\n".join(lines)


def is_documentation_only(files: Sequence[ChangedFile], checks: ChecksSection | None) -> bool:
    """Whether every changed file is an added, modified or removed `.md` file under
    `DOCUMENTATION_FOLDER`, outside the `tested_documents` of `checks`, the project's `[checks]`. A
    rename is none of the three, and a PR without files is not one. `checks` is None when the project
    has no `[checks]`."""
    tested_documents = () if checks is None else checks.tested_documents
    return _only_markdown_under(files, (DOCUMENTATION_FOLDER,)) and not any(
        has_path_prefix(file.path, tested_documents) for file in files
    )


def is_instruction_text_only(files: Sequence[ChangedFile]) -> bool:
    """Whether every changed file is an added, modified or removed `.md` file under a folder of
    `INSTRUCTION_TEXT_FOLDERS`. A rename is none of the three, and a PR without files is not one."""
    return _only_markdown_under(files, INSTRUCTION_TEXT_FOLDERS)


def _only_markdown_under(files: Sequence[ChangedFile], folders: Sequence[PurePosixPath]) -> bool:
    return bool(files) and all(
        file.status in _DOCUMENTATION_STATUSES
        and any(PurePosixPath(file.path).is_relative_to(folder) for folder in folders)
        and file.path.lower().endswith(".md")
        for file in files
    )


def documentation_only_detail(files: Sequence[ChangedFile]) -> str:
    """The words that name the files of a PR that `is_documentation_only` accepts."""
    return f"documentation-only, {len(files)} .md files under {DOCUMENTATION_FOLDER}/"
