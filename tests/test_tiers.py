"""The tier of a work item: the rules, the store's refusals, the
`yesmerge tier` commands and the sweep's adoption and label repair. A fake stands in for GitHub."""

import json
import re
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import COMMENT_URL, FakeGithub, stored_answer
from runner_error_lines import runner_errors

from yesmerge import config
from yesmerge.cli import main
from yesmerge.cli import tier as tier_module
from yesmerge.cli.complexity_comments import Refreshed
from yesmerge.cli.direction_events import PullRequestRecords
from yesmerge.cli.doctor import process_document_lines
from yesmerge.domain.approvals import NAMED_ITEM_FLAGS
from yesmerge.domain.direction import ReportRefusedError
from yesmerge.domain.human_list import built_in_item, effective_list
from yesmerge.domain.protected_paths import OwnPaths, ProtectedChanges
from yesmerge.domain.tiers import (
    CHALLENGE_REASON_PREFIX,
    CHECKPOINT_REASON_PREFIX,
    SPEC_ITEM,
    DiffOnTheHumanList,
    LabelsShow,
    NumberedQuote,
    PromotionFacts,
    TierReason,
    answer_reason_words,
    cleared_demotions,
    labels_show,
    move_refusal,
    moving_answer,
    numbered_quote,
    promotion_refusal,
    quoted_item,
    tier_check,
    tier_reason,
    worded_items,
)
from yesmerge.models import YesMergeError
from yesmerge.models.challenges import Answer, Challenge, NewChallenge, PullRequestSignal
from yesmerge.models.github import Comment, PullRequest
from yesmerge.models.human_list import HumanTiers
from yesmerge.models.tier_changes import NewTierChange, Tier, TierChange, TierMoveKind
from yesmerge.models.work import Intake, NewWorkItem, WorkItem
from yesmerge.origins import github
from yesmerge.project import ProjectConfig, TiersSection
from yesmerge.store.challenges import add_challenge
from yesmerge.store.tier_changes import add_tier_change, tier_changes_of
from yesmerge.store.work import add_work_item, set_pr_number

pytestmark = pytest.mark.usefixtures("fake_github", "fake_claude", "claude_home")

CYCLE_STANDARD = Path(__file__).parents[1] / "src" / "yesmerge" / "standards" / "cycle-standards.md"
SPECS_SKILL = Path(__file__).parents[1] / "src" / "yesmerge" / "skills" / "writing-design-specs" / "SKILL.md"
#: The effective list of a project that sets no switch and adds no own item.
BUILT_IN_LIST = effective_list(HumanTiers(), TiersSection())


def test_the_writing_design_specs_skill_quotes_the_spec_item_in_the_tier_line_of_a_spec_pr() -> None:
    """The skill gives the tier line of a spec PR, which is also the reason of its demotion. The code
    reads the quote of item 4 in that reason to show "Approve the spec"."""
    text = " ".join(SPECS_SKILL.read_text(encoding="utf-8").split())
    assert f'`Tier: human — list item 4: "{SPEC_ITEM}"`' in text


@pytest.mark.parametrize("document", [CYCLE_STANDARD, SPECS_SKILL], ids=["cycle-standard", "specs-skill"])
def test_each_quote_of_a_built_in_item_in_the_documents_holds_the_words_of_the_table(document: Path) -> None:
    """A tier line that a document gives as an example, such as `list item 2: "<the words>"`,
    quotes the words of the built-in item of that number, which the gate's check `intake_line`
    compares."""
    text = " ".join(document.read_text(encoding="utf-8").split())
    quotes = [found for found in map(numbered_quote, re.findall(r'list item \d+: "[^"]+"', text)) if found]
    assert quotes
    for quote in quotes:
        item = BUILT_IN_LIST.item(quote.number)
        assert item is not None and item.words == quote.words, quote


def test_the_standard_names_the_lines_of_item_8_that_the_doctor_prints() -> None:
    text = " ".join(CYCLE_STANDARD.read_text(encoding="utf-8").split())
    leads = {line.split(":", 1)[0] for line in process_document_lines(ProjectConfig())}
    assert set(re.findall(r"`(item 8 [a-z ]+)`", text)) == leads


@pytest.mark.parametrize(
    ("text", "cited"),
    [
        ('list item 8: "the process documents"', NumberedQuote(number=8, words="the process documents")),
        ("**List Item 11** — `spend`", NumberedQuote(number=11, words="spend")),
        ('list item 7: "`spend`"', NumberedQuote(number=7, words="spend")),
        ("list item 7 — rotates credentials", None),
        ('list: "spend"', None),
    ],
)
def test_the_numbered_quote_is_the_number_and_the_quote_right_after_it(text: str, cited: NumberedQuote | None) -> None:
    assert numbered_quote(text) == cited


@pytest.mark.parametrize(
    ("text", "items"),
    [
        ("credentials", ()),
        ("Spend", ("spend",)),
        ("the process documents and spend", ("spend", "the process documents")),
    ],
)
def test_the_worded_items_are_the_items_whose_words_the_text_holds(text: str, items: tuple[str, ...]) -> None:
    assert tuple(item.words for item in worded_items(text, BUILT_IN_LIST)) == items


NOW = datetime(2026, 9, 25, 12, tzinfo=UTC)
PLAN_TASK = Intake(tier="auto", criterion="criterion 1: a task of an approved design and plan")


CHECKPOINT_REASON = f"{CHECKPOINT_REASON_PREFIX}protected paths need tier human: process/new.md"
#: The checkpoint's demotion of a PR that changes a file of item 8 and a file under own item 12.
OWN_ITEM_REASON = f'{CHECKPOINT_REASON}, src/billing/pay.py (list item 12: "a change under src/billing")'
OWN_ITEM_LIST = effective_list(
    HumanTiers(), TiersSection.model_validate({"human": {"own": {"12": {"paths": ["src/billing/"]}}}})
)
NONE_CLEARED: frozenset[int] = frozenset()


def demotion_row(cause: str, reason: str) -> TierChange:
    """The newest tier row 2 of work item 1, a demotion to tier human on `cause` for `reason`."""
    return TierChange(id=2, work_item_id=1, tier="human", cause=cause, reason=reason, at=NOW)


@pytest.mark.parametrize(
    ("newest", "cleared", "expected"),
    [
        (demotion_row("challenge", "the words"), frozenset({2}), ("the report of the small-change check", None)),
        (demotion_row("list-item", CHECKPOINT_REASON), NONE_CLEARED, ("the checkpoint's demotion on a protected path", "the process documents")),
        (demotion_row("list-item", OWN_ITEM_REASON), NONE_CLEARED, ("the checkpoint's demotion on a protected path", "a change under src/billing")),
        (demotion_row("list-item", 'list item 7: "the value of a secret sent to a new place"'), NONE_CLEARED, ("the reason of the demotion", "the value of a secret sent to a new place")),
        (demotion_row("list-item", "the reason quotes nothing"), NONE_CLEARED, ("the reason of the demotion", None)),
        (demotion_row("contradiction", f"{CHECKPOINT_REASON_PREFIX}the words"), NONE_CLEARED, ("the tier line", "spend")),
    ],
    ids=["cleared-challenge", "checkpoint-demotion", "own-item-demotion", "agent-demotion", "no-item", "other-cause"],
)  # fmt: skip
def test_the_tier_reason_names_what_holds_the_pr_at_tier_human(
    newest: TierChange, cleared: frozenset[int], expected: tuple[str, str | None]
) -> None:
    """`expected` holds the source and the words of the quoted item."""
    reason = tier_reason(newest, 'Tier: human — list item 3: "spend"', OWN_ITEM_LIST, cleared)
    assert (reason.source, None if reason.item is None else reason.item.words) == expected


def test_the_tier_check_says_when_the_intake_line_quotes_no_item_of_the_human_list() -> None:
    check = tier_check(7, TierReason("the tier line", None), DiffOnTheHumanList(protected=None, migrations=()))
    assert check.splitlines()[0] == (
        "tier check of #7: the tier line quotes no item of the tier-human list, and YesMerge finds in the PR's diff no "
        "protected path that needs tier human"
    )


def test_the_tier_check_names_the_migration_files_as_item_5() -> None:
    diff = DiffOnTheHumanList(protected=None, migrations=("db/0002_widget.sql",))
    check = tier_check(7, TierReason("the tier line", BUILT_IN_LIST.item(5)), diff)
    assert check.splitlines()[1] == (
        'The PR carries the migration files db/0002_widget.sql. Item 5 of the tier-human list, "schema migrations, '
        'backfills and other one-off writes to production data", matches each schema migration.'
    )


@pytest.mark.parametrize(
    ("kind", "path", "target", "refusal"),
    [
        ("demote", ("auto",), "human", None),
        ("demote", ("human",), "auto", "tier:auto asks for less attention than tier:human; a demotion asks for more"),
        ("demote", ("human",), "human", "the tier is tier:human already"),
        ("promote", ("human",), "auto", None),
        ("promote", ("auto",), "human", "tier:human asks for more attention than tier:auto; a promotion asks for less"),
        ("set", ("auto", "human"), "auto", None),
        ("set", ("auto",), "auto", "the tier is tier:auto already"),
    ],
)
def test_a_move_is_refused_by_its_direction_and_the_path(  # noqa: PLR0913
    kind: TierMoveKind, path: tuple[Tier, ...], target: Tier, refusal: str | None
) -> None:
    found = move_refusal(kind, path, target)
    assert (found is None) == (refusal is None)
    assert (found or "").startswith(refusal or "")


DEMOTED_BY_CONTRADICTION = "the tier was demoted by `contradiction`, which the PR's diff cannot clear"


@pytest.mark.parametrize(
    ("causes", "held", "refusal"),
    [
        ([("human", "criterion")], False, None),
        ([("human", "criterion")], True, "the human holds the PR"),
        ([("auto", "criterion"), ("human", "list-item")], False, None),
        ([("human", "criterion"), ("auto", "scope-reduced"), ("human", "list-item")], False, None),
        ([("auto", "criterion"), ("human", "contradiction")], False, DEMOTED_BY_CONTRADICTION),
        ([("auto", "criterion"), ("human", f"list-item: {SPEC_ITEM}")], False, "the tier was demoted by `list-item`"),
        ([("auto", "criterion"), ("human", "challenge")], False, "the tier was demoted by `challenge`"),
        ([("auto", "criterion"), ("human", "set by the human")], False, "the tier was demoted by `set by the human`"),
        (
            [("auto", "criterion"), ("human", "contradiction"), ("auto", "set by the human"), ("human", "list-item")],
            False,
            None,
        ),
    ],
    ids=[
        "intake",
        "held",
        "list-item",
        "second promotion",
        "contradiction",
        "spec",
        "challenge",
        "the human's set",
        "contradiction that the human cleared",
    ],
)
def test_a_promotion_passes_only_a_demotion_with_the_trigger_list_item(
    causes: list[tuple[Tier, str]], held: bool, refusal: str | None
) -> None:
    """Each cause may carry its row's reason after a colon."""
    rows: list[TierChange] = []
    for minute, (tier, cause_and_reason) in enumerate(causes):
        cause, _, reason = cause_and_reason.partition(": ")
        new_row = change(tier, cause, minute).model_copy(update={"reason": reason})
        rows.append(TierChange(id=minute, **new_row.model_dump()))
    found = promotion_refusal(rows, "auto", PromotionFacts(held=held))
    assert (found is None) == (refusal is None)
    assert (found or "").startswith(refusal or "")


#: The reason of a demotion by the small-change check from before 2026-11-20, with the trigger `challenge`.
MOVING_REASON = f"{CHALLENGE_REASON_PREFIX}the challenger answered change, answer 5"
#: The reason of a demotion by the small-change check from 2026-11-20 on, with the trigger `list-item`.
NOT_SMALL_REASON = f"{CHALLENGE_REASON_PREFIX}{answer_reason_words('protected-change', 'change', 5)}"
#: The trigger and the reason of a demotion by the small-change check, before 2026-11-20 and after it.
SMALL_CHANGE_DEMOTIONS = [("challenge", MOVING_REASON), ("list-item", NOT_SMALL_REASON)]
SMALL_CHANGE_DEMOTION_IDS = ["challenge before 2026-11-20", "list-item from 2026-11-20 on"]


def demoted_rows(cause: str, reason: str) -> list[TierChange]:
    """The intake at tier auto, row 0, and a demotion on `cause` with `reason`, row 1."""
    demotion = change("human", cause, 1).model_copy(update={"reason": reason})
    return [TierChange(id=0, **change("auto", "criterion").model_dump()), TierChange(id=1, **demotion.model_dump())]


@pytest.mark.parametrize(("cause", "reason"), SMALL_CHANGE_DEMOTIONS, ids=SMALL_CHANGE_DEMOTION_IDS)
def test_a_promotion_passes_a_demotion_of_the_small_change_check_only_when_the_head_clears_it(
    cause: str, reason: str
) -> None:
    """The trigger `list-item` of a `not small` lets no promotion pass before the head clears it."""
    rows = demoted_rows(cause, reason)
    assert promotion_refusal(rows, "auto", PromotionFacts(held=False, cleared=frozenset({1}))) is None
    assert promotion_refusal(rows, "auto", PromotionFacts(held=True, cleared=frozenset({1}))) is not None
    assert promotion_refusal(rows, "auto", PromotionFacts(held=False)) == (
        f"the tier was demoted by `{cause}`, which the PR's diff cannot clear; a promotion past it is the human's, with "
        "`yesmerge tier set`"
    )


def head_changes(over_the_limits: tuple[str, ...], fingerprint: str) -> ProtectedChanges:
    return ProtectedChanges(
        uncovered=(), over_the_limits=over_the_limits, small=("a.md (-22 bytes)",), fingerprint=fingerprint, texts={}
    )


class ClearCase(NamedTuple):
    """The stored answer that the demotion's reason names, the head's protected changes, and the rows
    that the head clears."""

    answer: Challenge
    head: ProtectedChanges
    cleared: frozenset[int]


@pytest.mark.parametrize(
    "case",
    [
        ClearCase(stored_answer("protected-change", "protected:old"), head_changes((), "new"), frozenset({1})),
        ClearCase(stored_answer("protected-change", "protected:new"), head_changes((), "new"), frozenset()),
        ClearCase(
            stored_answer("protected-change", "protected:old"), head_changes(("a.md (+321 bytes)",), "new"), frozenset()
        ),
        ClearCase(stored_answer("complexity", "checkpoint:3"), head_changes((), "new"), frozenset()),
    ],
    ids=["within the limits, new texts", "the texts the challenger read", "over the limits", "another signal"],
)
@pytest.mark.parametrize(("cause", "reason"), SMALL_CHANGE_DEMOTIONS, ids=SMALL_CHANGE_DEMOTION_IDS)
def test_the_head_clears_a_protected_change_demotion_within_the_limits_on_new_texts(
    case: ClearCase, cause: str, reason: str
) -> None:
    answers = {5: case.answer}
    assert cleared_demotions(demoted_rows(cause, reason), answers.__getitem__, lambda: case.head) == case.cleared


@pytest.mark.parametrize(("cause", "reason"), SMALL_CHANGE_DEMOTIONS, ids=SMALL_CHANGE_DEMOTION_IDS)
@pytest.mark.parametrize(
    ("item_line", "cleared"),
    [("ITEM: 8", NONE_CLEARED), ("ITEM: none", frozenset({1})), (None, frozenset({1}))],
    ids=["item 8", "no item", "no item line"],
)
def test_the_head_never_clears_a_demotion_whose_stored_report_names_item_8(  # noqa: PLR0913 -- the values of two parametrizations
    cause: str, reason: str, item_line: str | None, cleared: frozenset[int]
) -> None:
    """The stored report decides, since every reason from 2026-11-20 on quotes item 8."""
    report = "\n".join(("the report", "ANSWER: not small", *([] if item_line is None else [item_line])))
    answers = {5: stored_answer("protected-change", "protected:old").model_copy(update={"report": report})}
    rows = demoted_rows(cause, reason)
    assert cleared_demotions(rows, answers.__getitem__, lambda: head_changes((), "new")) == cleared
    assert (promotion_refusal(rows, "auto", PromotionFacts(held=False, cleared=cleared)) is None) == bool(cleared)


def test_a_stored_report_whose_item_line_names_another_item_is_a_bug() -> None:
    report = "the report\nANSWER: not small\nITEM: 7"
    answers = {5: stored_answer("protected-change", "protected:old").model_copy(update={"report": report})}
    with pytest.raises(ReportRefusedError, match="neither 8 nor none"):
        cleared_demotions(demoted_rows("list-item", NOT_SMALL_REASON), answers.__getitem__, lambda: None)


def promoted_and_demoted_again() -> list[TierChange]:
    """A challenger's demotion at `protected-change`, a promotion past it, then a `list-item` demotion."""
    later = [change("auto", "scope-reduced", 2), change("human", "list-item", 3)]
    return [
        *demoted_rows("challenge", MOVING_REASON),
        *(TierChange(id=row_id, **row.model_dump()) for row_id, row in enumerate(later, start=2)),
    ]


def demoted_on_a_list_item() -> list[TierChange]:
    return demoted_rows("list-item", "the value of a secret sent to a new place")


@pytest.mark.parametrize(
    "rows_of",
    [demoted_on_a_list_item, promoted_and_demoted_again],
    ids=["a list-item demotion", "a challenger's demotion that a promotion passed"],
)
def test_the_head_is_not_measured_without_a_challenger_s_demotion_since_the_newest_promotion(
    rows_of: Callable[[], list[TierChange]],
) -> None:
    def measured() -> ProtectedChanges:
        raise AssertionError("the head was measured")

    answers = {5: stored_answer("protected-change", "protected:old")}
    assert cleared_demotions(rows_of(), answers.__getitem__, measured) == frozenset()


@pytest.mark.parametrize(
    ("labels", "tier", "shows"),
    [
        (["bug", "tier:human"], "human", "the tier"),
        (["tier:auto"], "human", "less attention"),
        ([], "human", "less attention"),
        (["tier:auto", "tier:human"], "human", "less attention"),
        (["tier:human"], "auto", "more attention"),
        (["tier:auto", "tier:human"], "auto", "more attention"),
    ],
)
def test_what_the_labels_show_beside_the_tier(labels: list[str], tier: Tier, shows: LabelsShow) -> None:
    assert labels_show(labels, tier) == shows


def change(tier: Tier, cause: str, minute: int = 0) -> NewTierChange:
    return NewTierChange(work_item_id=1, tier=tier, cause=cause, reason="", at=NOW + timedelta(minutes=minute))


def test_the_store_refuses_the_tier_the_work_item_holds(connection: sqlite3.Connection) -> None:
    add_tier_change(connection, change("auto", "criterion 1"))
    with pytest.raises(YesMergeError, match="work item 1 holds tier auto already"):
        add_tier_change(connection, change("auto", "escalation", 1))
    assert len(tier_changes_of(connection, 1)) == 1


def work_item(database: sqlite3.Connection, branch: str, pr: int | None, intake: Intake = PLAN_TASK) -> WorkItem:  # noqa: PLR0913
    item = add_work_item(database, NewWorkItem(project_id=1, branch=branch, intake=intake, at=NOW))
    assert item is not None
    if pr is not None:
        set_pr_number(database, item, pr)
    return item


def tiers(database: sqlite3.Connection, branch: str) -> list[tuple[str, str, str]]:
    """The tier, cause and reason of each row of the branch's work item, oldest first."""
    return database.execute(
        "SELECT tier, cause, reason FROM tier_changes JOIN work_items ON work_items.id = work_item_id "
        "WHERE branch = ? ORDER BY at, tier_changes.id",
        (branch,),
    ).fetchall()


def test_show_prints_the_tier_of_a_pr_and_of_every_open_work_item(
    fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    work_item(database, "feature", 7)
    fake_github.add(7, "feature", "OPEN", labels=["tier:auto"])
    work_item(database, "no-pr", None, Intake(tier="human", criterion="C list: schema migrations"))
    assert main(["tier", "demote", "7", "--trigger", "list-item", "--reason", "a UI change"]) == 0
    capsys.readouterr()
    assert main(["tier", "show", "7", "--json"]) == 0
    feature = {
        "pr": 7,
        "branch": "feature",
        "intake": "auto",
        "tier": "human",
        "path": ["auto", "human"],
        "cause": "list-item",
        "reason": "a UI change",
    }
    assert json.loads(capsys.readouterr().out) == feature
    assert main(["tier", "show", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == [
        feature,
        {
            "pr": None,
            "branch": "no-pr",
            "intake": "human",
            "tier": "human",
            "path": ["human"],
            "cause": "C list: schema migrations",
            "reason": "",
        },
    ]


def test_show_refuses_a_work_item_without_a_tier(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    database.execute(
        "INSERT INTO work_items (project_id, branch, pr_number, started_at, closed_at, outcome) "
        "VALUES (1, 'old', 3, '2026-09-01T00:00:00.000000+00:00', '2026-09-02T00:00:00.000000+00:00', 'completed')"
    )
    assert main(["tier", "show", "3", "--json"]) == 1
    assert "the work item of PR #3 has no tier" in capsys.readouterr().err


def test_a_demotion_writes_the_row_then_swaps_the_labels_and_posts_why(
    fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    work_item(database, "feature", 7)
    Path("yesmerge.toml").write_text("", encoding="utf-8")
    fake_github.add(7, "feature", "OPEN", labels=["bug", "tier:auto"])
    reason = 'list item 1: "significant changes in the UI"'
    assert main(["tier", "demote", "7", "--trigger", "list-item", "--reason", reason]) == 0
    assert capsys.readouterr().out == "PR #7: tier:auto -> tier:human, list-item\n"
    assert tiers(database, "feature") == [("auto", PLAN_TASK.criterion, ""), ("human", "list-item", reason)]
    assert fake_github.labels[7] == ["bug", "tier:human"]
    ((number, body),) = fake_github.comments
    assert (number, body.splitlines()[0]) == (7, "**Tier demoted: tier:auto → tier:human**, trigger `list-item`")
    assert reason in body


def test_a_demotion_on_a_contradiction_refuses_and_prints_the_command_of_the_challenger(
    fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    work_item(database, "feature", 7)
    Path("yesmerge.toml").write_text("", encoding="utf-8")
    fake_github.add(7, "feature", "OPEN", labels=["tier:auto"])
    assert main(["tier", "demote", "7", "--trigger", "contradiction", "--reason", "PR #5 chose the opposite"]) == 1
    error = capsys.readouterr().err
    assert (
        '`yesmerge challenge pr 7 --signal contradiction --other <the other PR> --reason "<the decision and the two '
        'choices>"`' in error
    )
    assert "**Decisions I made**" in error, "the refusal says what to do on a PR of another repository"
    assert tiers(database, "feature") == [("auto", PLAN_TASK.criterion, "")]
    assert (fake_github.labels[7], fake_github.comments) == (["tier:auto"], [])


def move_on_a_contradiction(pr: int = 7) -> int:
    """The move that `yesmerge challenge pr` makes on PR `pr` after an answer of the signal
    `contradiction` other than `ask the human`."""
    return tier_module.move(tier_module.TierMove("demote", pr, "human", "contradiction", "PR #5 chose the opposite"))


CONTRADICTIONS_AT = '[tiers.human]\ncontradictions = "{value}"\n'


@pytest.mark.parametrize(
    ("machine", "project", "tier"),
    [
        (CONTRADICTIONS_AT.format(value="auto"), "", "auto"),
        ("", CONTRADICTIONS_AT.format(value="auto"), "auto"),
        (CONTRADICTIONS_AT.format(value="auto"), CONTRADICTIONS_AT.format(value="human"), "human"),
        (CONTRADICTIONS_AT.format(value="human"), CONTRADICTIONS_AT.format(value="auto"), "auto"),
    ],
    ids=["the machine's file", "yesmerge.toml", "the project's human wins", "the project's auto wins"],
)
def test_a_contradiction_moves_the_tier_unless_its_switch_is_at_auto(  # noqa: PLR0913 -- one case tuple would hide the three values
    fake_github: FakeGithub, database: sqlite3.Connection, machine: str, project: str, tier: Tier
) -> None:
    work_item(database, "feature", 7)
    config.MACHINE_CONFIG_PATH.write_text(machine, encoding="utf-8")
    Path("yesmerge.toml").write_text(project, encoding="utf-8")
    fake_github.add(7, "feature", "OPEN", labels=["tier:auto"])
    assert move_on_a_contradiction() == 0
    assert tiers(database, "feature")[-1][0] == tier
    assert fake_github.labels[7] == [f"tier:{tier}"]


def test_a_contradiction_at_auto_is_posted_and_printed_and_a_list_item_still_moves_the_tier(
    fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    work_item(database, "feature", 7)
    Path("yesmerge.toml").write_text(CONTRADICTIONS_AT.format(value="auto"), encoding="utf-8")
    fake_github.add(7, "feature", "OPEN", labels=["tier:auto"])
    assert move_on_a_contradiction() == 0
    assert capsys.readouterr().out == (
        "PR #7 keeps its tier: `[tiers.human] contradictions` is at `auto`. Write the contradiction and your "
        "choice under **Decisions I made** in the PR body.\n"
    )
    assert tiers(database, "feature") == [("auto", PLAN_TASK.criterion, "")]
    ((number, body),) = fake_github.comments
    assert (number, body.splitlines()[0]) == (7, "**Tier kept**, trigger `contradiction`")
    assert "PR #5 chose the opposite" in body
    assert "yesmerge tier demote" not in body, "the note names no command"
    assert main(["tier", "demote", "7", "--trigger", "list-item", "--reason", "a UI change"]) == 0
    assert tiers(database, "feature")[-1] == ("human", "list-item", "a UI change")


def test_a_contradiction_at_auto_is_refused_as_at_human_for_no_work_item_and_for_a_pr_at_tier_human(
    fake_github: FakeGithub, database: sqlite3.Connection
) -> None:
    work_item(database, "feature", 7)
    Path("yesmerge.toml").write_text(CONTRADICTIONS_AT.format(value="auto"), encoding="utf-8")
    fake_github.add(7, "feature", "OPEN", labels=["tier:auto"])
    fake_github.add(3, "stray", "OPEN", labels=[])
    with pytest.raises(YesMergeError, match="PR #3"):
        move_on_a_contradiction(3)
    assert fake_github.comments == []
    assert main(["tier", "demote", "7", "--trigger", "list-item", "--reason", "a UI change"]) == 0
    fake_github.comments.clear()
    with pytest.raises(YesMergeError, match="PR #7: the tier is tier:human already"):
        move_on_a_contradiction()
    assert fake_github.comments == []


@pytest.mark.parametrize("trigger", ["escalation", "failed-fixes", "forecast-overrun", "challenge"])
def test_a_demotion_refuses_a_trigger_that_only_the_direction_check_moves_a_pr_on(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], trigger: str
) -> None:
    work_item(database, "feature", 7)
    with pytest.raises(SystemExit):
        main(["tier", "demote", "7", "--trigger", trigger, "--reason", "a signal fired"])
    assert "invalid choice" in capsys.readouterr().err
    assert tiers(database, "feature") == [("auto", PLAN_TASK.criterion, "")]


def test_a_demotion_refreshes_the_complexity_summary_and_a_failed_refresh_leaves_the_move(  # noqa: PLR0913
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work_item(database, "feature", 7)
    fake_github.add(7, "feature", "OPEN", labels=["tier:auto"])
    refreshed: list[int] = []

    def refresh(pr: int) -> Refreshed:
        refreshed.append(pr)
        if len(refreshed) > 1:
            raise YesMergeError("#7 has no feature or review_round checkpoint to summarize")
        return Refreshed(summary="the summary", changes=f"refreshed the complexity summary of #{pr}")

    monkeypatch.setattr(tier_module, "refresh_complexity_summary", refresh)
    assert main(["tier", "demote", "7", "--trigger", "list-item", "--reason", "a UI change"]) == 0
    printed = capsys.readouterr()
    assert (printed.out, printed.err) == (
        "PR #7: tier:auto -> tier:human, list-item\n",
        "refreshed the complexity summary of #7\n",
    )
    assert main(["tier", "set", "7", "--to", "auto", "--reason", "the human's call"]) == 0
    assert refreshed == [7]
    assert main(["tier", "demote", "7", "--trigger", "list-item", "--reason", "a finding"]) == 0
    assert capsys.readouterr().err == (
        "note: the complexity summary of #7 was not refreshed: #7 has no feature or review_round checkpoint to "
        "summarize\n"
    )
    assert tiers(database, "feature")[-1] == ("human", "list-item", "a finding")


def test_a_promotion_is_refused_after_a_demotion_and_the_human_s_set_moves_either_way(
    fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    work_item(database, "feature", 7)
    Path("yesmerge.toml").write_text("", encoding="utf-8")
    fake_github.add(7, "feature", "OPEN", labels=["tier:auto"])
    move_on_a_contradiction()
    assert main(["tier", "promote", "7", "--ground", "scope-reduced", "--reason", "smaller"]) == 1
    assert "PR #7: the tier was demoted" in capsys.readouterr().err
    assert main(["tier", "set", "7", "--to", "auto", "--reason", "the human read the fixes"]) == 0
    assert tiers(database, "feature")[-1] == ("auto", "set by the human", "the human read the fixes")
    assert fake_github.labels[7] == ["tier:auto"]
    assert fake_github.comments[-1][1].startswith("**Tier set: tier:human → tier:auto**, by the human")


def test_a_promotion_passes_a_demotion_with_the_trigger_list_item(
    fake_github: FakeGithub, database: sqlite3.Connection
) -> None:
    work_item(database, "feature", 7, Intake(tier="human", criterion="C list: the process documents"))
    fake_github.add(7, "feature", "OPEN", labels=["tier:human"])
    assert main(["tier", "promote", "7", "--ground", "misread-list", "--reason", "docs only"]) == 0
    assert (
        main(["tier", "demote", "7", "--trigger", "list-item", "--reason", "the value of a secret sent to a new place"])
        == 0
    )
    assert main(["tier", "promote", "7", "--ground", "scope-reduced", "--reason", "no secret any more"]) == 0
    assert [tier for tier, _, _ in tiers(database, "feature")] == ["human", "auto", "human", "auto"]
    assert fake_github.labels[7] == ["tier:auto"]


@pytest.mark.parametrize(
    ("ground", "over_the_limits", "exit_code"),
    [("scope-reduced", (), 0), ("scope-reduced", ("a.md (+321 bytes)",), 1), ("misread-list", (), 1)],
    ids=["within the limits", "over the limits", "another ground"],
)
@pytest.mark.parametrize("cause", ["challenge", "list-item"], ids=["before 2026-11-20", "from 2026-11-20 on"])
def test_a_promotion_passes_a_protected_change_demotion_when_the_head_is_within_the_limits(  # noqa: PLR0913 -- the fixtures and the case
    ground: str,
    over_the_limits: tuple[str, ...],
    exit_code: int,
    cause: str,
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work_item(database, "feature", 7)
    fake_github.add(7, "feature", "OPEN", labels=["tier:human"])
    answer = add_challenge(
        database, NewChallenge(**stored_answer("protected-change", "protected:old").model_dump(exclude={"id"}))
    )
    words = answer_reason_words("protected-change", "change", answer.id)
    if cause == "challenge":
        words = f"the challenger answered change, answer {answer.id}"
    reason = f"{CHALLENGE_REASON_PREFIX}{words}"
    add_tier_change(database, change("human", cause, 1).model_copy(update={"reason": reason}))

    def measured(_records: PullRequestRecords, _pr: int) -> ProtectedChanges:
        return head_changes(over_the_limits, "new")

    monkeypatch.setattr(tier_module, "protected_changes_at_head", measured)
    assert main(["tier", "promote", "7", "--ground", ground, "--reason", "the file shrank"]) == exit_code
    assert [tier for tier, _, _ in tiers(database, "feature")][-1] == ("auto" if exit_code == 0 else "human")


def test_a_failed_label_write_leaves_the_move_in_the_database(
    fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    work_item(database, "feature", 7)
    fake_github.add(7, "feature", "OPEN", labels=["tier:auto"])
    fake_github.writes_fail = True
    assert main(["tier", "demote", "7", "--trigger", "list-item", "--reason", "a UI change"]) == 0
    assert "the tier moved, and a GitHub write failed: `gh api` exited 1: HTTP 502" in capsys.readouterr().err
    assert tiers(database, "feature")[-1] == ("human", "list-item", "a UI change")
    assert fake_github.labels[7] == ["tier:auto"]


def test_the_sweep_adopts_an_open_pr_that_has_no_work_item(
    fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.add(9, "hand-made", "OPEN", labels=["tier:human"])
    fake_github.add(10, "two-labels", "OPEN", labels=["tier:auto", "tier:human"])
    work_item(database, "claimed", None)
    fake_github.add(11, "claimed", "OPEN", labels=["tier:human"])
    assert main(["lease", "sweep"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "adopted PR #9: created the work item of hand-made, tier human",
        "not adopted: two-labels: PR #10 carries tier:auto, tier:human",
        "wrote PR #11 to the work item of claimed",
        "wrote PR #9 to the work item of hand-made",
    ]
    assert tiers(database, "hand-made") == [("human", "imported from the tier label of PR #9", "")]
    assert tiers(database, "claimed") == [("auto", PLAN_TASK.criterion, "")]
    assert fake_github.comments == []


HUMAN_LINE = 'Tier: human — list: "the process documents"'
HUMAN_CAUSE = 'list: "the process documents"'
SHOW_PR_9 = ["tier", "show", "9", "--json"]


def open_a_pr_of_an_untiered_work_item(database: sqlite3.Connection, fake_github: FakeGithub, pr: int) -> str:
    """An untiered open work item that carries no PR number, and PR `pr` on its branch with the intake
    line and the label of tier human, in the current folder's project, which gets an empty
    `yesmerge.toml`, so that the intake reads the built-in items. Returns the branch."""
    branch = f"backlog/{pr}"
    Path("yesmerge.toml").write_text("", encoding="utf-8")
    assert add_work_item(database, NewWorkItem(project_id=1, branch=branch, intake=None, at=NOW)) is not None
    fake_github.add(pr, branch, "OPEN", labels=["tier:human"])
    fake_github.bodies[pr] = f"\n{HUMAN_LINE}\n\nWhat the PR changes.\n"
    return branch


@pytest.mark.parametrize(
    "case",
    [
        (HUMAN_LINE, "human", HUMAN_CAUSE, f"tier human, {HUMAN_CAUSE}"),
        (
            'Tier: auto — criterion 1: "a bug with a confirmed cause"',
            "auto",
            'criterion 1: "a bug with a confirmed cause"',
            'tier auto, criterion 1: "a bug with a confirmed cause"',
        ),
        ("Tier: auto", "auto", "", "tier auto"),
    ],
)
def test_a_command_that_names_the_pr_of_an_untiered_work_item_writes_the_first_tier_row_once(  # noqa: PLR0913
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, Tier, str, str],
) -> None:
    line, tier, cause, shown_tier = case
    branch = open_a_pr_of_an_untiered_work_item(database, fake_github, 9)
    fake_github.bodies[9], fake_github.labels[9] = line, [f"tier:{tier}"]
    assert main(SHOW_PR_9) == 0
    shown = capsys.readouterr()
    assert shown.err == f"PR #9: first tier row written, {shown_tier}\n"
    assert json.loads(shown.out)["path"] == [tier]
    assert main(SHOW_PR_9) == 0
    assert capsys.readouterr().err == ""
    assert tiers(database, branch) == [(tier, cause, "the tier line of PR 9")]


@pytest.mark.parametrize(
    "case",
    [
        ("What the PR changes.", ["tier:human"], "the first line of the PR body names no tier; it opens"),
        ("Tier: human — the human should see this", ["tier:human"], "names the item of the tier-human list"),
        (HUMAN_LINE, ["bug"], "its tier line says tier human, and the PR carries no tier label"),
        (HUMAN_LINE, ["tier:auto", "tier:human"], "and the PR carries tier:auto, tier:human; label the PR"),
        (HUMAN_LINE, ["tier:auto"], "and the PR carries tier:auto; label the PR tier:human alone, or edit"),
    ],
    ids=["no-intake-line", "no-list-item", "no-tier-label", "two-tier-labels", "another-tier-label"],
)
def test_a_refused_pr_gives_no_first_tier_row_until_the_worker_corrects_the_pr(  # noqa: PLR0913
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, list[str], str],
) -> None:
    body, labels, refusal = case
    branch = open_a_pr_of_an_untiered_work_item(database, fake_github, 9)
    fake_github.bodies[9], fake_github.labels[9] = body, labels
    assert main(SHOW_PR_9) == 1
    error = capsys.readouterr().err
    assert error.startswith("yesmerge: PR #9 gives its work item no tier: ")
    assert refusal in error
    assert tiers(database, branch) == []
    assert database.execute("SELECT pr_number FROM work_items").fetchall() == [(9,)]
    fake_github.bodies[9], fake_github.labels[9] = HUMAN_LINE, ["tier:human"]
    assert main(SHOW_PR_9) == 0
    assert tiers(database, branch) == [("human", HUMAN_CAUSE, "the tier line of PR 9")]


def test_the_sweep_writes_the_first_tier_row_of_an_untiered_work_item_whose_pr_is_open(
    fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """The worker of PR #9 died before its first command. The body of PR #10 has no intake line, and
    the label repair skips its untiered work item."""
    written = open_a_pr_of_an_untiered_work_item(database, fake_github, 9)
    refused = open_a_pr_of_an_untiered_work_item(database, fake_github, 10)
    fake_github.bodies[10] = "What the PR changes."
    assert main(["lease", "sweep", "--tiers"]) == 0
    swept = capsys.readouterr()
    assert swept.out.splitlines() == [
        f"wrote PR #9 to the work item of {written}",
        f"wrote PR #10 to the work item of {refused}",
        f"PR #9: first tier row written, tier human, {HUMAN_CAUSE}",
        "no first tier row: PR #10 gives its work item no tier: the first line of the PR body names no tier; it "
        "opens `Tier: auto` or `Tier: human — …`; edit the PR body",
    ]
    assert swept.err == ""
    assert (tiers(database, written), tiers(database, refused)) == (
        [("human", HUMAN_CAUSE, "the tier line of PR 9")],
        [],
    )
    assert fake_github.comments == []


def test_a_failed_read_of_the_pr_of_an_untiered_work_item_fails_the_sweep_of_the_project(  # noqa: PLR0913
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    branch = open_a_pr_of_an_untiered_work_item(database, fake_github, 9)

    def fail(repo: str, number: int, timeout: float) -> PullRequest:
        raise YesMergeError(f"`gh pr view {number}` exited 1: HTTP 502")

    monkeypatch.setattr(github, "pull_request", fail)
    assert main(["lease", "sweep"]) == 1
    swept = capsys.readouterr()
    assert swept.err == "the sweep failed on acme/widget: `gh pr view 9` exited 1: HTTP 502\n"
    assert "no first tier row" not in swept.out
    assert tiers(database, branch) == []


def test_the_sweep_repairs_a_label_below_the_tier_only_with_tiers(
    fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    work_item(database, "below", 7, Intake(tier="human", criterion="C list: secrets"))
    fake_github.add(7, "below", "OPEN", labels=["tier:auto"])
    work_item(database, "above", 8)
    fake_github.add(8, "above", "OPEN", labels=["tier:human"])
    work_item(database, "shown", 9)
    fake_github.add(9, "shown", "OPEN", labels=["tier:auto"])
    assert main(["lease", "sweep"]) == 0
    assert (capsys.readouterr().out, fake_github.labels[7]) == ("", ["tier:auto"])
    assert main(["lease", "sweep", "--tiers"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "repaired the tier label of PR #7: tier:auto -> tier:human",
        "PR #8 shows tier:human, above its tier auto; left as it is",
    ]
    assert fake_github.labels == {7: ["tier:human"], 8: ["tier:human"], 9: ["tier:auto"]}
    ((number, body),) = fake_github.comments
    assert number == 7
    assert "`yesmerge tier set 7 --to <tier> --reason <why>`" in body


def test_a_failed_repair_is_printed_and_the_sweep_exits_1(
    fake_github: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    work_item(database, "below", 7, Intake(tier="human", criterion="C list: secrets"))
    fake_github.add(7, "below", "OPEN", labels=["tier:auto"])
    fake_github.writes_fail = True
    assert main(["lease", "sweep", "--tiers"]) == 1
    assert "a GitHub write of the label repair of PR #7 failed: `gh api` exited 1" in capsys.readouterr().err
    [(project, error, level)] = runner_errors()
    assert (project, level) == ("acme/widget", "ERROR")
    assert error.startswith("a GitHub write of the label repair of PR #7 failed: `gh api` exited 1")


@pytest.mark.parametrize(
    ("reason", "answer_id"),
    [
        ("yesmerge challenge pr: the challenger answered change, answer 68", 68),
        (
            'yesmerge challenge pr: the small-change check answered not small, answer 9, list item 8: "the process documents"',
            9,
        ),
        ("yesmerge challenge pr: the challenger answered change, rewrite, answer 7", 7),
        ("yesmerge challenge pr: two runs of the challenger failed", None),
        ("the challenger answered change, answer 68", None),
        ('"the value of a secret sent to a new place": a new token', None),
    ],
    ids=["change", "not-small", "answer-with-comma", "no-stored-answer", "no-prefix", "agent-demotion"],
)
def test_the_moving_answer_is_the_answer_id_of_a_challenger_reason(reason: str, answer_id: int | None) -> None:
    assert moving_answer(reason) == answer_id


@pytest.mark.parametrize(
    ("signal", "answer", "words"),
    [
        ("escalation", "change", "the challenger answered change, answer 68"),
        ("second-review", "change-rewrite", "the challenger answered change, rewrite, answer 68"),
        (
            "protected-change",
            "change",
            'the small-change check answered not small, answer 68, list item 8: "the process documents"',
        ),
        ("contradiction", "keep", "the challenger answered keep this choice, answer 68"),
        ("contradiction", "change-rewrite", "the challenger answered take the other choice, answer 68"),
        (
            "contradiction",
            "change",
            'the challenger answered ask the human, answer 68, list item 9: "a disagreement between two sources that '
            'survives verification"',
        ),
    ],
)
def test_the_answer_reason_names_the_run_and_its_words_and_the_moving_answer_reads_it(
    signal: PullRequestSignal, answer: Answer, words: str
) -> None:
    assert answer_reason_words(signal, answer, 68) == words
    assert moving_answer(CHALLENGE_REASON_PREFIX + words) == 68


def test_a_reason_of_the_small_change_check_quotes_item_8_as_a_tier_line_does() -> None:
    assert quoted_item(answer_reason_words("protected-change", "change", 68), BUILT_IN_LIST) == BUILT_IN_LIST.item(8)


def test_a_reason_of_ask_the_human_at_contradiction_quotes_item_9_as_a_tier_line_does() -> None:
    assert quoted_item(answer_reason_words("contradiction", "change", 68), BUILT_IN_LIST) == BUILT_IN_LIST.item(9)


def test_the_comment_of_the_cycle_standard_says_that_an_own_item_does_not_match() -> None:
    """The cycle standard gives the start of the comment with which the agent says that the words of an
    own item with paths and words do not match the PR, and the gate reads the same start."""
    found = re.search(r"`(\[Claude\] Own item N does not match:)`", CYCLE_STANDARD.read_text(encoding="utf-8"))
    assert found is not None
    body = found[1].replace(" N ", " 12 ") + " the PR renames a variable"
    comment = Comment(id=1, url=COMMENT_URL, body=body, author="msoikis", author_role="OWNER", created_at=NOW)
    assert OwnPaths((), lambda: [comment]).unmatched() == {12}


def test_the_cycle_standard_names_the_item_of_each_flag_of_approve() -> None:
    text = " ".join(CYCLE_STANDARD.read_text(encoding="utf-8").split())
    named = re.findall(r"`(--include-[a-z-]+)` when (?:the human's yes on the issue|it) names item (\d+)", text)
    assert {flag: int(number) for flag, number in named} == {
        flag: built_in_item(key).number for flag, key in NAMED_ITEM_FLAGS.items()
    }
