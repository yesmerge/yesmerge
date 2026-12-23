import json
import re
import shlex
from pathlib import Path

import pytest
from conftest import MakeRepository
from platform_marks import only_on_posix
from test_init import TRIAL_STEP_PART

from yesmerge.cli import main
from yesmerge.cli.readiness_trial import (
    LEFT_OUT_LINE,
    RESULT_FILE,
    CoverageProbe,
    TrialResult,
    TrialRun,
    current_result,
    flaky_commands,
    folder_bytes,
    probe_file,
    probe_line,
    probe_outcome,
    tried_commands,
)
from yesmerge.domain.evidence import NO_MEASURED_LINE
from yesmerge.models import YesMergeError
from yesmerge.project import ProjectConfig, load_project_config

#: A `[checks]` table whose three commands pass.
PASSING_CHECKS = '[checks]\nprecommit = "true"\ntests = "true"\ncoverage = "true"\n'
#: A command that passes at its first run in a worktree, and fails at each later run.
PASSES_ONCE = "if [ -e .ran ]; then echo second run fails; exit 1; fi; touch .ran"
#: The probe file of the project of `python_checkout`.
PROBE_FILE = "src/widget/yesmerge_coverage_probe.py"
#: A coverage command that prints a changed-line coverage, and fails as diff-cover does under
#: `--fail-under`, while the index holds the probe file, and passes with no output otherwise.
LISTS_THE_STAGED_PROBE = (
    f"if git diff --cached --name-only | grep -qx {PROBE_FILE}; then echo 'Coverage: 0%'; exit 1; fi"
)


@pytest.fixture
def checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """The clone of a project whose `origin` holds one commit on `main`, whose `.gitignore` leaves out
    the files that the commands of the tests write."""
    return make_repository.cloned(tmp_path, {"README.md": "# widget\n", ".gitignore": "big\n.ran\n"})


@pytest.fixture
def python_checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """The clone of a project whose `origin` holds a Python package and its test on `main`."""
    return make_repository.cloned(
        tmp_path,
        {"src/widget/core.py": "VALUE = 1\n", "tests/test_core.py": "def test_value():\n    pass\n"},
    )


def write_config(checkout: Path, text: str) -> None:
    """Write the project's `yesmerge.toml`, with `main` as its default branch."""
    (checkout / "yesmerge.toml").write_text(f'[project]\ndefault_branch = "main"\n\n{text}', encoding="utf-8")


def checks(tests: str, coverage: str) -> str:
    """A `[checks]` table with the two commands, each as a TOML string, and no pre-commit command."""
    return f'[checks]\nprecommit = "none"\ntests = {json.dumps(tests)}\ncoverage = {json.dumps(coverage)}\n'


def trial_lines(checkout: Path, capsys: pytest.CaptureFixture[str], status: int) -> list[str]:
    """The lines of `yesmerge project trial` on `checkout`, after the command exited with `status`."""
    capsys.readouterr()
    assert main(["project", "trial", str(checkout)]) == status
    return capsys.readouterr().out.splitlines()


def run_lines(lines: list[str]) -> list[str]:
    """The line of each run, without the run time that ends the line of a run that ran."""
    return [re.sub(r" in \d+s$", "", line) for line in lines if line.startswith("round ")]


def flaky_line(command: str) -> str:
    """The line of the report on `command`, such as `check tests`, which passed in one round and failed in
    the other."""
    return (
        f"passed in one round and failed in the other: {command}, by a flaky test or by a command that does not "
        "survive a rerun"
    )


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
    checks = ("check precommit", "check tests", "check coverage")
    assert runs == [
        f"round {number}, {kind}"
        for number, kinds in (
            (1, ("setup step fill", *checks, "check clean worktree")),
            (2, (*checks, "check clean worktree", "setup step fill", "check clean worktree after setup")),
        )
        for kind in kinds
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
        "round 2, check clean worktree after setup: passed",
    ]
    assert flaky_line("check tests") in lines


def test_a_check_that_fails_on_its_second_run_shows_also_after_a_setup_step_that_cleans_up(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A worker runs the checks again without the `[setup]` steps, so a step that removes what the tests
    left behind hides no test that fails on its second run."""
    write_config(
        checkout,
        f'[setup]\nsteps = [{{ name = "clean", run = "rm -f .ran", timeout = "1m" }}]\n\n'
        f'[checks]\nprecommit = "none"\ntests = "{PASSES_ONCE}"\ncoverage = "none"\n',
    )
    lines = trial_lines(checkout, capsys, 1)
    assert "round 2, check tests: failed" in run_lines(lines)
    assert "round 2, setup step clean: passed" in run_lines(lines)
    assert flaky_line("check tests") in lines


def test_a_setup_step_that_does_not_survive_a_rerun_fails_in_round_2(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A new launch of a worker runs the `[setup]` steps again in the worktree of the branch."""
    write_config(
        checkout,
        f'[setup]\nsteps = [{{ name = "once", run = "{PASSES_ONCE}", timeout = "1m" }}]\n\n{PASSING_CHECKS}',
    )
    lines = trial_lines(checkout, capsys, 1)
    assert [line for line in run_lines(lines) if "setup step" in line] == [
        "round 1, setup step once: passed",
        "round 2, setup step once: failed",
    ]
    assert "round 2, check tests: passed" in run_lines(lines)
    assert flaky_line("setup step once") in lines


def test_a_setup_step_that_leaves_a_file_on_its_second_run_fails_the_trial(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """After a new launch of a worker runs the `[setup]` steps again, `yesmerge evidence run` refuses a
    worktree that holds such a file."""
    step = "if [ -e .ran ]; then touch backup.txt; fi; touch .ran"
    write_config(
        checkout, f'[setup]\nsteps = [{{ name = "backup", run = "{step}", timeout = "1m" }}]\n\n{PASSING_CHECKS}'
    )
    lines = trial_lines(checkout, capsys, 1)
    assert "round 2, check clean worktree: passed" in run_lines(lines)
    assert [line for line in lines if line.startswith("failed: ")] == [
        "failed: round 2, check clean worktree after setup: the worktree holds files that differ from HEAD: backup.txt"
    ]
    assert not [line for line in lines if line.startswith("passed in one round and failed in the other: ")]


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
    assert [line for line in run_lines(lines) if line.startswith("round 2, ")] == [
        *(
            f"round 2, {kind}: not run, because a command before it failed"
            for kind in ("check precommit", "check tests", "check coverage")
        ),
        "round 2, check clean worktree: passed",
        "round 2, setup step broken: failed",
        "round 2, setup step next: not run, because a command before it failed",
        "round 2, check clean worktree after setup: passed",
    ]


def test_a_file_that_git_does_not_ignore_fails_the_trial(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`yesmerge evidence run` refuses a checkout that holds such a file, so a worker would fail."""
    write_config(checkout, '[checks]\nprecommit = "none"\ntests = "touch coverage.xml"\ncoverage = "none"\n')
    lines = trial_lines(checkout, capsys, 1)
    assert "round 1, check tests: passed" in run_lines(lines)
    assert [line for line in lines if line.startswith("failed: ")] == [
        f"failed: round {number}, check {name}: the worktree holds files that differ from HEAD: coverage.xml"
        for number, name in ((1, "clean worktree"), (2, "clean worktree"), (2, "clean worktree after setup"))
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
    assert current_result(checkout, load_project_config(checkout), 10.0) is None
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
        current_result(checkout, load_project_config(checkout), 10.0)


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


@pytest.mark.parametrize(
    ("table", "probe"),
    [
        (checks("true", LISTS_THE_STAGED_PROBE), CoverageProbe(file=PROBE_FILE, outcome="listed")),
        (
            checks("true", f"if [ -e {PROBE_FILE} ]; then echo '{NO_MEASURED_LINE}'; fi"),
            CoverageProbe(file=PROBE_FILE, outcome="left out"),
        ),
        (
            checks("true", "true"),
            CoverageProbe(
                file=PROBE_FILE,
                outcome="not run",
                detail=f"the coverage command printed no `Coverage: <n>%` line and no {NO_MEASURED_LINE!r}",
            ),
        ),
        (checks("true", "none"), CoverageProbe(file=None, outcome="not run", detail="[checks] coverage is none")),
        (
            checks(f"test ! -e {PROBE_FILE}", "true"),
            CoverageProbe(
                file=PROBE_FILE,
                outcome="not run",
                detail=f"a step of the probe failed: step tests (`test ! -e {PROBE_FILE}`) exited 1",
            ),
        ),
    ],
    ids=["listed", "left out", "no coverage line", "no coverage command", "tests fail with the probe file"],
)
def test_the_coverage_probe_stages_a_new_source_file_and_reads_the_coverage_output(  # noqa: PLR0913 -- pytest gives each fixture and each parameter by its name, so one object cannot carry them
    python_checkout: Path, capsys: pytest.CaptureFixture[str], table: str, probe: CoverageProbe
) -> None:
    """The trial passes whatever the probe finds, and reports the probe's line before its outcome. The
    error of a failed command goes on with the folder and the output, so the test compares its start."""
    write_config(python_checkout, table)
    lines = trial_lines(python_checkout, capsys, 0)
    stored = stored_result(python_checkout).coverage_probe
    assert stored is not None
    assert (stored.file, stored.outcome) == (probe.file, probe.outcome)
    assert (stored.detail or "").startswith(probe.detail or "")
    assert (stored.detail is None) == (probe.detail is None)
    assert lines[-3:-1] == [probe_line(stored, python_checkout), "result: passed"]


def test_a_probe_file_that_git_ignores_ends_the_probe_and_not_the_trial(
    tmp_path: Path, make_repository: MakeRepository, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_repository.cloned(
        tmp_path, {"src/widget/core.py": "VALUE = 1\n", ".gitignore": "yesmerge_coverage_probe.py\n"}
    )
    write_config(project, checks("true", "true"))
    trial_lines(project, capsys, 0)
    probe = stored_result(project).coverage_probe
    assert probe is not None
    assert (probe.file, probe.outcome) == (PROBE_FILE, "not run")
    assert (probe.detail or "").startswith("a step of the probe failed: ")
    assert "ignored" in (probe.detail or "")


def test_a_report_that_leaves_out_the_probe_file_gets_the_warning() -> None:
    probe = CoverageProbe(file=PROBE_FILE, outcome="left out")
    checkout = Path("/my projects/widget")
    line = probe_line(probe, checkout)
    assert line == LEFT_OUT_LINE.format(file=PROBE_FILE, checkout=shlex.quote(str(checkout)))
    assert "'" in line


@pytest.mark.parametrize(
    ("files", "tests", "detail"),
    [
        (
            {"README.md": "# widget\n"},
            "true",
            "the default branch tracks no .py, .ts, .js file outside [project] test_paths",
        ),
        ({"src/core.py": "VALUE = 1\n"}, "exit 1", "a command of the rounds failed"),
    ],
    ids=["no source file", "failed rounds"],
)
def test_the_coverage_probe_adds_no_file_without_a_source_file_or_after_failed_rounds(  # noqa: PLR0913 -- pytest gives each fixture and each parameter by its name, so one object cannot carry them
    tmp_path: Path,
    make_repository: MakeRepository,
    capsys: pytest.CaptureFixture[str],
    files: dict[str, str],
    tests: str,
    detail: str,
) -> None:
    project = make_repository.cloned(tmp_path, files)
    write_config(project, checks(tests, "true"))
    trial_lines(project, capsys, 0 if tests == "true" else 1)
    assert stored_result(project).coverage_probe == CoverageProbe(file=None, outcome="not run", detail=detail)


@pytest.mark.parametrize(
    ("tracked", "probe"),
    [
        ([], None),
        (["README.md", "tests/test_core.py"], None),
        (["main.py"], "yesmerge_coverage_probe.py"),
        (["src/a/x.py", "src/a/y.py", "src/b/z.py", "tests/test_x.py"], "src/a/yesmerge_coverage_probe.py"),
        (["scripts/build.py", "src/cart.ts", "src/tax.ts", "test/cart.test.ts"], "src/yesmerge_coverage_probe.ts"),
        (["b/x.py", "a/y.py"], "a/yesmerge_coverage_probe.py"),
        (["lib/x.js", "lib/y.js", "bin/run.py"], "lib/yesmerge_coverage_probe.js"),
    ],
    ids=["nothing", "no source file", "top folder", "most files", "most files of a suffix", "a tie", "javascript"],
)
def test_the_probe_file_stands_beside_the_most_source_files_of_its_suffix(
    tracked: list[str], probe: str | None
) -> None:
    assert probe_file(tracked, ProjectConfig().test_paths) == probe


@pytest.mark.parametrize(
    ("printed", "outcome"),
    [
        ("src/widget/yesmerge_coverage_probe.py (0.0%): Missing lines 1-2\nCoverage: 0%\n", "listed"),
        ("\x1b[1mCoverage: 50%\x1b[0m\n", "listed"),
        (f"Diff Coverage\n{NO_MEASURED_LINE}\n", "left out"),
        ("diff-cover: command not found\n", "not run"),
    ],
    ids=["listed", "listed in colour", "left out", "neither line"],
)
def test_the_probe_outcome_follows_the_line_that_diff_cover_printed(printed: str, outcome: str) -> None:
    assert probe_outcome(PROBE_FILE, printed).outcome == outcome
