"""The job `results` of `.github/workflows/tests.yml`, in `scripts/ci_results.py`."""

import io
import json
import runpy
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import ci_results
import pytest
from ci_results import Job, JobResult, Outcome, Page

OWN_JOB = "results"
STEP: dict[str, str] = {"name": "Run the tests", "conclusion": "success"}


def job(name: str, conclusion: str | None, steps: list[object]) -> Job:
    """A job as `repos/<the repository>/actions/runs/<the run>/jobs` gives it, with the fields the script reads."""
    return {"name": name, "conclusion": conclusion, "steps": steps}


@pytest.mark.parametrize(
    ("conclusion", "steps", "outcome"),
    [
        ("success", [STEP], Outcome.PASSED),
        ("skipped", [], Outcome.PASSED),
        ("cancelled", [], Outcome.NOT_STARTED),
        ("cancelled", [STEP], Outcome.FAILED),
        ("failure", [STEP], Outcome.FAILED),
        ("timed_out", [STEP], Outcome.FAILED),
        (None, [], Outcome.FAILED),
    ],
)
def test_outcome_of(conclusion: str | None, steps: list[object], outcome: Outcome) -> None:
    assert ci_results.outcome_of(job("tests (macos-latest)", conclusion, steps)) is outcome


def test_job_results_read_every_page_and_leave_out_the_own_job() -> None:
    pages: list[Page] = [
        {"jobs": [job("tests (ubuntu-latest)", "success", [STEP]), job(OWN_JOB, None, [])]},
        {"jobs": [job("tests (macos-latest)", "cancelled", [])]},
    ]
    assert ci_results.job_results(pages, OWN_JOB) == [
        JobResult("tests (ubuntu-latest)", "success", Outcome.PASSED),
        JobResult("tests (macos-latest)", "cancelled", Outcome.NOT_STARTED),
    ]


def test_annotations_name_only_each_job_that_never_started() -> None:
    results = [
        JobResult("tests (macos-latest)", "cancelled", Outcome.NOT_STARTED),
        JobResult("tests (ubuntu-latest)", "failure", Outcome.FAILED),
    ]
    (line,) = ci_results.annotations(results)
    assert line.startswith("::warning::The job tests (macos-latest) was cancelled before its first step")


def test_summary_without_a_job_that_did_not_pass() -> None:
    assert ci_results.summary([JobResult("tests (ubuntu-latest)", "success", Outcome.PASSED)]).endswith(
        "Every job passed.\n"
    )


def test_summary_lists_each_job_that_did_not_pass() -> None:
    results = [
        JobResult("tests (ubuntu-latest)", "success", Outcome.PASSED),
        JobResult("tests (macos-latest)", "cancelled", Outcome.NOT_STARTED),
        JobResult("platform-check (windows-latest)", "failure", Outcome.FAILED),
    ]
    assert ci_results.summary(results).splitlines()[-2:] == [
        "| tests (macos-latest) | not started | cancelled |",
        "| platform-check (windows-latest) | failed | failure |",
    ]


@dataclass(frozen=True)
class ScriptRun:
    """The exit code of one run of the script, its output and the run's summary that it wrote."""

    code: object
    output: str
    summary: str


@pytest.fixture
def run_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Callable[[list[Page]], ScriptRun]:
    """Run the script as the job runs it, on the given pages of jobs."""

    def run(pages: list[Page]) -> ScriptRun:
        summary_file = tmp_path / "summary.md"
        monkeypatch.setenv(ci_results.SUMMARY_VARIABLE, str(summary_file))
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(pages)))
        monkeypatch.setattr(sys, "argv", ["ci_results.py", OWN_JOB])
        with pytest.raises(SystemExit) as exit_info:
            runpy.run_path(ci_results.__file__, run_name="__main__")
        return ScriptRun(exit_info.value.code, capsys.readouterr().out, summary_file.read_text())

    return run


@pytest.mark.parametrize(
    ("macos_job", "outcome"),
    [
        (job("tests (macos-latest)", "cancelled", []), Outcome.NOT_STARTED),
        (job("tests (macos-latest)", "failure", [STEP]), Outcome.FAILED),
    ],
)
def test_the_script_exits_1_only_for_a_failed_job(
    macos_job: Job, outcome: Outcome, run_script: Callable[[list[Page]], ScriptRun]
) -> None:
    pages: list[Page] = [
        {"jobs": [job("tests (ubuntu-latest)", "success", [STEP]), macos_job, job(OWN_JOB, None, [STEP])]}
    ]
    result = run_script(pages)
    failed = outcome is Outcome.FAILED
    assert result.code == int(failed)
    assert f"| tests (macos-latest) | {outcome} | {macos_job['conclusion']} |" in result.summary.splitlines()
    assert (
        "::warning::The job tests (macos-latest) was cancelled before its first step" in result.output
    ) is not failed
    assert ("These jobs failed: tests (macos-latest)" in result.output) is failed
