"""`docs/architecture.md` names every command and its actions, every database table, every scheduled
job and every label that an instruction document files, so that a session reads the parts that
YesMerge already has before it adds one."""

import argparse
import re
from pathlib import Path

import pytest

from yesmerge.cli import command_parser
from yesmerge.cli.service import JOBS
from yesmerge.config.files import load_toml_model
from yesmerge.domain.places import PACKAGE_BELOW_CHECKOUT, process_documents
from yesmerge.domain.tiers import is_documentation_only
from yesmerge.models.github import ChangedFile
from yesmerge.origins import launchd
from yesmerge.project import PROJECT_CONFIG_FILE, ProjectConfig
from yesmerge.store.connection import open_database

_REPOSITORY = Path(__file__).parent.parent
ARCHITECTURE = (_REPOSITORY / "docs" / "architecture.md").read_text()
# The label names after the flag, up to the closing backtick or the next flag.
_FILED_LABELS = re.compile(r"--(?:add-)?label((?:\s+[a-z][a-z:-]*)+)(?=`|\s+--)")
_COMMANDS_SECTION = ARCHITECTURE.split("## The commands", 1)[1].split("\n## ", 1)[0]


def _subparsers_action(parser: argparse.ArgumentParser) -> argparse._SubParsersAction[argparse.ArgumentParser] | None:  # pyright: ignore[reportPrivateUsage] - the one subparsers class
    actions = parser._actions  # pyright: ignore[reportPrivateUsage] - argparse lists its subparsers nowhere else
    for action in actions:
        if isinstance(action, argparse._SubParsersAction):  # pyright: ignore[reportPrivateUsage] - the one subparsers class
            return action  # pyright: ignore[reportUnknownVariableType] - argparse types the action loosely
    return None


def subcommands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    action = _subparsers_action(parser)
    return dict(action.choices) if action else {}


_GROUPS = subcommands(command_parser())


def _command_actions() -> list[tuple[str, str]]:
    return [(group, action) for group, parser in sorted(_GROUPS.items()) for action in sorted(subcommands(parser))]


def _action_of_span(words: list[str], group: str) -> str | None:
    """A span that starts with a command's name, such as `attention notify`, names an action of that
    command alone. Every other span names its first word as an action of each command of the bullet."""
    words = words[1:] if words[0] == "yesmerge" else words
    if words[0] not in _GROUPS:
        return words[0]
    return words[1] if words[0] == group and len(words) > 1 else None


def _actions_named_for_group(group: str) -> set[str | None]:
    bullets = [bullet for bullet in _COMMANDS_SECTION.split("\n- ") if f"`yesmerge {group}`" in bullet]
    spans = [span.split() for bullet in bullets for span in re.findall(r"`([^`]+)`", bullet)]
    return {_action_of_span(words, group) for words in spans}


def _filed_labels() -> list[str]:
    names = [
        names
        for path in process_documents(_REPOSITORY / PACKAGE_BELOW_CHECKOUT)
        for names in _FILED_LABELS.findall(path.read_text())
    ]
    return sorted({label for labels in names for label in labels.split()})


def _tables() -> list[str]:
    with open_database() as connection:
        rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return sorted(name for (name,) in rows)


@pytest.mark.parametrize("command", sorted(_GROUPS))
def test_the_file_names_each_command(command: str) -> None:
    assert re.search(rf"`yesmerge {re.escape(command)}[` ]", ARCHITECTURE)


@pytest.mark.parametrize(("group", "action"), _command_actions())
def test_the_line_of_each_command_names_each_action(group: str, action: str) -> None:
    assert action in _actions_named_for_group(group)


def _parsers_without_handler(name: str, parser: argparse.ArgumentParser) -> list[str]:
    """The parsers below `parser` that `main` reaches with no handler: a parser without a `run` default,
    when the parser has no subparsers or when a subparser below it reaches no handler either. A parser
    with a `run` default covers its subparsers."""
    if callable(parser.get_default("run")):
        return []
    children = subcommands(parser)
    if not children:
        return [name]
    return [
        missing
        for child, subparser in children.items()
        for missing in _parsers_without_handler(f"{name} {child}", subparser)
    ]


def test_each_action_registers_the_handler_that_main_runs() -> None:
    assert _parsers_without_handler("yesmerge", command_parser()) == []


def test_the_file_names_each_table() -> None:
    assert [table for table in _tables() if f"`{table}`" not in ARCHITECTURE] == []


@pytest.mark.parametrize("label", [launchd.label(job.name) for job in JOBS])
def test_the_file_names_each_scheduled_job(label: str) -> None:
    assert f"`{label}`" in ARCHITECTURE


def test_the_instruction_documents_file_labels() -> None:
    assert {"cleanup", "escape", "human-action"} <= set(_filed_labels())


@pytest.mark.parametrize("label", _filed_labels())
def test_the_file_names_each_label_that_a_document_files(label: str) -> None:
    assert f"`{label}`" in ARCHITECTURE


def test_agents_md_names_the_file() -> None:
    assert "`docs/architecture.md`" in (_REPOSITORY / "AGENTS.md").read_text()


def test_a_pr_that_changes_only_the_file_runs_the_tests() -> None:
    """The tests of this module read the file, so the gate demands their records of such a PR."""
    change = ChangedFile(path="docs/architecture.md", additions=1, deletions=1, status="modified")
    assert not is_documentation_only([change], load_toml_model(_REPOSITORY / PROJECT_CONFIG_FILE, ProjectConfig).checks)


def _help_of_command(name: str) -> str:
    action = _subparsers_action(command_parser())
    assert action, "the parser has no commands"
    choices: list[argparse.Action] = action._choices_actions  # pyright: ignore[reportPrivateUsage] - argparse keeps each command's help here alone
    helps = {choice.dest: str(choice.help) for choice in choices}
    return " ".join(helps[name].split())


def _bullet_of_resolve() -> str:
    bullet = next(bullet for bullet in _COMMANDS_SECTION.split("\n- ") if "`yesmerge resolve`" in bullet)
    return " ".join(bullet.split())


@pytest.mark.parametrize("text", [_help_of_command("resolve"), _bullet_of_resolve()], ids=["help", "architecture"])
def test_the_texts_of_resolve_say_that_it_files_the_after_the_merge_commands_only_before_the_probes_pass(
    text: str,
) -> None:
    assert "whose probes have not passed" in text
