import json
import re
from pathlib import Path

import pytest
from conftest import MakeRepository
from platform_marks import only_on_posix
from test_init import TRIAL_STEP_PART

from yesmerge.cli import main
from yesmerge.cli.readiness_trial import (
    RESULT_FILE,
    TrialResult,
    TrialRun,
    flaky_commands,
    folder_bytes,
    trial_passed,
    tried_commands,
)
from yesmerge.models import YesMergeError
from yesmerge.project import load_project_config

#: A `[checks]` table whose three commands pass.
PASSING_CHECKS = '[checks]\nprecommit = "true"\ntests = "true"\ncoverage = "true"\n'
#: A command that passes at its first run in a worktree, and fails at each later run.
PASSES_ONCE = "if [ -e .ran ]; then echo second run fails; exit 1; fi; touch .ran"


@pytest.fixture
def checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """The clone of a project whose `origin` holds one commit on `main`, whose `.gitignore` leaves out
    the files that the commands of the tests write."""
    return make_repository.cloned(tmp_path, {"README.md": "# widget\n", ".gitignore": "big\n.ran\n"})


def write_config(checkout: Path, text: str) -> None:
    """Write the project's `yesmerge.toml`, with `main` as its default branch."""
    (checkout / "yesmerge.toml").write_text(f'[project]\ndefault_branch = "main"\n\n{text}', encoding="utf-8")


def trial_lines(checkout: Path, capsys: pytest.CaptureFixture[str], status: int) -> list[str]:
    """The lines of `yesmerge project trial` on `checkout`, after the command exited with `status`."""
    capsys.readouterr()
    assert main(["project", "trial", str(checkout)]) == status
    return capsys.readouterr().out.splitlines()


def run_lines(lines: list[str]) -> list[str]:
    """The line of each run, without the run time that ends the line of a run that ran."""
    return [re.sub(r" in \d+s$", "", line) for line in lines if line.startswith("round ")]


def stored_result(checkout: Path) -> TrialResult:
    return TrialResult.model_validate_json((checkout / ".git" / RESULT_FILE).read_text(encoding="utf-8"))


def test_a_passing_trial_runs_each_command_twice_and_stores_its_result(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(
        checkout,
        f'[setup]\nsteps = [{{ name = "fill", run = "head -c 3000000 /dev/zero > big", timeout = "1m" }}]\n\n{PASSING_CHECKS}',
    )
    lines = trial_lines(checkout, capsys, 0)
    runs = [line.rpartition(":")[0] for line in lines if line.startswith("round ")]
    assert runs == [
        f"round {number}, {kind}"
        for number in (1, 2)
        for kind in ("setup step fill", "check precommit", "check tests", "check coverage", "check clean worktree")
    ]
    assert lines[-2:] == ["result: passed", f"stored the result in {checkout / '.git' / RESULT_FILE}"]
    result = stored_result(checkout)
    assert result.passed()
    assert result.worktree_bytes >= 3_000_000
    assert "then the worktree held 3 MB" in next(line for line in lines if line.startswith("a new worktree: "))
    assert result.commands == [
        "setup step fill: head -c 3000000 /dev/zero > big",
        "check precommit: true",
        "check tests: true",
        "check coverage: true",
    ]


def test_a_failed_check_fails_the_trial_and_names_the_error(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(
        checkout, '[checks]\nprecommit = "true"\ntests = "echo test_widget failed; exit 1"\ncoverage = "true"\n'
    )
    lines = trial_lines(checkout, capsys, 1)
    assert "round 1, check coverage: not run, because a command before it failed" in lines
    failed = [line for line in lines if line.startswith("failed: ")]
    assert len(failed) == 2
    assert failed[0].startswith("failed: round 1, check tests: step tests (`echo test_widget failed; exit 1`) exited 1")
    assert failed[0].endswith("test_widget failed")
    assert lines[-2] == "result: failed; fix each failed command above, and run the trial again"


def test_a_command_that_passes_only_once_shows_as_flaky(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(checkout, f'[checks]\nprecommit = "none"\ntests = "{PASSES_ONCE}"\ncoverage = "none"\n')
    lines = trial_lines(checkout, capsys, 1)
    assert run_lines(lines) == [
        "round 1, check tests: passed",
        "round 1, check clean worktree: passed",
        "round 2, check tests: failed",
        "round 2, check clean worktree: passed",
    ]
    assert (
        "passed in one round and failed in the other: check tests, by a flaky test or by a step that does not "
        "survive a rerun"
    ) in lines


def test_a_failed_setup_step_stops_the_round(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    steps = '[{ name = "broken", run = "exit 3", timeout = "1m" }, { name = "next", run = "true", timeout = "1m" }]'
    write_config(checkout, f"[setup]\nsteps = {steps}\n\n{PASSING_CHECKS}")
    lines = trial_lines(checkout, capsys, 1)
    assert [line for line in run_lines(lines) if line.startswith("round 1, ")] == [
        "round 1, setup step broken: failed",
        *(
            f"round 1, {kind}: not run, because a command before it failed"
            for kind in ("setup step next", "check precommit", "check tests", "check coverage")
        ),
        "round 1, check clean worktree: passed",
    ]


def test_a_file_that_git_does_not_ignore_fails_the_trial(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`yesmerge evidence run` refuses a checkout that holds such a file, so a worker would fail."""
    write_config(checkout, '[checks]\nprecommit = "none"\ntests = "touch coverage.xml"\ncoverage = "none"\n')
    lines = trial_lines(checkout, capsys, 1)
    assert "round 1, check tests: passed" in run_lines(lines)
    assert [line for line in lines if line.startswith("failed: ")] == [
        f"failed: round {number}, check clean worktree: the worktree holds files that differ from HEAD: coverage.xml"
        for number in (1, 2)
    ]


def test_a_project_without_checks_refuses(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(checkout, "")
    assert main(["project", "trial", str(checkout)]) == 1
    assert capsys.readouterr().err.startswith("yesmerge: yesmerge.toml has no [checks]; write the precommit")
    assert not (checkout / ".git" / RESULT_FILE).exists()


def test_the_doctor_counts_a_passed_trial_only_while_the_commands_stay(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["init", str(checkout)]) == 0
    text = (checkout / "yesmerge.toml").read_text(encoding="utf-8")
    (checkout / "yesmerge.toml").write_text(f"{text}\n{PASSING_CHECKS}", encoding="utf-8")
    assert not trial_passed(checkout, load_project_config(checkout), 10.0)
    trial_lines(checkout, capsys, 0)
    assert main(["doctor", "--project", str(checkout)]) == 0
    assert f"3. done: {TRIAL_STEP_PART}" in capsys.readouterr().out
    (checkout / "yesmerge.toml").write_text(f"{text}\n{PASSING_CHECKS.replace('tests = "true"', 'tests = "exit 0"')}")
    assert main(["doctor", "--project", str(checkout)]) == 0
    assert f"3. missing: {TRIAL_STEP_PART}; the tool: run `yesmerge project trial" in capsys.readouterr().out


def test_a_stored_file_without_a_result_refuses(checkout: Path) -> None:
    write_config(checkout, PASSING_CHECKS)
    (checkout / ".git" / RESULT_FILE).write_text(json.dumps({"at": "today"}), encoding="utf-8")
    with pytest.raises(YesMergeError, match="holds no result of a readiness trial"):
        trial_passed(checkout, load_project_config(checkout), 10.0)


def test_the_tried_commands_leave_out_a_check_of_none(checkout: Path) -> None:
    write_config(checkout, '[checks]\nprecommit = "none"\ntests = "make test"\ncoverage = "none"\n')
    assert tried_commands(load_project_config(checkout)) == ["check tests: make test"]


def run(number: int, name: str, passed: bool | None) -> TrialRun:
    return TrialRun(round=number, kind="check", name=name, passed=passed, seconds=1.0)


@pytest.mark.parametrize(
    ("runs", "flaky"),
    [
        ([run(1, "tests", True), run(2, "tests", True)], []),
        ([run(1, "tests", False), run(2, "tests", False)], []),
        ([run(1, "tests", True), run(2, "tests", False)], [("check", "tests")]),
        ([run(1, "tests", False), run(2, "tests", True)], [("check", "tests")]),
        ([run(1, "tests", False), run(2, "tests", None)], []),
    ],
    ids=["both passed", "both failed", "passed then failed", "failed then passed", "second not run"],
)
def test_a_command_is_flaky_when_it_passed_in_one_round_and_failed_in_another(
    runs: list[TrialRun], flaky: list[tuple[str, str]]
) -> None:
    assert flaky_commands(runs) == flaky


@only_on_posix
def test_the_disk_size_counts_each_file_once_and_follows_no_link_to_a_folder(tmp_path: Path) -> None:
    (tmp_path / "inside").mkdir()
    (tmp_path / "inside" / "a").write_bytes(b"x" * 100)
    (tmp_path / "b").write_bytes(b"y" * 50)
    (tmp_path / "link").symlink_to(tmp_path / "inside")
    assert folder_bytes(tmp_path) == 150
