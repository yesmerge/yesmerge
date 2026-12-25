"""The complexity commands end to end, from the command line to the rows, in a real repository
with a bare `origin`. A fake stands in for ruff and complexipy. It reads each file it is given and
counts the lines that hold `if`: the file's cyclomatic complexity is that count plus one, and its
cognitive complexity twice the count."""

import json
import shlex
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import COMMENT_URL, FakeGithub, MakeRepository, RegisteredCheckout, git, stored_answer

from yesmerge.cli import challenge, main
from yesmerge.cli import measure as measure_module
from yesmerge.domain.backlog import ItemText, item_body
from yesmerge.domain.complexity import built_lines_of, cognitive_delta
from yesmerge.domain.direction import ANY_SIZE_ITEM, NO_ITEM
from yesmerge.domain.tiers import CHALLENGE_REASON_PREFIX, answer_reason_words
from yesmerge.models import YesMergeError
from yesmerge.models.approvals import ApprovedHead, HumanWords, NewHold, NewYes
from yesmerge.models.challenges import NewChallenge
from yesmerge.models.complexity import MISSING_FILE, ComplexityCheckpoint, FileChange, FileTotals
from yesmerge.models.github import ADDED_STATUS, REMOVED_STATUS, Comment
from yesmerge.models.tier_changes import NewTierChange
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.origins import github
from yesmerge.project import ComplexitySection, ProjectConfig, Step
from yesmerge.store.approvals import add_holds, add_yes
from yesmerge.store.challenges import add_challenge
from yesmerge.store.complexity import checkpoints_of
from yesmerge.store.tier_changes import add_tier_change, tier_changes_of, tiers_of
from yesmerge.store.work import add_work_item, find_open_work_item, set_pr_number

YESMERGE_TOML = """
[project]
default_branch = "main"

[tiers]
auto_max_cognitive_delta = 4
small_change_paths = ["process/"]

[guard]
protected_paths = ["process/"]

[complexity]
ruff = "ruff"
complexipy = "complexipy"
"""
#: The protected process document of `main`, 80 words.
RULES = "\n".join(f"Rule number {number} holds." for number in range(20))
#: The count of conditions of each file of `main`, by path.
CONDITIONS = {"app/edited.py": 1, "app/kept.py": 2, "app/gone.py": 3, "tests/test_app.py": 1}
#: The protected process document grown by 360 bytes, over the limit of a small change.
GROWN_RULES = RULES + "\nA new rule holds." * 20
FIX_URL = "https://github.com/acme/widget/pull/7#discussion_r1"
NO_COMMENTS = "the work item of feature has no PR yet, so no complexity summary"


def code(conditions: int) -> str:
    """A module whose one function holds `conditions` lines with `if`."""
    body = "".join(f"    if x == {number}:\n        return {number}\n" for number in range(conditions))
    return f"def f(x):\n{body}    return -1\n"


class FakeMeters:
    """ruff and complexipy as the tests see them, printing file names as the real tools do.
    Records the folder and the files of each run."""

    def __init__(self) -> None:
        self.runs: list[tuple[str, Path, list[Path]]] = []

    def run_step(self, step: Step, folder: Path) -> str:
        words = shlex.split(step.run)
        files = [Path(word) for word in words if word.endswith(".py")]
        self.runs.append((step.name, folder, files))
        conditions = {path: path.read_text().count("if ") for path in files}
        if step.name == "ruff":
            message = "`f` is too complex ({} > 0)"
            return json.dumps(
                [
                    {"filename": str(path), "code": "C901", "message": message.format(n + 1)}
                    for path, n in conditions.items()
                ]
            )
        rows = [
            {
                "path": str(path.relative_to(folder) if path.is_relative_to(folder) else path),
                "function_name": "f",
                "complexity": 2 * n,
            }
            for path, n in conditions.items()
        ]
        Path(words[words.index("--output") + 1]).write_text(json.dumps(rows), encoding="utf-8")
        return "Results saved"

    def ruff_runs(self) -> list[list[Path]]:
        """The files of each ruff run, sorted."""
        return [sorted(files) for name, _, files in self.runs if name == "ruff"]


@pytest.fixture
def meters(monkeypatch: pytest.MonkeyPatch) -> FakeMeters:
    fake = FakeMeters()
    monkeypatch.setattr(measure_module, "run_step", fake.run_step)
    return fake


@pytest.fixture
def repository_folder(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """The primary checkout, a clone of a bare `origin`, on the branch `feature`. `main` holds
    `app/edited.py` with 1 condition, `app/kept.py` with 2, `app/gone.py` with 3 and `tests/test_app.py`
    with 1. `feature` has no commit of its own."""
    files = {path: code(conditions) for path, conditions in CONDITIONS.items()}
    files |= {"yesmerge.toml": YESMERGE_TOML, "process/rules.md": RULES}
    checkout = make_repository.cloned(tmp_path, files)
    git(checkout, "checkout", "--quiet", "-b", "feature")
    return checkout


@pytest.fixture
def checkout(registered_checkout: RegisteredCheckout) -> Path:
    """The registered primary checkout, as the current folder, with an open work item of tier auto on
    `feature`."""
    intake = Intake(tier="auto", criterion="criterion 1: a task of an approved plan")
    add_work_item(
        registered_checkout.connection,
        NewWorkItem(project_id=1, branch="feature", intake=intake, at=datetime.now(UTC)),
    )
    return registered_checkout.folder


@pytest.fixture
def database(checkout: Path, registered_checkout: RegisteredCheckout) -> sqlite3.Connection:
    return registered_checkout.connection


def rows(database: sqlite3.Connection) -> list[ComplexityCheckpoint]:
    return checkpoints_of(database, 1)


def commit_the_feature(checkout: Path) -> None:
    """Edit `app/edited.py` to 4 conditions, add `app/added.py` with 2, remove `app/gone.py`."""
    (checkout / "app" / "edited.py").write_text(code(4))
    (checkout / "app" / "added.py").write_text(code(2))
    git(checkout, "rm", "--quiet", "app/gone.py")
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", "the feature")


def folder_and_name(path: Path) -> str:
    return f"{path.parent.name}/{path.name}"


def run(*arguments: str) -> int:
    return main(["complexity", *arguments])


pytestmark = pytest.mark.usefixtures("meters")


def test_the_retired_baseline_kind_of_a_setup_step_records_nothing_and_succeeds(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, meters: FakeMeters, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "baseline") == 0
    assert (rows(database), meters.runs) == ([], [])
    assert capsys.readouterr().out.startswith("the kind baseline records nothing")


def test_a_feature_checkpoint_records_both_sides_of_each_changed_file(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, meters: FakeMeters, capsys: pytest.CaptureFixture[str]
) -> None:
    base = git(checkout, "rev-parse", "HEAD")
    commit_the_feature(checkout)
    head = git(checkout, "rev-parse", "HEAD")
    assert run("checkpoint", "--kind", "feature") == 0
    [feature] = rows(database)
    assert (feature.kind, feature.base_sha, feature.head_sha) == ("feature", base, head)
    assert (feature.cognitive_src, feature.cyclomatic_src, feature.source_lines) == (16, 11, 22)
    one_function = {"functions": 1, "classes": 0, "parameters": 1}
    assert feature.per_file == {
        "app/added.py": FileChange(
            base=MISSING_FILE, head=FileTotals(cognitive=4, cyclomatic=3, lines=6, **one_function)
        ),
        "app/edited.py": FileChange(
            base=FileTotals(cognitive=2, cyclomatic=2, lines=4, **one_function),
            head=FileTotals(cognitive=8, cyclomatic=5, lines=10, **one_function),
        ),
        "app/gone.py": FileChange(
            base=FileTotals(cognitive=6, cyclomatic=4, lines=8, **one_function), head=MISSING_FILE
        ),
    }
    test_paths = ProjectConfig().test_paths
    assert (cognitive_delta(feature, test_paths), built_lines_of(feature, test_paths)) == (16 - 12, 22 - 18)
    head_run, base_run = meters.ruff_runs()
    assert {folder for _, folder, _ in meters.runs} == {checkout}
    assert all(path.is_relative_to(checkout) for path in head_run)
    assert not any(path.is_relative_to(checkout) for path in base_run)
    assert [folder_and_name(path) for path in base_run] == ["app/edited.py", "app/gone.py"]
    assert [folder_and_name(path) for path in head_run] == [
        "app/added.py",
        "app/edited.py",
        "app/kept.py",
        "tests/test_app.py",
    ]
    assert capsys.readouterr().out.splitlines() == [
        f"feature recorded for feature at {head[:8]}",
        "head − baseline +4 cognitive (src)",
        NO_COMMENTS,
    ]


def test_a_checkpoint_of_a_backlog_branch_prints_the_forecast_of_its_issue(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    git(checkout, "checkout", "--quiet", "-b", "backlog/30")
    intake = Intake(tier="auto", criterion="criterion 1: a task of an approved plan")
    add_work_item(database, NewWorkItem(project_id=1, branch="backlog/30", intake=intake, at=datetime.now(UTC)))
    fake_github.issues[30] = ("The feature", item_body(ItemText(why="why", where="app", source="task T1", forecast=10)))
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    assert "forecast 10 source lines, built +4 (0.40x)" in capsys.readouterr().out.splitlines()


def test_the_budget_warning_and_a_rerun_at_the_same_head(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, meters: FakeMeters, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / "app" / "edited.py").write_text(code(4))
    git(checkout, "commit", "--quiet", "--all", "--message", "more conditions")
    assert run("checkpoint", "--kind", "feature") == 0
    runs = len(meters.runs)
    assert run("checkpoint", "--kind", "feature") == 0
    assert len(meters.runs) == runs
    assert [row.kind for row in rows(database)] == ["feature"]
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("feature recorded for feature")
    assert lines[4].startswith("feature not recorded: a checkpoint already measured feature")
    printed = [
        "head − baseline +6 cognitive (src)",
        "⚠ head − baseline +6 cognitive — over the tier-auto budget of 4: "
        "run a simplification pass and record the head again before merging",
        NO_COMMENTS,
    ]
    assert lines[1:4] == lines[5:8] == printed


def test_a_checkpoint_marks_a_pr_whose_feature_added_ten_or_more_as_high_risk(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    assert not any(line.startswith("high-risk PR") for line in capsys.readouterr().out.splitlines())
    (checkout / "app" / "edited.py").write_text(code(7))
    git(checkout, "commit", "--quiet", "--all", "--message", "more conditions")
    assert run("checkpoint", "--kind", "feature") == 0
    assert (
        "high-risk PR: the feature raised the source cognitive complexity by +10, 10 or more, so round 2 of stage E "
        "runs when round 1 holds an accepted finding of any score"
    ) in capsys.readouterr().out.splitlines()


def test_a_checkpoint_after_the_human_s_yes_prints_the_net_source_lines_since_the_approved_head(
    checkout: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    approved = git(checkout, "rev-parse", "HEAD")
    words = HumanWords(said_at=datetime.now(UTC), words="yes", said_in_session="human")
    head = ApprovedHead(work_item_id=1, repo="acme/widget", pr=7, head_sha=approved)
    add_yes(database, NewYes(message=words, heads=(head,), recorded_at=words.said_at))
    assert "since the approved head" not in capsys.readouterr().out
    (checkout / "app" / "kept.py").write_text(code(5))
    git(checkout, "commit", "--quiet", "--all", "--message", "the human's changes")
    assert run("checkpoint", "--kind", "review_round", "--label", "round1") == 0
    printed = capsys.readouterr().out.splitlines()
    assert f"net source lines since the approved head {approved[:8]}: +6" in printed
    assert "stage E reruns: no, +6 is within +50 and -50" in printed


@pytest.mark.parametrize(
    ("arguments", "dirty", "refusal"),
    [
        (["--kind", "feature"], True, "a feature checkpoint describes a commit"),
        (["--kind", "review_round"], False, "a review_round checkpoint needs --label"),
    ],
    ids=["dirty-tree", "round-without-label"],
)
def test_a_checkpoint_the_gate_cannot_read_is_refused(  # noqa: PLR0913
    checkout: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], dirty: bool, refusal: str
) -> None:
    if dirty:
        (checkout / "app" / "edited.py").write_text(code(9))
    assert run("checkpoint", *arguments) == 1
    assert refusal in capsys.readouterr().err


def test_a_checkpoint_after_the_branch_merged_is_refused_and_writes_no_row(
    checkout: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    git(checkout, "push", "--quiet", "origin", "feature:main")
    assert run("checkpoint", "--kind", "review_round", "--label", "round1") == 1
    assert "its PR has merged or the branch has no commit" in capsys.readouterr().err
    assert [row.kind for row in rows(database)] == ["feature"]


def test_a_moved_merge_base_measures_the_head_against_the_new_base(  # noqa: PLR0913
    checkout: Path, tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    git(tmp_path, "clone", "--quiet", str(tmp_path / "origin.git"), str(tmp_path / "other"))
    (tmp_path / "other" / "app" / "kept.py").write_text(code(7))
    git(tmp_path / "other", "commit", "--quiet", "--all", "--message", "main moves on")
    git(tmp_path / "other", "push", "--quiet", "origin", "main")
    git(checkout, "pull", "--quiet", "--no-rebase", "--no-edit", "origin", "main")
    new_base = git(checkout, "rev-parse", "origin/main")
    assert run("checkpoint", "--kind", "review_round", "--label", "round1") == 0
    assert [(row.kind, row.base_sha == new_base) for row in rows(database)] == [
        ("feature", False),
        ("review_round", True),
    ]
    assert "head − baseline +4 cognitive (src)" in capsys.readouterr().out.splitlines()


def test_a_fix_is_measured_against_the_row_before_it_and_replaced_when_measured_again(
    checkout: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    (checkout / "app" / "added.py").write_text(code(5))
    assert run("fix", "--comment", FIX_URL) == 0
    (checkout / "app" / "added.py").write_text(code(3))
    assert run("fix", "--comment", FIX_URL) == 0
    fixes = [row for row in rows(database) if row.kind == "review_fix"]
    assert [(row.label, row.cognitive_src) for row in fixes] == [(FIX_URL, 18)]
    assert capsys.readouterr().out.splitlines()[-3:] == [
        f"fix measured for {FIX_URL}: +6 lines, +0 functions, +0 classes, +0 parameters, "
        "+0 lines in files other than Python, +6 cognitive, +3 cyclomatic (src)",
        "escalate the finding: the fix raises the source cognitive complexity by 5 or more",
        f"fix measured for {FIX_URL}: +2 lines, +0 functions, +0 classes, +0 parameters, "
        "+0 lines in files other than Python, +2 cognitive, +1 cyclomatic (src)",
    ]


def test_a_fix_of_prose_counts_its_own_lines_and_not_those_of_the_fix_before_it(
    checkout: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    (checkout / "process" / "rules.md").write_text(RULES + "\nA new rule holds.\nA second rule holds.\n")
    assert run("fix", "--comment", FIX_URL) == 0
    (checkout / "docs").mkdir()
    (checkout / "docs" / "notes.md").write_text("one\ntwo\nthree\n")
    assert run("fix", "--comment", f"{FIX_URL[:-1]}2") == 0
    assert [row.other_line_growth for row in rows(database)] == [0, 2, 5]
    growth = [line.split(", ")[4] for line in capsys.readouterr().out.splitlines() if line.startswith("fix measured")]
    assert growth == ["+2 lines in files other than Python", "+3 lines in files other than Python"]


def test_a_round_checkpoint_orders_one_simplification_pass_when_the_review_fixes_outgrow_the_feature(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    (checkout / "app" / "added.py").write_text(code(9))
    git(checkout, "commit", "--quiet", "--all", "--message", "the review fixes")
    assert run("checkpoint", "--kind", "review_round", "--label", "round1") == 0
    order = (
        "run one simplification pass over the review fixes, then run the checkpoint again with "
        "`--kind review_round --label round1-simplified`"
    )
    assert order in capsys.readouterr().out.splitlines()
    (checkout / "app" / "edited.py").write_text(code(3))
    git(checkout, "commit", "--quiet", "--all", "--message", "the simplification pass")
    assert run("checkpoint", "--kind", "review_round", "--label", "round1-simplified") == 0
    assert "run one simplification pass" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("steps", "refusal"),
    [
        (["feature"], "has no change; measure a fix before you commit it"),
        (["change"], "no feature or review_round checkpoint"),
        (["feature", "pr-8", "change"], "the comment names PR #7, but feature is PR #8"),
    ],
    ids=["clean-tree", "no-feature-row", "another-pr"],
)
def test_a_fix_that_cannot_be_measured_is_refused(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], steps: list[str], refusal: str
) -> None:
    commit_the_feature(checkout)
    if "feature" in steps:
        assert run("checkpoint", "--kind", "feature") == 0
    if "pr-8" in steps:
        item = find_open_work_item(database, 1, "feature")
        assert item is not None
        set_pr_number(database, item, 8)
    if "change" in steps:
        (checkout / "app" / "added.py").write_text(code(5))
    assert run("fix", "--comment", FIX_URL) == 1
    assert refusal in capsys.readouterr().err


def test_delta_and_report_read_the_work_item_of_the_pr_found_through_its_branch(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.add(7, "feature", "OPEN")
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    (checkout / "app" / "added.py").write_text(code(6))
    git(checkout, "commit", "--quiet", "--all", "--message", "round 1")
    assert run("checkpoint", "--kind", "review_round", "--label", "round1") == 0
    head = rows(database)[-1]
    capsys.readouterr()
    assert run("delta", "--pr", "7", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {
        "pr": 7,
        "kind": "review_round",
        "label": "round1",
        "head_sha": head.head_sha,
        "base_sha": head.base_sha,
        "recorded_at": head.recorded_at.isoformat().replace("+00:00", "Z"),
        "delta": 12,
    }
    assert run("report", "--pr", "7") == 0
    assert capsys.readouterr().out.splitlines() == [
        "Complexity for #7",
        "  feature          +4 cognitive (src)",
        "  review fixes     +8  (200% of the feature)",
        "  rounds           [8]",
        "  head − baseline  +12",
    ]
    item = find_open_work_item(database, 1, "feature")
    assert item is not None
    assert item.pr_number == 7


def test_a_feature_checkpoint_at_the_head_of_a_review_round_keeps_the_cost_of_the_round(  # noqa: PLR0913 -- the fixtures
    checkout: Path, database: sqlite3.Connection, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.add(7, "feature", "OPEN")
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    (checkout / "app" / "added.py").write_text(code(6))
    git(checkout, "commit", "--quiet", "--all", "--message", "round 1")
    assert run("checkpoint", "--kind", "review_round", "--label", "round1") == 0
    assert run("checkpoint", "--kind", "feature") == 0
    assert [row.kind for row in rows(database)] == ["feature", "review_round"]
    capsys.readouterr()
    assert run("report", "--pr", "7") == 0
    assert "  review fixes     +8  (200% of the feature)" in capsys.readouterr().out.splitlines()


def test_delta_says_when_the_pr_has_no_feature_checkpoint(
    checkout: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.add(7, "feature", "OPEN")
    assert run("delta", "--pr", "7", "--json") == 0
    assert run("delta", "--pr", "7") == 0
    assert capsys.readouterr().out.splitlines() == ["null", "#7 has no feature or review_round checkpoint"]


def test_a_pr_without_a_work_item_is_refused_with_the_sweep(
    checkout: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.add(9, "elsewhere", "OPEN")
    assert run("delta", "--pr", "9") == 1
    assert "the sweep, `yesmerge lease sweep`, creates the work item" in capsys.readouterr().err


def test_a_project_without_a_complexity_section_is_refused(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (checkout / "yesmerge.toml").write_text('[project]\ndefault_branch = "main"\n')
    assert run("checkpoint", "--kind", "feature") == 1
    assert "has no [complexity] section" in capsys.readouterr().err


def test_a_measuring_command_that_writes_no_output_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "has space.py").write_text(code(1), encoding="utf-8")
    commands: list[str] = []

    def no_output(step: Step, folder: Path) -> str:
        commands.append(step.run)
        return "[]"

    monkeypatch.setattr(measure_module, "run_step", no_output)
    section = ComplexitySection(ruff="uv run ruff", complexipy="uv run complexipy")
    with pytest.raises(YesMergeError, match="`uv run complexipy` wrote no output"):
        measure_module.measure(
            tmp_path, ["has space.py"], measure_module.Meters(section=section, test_paths=["tests/**"], folder=tmp_path)
        )
    assert commands[0].startswith("uv run ruff check --no-cache")
    assert commands[0].endswith(f"--output-format json {shlex.quote(str(tmp_path.resolve() / 'has space.py'))}")


#: The files that PR 7 changes, unless a test sets others.
PR_7_FILES = ["app/edited.py", "app/added.py", "app/gone.py"]


@pytest.fixture
def pull_request_7(fake_github: FakeGithub) -> FakeGithub:
    """GitHub with PR 7 of the branch `feature`, open, without labels, changing `PR_7_FILES`."""
    fake_github.add(7, "feature", "OPEN")
    fake_github.changed_files[7] = list(PR_7_FILES)
    fake_github.file_statuses |= {"app/added.py": ADDED_STATUS, "app/gone.py": REMOVED_STATUS}
    return fake_github


def give_pr_7(database: sqlite3.Connection) -> None:
    item = find_open_work_item(database, 1, "feature")
    assert item is not None
    set_pr_number(database, item, 7)


def test_a_checkpoint_that_names_the_pr_gives_a_work_item_without_a_pr_its_number(  # noqa: PLR0913 -- the fixtures
    checkout: Path, database: sqlite3.Connection, pull_request_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_the_feature(checkout)
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    assert run("checkpoint", "--kind", "feature", "--pr", "7") == 0
    assert capsys.readouterr().out.splitlines()[-1] == "refreshed the complexity summary of #7"
    item = find_open_work_item(database, 1, "feature")
    assert item is not None
    assert item.pr_number == 7


def test_a_feature_checkpoint_of_a_work_item_with_a_pr_adds_the_summary_and_no_comment_on_the_diff(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, pull_request_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    give_pr_7(database)
    commit_the_feature(checkout)
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    assert run("checkpoint", "--kind", "feature") == 0
    assert capsys.readouterr().out.splitlines()[-1] == "refreshed the complexity summary of #7"
    ((number, summary),) = pull_request_7.comments
    assert number == 7
    assert summary.splitlines()[:5] == [
        "<!-- complexity-summary -->",
        "### 🧮 Complexity & size — whole PR",
        "",
        "**Tier:** `tier:auto`",
        "",
    ]
    assert (
        "| **PR total (source)** | **8** | **12** | **+4** | **+50%** | **6** | **8** | **+2** | **+33%** |" in summary
    )
    assert pull_request_7.labels[7] == []


def protected_change_event(measure: str) -> str:
    """What the checkpoint prints when it runs the challenger on the protected change of `measure`."""
    return (
        "signal protected-change fired, and its event holds no answer: markdown changes to protected paths at "
        f"tier auto, {measure}\n"
        "  running the small-change check on the protected change as `yesmerge challenge pr` does; the command waits "
        "for the small-change check's answer, which takes 1 to 5 minutes\n"
    )


class ProtectedChangeCase(NamedTuple):
    """The protected document a tier-auto PR commits, and what the checkpoint prints of it at its end."""

    rules: str
    event: str


@pytest.mark.parametrize(
    "case",
    [
        ProtectedChangeCase(
            RULES.replace("Rule number 3 holds.", "Rule number 3 always holds."),
            protected_change_event("within the limits: process/rules.md (+7 bytes)"),
        ),
        ProtectedChangeCase(
            GROWN_RULES, protected_change_event("over the limits of a small change: process/rules.md (+360 bytes)")
        ),
    ],
    ids=["small", "large"],
)
def test_a_checkpoint_runs_the_challenger_of_a_tier_auto_pr_with_a_protected_change_of_any_size(  # noqa: PLR0913
    case: ProtectedChangeCase,
    checkout: Path,
    database: sqlite3.Connection,
    pull_request_7: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    requests: list[challenge.PullRequestChallenge] = []

    def challenged(request: challenge.PullRequestChallenge) -> int:
        requests.append(request)
        return 0

    monkeypatch.setattr(challenge, "challenge_pr", challenged)
    give_pr_7(database)
    (checkout / "process" / "rules.md").write_text(case.rules)
    git(checkout, "commit", "--quiet", "--all", "--message", "the rules")
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    pull_request_7.changed_files[7] = ["process/rules.md"]
    assert run("checkpoint", "--kind", "feature") == 0
    assert capsys.readouterr().out.endswith(f"refreshed the complexity summary of #7\n{case.event}")
    assert [request.signal for request in requests] == ["protected-change"]
    assert tiers_of(database, 1) == ["auto"]
    assert "tier:human" not in pull_request_7.labels[7]


NO_PROTECTED_PATH = (
    'tier check of #7: the tier line quotes "the value of a secret sent to a new place", and YesMerge finds in the PR\'s diff no protected path that '
    "needs tier human\n"
)
PROMOTION = (
    "Name in one PR comment that starts with `Tier check:` the file or the command of the PR's diff that matches an "
    'item of the tier-human list. When you can name none, run: yesmerge tier promote 7 --ground scope-reduced --reason "<what '
    'the diff changes, and why it matches no item of the tier-human list>". Write no second `Tier check:` comment while '
    "the PR's diff still holds the file or the command that the first one names.\n"
)
MIGRATIONS = """
[deliver]
migrate = { run = "migrate", timeout = "1m" }
migrations = "db/*.py"
"""


def start_at_tier_human(database: sqlite3.Connection, pull_request_7: FakeGithub) -> None:
    """Make tier human the intake of the work item, and give PR 7 the intake line of the item `secrets`."""
    database.execute("UPDATE tier_changes SET tier = 'human'")
    database.commit()
    give_pr_7(database)
    pull_request_7.bodies[7] = 'Tier: human — list: "the value of a secret sent to a new place"\n\nThe body.'


class TierCheckCase(NamedTuple):
    """The protected document a tier-human PR commits, the migration file its diff names, if any, the
    tier check the checkpoint prints, and the table `[tiers.human]` of the project, if any."""

    rules: str
    migration: str | None
    check: str
    settings: str = ""


@pytest.mark.parametrize(
    "case",
    [
        TierCheckCase(RULES, None, NO_PROTECTED_PATH + PROMOTION),
        TierCheckCase(
            RULES,
            "db/0002_notes.py",
            f"{NO_PROTECTED_PATH}The PR carries the migration files db/0002_notes.py. Item 5 of the tier-human list, "
            '"schema migrations, backfills and other one-off writes to production data", matches each schema migration.'
            f"\n{PROMOTION}",
        ),
        TierCheckCase(RULES, "db/0002_notes.py", NO_PROTECTED_PATH + PROMOTION, '[tiers.human]\nmigrations = "auto"\n'),
        TierCheckCase(
            GROWN_RULES,
            "db/0002_notes.py",
            'tier check of #7: the tier line quotes "the value of a secret sent to a new place", and tier human stands: protected paths need tier '
            "human: process/rules.md (+360 bytes)\nWrite no `Tier check:` comment.\n",
        ),
    ],
    ids=[
        "nothing on the human list",
        "a migration",
        "a migration at auto",
        "a protected path and a migration",
    ],
)
def test_a_checkpoint_of_a_tier_human_pr_prints_the_tier_check(  # noqa: PLR0913
    case: TierCheckCase,
    checkout: Path,
    database: sqlite3.Connection,
    pull_request_7: FakeGithub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start_at_tier_human(database, pull_request_7)
    (checkout / "process" / "rules.md").write_text(case.rules)
    (checkout / "yesmerge.toml").write_text(YESMERGE_TOML + MIGRATIONS + case.settings)
    git(checkout, "commit", "--quiet", "--all", "--message", "the rules and the migration glob")
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    pull_request_7.changed_files[7] = [
        "app/edited.py",
        "process/rules.md",
        *([case.migration] if case.migration else []),
    ]
    assert run("checkpoint", "--kind", "feature") == 0
    assert capsys.readouterr().out.endswith(case.check)
    assert tiers_of(database, 1) == ["human"]
    assert pull_request_7.labels[7] == []


LIST_ITEM_CHECK = (
    'tier check of #7: the reason of the demotion quotes "the value of a secret sent to a new place", and YesMerge finds in the PR\'s diff no protected '
    "path that needs tier human\n" + PROMOTION
)


def checkpoint_after_a_demotion(  # noqa: PLR0913
    trigger: str, checkout: Path, database: sqlite3.Connection, pull_request_7: FakeGithub
) -> None:
    """Demote PR 7 on `trigger` for the item `secrets`, commit the feature and record a checkpoint at the PR's head."""
    give_pr_7(database)
    add_tier_change(
        database,
        NewTierChange(
            work_item_id=1,
            tier="human",
            cause=trigger,
            reason="the value of a secret sent to a new place",
            at=datetime.now(UTC),
        ),
    )
    commit_the_feature(checkout)
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    assert run("checkpoint", "--kind", "feature") == 0


def test_a_checkpoint_prints_the_tier_check_of_a_pr_demoted_with_the_trigger_list_item(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, pull_request_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    checkpoint_after_a_demotion("list-item", checkout, database, pull_request_7)
    assert capsys.readouterr().out.endswith(LIST_ITEM_CHECK)


def test_a_checkpoint_prints_no_tier_check_of_a_pr_demoted_by_a_contradiction(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, pull_request_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    checkpoint_after_a_demotion("contradiction", checkout, database, pull_request_7)
    assert "tier check" not in capsys.readouterr().out


CLEARED_CHALLENGE_CHECK = (
    "tier check of #7: the report of the small-change check quotes no item of the tier-human list, and YesMerge finds "
    "in the PR's diff no protected path that needs tier human\n" + PROMOTION
)


def demote_by_the_small_change_check(database: sqlite3.Connection, item_number: int | None = None) -> None:
    """Give PR 7 a demotion by the small-change check's `not small` on texts of an earlier head, whose
    stored report names the item `item_number` of the human list, or no item."""
    give_pr_7(database)
    item_line = f"ITEM: {item_number or NO_ITEM}"
    answered = stored_answer("protected-change", "protected:an earlier head").model_copy(
        update={"report": f"ANSWER: not small\n{item_line}"}
    )
    answer = add_challenge(database, NewChallenge(**answered.model_dump(exclude={"id"})))
    reason = f"{CHALLENGE_REASON_PREFIX}{answer_reason_words('protected-change', 'change', answer.id)}"
    add_tier_change(
        database, NewTierChange(work_item_id=1, tier="human", cause="list-item", reason=reason, at=datetime.now(UTC))
    )


SHRUNK_RULES = RULES.replace("Rule number 3 holds.", "")


@pytest.mark.parametrize(
    ("rules", "item_number", "printed"),
    [(SHRUNK_RULES, None, CLEARED_CHALLENGE_CHECK), (GROWN_RULES, None, None), (SHRUNK_RULES, ANY_SIZE_ITEM, None)],
    ids=["shrunk within the limits", "over the limits", "a change on the process documents"],
)
def test_a_checkpoint_prints_the_tier_check_past_a_protected_change_demotion_within_the_limits(  # noqa: PLR0913
    rules: str,
    item_number: int | None,
    printed: str | None,
    checkout: Path,
    database: sqlite3.Connection,
    pull_request_7: FakeGithub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    demote_by_the_small_change_check(database, item_number)
    (checkout / "process" / "rules.md").write_text(rules)
    git(checkout, "commit", "--quiet", "--all", "--message", "the rules")
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    pull_request_7.changed_files[7] = ["process/rules.md"]
    assert run("checkpoint", "--kind", "feature") == 0
    out = capsys.readouterr().out
    if printed is None:
        assert "tier check" not in out
    else:
        assert out.endswith(printed)
    assert tiers_of(database, 1) == ["auto", "human"]


def test_a_checkpoint_at_an_unpushed_head_measures_no_protected_change_for_the_tier_check(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, pull_request_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    """GitHub still lists the protected file that the unpushed head removed."""
    demote_by_the_small_change_check(database)
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    pull_request_7.changed_files[7] = ["process/rules.md"]
    git(checkout, "rm", "--quiet", "process/rules.md")
    git(checkout, "commit", "--quiet", "--message", "no rules")
    assert run("checkpoint", "--kind", "feature") == 0
    assert capsys.readouterr().out.endswith(
        f"the tier check of #7 waits for a checkpoint at the PR's head {pull_request_7.head_sha[:8]}\n"
    )


def test_a_checkpoint_prints_no_tier_check_of_a_pr_that_the_human_holds(  # noqa: PLR0913
    checkout: Path,
    database: sqlite3.Connection,
    pull_request_7: FakeGithub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start_at_tier_human(database, pull_request_7)
    add_holds(database, NewHold(message=None, caller_session="", work_item_ids=(1,), recorded_at=datetime.now(UTC)))
    commit_the_feature(checkout)
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    assert run("checkpoint", "--kind", "feature") == 0
    assert "tier check" not in capsys.readouterr().out


def test_a_checkpoint_demotes_a_tier_auto_pr_with_a_protected_change_that_no_small_change_covers(  # noqa: PLR0913
    checkout: Path,
    database: sqlite3.Connection,
    pull_request_7: FakeGithub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    give_pr_7(database)
    (checkout / "process" / "new.md").write_text("A new rule.")
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", "a new process document")
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    pull_request_7.changed_files[7] = ["process/new.md"]
    pull_request_7.file_statuses["process/new.md"] = ADDED_STATUS
    assert run("checkpoint", "--kind", "feature") == 0
    assert tiers_of(database, 1) == ["auto", "human"]
    assert "tier:human" in pull_request_7.labels[7]
    assert "signal protected-change" not in capsys.readouterr().out


#: Own item 12 of the project, with paths and words.
OWN_ITEM_TOML = '\n[tiers.human.own.12]\nwords = "a change of the app rules"\npaths = ["app/"]\n'
OWN_ITEM_DEMOTION = (
    'yesmerge complexity checkpoint: protected paths need tier human: app/edited.py (list item 12: "a change of '
    'the app rules")'
)


@pytest.mark.parametrize(
    ("comments", "demotions"),
    [([], [OWN_ITEM_DEMOTION]), (["[Claude] Own item 12 does not match: the PR renames a variable"], [])],
    ids=["words-match", "words-do-not-match"],
)
def test_a_checkpoint_demotes_a_tier_auto_pr_under_a_path_of_an_own_item(  # noqa: PLR0913 -- the fixtures and the case
    comments: list[str], demotions: list[str], checkout: Path, database: sqlite3.Connection, pull_request_7: FakeGithub
) -> None:
    give_pr_7(database)
    with (checkout / "yesmerge.toml").open("a") as config:
        config.write(OWN_ITEM_TOML)
    commit_the_feature(checkout)
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    pull_request_7.changed_files[7] = ["app/edited.py"]
    pull_request_7.conversation[7] = [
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
    assert run("checkpoint", "--kind", "feature") == 0
    assert [change.reason for change in tier_changes_of(database, 1)[1:]] == demotions


def test_a_checkpoint_at_an_unpushed_head_leaves_the_demotion_to_a_checkpoint_at_the_prs_head(  # noqa: PLR0913
    checkout: Path,
    database: sqlite3.Connection,
    pull_request_7: FakeGithub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    give_pr_7(database)
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    (checkout / "process" / "new.md").write_text("A new rule.")
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", "a new process document")
    assert run("checkpoint", "--kind", "feature") == 0
    assert tiers_of(database, 1) == ["auto"]
    assert f"the protected paths of #7 wait for a checkpoint at the PR's head {pull_request_7.head_sha[:8]}" in (
        capsys.readouterr().out
    )


def test_a_checkpoint_at_an_unpushed_head_measures_the_protected_paths_at_the_prs_head(  # noqa: PLR0913
    checkout: Path,
    database: sqlite3.Connection,
    pull_request_7: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def challenged(_request: challenge.PullRequestChallenge) -> int:
        return 0

    monkeypatch.setattr(challenge, "challenge_pr", challenged)
    give_pr_7(database)
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    pull_request_7.changed_files[7] = ["process/rules.md"]
    (checkout / "process" / "rules.md").write_text(GROWN_RULES)
    git(checkout, "commit", "--quiet", "--all", "--message", "the rules")
    assert run("checkpoint", "--kind", "feature") == 0
    assert capsys.readouterr().out.endswith(protected_change_event("within the limits: process/rules.md (+0 bytes)"))


def test_a_checkpoint_at_an_unpushed_head_leaves_the_tier_check_to_a_checkpoint_at_the_prs_head(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, pull_request_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    start_at_tier_human(database, pull_request_7)
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    assert capsys.readouterr().out.endswith(
        f"the tier check of #7 waits for a checkpoint at the PR's head {pull_request_7.head_sha[:8]}\n"
    )


def test_a_checkpoint_refuses_to_measure_a_file_list_that_github_may_have_cut(  # noqa: PLR0913
    checkout: Path,
    database: sqlite3.Connection,
    pull_request_7: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(github, "PULL_REQUEST_FILE_LIMIT", len(pull_request_7.changed_files[7]))
    give_pr_7(database)
    commit_the_feature(checkout)
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    assert run("checkpoint", "--kind", "feature") == 1
    assert capsys.readouterr().err == (
        "yesmerge: GitHub lists only the first 3 files of #7, so a protected path or a migration file may be missing\n"
    )


def test_summary_edits_its_comment_and_deletes_the_duplicates(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, pull_request_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    give_pr_7(database)
    pull_request_7.head_sha = git(checkout, "rev-parse", "HEAD")
    pull_request_7.conversation[7] = [
        Comment(
            id=key,
            url=COMMENT_URL,
            body=body,
            author="msoikis",
            author_role="OWNER",
            created_at=datetime(2026, 10, 20, tzinfo=UTC),
        )
        for key, body in [(1, "<!-- complexity-summary -->\nold"), (2, "<!-- complexity-summary -->"), (3, "hi")]
    ]
    capsys.readouterr()
    assert run("summary", "--pr", "7") == 0
    printed = capsys.readouterr()
    assert [(comment.id, comment.body) for comment in pull_request_7.conversation[7]] == [
        (1, f"<!-- complexity-summary -->\n{printed.out.rstrip()}"),
        (3, "hi"),
    ]
    assert pull_request_7.comments == []
    assert printed.err == "refreshed the complexity summary of #7\n"


def test_the_summary_warns_while_the_pr_head_is_past_the_checkpoint(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, pull_request_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_the_feature(checkout)
    assert run("checkpoint", "--kind", "feature") == 0
    give_pr_7(database)
    pull_request_7.head_sha = "later2222cccc"
    capsys.readouterr()
    assert run("summary", "--pr", "7") == 0
    printed = capsys.readouterr()
    assert len(pull_request_7.comments) == 1
    assert "⚠ **The PR's head is now `later222`.**" in printed.out
    assert printed.err == "refreshed the complexity summary of #7\n"


def test_summary_refuses_a_pr_without_a_feature_or_review_round_checkpoint(  # noqa: PLR0913
    checkout: Path, database: sqlite3.Connection, pull_request_7: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    give_pr_7(database)
    assert run("summary", "--pr", "7") == 1
    assert (
        "#7: no feature or review_round checkpoint; run `yesmerge complexity checkpoint --kind feature`"
        in capsys.readouterr().err
    )
    assert pull_request_7.comments == []


def test_lines_prints_the_lines_per_code_line_of_the_python_source_outside_the_tests(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`main` holds 18 lines of code in three source files. An untracked file adds 7 lines, 2 of them
    code. The 5 lines of `tests/test_app.py` stay out."""
    documented = '"""A module."""\n\n# A comment.\ndef g():\n    """The docstring\n    of g."""\n    return 1\n'
    (checkout / "app" / "documented.py").write_text(documented)
    assert run("lines") == 0
    assert capsys.readouterr().out == "25 lines in 4 Python source files, 20 of them code: 1.25 lines per code line\n"
