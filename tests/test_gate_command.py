"""`yesmerge gate check`, from the command line to the printed table and JSON, in a real repository
with a bare `origin`. A fake stands in for GitHub. The registered repository
`acme/widget` holds the work item of PR #7 on `feature` at tier auto, with its evidence and its
complexity checkpoint at the head, and the work item of PR #8 on `other` at tier human, without a yes."""

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import COMMENT_URL, FakeGithub, MakeRepository, RegisteredCheckout, git
from sample_rows import PARENT_ROWS, insert
from test_direction import answer_row

from yesmerge.cli import main
from yesmerge.domain import gate
from yesmerge.domain.backlog import ItemText, item_body
from yesmerge.domain.tiers import CHALLENGE_REASON_PREFIX, CHECKPOINT_REASON_PREFIX, answer_reason_words
from yesmerge.models.approvals import HumanWords, NewIssueDecision
from yesmerge.models.challenges import NewChallenge
from yesmerge.models.complexity import CheckpointKind, NewCheckpoint
from yesmerge.models.evidence import CheckName, EvidenceCheck
from yesmerge.models.github import CheckRun, Comment
from yesmerge.models.tier_changes import NewTierChange, Tier
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.origins import github
from yesmerge.store.approvals import add_issue_decisions
from yesmerge.store.challenges import add_challenge
from yesmerge.store.complexity import add_checkpoint
from yesmerge.store.evidence import put_evidence_check
from yesmerge.store.rows import utc_text
from yesmerge.store.tier_changes import add_tier_change
from yesmerge.store.work import add_work_item, set_pr_number

NOW = datetime(2026, 9, 26, 9, 0, tzinfo=UTC)
HEAD = "c" * 40
BASE = "b" * 40
CHECK_NAMES = [
    "tier_history",
    "intake_line",
    "issue_stays_open",
    "escape_line",
    "checkpoint",
    "protected_paths",
    "review_clean",
    "escalations_answered",
    "direction",
    "approval",
    "evidence",
    "ci_jobs",
    "manifest",
    "migrations",
    "mergeable",
    "previous_delivery",
]
YESMERGE_TOML = """
[project]
default_branch = "main"

[checks]
precommit = "make lint"
tests = "make test"
coverage = "make coverage"
ci_jobs = ["tests"]

[deliver]
migrate = { run = "make migrate", timeout = "15m" }
migrations = "db/migrations/*.py"

[guard]
protected_paths = [".agent/"]

[complexity]
ruff = "ruff"
complexipy = "complexipy"
"""
INTAKE_LINE = {
    7: 'Tier: auto — criterion 1: "a task of an approved design and plan"',
    8: 'Tier: human — list: "spend"',
}


def add_pull_request(fake: FakeGithub, number: int, branch: str) -> None:
    """An open PR on `branch` with its intake line, which changes `app/widget.py`."""
    fake.add(number, branch, "OPEN", opened=NOW)
    fake.bodies[number] = f"{INTAKE_LINE.get(number, '')}\n\nWhat the PR builds."
    fake.changed_files[number] = ["app/widget.py"]


@pytest.fixture
def fake(fake_github: FakeGithub) -> FakeGithub:
    fake_github.head_sha = HEAD
    fake_github.merge_base = BASE
    fake_github.mergeable = "MERGEABLE"
    fake_github.check_runs_at[HEAD] = [CheckRun(name="tests (ubuntu-latest)", status="completed", conclusion="success")]
    add_pull_request(fake_github, 7, "feature")
    add_pull_request(fake_github, 8, "other")
    return fake_github


@pytest.fixture
def repository_folder(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """The primary checkout, a clone of a bare `origin`."""
    return make_repository.cloned(tmp_path, {"yesmerge.toml": YESMERGE_TOML})


@pytest.fixture
def checkout(registered_checkout: RegisteredCheckout) -> Path:
    return registered_checkout.folder


@pytest.fixture
def database(registered_checkout: RegisteredCheckout) -> sqlite3.Connection:
    connection = registered_checkout.connection
    items: tuple[tuple[int, str, Tier], ...] = ((7, "feature", "auto"), (8, "other", "human"))
    for pr, branch, tier in items:
        item = add_work_item(
            connection, NewWorkItem(project_id=1, branch=branch, intake=Intake(tier=tier, criterion="c"), at=NOW)
        )
        assert item is not None
        set_pr_number(connection, item, pr)
    for check in ("precommit", "tests", "stage_d"):
        put_evidence_check(connection, evidence(check))
    add_checkpoint(connection, checkpoint("feature", HEAD, 110))
    return connection


def evidence(check: CheckName) -> EvidenceCheck:
    return EvidenceCheck(
        check=check,
        passed=True,
        detail="ok",
        test_command="make test" if check == "tests" else None,
        changed_line_coverage=100.0 if check == "tests" else None,
        exercised="the widget page" if check == "stage_d" else None,
        work_item_id=1,
        head_sha=HEAD,
        at=NOW,
    )


def checkpoint(kind: CheckpointKind, head: str, cognitive: int) -> NewCheckpoint:
    totals = {"cognitive_tests": 0, "cyclomatic_src": 0, "source_lines": None, "source_functions": None}
    totals |= {"source_classes": None, "source_parameters": None}
    return NewCheckpoint.model_validate(
        totals
        | {
            "cognitive_src": cognitive,
            "work_item_id": 1,
            "kind": kind,
            "label": "",
            "base_sha": BASE,
            "head_sha": head,
            "recorded_at": NOW,
            "per_file": {"src/app.py": {"base": {"cognitive": 100}, "head": {"cognitive": cognitive}}},
        }
    )


def printed_json(capsys: pytest.CaptureFixture[str], *arguments: str) -> list[dict[str, Any]]:
    capsys.readouterr()
    assert main(["gate", "check", *arguments, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def failing_checks(result: dict[str, Any]) -> dict[str, str]:
    return {check["name"]: check["detail"] for check in result["checks"] if not check["passed"]}


@pytest.mark.usefixtures("database")
def test_a_pr_that_meets_every_check_passes_in_the_table_and_the_json(
    fake: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["gate", "check", "7"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[:2] for line in lines[:-1]] == [[name, "PASS"] for name in CHECK_NAMES]
    assert lines[1:5] == [
        f"intake_line           PASS  {INTAKE_LINE[7]}",
        "issue_stays_open      PASS  not a branch of a backlog issue",
        "escape_line           PASS  not an escape PR",
        "checkpoint            PASS  head − baseline +10 cognitive",
    ]
    assert lines[-1] == f"tier:auto @ {HEAD[:8]}: PASS — mergeable"
    (result,) = printed_json(capsys, "7")
    assert {key: result[key] for key in ("pr", "head", "tier", "passed")} == {
        "pr": 7,
        "head": HEAD,
        "tier": "auto",
        "passed": True,
    }
    assert [check["name"] for check in result["checks"]] == CHECK_NAMES
    assert {check["name"]: check["reason"] for check in result["checks"] if check["reason"]} == {"approval": "ok"}


@pytest.mark.usefixtures("database")
def test_a_ci_job_that_is_not_green_at_the_head_fails_the_gate(
    fake: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.check_runs_at[HEAD].append(CheckRun(name="tests (windows-latest)", status="completed", conclusion="failure"))
    (result,) = printed_json(capsys, "7")
    assert failing_checks(result) == {
        "ci_jobs": "not green at the head: tests (windows-latest) failure. "
        "`gh pr checks 7 --watch` waits for a queued or running job"
    }


@pytest.mark.usefixtures("database")
def test_a_pr_without_a_work_item_fails_tier_history_and_runs_no_other_check(
    fake: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    add_pull_request(fake, 9, "unknown")
    assert main(["gate", "check", "9"]) == 1
    tier_history, verdict = capsys.readouterr().out.splitlines()
    assert tier_history.startswith("tier_history  FAIL  no work item carries PR #9, and its branch unknown has no open")
    assert "`yesmerge lease sweep`" in tier_history
    assert verdict == f"no tier @ {HEAD[:8]}: FAIL — not mergeable"
    (result,) = printed_json(capsys, "9")
    assert (result["tier"], result["passed"], len(result["checks"])) == (None, False, 1)


def test_the_pr_of_an_untiered_work_item_fails_tier_history_and_the_gate_writes_no_tier_row(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert add_work_item(database, NewWorkItem(project_id=1, branch="backlog/9", intake=None, at=NOW)) is not None
    add_pull_request(fake, 9, "backlog/9")
    assert main(["gate", "check", "9"]) == 1
    tier_history, verdict = capsys.readouterr().out.splitlines()
    assert tier_history == "tier_history  FAIL  the work item of backlog/9 has no tier"
    assert verdict == f"no tier @ {HEAD[:8]}: FAIL — not mergeable"
    untiered = (
        "SELECT pr_number, (SELECT count(*) FROM tier_changes WHERE work_item_id = work_items.id) FROM work_items"
    )
    assert database.execute(f"{untiered} WHERE branch = 'backlog/9'").fetchall() == [(None, 0)]


def fail_the_files_read(fake: FakeGithub, _monkeypatch: pytest.MonkeyPatch) -> None:
    fake.failing.add("files")


def cut_the_files_list(_fake: FakeGithub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "PULL_REQUEST_FILE_LIMIT", 1)


@pytest.mark.parametrize(
    ("setup", "error"),
    [
        (fail_the_files_read, "`gh files` exited 1: HTTP 502"),
        (cut_the_files_list, "GitHub lists only the first 1 files of #7, so a protected path or a migration file may be missing"),
    ],
    ids=["failing-read", "cut-list"],
)  # fmt: skip
@pytest.mark.usefixtures("database")
def test_a_files_read_that_fails_or_may_be_cut_fails_each_check_that_made_it(  # noqa: PLR0913
    fake: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setup: Callable[[FakeGithub, pytest.MonkeyPatch], None],
    error: str,
) -> None:
    setup(fake, monkeypatch)
    (result,) = printed_json(capsys, "7")
    assert failing_checks(result) == {
        "checkpoint": error,
        "protected_paths": error,
        "approval": error,
        "evidence": error,
        "migrations": error,
    }


@pytest.mark.parametrize(
    ("complexity", "outcome"),
    [
        ("kept", (False, "no feature or review_round checkpoint; run `yesmerge complexity checkpoint --kind feature`")),
        ("removed", (True, gate.NO_COMPLEXITY_DETAIL)),
    ],
)  # fmt: skip
@pytest.mark.usefixtures("fake")
def test_a_python_pr_without_a_checkpoint_passes_only_in_a_project_without_complexity(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    database: sqlite3.Connection,
    checkout: Path,
    capsys: pytest.CaptureFixture[str],
    complexity: str,
    outcome: tuple[bool, str],
) -> None:
    """PR #7 at tier auto changes `app/widget.py`, and its work item has no complexity checkpoint."""
    database.execute("DELETE FROM complexity_checkpoints")
    if complexity == "removed":
        (checkout / "yesmerge.toml").write_text(YESMERGE_TOML.split("[complexity]")[0])
    (result,) = printed_json(capsys, "7")
    (measured,) = [check for check in result["checks"] if check["name"] == "checkpoint"]
    assert (measured["passed"], measured["detail"]) == outcome


@pytest.mark.usefixtures("database")
def test_a_tier_without_a_checkpoint_reads_no_diff(fake: FakeGithub, capsys: pytest.CaptureFixture[str]) -> None:
    fake.diff_too_large = True
    (result,) = printed_json(capsys, "8")
    (measured,) = [check for check in result["checks"] if check["name"] == "checkpoint"]
    assert (measured["passed"], measured["detail"]) == (True, "tier human needs no complexity checkpoint")
    assert "diff" not in fake.calls


@pytest.mark.usefixtures("database")
def test_a_diff_github_refuses_as_too_large_is_read_from_local_git(
    fake: FakeGithub, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.diff_too_large = True
    assert failing_checks(printed_json(capsys, "7")[0])["checkpoint"].startswith(
        f"GitHub refuses the diff of #7 as too large, and local git cannot read it: `git -C {checkout} fetch"
    )
    fake.merge_base = git(checkout, "rev-parse", "HEAD")
    git(checkout, "checkout", "--quiet", "-b", "feature")
    (checkout / "logo.png").write_bytes(b"\x89PNG\0\0")
    git(checkout, "add", "logo.png")
    git(checkout, "commit", "--quiet", "--message", "a logo")
    git(checkout, "push", "--quiet", "origin", "feature")
    fake.head_sha = git(checkout, "rev-parse", "HEAD")
    assert failing_checks(printed_json(capsys, "7")[0])["checkpoint"] == (
        "a binary file at tier auto, which has no line count: logo.png; run: yesmerge tier demote <pr> "
        "--trigger list-item --reason 'list item 11: \"a binary file\"'"
    )


@pytest.mark.usefixtures("database")
def test_a_plan_with_a_refused_manifest_fails_the_manifest_check_at_the_head(
    fake: FakeGithub, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / "yesmerge.toml").write_text(
        YESMERGE_TOML.replace("[project]\n", '[project]\nplans_dir = "docs/plans"\n')
    )
    plan = "docs/plans/2026-10-27-widget-plan.md"
    git(checkout, "checkout", "--quiet", "-b", "feature")
    (checkout / "docs" / "plans").mkdir(parents=True)
    (checkout / plan).write_text(
        "# Plan\n\n## Tasks\n\n```yaml\nname: widget\ntasks:\n  - id: T1\n    title: a: b\n```\n"
    )
    git(checkout, "add", plan)
    git(checkout, "commit", "--quiet", "--message", "a plan")
    git(checkout, "push", "--quiet", "origin", "feature")
    git(checkout, "checkout", "--quiet", "-")
    fake.head_sha = git(checkout, "rev-parse", "feature")
    fake.changed_files[7] = [plan]
    fake.file_statuses[plan] = "added"
    assert failing_checks(printed_json(capsys, "7")[0])["manifest"] == (
        f"{plan} line 9: the reader cannot read the yaml: mapping values are not allowed here"
    )


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    ("addition", "detail"),
    [
        (
            '\n[tiers]\nsmall_change_paths = [".agent/"]\n',
            "markdown changes to protected paths at tier auto, within the limits: .agent/rules.md (+12 bytes); "
            "run `yesmerge challenge pr 7 --signal protected-change`",
        ),
        ('\n[review]\ncoding_standards = ".agent/rules.md"\n', "protected paths need tier human: .agent/rules.md"),
    ],
    ids=["small-change-paths", "coding-standards-under-a-protected-prefix"],
)
def test_a_small_change_to_a_protected_markdown_file_is_measured_between_the_merge_base_and_the_head(  # noqa: PLR0913 -- pytest gives each fixture and the case as one parameter
    addition: str, detail: str, fake: FakeGithub, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A file under `[tiers] small_change_paths` waits for the small-change check. The file that
    `[review] coding_standards` names stays as protected as a prefix of `[guard] protected_paths` makes it."""
    rules = checkout / ".agent" / "rules.md"
    rules.parent.mkdir()
    rules.write_text("".join(f"rule {number}\n" for number in range(50)))
    git(checkout, "add", ".agent")
    git(checkout, "commit", "--quiet", "--message", "the rules")
    fake.merge_base = git(checkout, "rev-parse", "HEAD")
    git(checkout, "checkout", "--quiet", "-b", "feature")
    rules.write_text(rules.read_text().replace("rule 7\n", "rule 7, read twice\n"))
    git(checkout, "commit", "--quiet", "--all", "--message", "a reworded rule")
    git(checkout, "push", "--quiet", "origin", "feature")
    fake.head_sha = git(checkout, "rev-parse", "HEAD")
    fake.changed_files[7] = [".agent/rules.md"]
    (checkout / "yesmerge.toml").write_text(YESMERGE_TOML + addition)
    (result,) = printed_json(capsys, "7")
    (protected,) = [check for check in result["checks"] if check["name"] == "protected_paths"]
    assert (protected["passed"], protected["detail"]) == (False, detail)


@pytest.mark.parametrize(
    ("addition", "outcome"),
    [
        ("\n[tiers]\nauto_daily_cap = 120\n", (True, "changes no protected path")),
        ('\n[tiers]\nsmall_change_paths = [".agent/"]\n', (False, "protected paths need tier human: yesmerge.toml")),
        ('\n[review]\ncoding_standards = "docs/rules.md"\n', (False, "protected paths need tier human: yesmerge.toml")),
    ],
    ids=["another-key", "a-protecting-key", "coding-standards"],
)
@pytest.mark.usefixtures("database")
def test_a_change_to_yesmerge_toml_is_protected_only_at_a_protecting_key(  # noqa: PLR0913
    addition: str, outcome: tuple[bool, str], fake: FakeGithub, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.merge_base = git(checkout, "rev-parse", "HEAD")
    git(checkout, "checkout", "--quiet", "-b", "feature")
    with (checkout / "yesmerge.toml").open("a") as config:
        config.write(addition)
    git(checkout, "commit", "--quiet", "--all", "--message", "a changed config")
    git(checkout, "push", "--quiet", "origin", "feature")
    fake.head_sha = git(checkout, "rev-parse", "HEAD")
    fake.changed_files[7] = ["yesmerge.toml"]
    (result,) = printed_json(capsys, "7")
    (protected,) = [check for check in result["checks"] if check["name"] == "protected_paths"]
    assert (protected["passed"], protected["detail"]) == outcome


@pytest.mark.parametrize(
    ("comments", "outcome"),
    [
        ([], (False, 'protected paths need tier human: src/tax/rate.py (list item 12: "a change of the tax rules")')),
        (["[Claude] Own item 12 does not match: the PR renames a variable"], (True, "changes no protected path")),
    ],
    ids=["words-match", "words-do-not-match"],
)
@pytest.mark.usefixtures("database")
def test_a_path_of_an_own_item_needs_tier_human_until_a_comment_says_its_words_do_not_match(  # noqa: PLR0913 -- the fixtures and the case
    comments: list[str], outcome: tuple[bool, str], fake: FakeGithub, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    own_item = '\n[tiers.human.own.12]\nwords = "a change of the tax rules"\npaths = ["src/tax/"]\n'
    (checkout / "yesmerge.toml").write_text(YESMERGE_TOML + own_item)
    fake.changed_files[7] = ["src/tax/rate.py"]
    fake.conversation[7] = [
        Comment(
            id=key,
            url=COMMENT_URL,
            body=body,
            author="msoikis",
            author_role="OWNER",
            created_at=datetime(2026, 10, 20, tzinfo=UTC),
        )
        for key, body in enumerate(comments)
    ]
    (result,) = printed_json(capsys, "7")
    (protected,) = [check for check in result["checks"] if check["name"] == "protected_paths"]
    assert (protected["passed"], protected["detail"]) == outcome


def test_an_escalated_finding_fails_the_check_escalations_answered_until_the_challenger_keeps_it(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    for table, row in PARENT_ROWS:
        if table in {"review_runs", "review_findings"}:
            insert(database, table, row)
    database.commit()
    (result,) = printed_json(capsys, "7")
    assert failing_checks(result) == {
        "escalations_answered": "1 escalated finding(s) without a keep answer, first finding 1, 7-code-00, scores 8 and "
        "is escalated; run `yesmerge challenge pr 7 --signal escalation --finding 1`"
    }
    answer = answer_row("escalation", "finding:1", "keep-fix")
    add_challenge(database, NewChallenge.model_validate(answer.model_dump(exclude={"id"})))
    (result,) = printed_json(capsys, "7")
    assert failing_checks(result) == {}


@pytest.mark.usefixtures("database")
def test_a_small_change_that_git_cannot_read_fails_the_check_with_the_pr_and_the_file(
    fake: FakeGithub, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.changed_files[7] = [".agent/rules.md"]
    (checkout / "yesmerge.toml").write_text(YESMERGE_TOML + '\n[tiers]\nsmall_change_paths = [".agent/"]\n')
    assert failing_checks(printed_json(capsys, "7")[0])["protected_paths"].startswith(
        "yesmerge cannot measure the change to .agent/rules.md in #7: "
    )


def test_a_yes_stands_until_a_migration_that_the_pr_carries_changes(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    own = "db/migrations/0002_widget.py"
    fake.changed_files[8] = [own]
    fake.file_statuses[own] = "added"
    said_at = utc_text(NOW)
    approval = {"decision": "yes", "said_at": said_at, "words": "yes", "said_in_session": "s", "recorded_at": said_at}
    insert(database, "approvals", approval | {"work_item_id": 2, "head_sha": "d" * 40})

    def approval_of_pr_8() -> str:
        (result,) = printed_json(capsys, "8")
        (check,) = [check for check in result["checks"] if check["name"] == "approval"]
        return f"{check['reason']}: {check['detail']}"

    fake.compared_paths = ("db/migrations/0001_other.py", "app/widget.py")
    assert approval_of_pr_8().startswith("ok: approved at ")
    fake.compared_paths = (own,)
    assert approval_of_pr_8() == f"want-of-yes: migration files changed since the yes at dddddddd: {own}"
    fake.compared_paths = tuple(f"app/module_{index}.py" for index in range(300))
    assert approval_of_pr_8() == (
        ": GitHub lists only the first 300 files changed since dddddddd, so a changed migration file may be missing"
    )


@pytest.mark.usefixtures("fake")
def test_a_change_answer_after_the_yes_wants_a_new_yes_and_a_tier_move_does_not(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    said_at = utc_text(NOW)
    approval = {"decision": "yes", "said_at": said_at, "words": "yes", "said_in_session": "s", "recorded_at": said_at}
    insert(database, "approvals", approval | {"work_item_id": 2, "head_sha": HEAD})
    moves: tuple[tuple[Tier, int], ...] = (("auto", 1), ("human", 2))
    for tier, hours in moves:
        move = NewTierChange(work_item_id=2, tier=tier, cause="challenge", reason="", at=NOW + timedelta(hours=hours))
        add_tier_change(database, move)

    def approval_of_pr_8() -> tuple[str, str]:
        (result,) = printed_json(capsys, "8")
        (check,) = [check for check in result["checks"] if check["name"] == "approval"]
        return check["reason"], check["detail"]

    assert approval_of_pr_8()[0] == "ok"
    answer = answer_row("protected-change", "protected:texts", "change").model_copy(
        update={"work_item_id": 2, "ended_at": NOW + timedelta(hours=3)}
    )
    add_challenge(database, NewChallenge.model_validate(answer.model_dump(exclude={"id"})))
    reason, detail = approval_of_pr_8()
    assert reason == "want-of-yes"
    assert "after the yes came the small-change check's not small at " in detail


@pytest.mark.usefixtures("database")
def test_every_open_pr_comes_from_one_read_of_the_open_list(
    fake: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["gate", "check", "--all"]) == 1
    printed = capsys.readouterr().out
    assert printed.startswith("#7\ntier_history")
    assert "\n\n#8\ntier_history" in printed
    assert printed.endswith(f"tier:human @ {HEAD[:8]}: FAIL — not mergeable\n")
    assert fake.calls.count("open_pull_requests") == 1
    results = printed_json(capsys, "--all")
    assert [(result["pr"], result["passed"]) for result in results] == [(7, True), (8, False)]
    assert failing_checks(results[1]) == {
        "approval": "no yes recorded for #8; once the human says yes, record the words with "
        "`yesmerge approve 8 --quote '<their message>'`",
        "evidence": "missing: precommit, tests, stage_d",
    }


@pytest.mark.usefixtures("database")
def test_an_open_list_github_cannot_give_is_refused_with_exit_2(
    fake: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.failing.add("open_pull_requests")
    assert main(["gate", "check", "--all", "--json"]) == 2
    assert capsys.readouterr().err == "yesmerge: `gh open_pull_requests` exited 1: HTTP 502\n"


def test_a_folder_outside_every_registered_project_is_refused_with_exit_2(  # noqa: PLR0913
    tmp_path: Path, make_repository: MakeRepository, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(make_repository(tmp_path / "elsewhere", None))
    assert main(["gate", "check", "7"]) == 2
    assert "no project is registered at" in capsys.readouterr().err


@pytest.mark.usefixtures("database")
def test_the_cached_gate_counts_an_unsettled_mergeability_as_passing_and_reads_github_once(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.mergeable = "UNKNOWN"
    assert failing_checks(printed_json(capsys, "7")[0]) == {
        "mergeable": "GitHub has not settled the mergeability; run the gate again in a moment"
    }
    (result,) = printed_json(capsys, "7", "--cached")
    assert result["passed"]
    stored = database.execute("SELECT kind FROM obs_github ORDER BY kind").fetchall()
    assert [kind for (kind,) in stored] == ["check_runs", "comparison", "diff", "files", "mergeable", "threads"]
    reads = len(fake.calls)
    printed_json(capsys, "7", "--cached")
    assert fake.calls[reads:] == []


def test_the_cached_gate_reads_the_forecast_line_through_the_cache_and_the_live_gate_reads_it_live(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    new = NewWorkItem(project_id=1, branch="backlog/402", intake=Intake(tier="auto", criterion="c"), at=NOW)
    item = add_work_item(database, new)
    assert item is not None
    set_pr_number(database, item, 9)
    add_pull_request(fake, 9, "backlog/402")
    fake.issues[402] = (
        "Issue 402",
        item_body(ItemText(why="why", where="app/widget.py", source="task T1", forecast=10)),
    )
    fake.labels[402] = ["backlog"]
    for arguments in (("9", "--cached"), ("9", "--cached"), ("9",)):
        printed_json(capsys, *arguments)
    # The cached runs read issue 402 once into the cache. The live run reads it once for the forecast
    # and once more for the walk of the approval, which a merge decision reads live at each read.
    assert fake.calls.count("issue") == 3
    stored = database.execute("SELECT kind FROM obs_github WHERE key = 'issue 402'").fetchall()
    assert stored == [("issue",)]


def test_the_live_gate_of_two_prs_reads_the_backlog_list_once(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """The check `escape_line` of each `backlog/<n>` PR reads the labels of its issue from one list."""
    for number, issue in ((9, 402), (10, 403)):
        new = NewWorkItem(project_id=1, branch=f"backlog/{issue}", intake=Intake(tier="auto", criterion="c"), at=NOW)
        item = add_work_item(database, new)
        assert item is not None
        set_pr_number(database, item, number)
        add_pull_request(fake, number, f"backlog/{issue}")
    main(["gate", "check", "9", "10", "--json"])
    assert len(json.loads(capsys.readouterr().out)) == 2
    assert fake.calls.count("open_backlog_issues") == 1


REPAIR_LINE = "Escape. Introduced by PR 8. Should have been caught by stage D. Review missed. Cause no-test."
NEEDS_A_LINE = "so the PR is an escape PR and needs an escape line"


def escape_line_detail(capsys: pytest.CaptureFixture[str], pr: int) -> str:
    (result,) = printed_json(capsys, str(pr))
    return next(
        f"{'PASS' if check['passed'] else 'FAIL'} {check['detail']}"
        for check in result["checks"]
        if check["name"] == "escape_line"
    )


@pytest.mark.parametrize(
    ("labels", "without_line"),
    [
        (("escape",), f"FAIL backlog issue 402 carries the label escape, {NEEDS_A_LINE}"),
        (("log-error",), f"FAIL backlog issue 402 carries the label log-error, {NEEDS_A_LINE}"),
        (("bug",), "PASS not an escape PR"),
    ],
    ids=["escape", "log-error", "neither"],
)
def test_the_pr_of_a_backlog_issue_with_a_repair_label_needs_an_escape_line(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    labels: tuple[str, ...],
    without_line: str,
) -> None:
    new = NewWorkItem(project_id=1, branch="backlog/402", intake=Intake(tier="auto", criterion="c"), at=NOW)
    item = add_work_item(database, new)
    assert item is not None
    set_pr_number(database, item, 9)
    add_pull_request(fake, 9, "backlog/402")
    fake.issues[402] = ("a defect", "")
    fake.labels[402] = ["backlog", *labels]
    assert escape_line_detail(capsys, 9).startswith(without_line)
    fake.pull_requests[8] = ("other", "MERGED", NOW)
    fake.bodies[9] = f"{REPAIR_LINE}\n{fake.bodies[9]}"
    assert escape_line_detail(capsys, 9) == "PASS introduced by #8, stage D, cause no-test, review missed"


@pytest.mark.parametrize(
    ("subject", "passes"),
    [
        ("Merge pull request #3160 from acme/widget-marks", True),
        ("Mark the widgets (#3160)", True),
        ("Merge pull request #31605 from acme/widget-marks", False),
        ("Undo the marks of #3160 in the widget", False),
    ],
    ids=["merge commit", "squashed commit", "longer number", "mention"],
)
def test_the_history_of_the_default_branch_proves_the_merge_of_a_pr_that_github_hides(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    database: sqlite3.Connection,
    fake: FakeGithub,
    checkout: Path,
    capsys: pytest.CaptureFixture[str],
    subject: str,
    *,
    passes: bool,
) -> None:
    assert database
    fake.failing_pull_requests.add(3160)
    fake.bodies[7] = f"{REPAIR_LINE.replace('PR 8', 'PR #3160')}\n{fake.bodies[7]}"
    assert escape_line_detail(capsys, 7).startswith("FAIL")
    git(checkout, "commit", "--quiet", "--allow-empty", "--message", subject)
    git(checkout, "push", "--quiet", "origin", "main")
    assert escape_line_detail(capsys, 7).startswith("PASS introduced by #3160" if passes else "FAIL")


def test_a_yes_on_an_issue_above_the_pr_passes_approval_and_reads_the_other_checks_at_tier_auto(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    item = add_work_item(
        database, NewWorkItem(project_id=1, branch="backlog/50", intake=Intake(tier="human", criterion="c"), at=NOW)
    )
    assert item is not None
    set_pr_number(database, item, 10)
    add_pull_request(fake, 10, "backlog/50")
    fake.bodies[10] = 'Tier: human — list: "spend"\n\nWhat the PR builds.'
    fake.parents[50] = 40
    yes = NewIssueDecision(
        message=HumanWords(said_at=NOW, words="", said_in_session=""),
        project_id=1,
        issue_numbers=(40,),
        decision="yes",
        items=(1, 2, 3, 5, 8),
        source="dashboard",
        recorded_at=NOW,
    )
    add_issue_decisions(database, [yes])
    (result,) = printed_json(capsys, "10")
    approval = next(check for check in result["checks"] if check["name"] == "approval")
    assert (approval["passed"], approval["detail"].startswith("yes on issue acme/widget#40 at ")) == (True, True)
    assert approval["detail"].endswith("covers item 3")
    assert failing_checks(result)["checkpoint"].startswith("no feature or review_round checkpoint")

    newer = HumanWords(said_at=NOW + timedelta(minutes=1), words="", said_in_session="")
    add_issue_decisions(database, [yes.model_copy(update={"message": newer, "items": (1, 2)})])
    failing = failing_checks(printed_json(capsys, "10")[0])
    assert "leaves out item 3" in failing["approval"]
    assert "checkpoint" not in failing

    fake.unknown.add(40)
    (result,) = printed_json(capsys, "10")
    failing = failing_checks(result)
    assert "HTTP 404" in failing["approval"]
    assert "checkpoint" not in failing


def test_approve_every_pr_holds_a_tier_auto_pr_and_a_pr_under_an_issue_s_yes_for_the_pr_s_own_yes(  # noqa: PLR0913 -- the fixtures
    fake: FakeGithub, database: sqlite3.Connection, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """While `approve_every_pr` is true, the tier-auto PR #7 fails the check `approval`. The yes on
    issue #40 covers no PR, so the checks read PR #10 at its tier human, and the checkpoint passes."""
    (checkout / "yesmerge.toml").write_text(YESMERGE_TOML + "\n[tiers]\napprove_every_pr = true\n")
    item = add_work_item(
        database, NewWorkItem(project_id=1, branch="backlog/50", intake=Intake(tier="human", criterion="c"), at=NOW)
    )
    assert item is not None
    set_pr_number(database, item, 10)
    add_pull_request(fake, 10, "backlog/50")
    fake.bodies[10] = 'Tier: human — list: "spend"\n\nWhat the PR builds.'
    fake.parents[50] = 40
    yes = NewIssueDecision(
        message=HumanWords(said_at=NOW, words="", said_in_session=""),
        project_id=1,
        issue_numbers=(40,),
        decision="yes",
        items=(1, 2, 3, 5, 8),
        source="dashboard",
        recorded_at=NOW,
    )
    add_issue_decisions(database, [yes])
    auto_pr, issue_pr = printed_json(capsys, "7", "10")
    assert failing_checks(auto_pr)["approval"].startswith(
        "tier auto, and `approve_every_pr` holds the PR for the human's yes; no yes recorded for #7"
    )
    failing = failing_checks(issue_pr)
    assert failing["approval"].startswith("a yes on an issue covers no PR while `approve_every_pr` is true")
    assert "checkpoint" not in failing


@pytest.mark.parametrize(
    "reason",
    [
        f"{CHECKPOINT_REASON_PREFIX}protected paths need tier human: .agent/new.md",
        f"{CHALLENGE_REASON_PREFIX}{answer_reason_words('protected-change', 'change', 12)}",
    ],
    ids=["the checkpoint", "the small-change check"],
)
def test_a_yes_on_an_issue_above_the_pr_covers_a_demotion_on_a_protected_path(  # noqa: PLR0913 -- the fixtures and the case
    reason: str, fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """A yes on an issue that covers item 8 covers the
    `not small` of the small-change check, as it covers the checkpoint's demotion."""
    item = add_work_item(
        database, NewWorkItem(project_id=1, branch="backlog/50", intake=Intake(tier="auto", criterion="c"), at=NOW)
    )
    assert item is not None
    set_pr_number(database, item, 10)
    add_pull_request(fake, 10, "backlog/50")
    fake.changed_files[10] = [".agent/new.md"]
    fake.file_statuses[".agent/new.md"] = "added"
    add_tier_change(
        database,
        NewTierChange(
            work_item_id=item.id, tier="human", cause="list-item", reason=reason, at=NOW + timedelta(minutes=1)
        ),
    )
    fake.parents[50] = 40
    yes = NewIssueDecision(
        message=HumanWords(said_at=NOW, words="", said_in_session=""),
        project_id=1,
        issue_numbers=(40,),
        decision="yes",
        items=(2, 8),
        source="dashboard",
        recorded_at=NOW,
    )
    add_issue_decisions(database, [yes])
    (result,) = printed_json(capsys, "10")
    approval = next(check for check in result["checks"] if check["name"] == "approval")
    assert (approval["passed"], approval["detail"].endswith("covers item 8")) == (True, True)
