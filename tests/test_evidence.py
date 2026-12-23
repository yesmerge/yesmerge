"""`yesmerge evidence record|run|show` from the command line to the rows, and the verdict on the check
results of one head. A fake stands in for GitHub."""

import json
import os
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import (
    NICENESS_OF_A_FAMILY,
    FakeGithub,
    MakeRepository,
    RegisteredCheckout,
    git,
    held_test_slot,
    slot_lock_file,
)
from platform_marks import only_on_posix

from yesmerge.cli import evidence as evidence_module
from yesmerge.cli import main, test_slots
from yesmerge.cli.evidence import INSTRUCTION_TEXT_SKIP, LOG_FOLDER
from yesmerge.cli.lease import SESSION_MARKER_VARIABLE
from yesmerge.cli.test_slots import SLOT_WAIT_SECONDS, SlotKind
from yesmerge.domain.evidence import evidence_verdict
from yesmerge.models.evidence import EvidenceAtHead, EvidenceCheck, Verdict
from yesmerge.models.tier_changes import Tier
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.origins import command
from yesmerge.project import NO_COMMAND, ChecksSection
from yesmerge.store.connection import open_database
from yesmerge.store.evidence import evidence_at, newest_passed_tests, put_evidence_check
from yesmerge.store.logs import parsed_between
from yesmerge.store.projects import add_project
from yesmerge.store.tier_changes import tiers_of
from yesmerge.store.tool_runs import SLOT_WAIT_PURPOSE, TOOL_RUNS_LOG, LoggedToolRun, RunPurpose
from yesmerge.store.work import add_work_item, find_open_work_item

HEAD = "1" * 40
NEW_HEAD = "2" * 40
#: The merge base of `HEAD` and the default branch.
TESTS = "uv run pytest --cov --cov-report=xml:coverage.xml"
AT = datetime(2026, 9, 25, 10, 0, tzinfo=UTC)
#: The `[checks]` section of the project, and the same section with a coverage threshold.
SECTION = ChecksSection(precommit="uv run pre-commit run --all-files", tests=TESTS, coverage="diff-cover")
SECTION_AT_90 = SECTION.model_copy(update={"min_changed_line_coverage": 90.0})
SECTION_AT_0 = SECTION.model_copy(update={"min_changed_line_coverage": 0.0})
#: `SECTION` of a project without a coverage command.
SECTION_WITHOUT_COVERAGE = SECTION.model_copy(update={"coverage": NO_COMMAND})
#: `SECTION` as the text of `yesmerge.toml`.
CHECKS_SECTION = (
    f'[checks]\nprecommit = "{SECTION.precommit}"\ntests = "{SECTION.tests}"\ncoverage = "{SECTION.coverage}"\n'
)

#: A passed result of each check at `HEAD`, as the verdict demands it.
PASSED = {
    "precommit": EvidenceCheck(work_item_id=1, head_sha=HEAD, check="precommit", passed=True, detail="clean", at=AT),
    "tests": EvidenceCheck(
        work_item_id=1,
        head_sha=HEAD,
        check="tests",
        passed=True,
        detail="212 passed",
        at=AT,
        test_command=TESTS,
        changed_line_coverage=92.5,
    ),
    "stage_d": EvidenceCheck(
        work_item_id=1,
        head_sha=HEAD,
        check="stage_d",
        passed=True,
        detail="the page rendered",
        at=AT,
        exercised="the refusal of a blank name",
    ),
}


@pytest.mark.parametrize(
    ("changes", "section", "passed", "reason"),
    [
        ({}, SECTION, True, "precommit passed, tests passed, stage_d passed"),
        ({"stage_d": None}, SECTION, False, "missing: stage_d"),
        ({"precommit": None, "stage_d": None}, SECTION, False, "missing: precommit, stage_d"),
        ({"tests": {"passed": False}}, SECTION, False, "failed: tests"),
        ({}, None, False, "the project's yesmerge.toml has no [checks] tests command"),
        (
            {"tests": {"test_command": "uv run pytest tests/test_a.py"}},
            SECTION,
            False,
            f"tests ran 'uv run pytest tests/test_a.py', not the [checks] tests command {TESTS!r}",
        ),
        (
            {"tests": {"test_command": None}},
            SECTION,
            False,
            f"tests ran no command, not the [checks] tests command {TESTS!r}",
        ),
        ({"tests": {"changed_line_coverage": None}}, SECTION, False, "tests recorded no changed-line coverage"),
        (
            {"tests": {"changed_line_coverage": 90.0}},
            SECTION_AT_90,
            True,
            "precommit passed, tests passed, stage_d passed",
        ),
        (
            {"tests": {"changed_line_coverage": 89.5}},
            SECTION_AT_90,
            False,
            "tests recorded 89.5% changed-line coverage, below the [checks] min_changed_line_coverage of 90%",
        ),
        ({"tests": {"changed_line_coverage": 80.0}}, SECTION, True, "precommit passed, tests passed, stage_d passed"),
        (
            {"tests": {"changed_line_coverage": 79.0}},
            SECTION,
            False,
            "tests recorded 79% changed-line coverage, below the [checks] min_changed_line_coverage of 80%",
        ),
        (
            {"tests": {"changed_line_coverage": 0.0}},
            SECTION_AT_0,
            True,
            "precommit passed, tests passed, stage_d passed",
        ),
        (
            {"tests": {"changed_line_coverage": None}},
            SECTION_WITHOUT_COVERAGE,
            True,
            "precommit passed, tests passed, stage_d passed",
        ),
        (
            {"tests": {"changed_line_coverage": 10.0}},
            SECTION_WITHOUT_COVERAGE,
            True,
            "precommit passed, tests passed, stage_d passed",
        ),
    ],
    ids=[
        "all-passed",
        "missing-one",
        "missing-two",
        "failed",
        "no-checks-section",
        "scoped-test-command",
        "no-test-command",
        "no-coverage",
        "coverage-at-threshold",
        "coverage-below-threshold",
        "coverage-at-default",
        "coverage-below-default",
        "threshold-zero",
        "no-coverage-command",
        "low-coverage-without-a-coverage-command",
    ],
)
def test_the_verdict(  # noqa: PLR0913
    changes: dict[str, dict[str, object] | None], section: ChecksSection | None, passed: bool, reason: str
) -> None:
    checks = [
        check.model_copy(update=changes.get(name, {}))
        for name, check in PASSED.items()
        if name not in changes or changes[name] is not None
    ]
    verdict = evidence_verdict(checks, section)
    assert (verdict.passed, verdict.reason) == (passed, reason)


@pytest.fixture
def github_of_pr_7(registered_checkout: RegisteredCheckout, fake_github: FakeGithub) -> FakeGithub:
    """The registered repository `acme/widget` as the current folder, with a `[checks]` section. Its
    branch `feature` has an open work item without a PR number, and the head of the checkout is the
    head of the open PR #7."""
    checkout = registered_checkout.folder
    (checkout / "yesmerge.toml").write_text(CHECKS_SECTION)
    intake = Intake(tier="auto", criterion="criterion 1: a task of an approved plan")
    add_work_item(registered_checkout.connection, NewWorkItem(project_id=1, branch="feature", intake=intake, at=AT))
    fake_github.add(7, "feature", "OPEN")
    fake_github.head_sha = git(checkout, "rev-parse", "HEAD")
    return fake_github


def commit_new_head() -> str:
    """Commit a new head in the current checkout, and return the head."""
    git(Path.cwd(), "commit", "--quiet", "--allow-empty", "--message", "next")
    return git(Path.cwd(), "rev-parse", "HEAD")


def record(capsys: pytest.CaptureFixture[str], *arguments: str) -> str:
    """What `yesmerge evidence record 7 <arguments>` printed, after it exited 0."""
    assert main(["evidence", "record", "7", *arguments]) == 0
    return capsys.readouterr().out


def record_all(capsys: pytest.CaptureFixture[str]) -> None:
    """Record a passed result of each check."""
    record(capsys, "precommit", "--passed", "--detail", "clean")
    record(
        capsys,
        "tests",
        "--passed",
        "--detail",
        "212 passed",
        "--test-command",
        TESTS,
        "--changed-line-coverage",
        "92.5",
    )
    record(capsys, "stage_d", "--passed", "--detail", "the page rendered", "--exercised", "the refusal of a blank name")


def stored(head_sha: str) -> list[EvidenceCheck]:
    with open_database() as connection:
        return evidence_at(connection, 1, head_sha)


def test_each_check_is_recorded_at_the_checkouts_head_on_the_work_item_of_its_branch(
    github_of_pr_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    head = github_of_pr_7.head_sha
    assert record(capsys, "precommit", "--failed", "--detail", "ruff: 2 errors") == (
        f"recorded precommit of PR #7 at {head[:8]}: failed\n"
    )
    record_all(capsys)
    rows = {row.check: row for row in stored(head)}
    ignored = {"at", "head_sha"}
    assert {name: row.model_dump(exclude=ignored) for name, row in rows.items()} == {
        name: row.model_dump(exclude=ignored) for name, row in PASSED.items()
    }
    assert github_of_pr_7.compared == []
    with open_database() as connection:
        item = find_open_work_item(connection, 1, "feature")
    assert item is not None
    assert item.pr_number == 7


@pytest.mark.parametrize(
    ("session_marker", "outcome", "prefix"),
    [("1", "passed", "[Claude] "), (None, "failed", "")],
    ids=["passed-under-claude-code", "failed-outside-claude-code"],
)
def test_a_stage_d_record_posts_the_check_on_the_pr(  # noqa: PLR0913 -- three fixtures and the three values of a case, which a model of the case would only rename
    github_of_pr_7: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    session_marker: str | None,
    outcome: str,
    prefix: str,
) -> None:
    if session_marker is not None:
        monkeypatch.setenv(SESSION_MARKER_VARIABLE, session_marker)
    head = github_of_pr_7.head_sha
    record(capsys, "precommit", "--passed", "--detail", "clean")
    assert github_of_pr_7.comments == []
    printed = record(
        capsys, "stage_d", f"--{outcome}", "--detail", "the page rendered", "--exercised", "the refusal of a blank name"
    )
    assert github_of_pr_7.comments == [
        (
            7,
            f"{prefix}Stage D, the end-to-end check, {outcome} at {head[:8]}.\n\n"
            "**Exercised:** the refusal of a blank name\n\n**Ran and observed:** the page rendered",
        )
    ]
    assert printed.endswith(
        "posted the stage D check on PR #7: https://github.com/acme/widget/issues/7#issuecomment-1\n"
    )


def test_a_refused_stage_d_record_posts_nothing(github_of_pr_7: FakeGithub) -> None:
    pr_head = github_of_pr_7.head_sha
    github_of_pr_7.head_sha = NEW_HEAD
    arguments = ["stage_d", "--passed", "--detail", "the page rendered", "--exercised", "the refusal"]
    assert main(["evidence", "record", "7", *arguments]) == 1
    assert (stored(pr_head), github_of_pr_7.comments) == ([], [])


def test_carry_over_copies_the_newest_stage_d_record_to_the_new_head_and_posts_it(
    github_of_pr_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    old_head = github_of_pr_7.head_sha
    record(capsys, "stage_d", "--failed", "--detail", "the page broke", "--exercised", "the blank name")
    record(capsys, "stage_d", "--passed", "--detail", "the page rendered", "--exercised", "the refusal of a blank name")
    new_head = github_of_pr_7.head_sha = commit_new_head()
    printed = record(capsys, "stage_d", "--carry-over")
    detail = f"carried over from {old_head[:8]}, because no later commit changed what a person or a program sees"
    assert [(row.passed, row.exercised, row.detail) for row in stored(new_head)] == [
        (True, "the refusal of a blank name", detail)
    ]
    assert github_of_pr_7.comments[-1] == (
        7,
        f"Stage D, the end-to-end check, passed at {new_head[:8]}.\n\n"
        f"**Exercised:** the refusal of a blank name\n\n**Ran and observed:** {detail}",
    )
    assert printed.startswith(f"recorded stage_d of PR #7 at {new_head[:8]}: passed\n")


@pytest.mark.parametrize(
    ("earlier_outcome", "new_head", "refusal"),
    [
        (None, True, "PR #7 holds no stage_d record to carry over; run the stage-D check, and record it"),
        (
            "--failed",
            True,
            "the newest stage_d record of PR #7, at {old}, failed; run the stage-D check again, and record it",
        ),
        ("--passed", False, "the newest stage_d record of PR #7 already stands at {old}"),
    ],
    ids=["no-record", "failed-record", "record-at-this-head"],
)
def test_carry_over_refuses_a_missing_failed_or_current_stage_d_record_and_writes_nothing(  # noqa: PLR0913 -- two fixtures and the three values of a case, which a model of the case would only rename
    github_of_pr_7: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    earlier_outcome: str | None,
    new_head: bool,
    refusal: str,
) -> None:
    old_head = github_of_pr_7.head_sha
    if earlier_outcome is not None:
        record(capsys, "stage_d", earlier_outcome, "--detail", "the page rendered", "--exercised", "the refusal")
    head = github_of_pr_7.head_sha = commit_new_head() if new_head else old_head
    stored_before = stored(head)
    comments_before = list(github_of_pr_7.comments)
    assert main(["evidence", "record", "7", "stage_d", "--carry-over"]) == 1
    assert capsys.readouterr().err == f"yesmerge: {refusal.format(old=old_head[:8])}\n"
    assert (stored(head), github_of_pr_7.comments) == (stored_before, comments_before)


def test_a_new_head_keeps_the_results_of_the_old_one(
    github_of_pr_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    old_head = github_of_pr_7.head_sha
    record(capsys, "precommit", "--passed", "--detail", "clean")
    new_head = github_of_pr_7.head_sha = commit_new_head()
    record(capsys, "precommit", "--failed", "--detail", "ruff: 2 errors")
    assert [(row.head_sha, row.passed) for row in stored(old_head) + stored(new_head)] == [
        (old_head, True),
        (new_head, False),
    ]


def assert_refused(capsys: pytest.CaptureFixture[str], checkout_head: str, pr_head: str) -> None:
    """A record at `checkout_head` fails, names both heads and writes nothing."""
    assert main(["evidence", "record", "7", "precommit", "--passed", "--detail", "clean"]) == 1
    assert capsys.readouterr().err == (
        f"yesmerge: the current checkout is at {checkout_head}, but GitHub's head of PR #7 of acme/widget is"
        f" {pr_head}. Record the result from a checkout at the PR's head\n"
    )
    assert stored(checkout_head) + stored(pr_head) == []


def test_a_checkout_ahead_of_the_prs_head_is_refused(
    github_of_pr_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_head = github_of_pr_7.head_sha
    assert_refused(capsys, commit_new_head(), pr_head)


def test_a_checkout_behind_the_prs_head_is_refused(
    github_of_pr_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout_head = github_of_pr_7.head_sha
    github_of_pr_7.head_sha = commit_new_head()
    git(Path.cwd(), "reset", "--quiet", "--hard", checkout_head)
    assert_refused(capsys, checkout_head, github_of_pr_7.head_sha)


@pytest.mark.parametrize(
    "arguments",
    [
        ["stage_d", "--passed", "--detail", "the page rendered"],
        ["stage_d", "--failed", "--exercised", "the refusal"],
        ["stage_d", "--carry-over", "--detail", "the page rendered"],
        ["stage_d", "--carry-over", "--exercised", "the refusal"],
        ["stage_d", "--passed", "--carry-over", "--detail", "the page rendered", "--exercised", "the refusal"],
        ["tests", "--passed", "--detail", "212 passed", "--changed-line-coverage", "90"],
        ["tests", "--failed", "--detail", "3 failed", "--test-command", TESTS],
        ["tests", "--passed", "--detail", "212 passed", "--test-command", TESTS, "--changed-line-coverage", "100.5"],
        ["tests", "--passed", "--detail", "212 passed", "--test-command", TESTS, "--changed-line-coverage", "-1"],
        ["precommit", "--passed", "--detail", "clean", "--exercised", "the refusal"],
        ["precommit", "--passed", "--failed", "--detail", "clean"],
        ["precommit", "--detail", "clean"],
        ["precommit", "--passed", "--detail", " "],
    ],
    ids=[
        "stage-d-without-exercised",
        "stage-d-without-detail",
        "carry-over-with-detail",
        "carry-over-with-exercised",
        "carry-over-and-passed",
        "tests-without-command",
        "tests-without-coverage",
        "coverage-above-100",
        "coverage-below-0",
        "exercised-on-precommit",
        "passed-and-failed",
        "neither-passed-nor-failed",
        "blank-detail",
    ],
)
def test_a_record_the_command_line_refuses_writes_nothing(github_of_pr_7: FakeGithub, arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as refusal:
        main(["evidence", "record", "7", *arguments])
    assert refusal.value.code == 2
    assert stored(github_of_pr_7.head_sha) == []


def test_a_pr_that_is_not_open_is_refused(github_of_pr_7: FakeGithub, capsys: pytest.CaptureFixture[str]) -> None:
    github_of_pr_7.add(7, "feature", "MERGED")
    assert main(["evidence", "record", "7", "precommit", "--passed", "--detail", "clean"]) == 1
    assert capsys.readouterr().err == "yesmerge: PR #7 of acme/widget is not open\n"


def show(capsys: pytest.CaptureFixture[str], head_sha: str) -> EvidenceAtHead:
    capsys.readouterr()
    assert main(["evidence", "show", "7", "--head", head_sha, "--json"]) == 0
    return EvidenceAtHead.model_validate_json(capsys.readouterr().out)


def test_show_prints_the_results_at_the_head_and_their_verdict(
    github_of_pr_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    record(
        capsys, "tests", "--failed", "--detail", "3 failed", "--test-command", TESTS, "--changed-line-coverage", "40"
    )
    record_all(capsys)
    shown = show(capsys, github_of_pr_7.head_sha)
    assert [(check.check, check.passed) for check in shown.checks] == [
        ("precommit", True),
        ("stage_d", True),
        ("tests", True),
    ]
    assert shown.verdict == Verdict(passed=True, reason="precommit passed, tests passed, stage_d passed")
    assert show(capsys, NEW_HEAD) == EvidenceAtHead(
        pr=7, head_sha=NEW_HEAD, checks=[], verdict=Verdict(passed=False, reason="missing: precommit, tests, stage_d")
    )


def test_show_fails_the_verdict_of_a_project_without_a_checks_section(
    github_of_pr_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    Path("yesmerge.toml").write_text("", encoding="utf-8")
    record_all(capsys)
    assert show(capsys, github_of_pr_7.head_sha).verdict == Verdict(
        passed=False, reason="the project's yesmerge.toml has no [checks] tests command"
    )


#: The `[checks]` commands of `evidence run`, each standing in for its real command by what it prints.
PRINT_CLEAN = "echo every hook passed"
PRINT_PASSED_TESTS = "printf 'collected 3 items\\n===== 3 passed in 0.10s =====\\n\\n'"
PRINT_COVERAGE = "echo Coverage: 87.5%"
FAIL = "echo broken; exit 1"


def run_checks_section(precommit: str, tests: str, coverage: str) -> str:
    """`yesmerge.toml` with the three `[checks]` commands. A JSON string is a TOML string."""
    return f"[checks]\nprecommit = {json.dumps(precommit)}\ntests = {json.dumps(tests)}\ncoverage = {json.dumps(coverage)}\n"


#: The intake of the work item of `run_checkout`, unless a test passes the fixture another one.
RUN_INTAKE = Intake(tier="auto", criterion="criterion 1: a task of an approved plan")


@pytest.fixture
def run_checkout(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    tmp_path: Path,
    make_repository: MakeRepository,
    monkeypatch: pytest.MonkeyPatch,
    fake_github: FakeGithub,
    request: pytest.FixtureRequest,
) -> Path:
    """The current folder: the registered clone `acme/widget` of a bare `origin`, on the branch
    `feature` of the open PR #7, whose head is the checkout's head. The `[checks]` commands pass. The
    work item of `feature` has the intake that an indirect parameter gives, `RUN_INTAKE` without one."""
    toml = run_checks_section(PRINT_CLEAN, PRINT_PASSED_TESTS, PRINT_COVERAGE)
    checkout = make_repository.cloned(tmp_path, {"yesmerge.toml": toml})
    git(checkout, "checkout", "--quiet", "-b", "feature")
    with open_database() as connection:
        project, _ = add_project(connection, "acme/widget", checkout)
        intake = getattr(request, "param", RUN_INTAKE)
        add_work_item(connection, NewWorkItem(project_id=project.id, branch="feature", intake=intake, at=AT))
    monkeypatch.chdir(checkout)
    fake_github.add(7, "feature", "OPEN")
    fake_github.head_sha = git(checkout, "rev-parse", "HEAD")
    return checkout


def use_checks(checkout: Path, fake_github: FakeGithub, precommit: str, tests: str, coverage: str) -> str:  # noqa: PLR0913
    """Commit the `[checks]` commands as the new head of the checkout and of PR #7, and return the head."""
    (checkout / "yesmerge.toml").write_text(run_checks_section(precommit, tests, coverage))
    git(checkout, "commit", "--quiet", "--all", "--message", "checks")
    fake_github.head_sha = git(checkout, "rev-parse", "HEAD")
    return fake_github.head_sha


def stored_results(head_sha: str) -> dict[str, tuple[bool, str | None, float | None]]:
    """Each stored check at the head, by name: whether it passed, its test command and its coverage."""
    return {row.check: (row.passed, row.test_command, row.changed_line_coverage) for row in stored(head_sha)}


def test_run_records_precommit_and_tests_at_the_checkouts_head(
    run_checkout: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["evidence", "run", "7"]) == 0
    head = fake_github.head_sha
    assert stored_results(head) == {"precommit": (True, None, None), "tests": (True, PRINT_PASSED_TESTS, 87.5)}
    tests = next(row for row in stored(head) if row.check == "tests")
    logs = run_checkout / ".git" / LOG_FOLDER
    assert tests.detail == f"3 passed in 0.10s; `{PRINT_COVERAGE}` passed, output in {logs / 'coverage.log'}"
    assert (logs / "tests.log").read_text() == "collected 3 items\n===== 3 passed in 0.10s =====\n\n"
    printed = capsys.readouterr().out
    assert f"recorded tests of PR #7 at {head[:8]}: passed" in printed


@pytest.mark.parametrize(
    ("commands", "expected", "skipped"),
    [
        (
            (NO_COMMAND, PRINT_PASSED_TESTS, PRINT_COVERAGE),
            {"precommit": (True, None, None), "tests": (True, PRINT_PASSED_TESTS, 87.5)},
            ("precommit", f"not run: [checks] precommit is {NO_COMMAND}"),
        ),
        (
            (PRINT_CLEAN, PRINT_PASSED_TESTS, NO_COMMAND),
            {"precommit": (True, None, None), "tests": (True, PRINT_PASSED_TESTS, None)},
            ("coverage", f"3 passed in 0.10s; no changed-line coverage, because [checks] coverage is {NO_COMMAND}"),
        ),
    ],
    ids=["precommit-is-none", "coverage-is-none"],
)
def test_run_skips_a_command_that_the_project_sets_to_none(  # noqa: PLR0913 -- pytest gives each fixture and parameter by its name
    run_checkout: Path,
    fake_github: FakeGithub,
    commands: tuple[str, str, str],
    expected: dict[str, tuple[bool, str | None, float | None]],
    skipped: tuple[str, str],
) -> None:
    """`skipped` holds the command that sets none, and the detail of the check that records the skip."""
    head = use_checks(run_checkout, fake_github, *commands)
    assert main(["evidence", "run", "7"]) == 0
    assert stored_results(head) == expected
    command_name, detail = skipped
    check = "precommit" if command_name == "precommit" else "tests"
    assert next(row.detail for row in stored(head) if row.check == check) == detail
    logs = {log.stem for log in (run_checkout / ".git" / LOG_FOLDER).iterdir()}
    assert logs == {"precommit", "tests", "coverage"} - {command_name}


def missing_stage_d_line(head_sha: str) -> str:
    """The line with which `evidence run` names the missing `stage_d` record of PR #7 at the head."""
    return (
        f"PR #7 has no stage_d record at {head_sha[:8]}, and the gate's check `evidence` needs one. At stage D,"
        " run the check or record its skip, then record the result at this head with"
        ' `yesmerge evidence record 7 stage_d --passed|--failed --exercised "…" --detail "…"`. When no commit'
        " since the last stage_d record changed what a person or a program sees, run"
        " `yesmerge evidence record 7 stage_d --carry-over` instead\n"
    )


def test_run_ends_with_the_command_of_the_missing_stage_d_record(
    run_checkout: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["evidence", "run", "7"]) == 0
    assert capsys.readouterr().out.endswith(missing_stage_d_line(fake_github.head_sha))


@pytest.mark.parametrize(
    ("commands", "changed_files", "exit_status"),
    [
        ((FAIL, PRINT_PASSED_TESTS, PRINT_COVERAGE), None, 1),
        ((PRINT_CLEAN, FAIL, FAIL), ["docs/guide.md"], 0),
    ],
    ids=["a-check-failed", "documentation-only"],
)
def test_run_names_no_stage_d_record_after_a_failed_check_or_on_a_documentation_only_pr(  # noqa: PLR0913
    run_checkout: Path,
    fake_github: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    commands: tuple[str, str, str],
    changed_files: list[str] | None,
    exit_status: int,
) -> None:
    head = use_checks(run_checkout, fake_github, *commands)
    if changed_files is not None:
        fake_github.changed_files[7] = changed_files
    assert main(["evidence", "run", "7"]) == exit_status
    assert missing_stage_d_line(head) not in capsys.readouterr().out


def test_run_names_no_stage_d_record_at_a_head_that_holds_one(
    run_checkout: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    record(capsys, "stage_d", "--passed", "--detail", "the page rendered", "--exercised", "skipped: docs only")
    assert main(["evidence", "run", "7"]) == 0
    assert missing_stage_d_line(fake_github.head_sha) not in capsys.readouterr().out


def stage_d_of(head_sha: str) -> EvidenceCheck | None:
    """The stored `stage_d` result of PR #7 at the head."""
    return next((row for row in stored(head_sha) if row.check == "stage_d"), None)


@pytest.mark.parametrize(
    ("changed_files", "earlier_check", "skips"),
    [
        (["src/yesmerge/standards/cycle-standards.md", "plugin/skills/escape-line/SKILL.md"], None, True),
        (["plugin/skills/escape-line/SKILL.md"], "skipped: instruction text", False),
        (["plugin/skills/independent-review/RUBRIC.md"], "the scores of 3 stored findings", False),
        (["src/yesmerge/standards/cycle-standards.md", "src/yesmerge/prompts/reviewer.md"], None, False),
        (["plugin/skills/escape-line/SKILL.md", "plugin/skills/escape-line/check.py"], None, False),
    ],
    ids=[
        "a-standard-and-a-skill",
        "a-skill-after-a-skip",
        "a-skill-after-a-check",
        "a-standard-and-a-prompt",
        "a-skill-and-its-code",
    ],
)
def test_run_records_the_stage_d_skip_only_when_every_changed_file_is_the_text_of_a_standard_or_a_skill(  # noqa: PLR0913 -- one tuple of the case would read its values by index
    run_checkout: Path,
    fake_github: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    changed_files: list[str],
    earlier_check: str | None,
    skips: bool,
) -> None:
    fake_github.changed_files[7] = changed_files
    if earlier_check is not None:
        record(capsys, "stage_d", "--passed", "--detail", "an earlier head", "--exercised", earlier_check)
        fake_github.head_sha = commit_new_head()
        fake_github.comments.clear()
    assert main(["evidence", "run", "7"]) == 0
    head = fake_github.head_sha
    printed = capsys.readouterr().out
    stage_d = stage_d_of(head)
    if not skips:
        assert (stage_d, printed.endswith(missing_stage_d_line(head))) == (None, True)
        return
    assert stage_d is not None
    assert (stage_d.passed, stage_d.exercised) == (True, INSTRUCTION_TEXT_SKIP)
    assert stage_d.detail == (
        "every changed file is a .md file under src/yesmerge/standards/ or plugin/skills/,"
        f" and `{PRINT_PASSED_TESTS}` passed at this head"
    )
    assert [number for number, _ in fake_github.comments] == [7]
    assert printed.endswith(
        f"the stage-D skip of instruction text stands at {head[:8]} until a stage_d record at that head replaces it\n"
    )


@pytest.mark.parametrize(
    ("exercised", "review_fix", "carried"),
    [
        ("skipped: unseen change, a type hint", False, True),
        ("skipped: unseen change, a type hint", True, False),
        ("the refusal of a blank name", False, False),
    ],
    ids=["a-skip-over-a-merge-of-main", "a-skip-over-a-review-fix", "a-check-over-a-merge-of-main"],
)
def test_run_carries_a_stage_d_skip_only_over_clean_merges_of_the_default_branch(  # noqa: PLR0913 -- one tuple of the case would read its values by index
    run_checkout: Path,
    tmp_path: Path,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exercised: str,
    review_fix: bool,
    carried: bool,
) -> None:
    push_feature(run_checkout, fake_github)
    skipped_head = fake_github.head_sha
    record(capsys, "stage_d", "--passed", "--detail", "the unit tests cover it", "--exercised", exercised)
    if review_fix:
        (run_checkout / "fix.txt").write_text("a review fix")
        git(run_checkout, "add", "fix.txt")
        git(run_checkout, "commit", "--quiet", "--message", "a review fix")
        push_feature(run_checkout, fake_github)
    push_to_main(tmp_path, {"newer.txt": "from main"})
    github_shows_the_push_after_one_wait(monkeypatch, fake_github, run_checkout)
    assert main(["evidence", "run", "7"]) == 0
    head = git(run_checkout, "rev-parse", "HEAD")
    printed = capsys.readouterr().out
    stage_d = stage_d_of(head)
    if not carried:
        assert (stage_d, printed.endswith(missing_stage_d_line(head))) == (None, True)
        return
    assert stage_d is not None
    assert (stage_d.passed, stage_d.exercised) == (True, exercised)
    assert stage_d.detail == f"carried over from {skipped_head[:8]}, because each later commit is a clean merge of main"
    assert f"recorded stage_d of PR #7 at {head[:8]}: passed" in printed


@pytest.mark.parametrize(
    ("commands", "expected"),
    [
        ((FAIL, PRINT_PASSED_TESTS, PRINT_COVERAGE), {"precommit": (False, None, None)}),
        (
            (PRINT_CLEAN, FAIL, PRINT_COVERAGE),
            {"precommit": (True, None, None), "tests": (False, FAIL, None)},
        ),
        (
            (PRINT_CLEAN, PRINT_PASSED_TESTS, "echo Coverage: 40%; exit 1"),
            {"precommit": (True, None, None), "tests": (False, PRINT_PASSED_TESTS, 40.0)},
        ),
        (
            (PRINT_CLEAN, PRINT_PASSED_TESTS, FAIL),
            {"precommit": (True, None, None), "tests": (False, PRINT_PASSED_TESTS, None)},
        ),
        (
            (PRINT_CLEAN, PRINT_PASSED_TESTS, "echo Coverage: 79%"),
            {"precommit": (True, None, None), "tests": (False, PRINT_PASSED_TESTS, 79.0)},
        ),
    ],
    ids=["precommit-fails", "tests-fail", "coverage-below-threshold", "coverage-cannot-run", "coverage-below-minimum"],
)
def test_run_records_a_failed_check_and_exits_1(  # noqa: PLR0913
    run_checkout: Path,
    fake_github: FakeGithub,
    commands: tuple[str, str, str],
    expected: dict[str, tuple[bool, str | None, float | None]],
) -> None:
    head = use_checks(run_checkout, fake_github, *commands)
    assert main(["evidence", "run", "7"]) == 1
    assert stored_results(head) == expected


# The test reads `os.nice`, which Windows lacks. `test_project_commands` covers the Windows priority of a step.
@only_on_posix
def test_run_starts_each_check_with_its_children_at_low_os_priority(
    run_checkout: Path, fake_github: FakeGithub, tmp_path: Path
) -> None:
    """On 2026-12-16 two full suites at normal priority made the dashboard's board page take 205 s."""
    niceness = tmp_path / "niceness"
    write_niceness = f"({NICENESS_OF_A_FAMILY}) >> {niceness}"
    checks = (PRINT_CLEAN, PRINT_PASSED_TESTS, PRINT_COVERAGE)
    use_checks(run_checkout, fake_github, *(f"{write_niceness}; {check}" for check in checks))
    assert main(["evidence", "run", "7"]) == 0
    own = os.nice(0)
    assert [int(value) > own for value in niceness.read_text().split()] == [True] * 6


def test_run_reads_the_summary_and_the_coverage_without_colour_codes(
    run_checkout: Path, fake_github: FakeGithub
) -> None:
    tests = r"printf '\033[31m\033[1m1 failed\033[0m, \033[32m3 passed\033[0m in 0.10s\n'"
    coverage = r"printf '\033[1mCoverage: 85%%\033[0m\n'"
    head = use_checks(run_checkout, fake_github, PRINT_CLEAN, tests, coverage)
    assert main(["evidence", "run", "7"]) == 0
    row = next(row for row in stored(head) if row.check == "tests")
    assert (row.detail.split(";")[0], row.changed_line_coverage) == ("1 failed, 3 passed in 0.10s", 85.0)


def test_run_records_full_coverage_of_a_diff_that_changes_no_measured_line(
    run_checkout: Path, fake_github: FakeGithub
) -> None:
    coverage = "echo No lines with coverage information in this diff."
    head = use_checks(run_checkout, fake_github, PRINT_CLEAN, PRINT_PASSED_TESTS, coverage)
    assert main(["evidence", "run", "7"]) == 0
    assert stored_results(head)["tests"] == (True, PRINT_PASSED_TESTS, 100.0)


def test_run_records_the_tests_of_a_documentation_only_pr_as_passed_without_running_them(
    run_checkout: Path, fake_github: FakeGithub
) -> None:
    head = use_checks(run_checkout, fake_github, PRINT_CLEAN, FAIL, FAIL)
    fake_github.changed_files[7] = ["docs/guide.md"]
    assert main(["evidence", "run", "7"]) == 0
    assert stored_results(head) == {"precommit": (True, None, None), "tests": (True, None, None)}
    tests = next(row for row in stored(head) if row.check == "tests")
    assert tests.detail == "not run: documentation-only, 1 .md files under docs/"
    assert not (run_checkout / ".git" / LOG_FOLDER / "tests.log").exists()


def test_run_runs_the_tests_of_a_pr_that_changes_only_a_tested_document(
    run_checkout: Path, fake_github: FakeGithub
) -> None:
    toml = run_checks_section(PRINT_CLEAN, FAIL, PRINT_COVERAGE) + 'tested_documents = ["docs/architecture.md"]\n'
    (run_checkout / "yesmerge.toml").write_text(toml)
    git(run_checkout, "commit", "--quiet", "--all", "--message", "checks")
    head = fake_github.head_sha = git(run_checkout, "rev-parse", "HEAD")
    fake_github.changed_files[7] = ["docs/architecture.md"]
    assert main(["evidence", "run", "7"]) == 1
    assert stored_results(head) == {"precommit": (True, None, None), "tests": (False, FAIL, None)}


APP = 'def total(a, b):\n    """The sum."""\n    return a + b\n'


def commit_files(checkout: Path, fake_github: FakeGithub, files: Mapping[str, str]) -> str:
    """Commit the files as the new head of the checkout and of PR #7, and return the head."""
    for name, content in files.items():
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).write_text(content)
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", "files")
    fake_github.head_sha = git(checkout, "rev-parse", "HEAD")
    return fake_github.head_sha


@pytest.fixture
def counted_tests(run_checkout: Path, tmp_path: Path, fake_github: FakeGithub) -> tuple[str, Path]:
    """Checks whose tests command writes one line to a file outside the checkout at each run, at a
    head with `app.py` whose tests passed. The tests command, and the file of its runs."""
    runs = tmp_path / "runs.txt"
    tests = f"echo ran >> {runs.as_posix()}; {PRINT_PASSED_TESTS}"
    (run_checkout / "yesmerge.toml").write_text(
        run_checks_section(PRINT_CLEAN, tests, PRINT_COVERAGE), encoding="utf-8"
    )
    commit_files(run_checkout, fake_github, {"app.py": APP})
    assert main(["evidence", "run", "7"]) == 0
    return tests, runs


def test_run_carries_the_tests_of_an_earlier_head_to_a_head_that_changes_only_comments(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    run_checkout: Path, fake_github: FakeGithub, counted_tests: tuple[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    tests, runs = counted_tests
    earlier = fake_github.head_sha
    new_app = APP.replace('"""The sum."""', '"""The sum of both."""\n    # add them')
    head = commit_files(run_checkout, fake_github, {"app.py": new_app})
    capsys.readouterr()
    assert main(["evidence", "run", "7"]) == 0
    assert runs.read_text(encoding="utf-8") == "ran\n"
    assert stored_results(head) == {"precommit": (True, None, None), "tests": (True, tests, 87.5)}
    carried = next(row for row in stored(head) if row.check == "tests")
    original = next(row for row in stored(earlier) if row.check == "tests")
    assert carried.detail == f"carried from {earlier[:8]}, whose code the head keeps: {original.detail}"
    printed = capsys.readouterr().out
    assert (
        f"the change from {earlier[:8]} changes only comment lines, blank lines and docstrings of Python files"
        in printed
    )
    assert missing_stage_d_line(head) in printed


def test_run_carries_the_tests_without_coverage_of_a_project_whose_coverage_is_none(
    run_checkout: Path, tmp_path: Path, fake_github: FakeGithub
) -> None:
    runs = tmp_path / "runs.txt"
    tests = f"echo ran >> {runs.as_posix()}; {PRINT_PASSED_TESTS}"
    (run_checkout / "yesmerge.toml").write_text(run_checks_section(PRINT_CLEAN, tests, NO_COMMAND), encoding="utf-8")
    commit_files(run_checkout, fake_github, {"app.py": APP})
    assert main(["evidence", "run", "7"]) == 0
    new_app = APP.replace('"""The sum."""', '"""The sum of both."""')
    head = commit_files(run_checkout, fake_github, {"app.py": new_app})
    assert main(["evidence", "run", "7"]) == 0
    assert runs.read_text(encoding="utf-8") == "ran\n"
    assert stored_results(head) == {"precommit": (True, None, None), "tests": (True, tests, None)}


@pytest.mark.parametrize(
    "files",
    [{"app.py": APP.replace("a + b", "a - b")}, {"notes.txt": "a config"}, {"docs/guide.md": "# Guide\n"}],
    ids=["code", "other-file", "markdown"],
)
def test_run_reruns_the_tests_at_a_head_that_changes_more_than_comments(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    run_checkout: Path, fake_github: FakeGithub, counted_tests: tuple[str, Path], files: dict[str, str]
) -> None:
    tests, runs = counted_tests
    head = commit_files(run_checkout, fake_github, files)
    assert main(["evidence", "run", "7"]) == 0
    assert runs.read_text(encoding="utf-8") == "ran\nran\n"
    assert stored_results(head)["tests"] == (True, tests, 87.5)


#: A head that the repository of the checkout does not hold.
LOST_HEAD = "f" * 40


@pytest.mark.parametrize(
    "update",
    [{"test_command": "uv run pytest"}, {"head_sha": LOST_HEAD}, {"changed_line_coverage": 79.0}],
    ids=["another-tests-command", "a-head-the-repository-lacks", "coverage-below-minimum"],
)
def test_run_reruns_the_tests_when_the_newest_passed_tests_cannot_carry(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    run_checkout: Path, fake_github: FakeGithub, counted_tests: tuple[str, Path], update: dict[str, object]
) -> None:
    _, runs = counted_tests
    earlier = next(row for row in stored(fake_github.head_sha) if row.check == "tests")
    newest = earlier.model_copy(update={**update, "at": datetime.now(UTC)})
    with open_database() as connection:
        put_evidence_check(connection, newest)
    commit_files(run_checkout, fake_github, {"app.py": APP.replace("The sum.", "The sum of both.")})
    assert main(["evidence", "run", "7"]) == 0
    assert runs.read_text(encoding="utf-8") == "ran\nran\n"


@pytest.mark.parametrize(
    "update",
    [{"passed": False}, {"test_command": None}, {"head_sha": NEW_HEAD}],
    ids=["failed", "no-test-command", "at-the-asked-head"],
)
def test_newest_passed_tests_leaves_out_a_result_that_cannot_carry(update: dict[str, object]) -> None:
    with open_database() as connection:
        project, _ = add_project(connection, "acme/widget", Path("/checkout"))
        add_work_item(connection, NewWorkItem(project_id=project.id, branch="feature", intake=RUN_INTAKE, at=AT))
        put_evidence_check(connection, PASSED["tests"].model_copy(update=update))
        assert newest_passed_tests(connection, 1, NEW_HEAD) is None


@pytest.mark.parametrize("run_checkout", [None], indirect=True, ids=["untiered"])
def test_run_writes_the_first_tier_row_of_a_new_pr_before_any_check_runs(
    run_checkout: Path, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dashboard showed Look on a new tier-auto PR while its checks still ran."""
    fake_github.bodies[7], fake_github.labels[7] = "Tier: auto\n\nWhat the PR changes.", ["tier:auto"]
    tiers_during_the_checks: list[list[Tier]] = []

    real_test_slot = test_slots.test_slot

    @contextmanager
    def slot_after_a_read_of_the_tiers(kind: SlotKind, pr: int, checkout: Path) -> Generator[int]:
        with open_database() as connection:
            tiers_during_the_checks.append(tiers_of(connection, 1))
        with real_test_slot(kind, pr, checkout) as slot:
            yield slot

    monkeypatch.setattr(evidence_module, "test_slot", slot_after_a_read_of_the_tiers)
    assert main(["evidence", "run", "7"]) == 0
    assert tiers_during_the_checks == [["auto"]]


@pytest.mark.parametrize("run_checkout", [None], indirect=True, ids=["untiered"])
def test_run_refuses_a_pr_that_gives_its_untiered_work_item_no_tier_before_any_check_runs(
    run_checkout: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.bodies[7], fake_github.labels[7] = "What the PR changes.", ["tier:auto"]
    assert main(["evidence", "run", "7"]) == 1
    assert capsys.readouterr().err.startswith("yesmerge: PR #7 gives its work item no tier: ")
    assert not (run_checkout / ".git" / LOG_FOLDER).exists()


def test_run_refuses_a_checkout_with_uncommitted_files(
    run_checkout: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    (run_checkout / "notes.txt").write_text("draft")
    (run_checkout / "yesmerge.toml").write_text(run_checks_section(FAIL, FAIL, FAIL))
    assert main(["evidence", "run", "7"]) == 1
    assert capsys.readouterr().err == (
        "yesmerge: the checkout holds files that differ from HEAD: notes.txt, yesmerge.toml. Commit them or"
        " remove them, then run the checks again\n"
    )
    assert stored(fake_github.head_sha) == []


def push_to_main(tmp_path: Path, files: dict[str, str]) -> None:
    """Commit `files` on `main` of `origin` from another clone, as another PR's merge does."""
    other = tmp_path / "other"
    git(tmp_path, "clone", "--quiet", str(tmp_path / "origin.git"), str(other))
    for name, content in files.items():
        (other / name).write_text(content)
    git(other, "add", ".")
    git(other, "commit", "--quiet", "--allow-empty", "--message", "a newer main")
    git(other, "push", "--quiet", "origin", "main")


def push_feature(checkout: Path, fake_github: FakeGithub) -> None:
    """Push `feature` to `origin`, as the PR's head."""
    git(checkout, "push", "--quiet", "origin", "feature")
    fake_github.head_sha = git(checkout, "rev-parse", "HEAD")


def github_shows_the_push_after_one_wait(
    monkeypatch: pytest.MonkeyPatch, fake_github: FakeGithub, checkout: Path
) -> None:
    """Make GitHub show the checkout's head as the PR's head only after `run` waited once."""

    def wait(_: float) -> None:
        fake_github.head_sha = git(checkout, "rev-parse", "HEAD")

    monkeypatch.setattr(evidence_module, "sleep", wait)


def test_run_merges_a_default_branch_without_conflict_pushes_the_merge_and_checks_it(  # noqa: PLR0913
    run_checkout: Path,
    tmp_path: Path,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    push_feature(run_checkout, fake_github)
    push_to_main(tmp_path, {"newer.txt": "from main"})
    github_shows_the_push_after_one_wait(monkeypatch, fake_github, run_checkout)
    assert main(["evidence", "run", "7"]) == 0
    head = git(run_checkout, "rev-parse", "HEAD")
    assert git(run_checkout, "rev-parse", "origin/feature") == head
    assert (run_checkout / "newer.txt").read_text() == "from main"
    assert stored_results(head) == {"precommit": (True, None, None), "tests": (True, PRINT_PASSED_TESTS, 87.5)}
    printed = capsys.readouterr().out
    assert f"merged origin/main into feature and pushed {head[:8]}" in printed
    assert "the project's yesmerge.toml has no [complexity], so no feature checkpoint was recorded" in printed


def test_run_stops_at_a_merge_that_conflicts_and_names_the_files(  # noqa: PLR0913
    run_checkout: Path, tmp_path: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    (run_checkout / "shared.txt").write_text("from feature")
    git(run_checkout, "add", "shared.txt")
    git(run_checkout, "commit", "--quiet", "--message", "feature side")
    push_feature(run_checkout, fake_github)
    push_to_main(tmp_path, {"shared.txt": "from main"})
    assert main(["evidence", "run", "7"]) == 1
    assert capsys.readouterr().err == (
        "yesmerge: the merge of origin/main into feature conflicts in shared.txt. Resolve each conflict by the"
        " intent of both sides, commit the merge, push, and run the checks again\n"
    )
    assert git(run_checkout, "rev-parse", "origin/feature") == fake_github.head_sha
    assert stored(fake_github.head_sha) == []


@pytest.mark.parametrize(
    ("checkout_arguments", "shown"), [(["main"], "main"), (["--detach"], "a detached HEAD")], ids=["main", "detached"]
)
def test_run_refuses_a_checkout_at_the_prs_head_on_another_branch_than_the_prs(  # noqa: PLR0913
    run_checkout: Path,
    fake_github: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    checkout_arguments: list[str],
    shown: str,
) -> None:
    git(run_checkout, "checkout", "--quiet", *checkout_arguments)
    assert main(["evidence", "run", "7"]) == 1
    assert capsys.readouterr().err == f"yesmerge: {run_checkout} is on {shown}, not on feature, the branch of PR #7\n"
    assert not (run_checkout / ".git" / LOG_FOLDER).exists()


def test_run_refuses_a_pushed_merge_that_github_never_shows_as_the_prs_head(  # noqa: PLR0913
    run_checkout: Path,
    tmp_path: Path,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    push_feature(run_checkout, fake_github)
    push_to_main(tmp_path, {"newer.txt": "from main"})
    waits: list[float] = []
    monkeypatch.setattr(evidence_module, "sleep", waits.append)
    assert main(["evidence", "run", "7"]) == 1
    assert len(waits) == evidence_module.PUSHED_HEAD_READS - 1
    assert "but GitHub's head of PR #7 of acme/widget is" in capsys.readouterr().err
    assert stored(git(run_checkout, "rev-parse", "HEAD")) == []


def test_run_records_the_feature_checkpoint_after_every_check_passed(
    run_checkout: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    (run_checkout / "yesmerge.toml").write_text(
        run_checks_section(PRINT_CLEAN, PRINT_PASSED_TESTS, PRINT_COVERAGE)
        + '[complexity]\nruff = "ruff"\ncomplexipy = "complexipy"\n'
    )
    git(run_checkout, "commit", "--quiet", "--all", "--message", "complexity")
    fake_github.head_sha = git(run_checkout, "rev-parse", "HEAD")
    assert main(["evidence", "run", "7"]) == 0
    printed = capsys.readouterr().out
    assert f"feature recorded for feature at {fake_github.head_sha[:8]}" in printed
    assert "head − baseline +0 cognitive (src)" in printed


def test_run_refuses_a_checkout_at_another_head_than_the_prs_before_any_check_runs(
    run_checkout: Path, fake_github: FakeGithub
) -> None:
    pr_head = fake_github.head_sha
    commit_new_head()
    assert main(["evidence", "run", "7"]) == 1
    assert not (run_checkout / ".git" / LOG_FOLDER).exists()
    assert stored(pr_head) == []


@pytest.mark.parametrize(
    ("commands", "refusal"),
    [
        ((PRINT_CLEAN, PRINT_PASSED_TESTS, "echo all good"), "coverage.log holds no `Coverage: <n>%` line"),
        (
            ("git commit --quiet --allow-empty --message moved", PRINT_PASSED_TESTS, PRINT_COVERAGE),
            "HEAD moved from {head} while the checks ran",
        ),
        (
            ("echo x > stray.txt", PRINT_PASSED_TESTS, PRINT_COVERAGE),
            "the checkout holds files that differ from HEAD: stray.txt",
        ),
    ],
    ids=["coverage-without-its-line", "head-moved", "file-written"],
)
def test_run_refuses_to_record_a_passed_coverage_without_its_line_or_a_checkout_that_changed_while_the_checks_ran(  # noqa: PLR0913
    run_checkout: Path,
    fake_github: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    commands: tuple[str, str, str],
    refusal: str,
) -> None:
    head = use_checks(run_checkout, fake_github, *commands)
    assert main(["evidence", "run", "7"]) == 1
    assert refusal.format(head=head) in capsys.readouterr().err
    assert stored(head) == []


def test_run_waits_while_another_run_holds_the_test_slot(
    run_checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Up to 9 full suites ran at once on the machine."""
    waits: list[float] = []
    with held_test_slot() as release:

        def other_run_ends(seconds: float) -> None:
            waits.append(seconds)
            release()

        monkeypatch.setattr(test_slots, "sleep", other_run_ends)
        monkeypatch.setattr(test_slots, "LEAST_LOGGED_WAIT_SECONDS", 0.0)
        started = datetime.now(UTC)
        assert main(["evidence", "run", "7"]) == 0
    assert waits == [SLOT_WAIT_SECONDS]
    out = capsys.readouterr().out
    assert "waits for a test slot, number 2 in the queue" in out
    assert "took the test slot after" in out
    lines, _ = parsed_between(TOOL_RUNS_LOG, LoggedToolRun, started, datetime.now(UTC))
    assert [(line.purpose, line.pr) for line in lines if line.purpose == SLOT_WAIT_PURPOSE] == [(SLOT_WAIT_PURPOSE, 7)]


def test_only_the_tests_command_inherits_the_lock_of_the_test_slot(
    run_checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A check runs in a process group of its own, so the tests command keeps the slot held only
    through the inherited descriptor when `yesmerge evidence run` is killed first. Pre-commit and the
    coverage report run outside the slot."""
    lock_file = slot_lock_file()
    inherited: list[bool] = []
    real_run_to_log = command.run_to_log

    def run_and_look(  # noqa: PLR0913 -- the signature of `command.run_to_log`, as `run` calls it
        check: Sequence[str],
        folder: Path,
        environment: Mapping[str, str],
        log: Path,
        *,
        purpose: RunPurpose,
        inherited_descriptors: Sequence[int],
        low_priority: bool,
    ) -> int:
        inodes = [os.fstat(descriptor).st_ino for descriptor in inherited_descriptors]
        inherited.append(bool(inodes) and inodes == [lock_file.stat().st_ino])
        return real_run_to_log(
            check,
            folder,
            environment,
            log,
            purpose=purpose,
            inherited_descriptors=inherited_descriptors,
            low_priority=low_priority,
        )

    monkeypatch.setattr(command, "run_to_log", run_and_look)
    assert main(["evidence", "run", "7"]) == 0
    assert inherited == [False, True, False]
