"""The table of the built-in items of the tier-human list, the constants that read it, the table
`[tiers.human]` of both files, and the effective list."""

import re
import tomllib
from pathlib import Path

import pytest

from yesmerge.config import load_machine_config
from yesmerge.config.files import load_toml_model, load_toml_model_without_unknown_keys
from yesmerge.domain.approvals import APPROVABLE_ITEMS, DEFAULT_ITEMS, NAMED_ITEM_FLAGS
from yesmerge.domain.direction import ANY_SIZE_ITEM
from yesmerge.domain.human_list import BUILT_IN_ITEMS, CONTRADICTIONS, EffectiveItem, built_in_item, effective_list
from yesmerge.models import YesMergeError
from yesmerge.models.human_list import FIRST_OWN_NUMBER, HumanTiers
from yesmerge.project import ProjectConfig, TiersSection


def test_the_numbers_run_from_1_to_11_in_order_and_each_key_is_unique() -> None:
    assert [item.number for item in BUILT_IN_ITEMS] == list(range(1, 12))
    assert len({item.key for item in BUILT_IN_ITEMS}) == len(BUILT_IN_ITEMS)


def test_the_constants_read_the_coverage_of_the_table() -> None:
    assert APPROVABLE_ITEMS == (1, 2, 3, 5, 6, 7, 8, 11)
    assert DEFAULT_ITEMS == (1, 2, 3, 5, 8, 11)
    assert ANY_SIZE_ITEM == 8
    assert tuple(item.words for item in BUILT_IN_ITEMS) == (
        "significant changes in the UI",
        "LLM prompts and model choices",
        "spend",
        "a design spec that meets a condition of the stop for the human at stage B",
        "schema migrations, backfills and other one-off writes to production data",
        "destructive or irreversible operations",
        "the value of a secret sent to a new place",
        "the process documents",
        "a disagreement between two sources that survives verification",
        "anything demoted out of auto",
        "a binary file",
    )


def test_built_in_item_returns_the_row_of_a_key() -> None:
    assert built_in_item("migrations") == BUILT_IN_ITEMS[4]


def test_built_in_item_raises_for_an_unknown_key() -> None:
    with pytest.raises(KeyError):
        built_in_item("no_such_item")


def test_a_switch_of_every_switched_item_and_no_other_is_a_key_of_tier_human() -> None:
    switched = {item.key for item in BUILT_IN_ITEMS if item.switch}
    assert set(HumanTiers.model_fields) - {"own"} == switched | {CONTRADICTIONS.key}
    assert len(BUILT_IN_ITEMS) + 1 == FIRST_OWN_NUMBER


@pytest.mark.parametrize(
    ("text", "refusal"),
    [
        ('[tiers.human]\nsecrets = "ask"\n', "tiers.human.secrets: Input should be 'human' or 'auto'"),
        ('[tiers.human]\nprocess_documents = "auto"\n', "tiers.human.process_documents: Extra inputs are not permitted"),
        ('[tiers.human.own.11]\nwords = "a change of the billing code"\n', "tiers.human.own.11.[key]: Input should be greater than or equal to 12"),
        ('[tiers.human.own.12]\nwords = "a change of the billing code."\n', "end with a letter or a digit"),
        ('[tiers.human.own.12]\nwords = "a change of the \\"billing\\" code"\n', "hold no quotation mark"),
        ("[tiers.human.own.12]\npaths = []\n", "an own item holds words, paths or both"),
        ('[tiers.human.own.12]\npaths = ["src/bill."]\n', 'the paths give no words that a tier line can quote: "a change under src/bill."'),
        ('[tiers.human.own.012]\nwords = "a change of the billing code"\n', "plain digits without a leading zero"),
    ],
    ids=[
        "unknown-value", "item-without-switch", "built-in-number", "punctuation", "quotation-mark", "no-words",
        "unquotable-path", "leading-zero",
    ],
)  # fmt: skip
def test_both_files_refuse_a_wrong_tier_human_table(tmp_path: Path, text: str, refusal: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(text)
    with pytest.raises(YesMergeError, match=re.escape(refusal)):
        load_machine_config(path)
    with pytest.raises(YesMergeError, match=re.escape(refusal)):
        load_toml_model(path, ProjectConfig)


def _tiers(text: str) -> HumanTiers:
    return HumanTiers.model_validate(tomllib.loads(text))


@pytest.mark.parametrize(
    ("machine", "project", "value_and_source"),
    [
        ("", "", ("human", "built-in")),
        ('secrets = "auto"', "", ("auto", "your file")),
        ('secrets = "auto"', 'secrets = "human"', ("human", "yesmerge.toml")),
        ("", 'secrets = "auto"', ("auto", "yesmerge.toml")),
    ],
    ids=["default", "machine", "project-over-machine", "project"],
)
def test_the_project_switch_wins_over_the_machine_switch_and_the_default(
    machine: str, project: str, value_and_source: tuple[str, str]
) -> None:
    effective = effective_list(_tiers(machine), TiersSection(human=_tiers(project)))
    assert [item.number for item in effective.items] == list(range(1, 12))
    secrets = effective.item(built_in_item("secrets").number)
    assert secrets is not None
    assert (secrets.value, secrets.source) == value_and_source


def test_own_items_of_both_files_join_the_list_in_order_of_number_at_human() -> None:
    machine = _tiers('[own.13]\nwords = "a change of the terms"\n')
    project = _tiers(
        'ui_changes = "auto"\n[own.12]\nwords = "a change of the billing code"\npaths = ["src/billing/"]\n'
    )
    effective = effective_list(machine, TiersSection(human=project))
    assert [item.number for item in effective.items] == list(range(1, 14))
    assert effective.item(12) == EffectiveItem(
        12, "a change of the billing code", "human", "yesmerge.toml", False, ("src/billing/",), True, None
    )
    assert effective.item(13) == EffectiveItem(13, "a change of the terms", "human", "your file", False, (), True, None)
    assert effective.item(14) is None
    assert [item.number for item in effective.path_items()] == [12]
    assert [item.number for item in effective.human_items()] == [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]
    assert [item.own for item in effective.items].count(True) == 2


@pytest.mark.parametrize(
    ("project", "at_human"),
    [("", True), ('migrations = "auto"', False)],
    ids=["default", "switched-off"],
)
def test_at_human_reads_the_value_of_a_built_in_item_by_its_key(project: str, at_human: bool) -> None:
    effective = effective_list(_tiers(""), TiersSection(human=_tiers(project)))
    assert effective.at_human("migrations") is at_human
    with pytest.raises(KeyError):
        effective.at_human("no_such_item")


def test_an_own_number_that_both_files_define_is_refused() -> None:
    own = _tiers('[own.12]\nwords = "a change of the billing code"\n')
    with pytest.raises(YesMergeError, match="both define the own tier-human items 12"):
        effective_list(own, TiersSection(human=own))


def test_the_runtime_loader_leaves_out_an_unknown_key_of_an_own_item(tmp_path: Path) -> None:
    path = tmp_path / "yesmerge.toml"
    path.write_text('[tiers.human.own.12]\nwords = "a change of the billing code"\ncolour = "red"\n')
    project_config, unknown_keys = load_toml_model_without_unknown_keys(path, ProjectConfig)
    assert unknown_keys == ["tiers.human.own.12.colour"]
    assert project_config.tiers.human.own[12].words == "a change of the billing code"


def test_an_own_item_with_paths_only_quotes_words_built_from_its_paths() -> None:
    project = _tiers('[own.12]\npaths = ["src/billing/", "src/payments"]\n')
    item = effective_list(HumanTiers(), TiersSection(human=project)).item(12)
    assert item is not None
    assert (item.words, item.has_words) == ("a change under src/billing or src/payments", False)


def test_a_flag_of_approve_names_each_item_that_a_yes_on_an_issue_covers_only_when_named() -> None:
    named = sorted(built_in_item(key).number for key in NAMED_ITEM_FLAGS.values())
    assert named == [item.number for item in BUILT_IN_ITEMS if item.issue_coverage == "when named"]
