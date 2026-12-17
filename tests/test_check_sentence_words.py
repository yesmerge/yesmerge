"""The check `scripts/check_sentence_words.py`, over git repositories of a test, and over this repository,
which runs the check in `yesmerge evidence run`."""

from pathlib import Path

import check_sentence_words
import pytest
from conftest import OWN_PROJECT_CONFIG, MakeRepository, git
from test_instruction_text import sentence_of

from yesmerge.config import load_machine_config
from yesmerge.config.files import load_toml_model_without_unknown_keys
from yesmerge.domain.instruction_text import MAXIMUM_SENTENCE_WORDS
from yesmerge.project import ProjectConfig

SKILL = "plugin/skills/demo/SKILL.md"
PROMPT = "src/yesmerge/prompts/demo/new.md"
ADDON_PROMPT = "addons/demo/src/demo_addon/prompts/new.md"
LONG_WORDS = MAXIMUM_SENTENCE_WORDS + 1


def write(folder: Path, path: str, text: str) -> None:
    (folder / path).parent.mkdir(parents=True, exist_ok=True)
    (folder / path).write_text(text)


def commit_all(folder: Path, message: str) -> None:
    git(folder, "add", "--all")
    git(folder, "commit", "--quiet", "--message", message)


@pytest.fixture
def branch(make_repository: MakeRepository, tmp_path: Path) -> Path:
    """A repository whose `main` holds a skill with one long sentence, on the branch `work` from `main`."""
    folder = make_repository(tmp_path / "repository", None)
    write(folder, SKILL, f"# Demo\n\n{sentence_of(LONG_WORDS, 'Old')}\n\nShort.\n")
    commit_all(folder, "skill")
    git(folder, "checkout", "--quiet", "-b", "work")
    return folder


def reports(folder: Path) -> list[str]:
    return check_sentence_words.long_sentence_reports(folder, "main", load_machine_config().call_timeout_seconds)


def test_a_long_sentence_that_the_branch_adds_is_reported_with_its_file_line_and_count(branch: Path) -> None:
    write(branch, SKILL, f"# Demo\n\n{sentence_of(LONG_WORDS, 'Old')}\n\nShort.\n\n{sentence_of(LONG_WORDS, 'New')}\n")
    assert reports(branch) == [f"{SKILL}:7: {LONG_WORDS} words: New word word word word word word word …"]


@pytest.mark.parametrize("document", [PROMPT, ADDON_PROMPT], ids=["a prompt of the core", "a prompt of an add-on"])
def test_a_long_sentence_of_a_staged_new_document_is_reported(branch: Path, document: str) -> None:
    write(branch, document, f"{sentence_of(LONG_WORDS, 'New')}\n")
    git(branch, "add", document)
    assert [line.split(":")[0] for line in reports(branch)] == [document]


def test_a_long_sentence_that_the_merge_base_holds_is_no_change(branch: Path) -> None:
    rewrapped = sentence_of(LONG_WORDS, "Old").replace("word word ", "word\nword ", 1)
    write(branch, SKILL, f"# Demo\n\n{rewrapped}\n\nShort, now longer.\n")
    commit_all(branch, "rewrap")
    assert reports(branch) == []


@pytest.mark.parametrize(
    "merge_arguments",
    [["--no-edit"], ["--no-commit", "--no-ff"]],
    ids=["committed merge", "merge result without a commit, as yesmerge deliver makes it"],
)
def test_a_long_sentence_that_the_branch_merges_from_main_is_no_change(
    branch: Path, merge_arguments: list[str]
) -> None:
    git(branch, "checkout", "--quiet", "main")
    write(branch, SKILL, f"# Demo\n\n{sentence_of(LONG_WORDS, 'Main')}\n\nShort.\n")
    commit_all(branch, "main grows")
    git(branch, "checkout", "--quiet", "work")
    write(branch, "notes.txt", "work\n")
    commit_all(branch, "work")
    git(branch, "merge", "--quiet", *merge_arguments, "main")
    assert reports(branch) == []


@pytest.mark.parametrize(
    ("path", "text"),
    [
        (SKILL, f"# Demo\n\n```text\n{sentence_of(LONG_WORDS, 'Code')}\n```\n"),
        ("docs/notes.md", f"{sentence_of(LONG_WORDS, 'Docs')}\n"),
        ("plugin/skills/demo/notes.txt", f"{sentence_of(LONG_WORDS, 'Text')}\n"),
    ],
    ids=["code block", "outside the instruction folders", "not markdown"],
)
def test_a_long_sentence_outside_the_prose_of_an_instruction_document_is_not_reported(
    branch: Path, path: str, text: str
) -> None:
    write(branch, path, text)
    git(branch, "add", "--all")
    assert reports(branch) == []


def test_a_long_sentence_of_a_renamed_document_that_the_old_path_holds_is_no_change(branch: Path) -> None:
    moved = "plugin/skills/moved/SKILL.md"
    (branch / moved).parent.mkdir(parents=True)
    git(branch, "mv", SKILL, moved)
    with (branch / moved).open("a") as document:
        document.write(f"\n{sentence_of(LONG_WORDS, 'New')}\n")
    assert [line.split(":")[:2] for line in reports(branch)] == [[moved, "7"]]


def test_a_deleted_document_is_not_reported(branch: Path) -> None:
    git(branch, "rm", "--quiet", SKILL)
    assert reports(branch) == []


def test_main_prints_the_reports_and_exits_1_and_exits_0_without_one(
    branch: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(branch)
    assert check_sentence_words.main(["main"]) == 0
    write(branch, SKILL, f"# Demo\n\n{sentence_of(LONG_WORDS, 'New')}\n")
    assert check_sentence_words.main(["main"]) == 1
    assert capsys.readouterr().out.splitlines()[-2:] == [
        f"{SKILL}:3: {LONG_WORDS} words: New word word word word word word word …",
        check_sentence_words.HOW_TO_FIX,
    ]


def test_main_without_the_branch_prints_its_usage() -> None:
    with pytest.raises(SystemExit, match="usage: check_sentence_words.py"):
        check_sentence_words.main([])


def test_each_new_sentence_of_this_repository_s_instruction_documents_holds_at_most_30_words() -> None:
    config, _ = load_toml_model_without_unknown_keys(OWN_PROJECT_CONFIG, ProjectConfig)
    branch = f"origin/{config.project.default_branch}"
    found = check_sentence_words.long_sentence_reports(
        OWN_PROJECT_CONFIG.parent, branch, load_machine_config().call_timeout_seconds
    )
    assert found == [], "\n".join([*found, check_sentence_words.HOW_TO_FIX])
