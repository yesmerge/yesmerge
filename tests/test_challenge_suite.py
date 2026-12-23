"""`yesmerge challenge suite`: the suite file of this repository, and the command over the cases of a
suite. The fake sessions of `test_challenge_rule` stand in for each session and for each judge."""

from pathlib import Path

import pytest
from conftest import RegisteredCheckout, git
from test_challenge_rule import (
    BASE_DOCUMENT,
    DOCUMENT,
    RULE,
    SECOND_RULE,
    FakeSessions,
    commit_document,
    prepared_checkout,
)

from yesmerge.cli import challenge_suite, main
from yesmerge.domain.rule_test import without_rules
from yesmerge.origins import command

pytestmark = pytest.mark.usefixtures("claude_home", "codex_home")

#: The top folder of this repository.
REPOSITORY = Path(__file__).resolve().parent.parent
#: The number of cases of the suite.
SUITE_CASES = 11


@pytest.fixture
def checkout(registered_checkout: RegisteredCheckout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The registered repository `acme/widget` as the current folder, as `prepared_checkout` says."""
    return prepared_checkout(registered_checkout, monkeypatch, tmp_path)


def test_each_case_of_the_suite_names_a_task_and_rules_that_its_document_holds_once() -> None:
    suite = challenge_suite.read_suite(REPOSITORY)
    assert len(suite.cases) == SUITE_CASES
    assert len({case.name for case in suite.cases}) == SUITE_CASES
    for case in suite.cases:
        assert (REPOSITORY / case.task).is_file(), case.name
        without_rules((REPOSITORY / case.document).read_text(), case.rules)


def write_suite(folder: Path, *documents: str) -> None:
    """Write a suite file of one case per document in `documents`, each on `RULE` and `SECOND_RULE`."""
    cases = "".join(
        f'[[cases]]\nname = "case of {document}"\ndocument = "{document}"\ntask = "task.md"\n'
        f'rules = ["{RULE}", "{SECOND_RULE}"]\n\n'
        for document in documents
    )
    (folder / challenge_suite.SUITE_FILE).parent.mkdir(parents=True, exist_ok=True)
    (folder / challenge_suite.SUITE_FILE).write_text(cases)


def run_suite(monkeypatch: pytest.MonkeyPatch, sessions: FakeSessions) -> int:
    monkeypatch.setattr(command, "run_to_log", sessions)
    return main(["challenge", "suite", "--base", "HEAD"])


@pytest.mark.parametrize(
    ("base", "now", "exit_status", "result", "regressions"),
    [
        (BASE_DOCUMENT, DOCUMENT, 0, "better than at {commit} in 2 and worse in 0", "none"),
        (DOCUMENT, BASE_DOCUMENT, 1, "better than at {commit} in 0 and worse in 2", "case of rules.md"),
    ],
    ids=["better", "regression"],
)
def test_the_suite_runs_the_changed_cases_and_names_each_regression(  # noqa: PLR0913 -- the fixtures and the case
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    base: str,
    now: str,
    exit_status: int,
    result: str,
    regressions: str,
) -> None:
    (checkout / "same.md").write_text(DOCUMENT)
    git(checkout, "add", "same.md")
    commit_document(checkout, base)
    (checkout / "rules.md").write_text(now)
    write_suite(checkout, "same.md", "rules.md")
    commit = git(checkout, "rev-parse", "HEAD")
    sessions = FakeSessions()
    assert run_suite(monkeypatch, sessions) == exit_status
    assert len(sessions.session_commands) == 4
    printed = capsys.readouterr().out
    assert f"## case 1: case of same.md\nthe document is the same at {commit}, so no session starts\n" in printed
    assert "- case of same.md: the document is the same\n" in printed
    assert (
        f"- case of rules.md: changed the output in 2 of 2 pairs: the session with the document as it stands "
        f"followed the rules {result.format(commit=commit)}\n" in printed
    )
    assert printed.endswith(f"cases that follow the rules worse than at {commit}: {regressions}\n")


def test_the_suite_stops_at_the_first_case_that_fails(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_document(checkout, BASE_DOCUMENT)
    (checkout / "rules.md").write_text(DOCUMENT)
    write_suite(checkout, "rules.md", "rules.md")
    monkeypatch.setattr("yesmerge.cli.challenge_rule._refused_by_pacing", lambda: True)
    sessions = FakeSessions()
    assert run_suite(monkeypatch, sessions) == 1
    printed = capsys.readouterr().out
    assert printed.endswith("the suite stops at case 1\n")
    assert "## case 2" not in printed
