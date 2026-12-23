"""The setup of small existing projects, as a setup session sets up a project that YesMerge does not know
yet, without Claude. Each project's files stand in a folder of `tests/existing_projects/`, outside the
package that users install. The table `PROJECTS` holds the part of each project that a setup session
writes, the `[checks]` table, and the files of a first PR. A project can start from the files of a base
project, so that the repository holds one copy of each shared file.

The test runs `yesmerge init`, `yesmerge doctor --project`, `yesmerge project trial` and
`yesmerge evidence run` on each project. A project with a fault gets the failure that names the fault,
and a project whose coverage report leaves out a file that no test loads gets the warning of the
coverage probe from the trial and from the doctor."""

import json
import shlex
import shutil
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import FakeGithub, MakeRepository, git
from test_init import TRIAL_STEP_PART

from yesmerge.cli import main
from yesmerge.cli.doctor import PYTHON_CONVENTIONS_LINE, UNMEASURED_LINE
from yesmerge.cli.evidence import LOG_FOLDER
from yesmerge.cli.project_instructions import NO_COVERAGE_LINE, NO_PRECOMMIT_LINE
from yesmerge.cli.readiness_trial import LEFT_OUT_LINE, RESULT_FILE, ProbeOutcome, TrialResult
from yesmerge.domain.evidence import NO_MEASURED_LINE
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.project import PROJECT_CONFIG_FILE
from yesmerge.project.templates import PYTHON_CONVENTIONS_TEMPLATE
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project
from yesmerge.store.work import add_work_item

#: The folder of the stored projects.
PROJECTS_FOLDER = Path(__file__).parent / "existing_projects"
#: The PR of each project, and its branch.
PR, BRANCH = 7, "feature"
#: The part of the setup step of `[checks]`, which the setup session takes.
CHECKS_STEP_PART = "the commands of [checks] in yesmerge.toml"
#: The intake of the work item of the PR.
INTAKE = Intake(tier="auto", criterion="criterion 1: a task of an approved plan")
#: The Python of the test run, which holds pytest, as the bash command of a step names it. A login shell
#: can put another Python first on the PATH, such as the Python of macOS. Git Bash reads a backslash as
#: an escape, so the path takes the form with slashes.
PYTHON = shlex.quote(Path(sys.executable).as_posix())
#: The time at which the work item of the PR opened.
AT = datetime(2026, 9, 25, 10, 0, tzinfo=UTC)

#: The `[checks]` commands of the TypeScript projects. Node runs the TypeScript files without a build
#: step, and writes the coverage of the tests as an lcov file, which diff-cover reads.
TYPESCRIPT_CHECKS = """[checks]
precommit = "node scripts/lint.mjs"
tests = "node --experimental-strip-types --test --experimental-test-coverage --test-reporter=spec --test-reporter=lcov --test-reporter-destination=stdout --test-reporter-destination=lcov.info test/*.test.ts"
coverage = "diff-cover lcov.info --compare-branch=origin/main"
"""
#: The probe file of the readiness trial of the TypeScript projects.
TYPESCRIPT_PROBE_FILE = "src/yesmerge_coverage_probe.ts"
#: The files of the PR of each project that adds a feature: a function and its test.
DISCOUNT_CHANGE = {
    "src/discount.ts": "export function discounted(price: number, percent: number): number {\n"
    "  return price - (price * percent) / 100;\n}\n",
    "test/discount.test.ts": 'import assert from "node:assert/strict";\nimport { test } from "node:test";\n'
    'import { discounted } from "../src/discount.ts";\n\n'
    'test("discounted takes the percent off the price", () => {\n  assert.equal(discounted(80, 25), 60);\n});\n',
}
#: The file of the PR that adds a function without a test. No test imports the file, so only the test
#: that loads each source file brings the file into the coverage report.
UNTESTED_CHANGE = {
    "src/untested.ts": "export function doubled(price: number): number {\n  return price * 2;\n}\n",
}
#: The files of the PR of each other project: a changelog.
CHANGELOG_CHANGE = {"CHANGELOG.md": "# Changes\n\n- The first release.\n"}


@dataclass(frozen=True)
class ExistingProject:
    """One stored project and what its setup must show.

    - `name`: the name of the project's test case.
    - `folder`: the project's folder under `PROJECTS_FOLDER`.
    - `base`: the folder of the project whose files come first, or None.
    - `checks`: the `[checks]` table that the setup session writes into `yesmerge.toml`.
    - `change`: the text of each file that the project's PR adds, by its path.
    - `warnings`: the warnings of `yesmerge doctor --project` on the project's language and on its
      `[checks]`, with `{path}` for the path of `yesmerge.toml`.
    - `trial_failure`: a text of the first failure of the readiness trial, or None when the trial passes.
    - `evidence_text`: a text of the output of `yesmerge evidence run` or of one of its log files, which
      names the project's fault, or which shows that the check measured the PR.
    - `evidence_passes`: whether `yesmerge evidence run` passes the project's PR.
    - `optional_programs`: the programs of the project's commands that a test machine can lack, so that
      the test skips the project on a machine without them.
    - `left_out_files`: the paths of the files of `base` and `folder` that the project leaves out.
    - `probe`: what the coverage probe of the readiness trial finds.
    """

    name: str
    folder: str
    checks: str
    change: dict[str, str]
    warnings: tuple[str, ...]
    trial_failure: str | None
    evidence_text: str
    evidence_passes: bool
    base: str | None = None
    optional_programs: tuple[str, ...] = ()
    left_out_files: tuple[str, ...] = ()
    probe: ProbeOutcome = "not run"

    def files(self) -> dict[str, str]:
        """The text of each file of the project, by its path in the project: the files of the base
        project, then the project's own files, which replace a base file of the same path, without the
        files of `left_out_files`."""
        folders = [PROJECTS_FOLDER / name for name in (self.base, self.folder) if name is not None]
        files = {
            path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
            for folder in folders
            for path in sorted(folder.rglob("*"))
            if path.is_file()
        }
        return {path: text for path, text in files.items() if path not in self.left_out_files}


#: The warnings of the doctor on a project without `[checks] precommit` and `[checks] coverage`.
NO_LINTER_WARNINGS = (NO_PRECOMMIT_LINE, NO_COVERAGE_LINE)
PROJECTS = [
    ExistingProject(
        name="typescript",
        folder="typescript",
        checks=TYPESCRIPT_CHECKS,
        change=DISCOUNT_CHANGE,
        warnings=(UNMEASURED_LINE,),
        trial_failure=None,
        evidence_text="src/discount.ts (100%)",
        evidence_passes=True,
        optional_programs=("node",),
        probe="listed",
    ),
    ExistingProject(
        name="typescript-untested-file",
        folder="typescript",
        checks=TYPESCRIPT_CHECKS,
        change=UNTESTED_CHANGE,
        warnings=(UNMEASURED_LINE,),
        trial_failure=None,
        evidence_text="src/untested.ts (33.3%): Missing lines 2-3",
        evidence_passes=False,
        optional_programs=("node",),
        probe="listed",
    ),
    # A project set up before PR #294: no test loads each source file, so the untested file passes the
    # evidence run, and the probe of the trial warns on the gap.
    ExistingProject(
        name="typescript-without-loading-test",
        folder="typescript",
        checks=TYPESCRIPT_CHECKS,
        change=UNTESTED_CHANGE,
        warnings=(UNMEASURED_LINE,),
        trial_failure=None,
        evidence_text=NO_MEASURED_LINE,
        evidence_passes=True,
        optional_programs=("node",),
        left_out_files=("test/sources.test.ts",),
        probe="left out",
    ),
    ExistingProject(
        name="typescript-failing-tests",
        folder="typescript-failing-tests",
        base="typescript",
        checks=TYPESCRIPT_CHECKS,
        change=DISCOUNT_CHANGE,
        warnings=(UNMEASURED_LINE,),
        trial_failure="total rounds to whole cents",
        evidence_text="total rounds to whole cents",
        evidence_passes=False,
        optional_programs=("node",),
    ),
    ExistingProject(
        name="shell-no-linter",
        folder="shell-no-linter",
        checks='[checks]\nprecommit = "none"\ntests = "bash test/greet_test.sh"\ncoverage = "none"\n',
        change=CHANGELOG_CHANGE,
        warnings=(UNMEASURED_LINE, *NO_LINTER_WARNINGS),
        trial_failure=None,
        evidence_text="pre-commit did not run: [checks] precommit is none",
        evidence_passes=True,
    ),
    ExistingProject(
        name="python-no-tests",
        folder="python-no-tests",
        checks=(
            "[checks]\n"
            f"precommit = {json.dumps(f'{PYTHON} -m compileall -q inventory.py')}\n"
            f"tests = {json.dumps(f'{PYTHON} -m pytest --cov=inventory --cov-report=xml:coverage.xml')}\n"
            'coverage = "diff-cover coverage.xml --compare-branch=origin/main"\n'
        ),
        change=CHANGELOG_CHANGE,
        warnings=(PYTHON_CONVENTIONS_LINE.format(template=PYTHON_CONVENTIONS_TEMPLATE),),
        trial_failure="no tests ran",
        evidence_text="no tests ran",
        evidence_passes=False,
    ),
]
#: Every warning that a `warnings` field of `PROJECTS` can hold, so that a test sees each one that the
#: doctor prints and the project does not expect.
KNOWN_WARNINGS = {warning for project in PROJECTS for warning in project.warnings}


def doctor_lines(checkout: Path, capsys: pytest.CaptureFixture[str]) -> list[str]:
    """The lines of `yesmerge doctor --project` on `checkout`."""
    capsys.readouterr()
    assert main(["doctor", "--project", str(checkout)]) == 0
    return capsys.readouterr().out.splitlines()


def step_state(lines: list[str], number: int, part: str) -> str:
    """The state, `done` or `missing`, of the setup step `number`, which sets up `part`."""
    (line,) = [line for line in lines if line.startswith(f"{number}. ") and f": {part}; " in line]
    return line.split(":")[0].removeprefix(f"{number}. ")


def left_out_warnings(lines: list[str]) -> list[str]:
    """The lines that warn that the coverage report left out the probe file."""
    return [line for line in lines if line.startswith(LEFT_OUT_LINE.partition("{file}")[0])]


def set_up(checkout: Path, project: ExistingProject, capsys: pytest.CaptureFixture[str]) -> list[str]:
    """Take the setup steps that a setup session takes on the project before the trial: `yesmerge init`,
    and the write of the project's `[checks]`, which the session commits and pushes to `main`. Return the
    lines of the doctor after them."""
    assert main(["init", str(checkout)]) == 0
    config = checkout / PROJECT_CONFIG_FILE
    config.write_text(f"{config.read_text(encoding='utf-8')}\n{project.checks}", encoding="utf-8")
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", "Set up YesMerge")
    git(checkout, "push", "--quiet", "origin", "HEAD:main")
    return doctor_lines(checkout, capsys)


def open_pr(checkout: Path, project: ExistingProject, fake_github: FakeGithub) -> None:
    """Register the project, commit its change on the branch of its PR, and open the PR on the fake
    GitHub, with the commit as its head."""
    with open_database() as connection:
        registered, _ = add_project(connection, "acme/widget", checkout)
        add_work_item(connection, NewWorkItem(project_id=registered.id, branch=BRANCH, intake=INTAKE, at=AT))
    git(checkout, "checkout", "--quiet", "-b", BRANCH)
    for path, text in project.change.items():
        (checkout / path).parent.mkdir(parents=True, exist_ok=True)
        (checkout / path).write_text(text, encoding="utf-8", newline="\n")
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", "The change of the PR")
    fake_github.add(PR, BRANCH, "OPEN")
    fake_github.head_sha = git(checkout, "rev-parse", "HEAD")
    fake_github.changed_files[PR] = list(project.change)


def missing_programs(project: ExistingProject) -> list[str]:
    """The programs of `project.optional_programs` that are not on the PATH."""
    return [program for program in project.optional_programs if shutil.which(program) is None]


@pytest.mark.parametrize(
    "project",
    [
        pytest.param(
            project,
            id=project.name,
            marks=pytest.mark.skipif(
                bool(missing_programs(project)),
                reason=f"the project's commands need {project.optional_programs} on the PATH",
            ),
        )
        for project in PROJECTS
    ],
)
def test_the_setup_commands_pass_a_project_or_name_its_fault(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    project: ExistingProject,
    tmp_path: Path,
    make_repository: MakeRepository,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    checkout = make_repository.cloned(tmp_path, project.files())
    lines = set_up(checkout, project, capsys)
    assert step_state(lines, 2, CHECKS_STEP_PART) == "done"
    assert step_state(lines, 3, TRIAL_STEP_PART) == "missing"
    config_path = checkout / PROJECT_CONFIG_FILE
    expected = {warning.format(path=config_path) for warning in project.warnings}
    known = {warning.format(path=config_path) for warning in KNOWN_WARNINGS}
    assert known & set(lines) == expected

    capsys.readouterr()
    assert main(["project", "trial", str(checkout)]) == (0 if project.trial_failure is None else 1)
    # The error of a failed command ends with the end of the command's output, over several lines.
    trial_output = capsys.readouterr().out
    _, _, first_failure = trial_output.partition("\nfailed: ")
    if project.trial_failure is None:
        assert first_failure == ""
    else:
        assert first_failure.startswith("round 1, check tests: ")
        assert project.trial_failure in first_failure.split("\nfailed: ")[0]
    trial_state = "done" if project.trial_failure is None else "missing"
    lines = doctor_lines(checkout, capsys)
    assert step_state(lines, 3, TRIAL_STEP_PART) == trial_state
    probe = TrialResult.model_validate_json(
        (checkout / ".git" / RESULT_FILE).read_text(encoding="utf-8")
    ).coverage_probe
    assert probe is not None
    assert probe.outcome == project.probe
    left_out = LEFT_OUT_LINE.format(file=TYPESCRIPT_PROBE_FILE, checkout=shlex.quote(str(checkout)))
    warned = [left_out] if project.probe == "left out" else []
    assert left_out_warnings(trial_output.splitlines()) == warned
    assert left_out_warnings(lines) == warned

    open_pr(checkout, project, fake_github)
    monkeypatch.chdir(checkout)
    capsys.readouterr()
    assert main(["evidence", "run", str(PR)]) == (0 if project.evidence_passes else 1)
    logs = sorted((checkout / ".git" / LOG_FOLDER).glob("*.log"))
    printed = capsys.readouterr().out + "".join(log.read_text(encoding="utf-8") for log in logs)
    assert project.evidence_text in printed
