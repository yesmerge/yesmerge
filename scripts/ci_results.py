"""The job `results` of `.github/workflows/tests.yml`: it names each job of the run that failed, and in a
second list each job that never started. GitHub cancels a job that finds no hosted machine, such as a macOS job
after 15 minutes in the queue, and the whole run then counts as failed. Such a job ends `cancelled`
before its first step, so no test ran on it. A job that a person cancelled before its first step looks
the same, so the script names both as a job that never started.

The script reads the jobs of the run from standard input, as `gh api --paginate --slurp` prints the
pages of `repos/<the repository>/actions/runs/<the run>/jobs`. The argument names the job that runs the
script, which the script leaves out. The script prints a warning annotation for each job that never
started, and writes a table of every job that did not pass into the run's summary. It exits 1 when a job
failed, and the job `results` is then red. A failed read of the jobs, such as a failed `gh api`, also
turns the job red, with the error in its log. The script needs only the standard
library, so the job runs it without an install."""

import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TypedDict

#: The conclusions of a job that did not fail: it passed, or its condition left it out.
PASSING_CONCLUSIONS = frozenset({"success", "skipped"})
#: The conclusion of a job that GitHub or a person cancelled.
CANCELLED_CONCLUSION = "cancelled"
#: The environment variable that names the file of the run's summary, which GitHub Actions sets.
SUMMARY_VARIABLE = "GITHUB_STEP_SUMMARY"


class Job(TypedDict):
    """The fields of a job that the script reads, as the GitHub API gives them. A job that never started
    has an empty list of steps."""

    name: str
    conclusion: str | None
    steps: list[object]


class Page(TypedDict):
    """One page of the jobs of a run."""

    jobs: list[Job]


class Outcome(StrEnum):
    """How a job of the run ended."""

    PASSED = "passed"
    NOT_STARTED = "not started"
    FAILED = "failed"


@dataclass(frozen=True)
class JobResult:
    """One job of the run, its conclusion as GitHub gives it, and how the job ended."""

    name: str
    conclusion: str | None
    outcome: Outcome


def outcome_of(job: Job) -> Outcome:
    """How the job ended. A cancelled job without a step never started. Every other cancelled job, and
    a job without a conclusion, failed."""
    conclusion = job["conclusion"]
    if conclusion in PASSING_CONCLUSIONS:
        return Outcome.PASSED
    if conclusion == CANCELLED_CONCLUSION and not job["steps"]:
        return Outcome.NOT_STARTED
    return Outcome.FAILED


def job_results(pages: Sequence[Page], own_job: str) -> list[JobResult]:
    """The result of each job of the pages, other than the job `own_job`."""
    return [
        JobResult(name=job["name"], conclusion=job["conclusion"], outcome=outcome_of(job))
        for page in pages
        for job in page["jobs"]
        if job["name"] != own_job
    ]


def annotations(results: Sequence[JobResult]) -> list[str]:
    """One warning annotation of GitHub Actions for each job that never started. The annotation has no
    title, because a job name can hold a comma, which ends a property of the annotation."""
    return [
        f"::warning::The job {result.name} was cancelled before its first step, so no test ran on it. "
        "GitHub cancels such a job when it finds no machine for it, and a person can cancel it too."
        for result in results
        if result.outcome is Outcome.NOT_STARTED
    ]


def summary(results: Sequence[JobResult]) -> str:
    """The markdown of the run's summary: a table of each job that did not pass."""
    not_passed = [result for result in results if result.outcome is not Outcome.PASSED]
    if not not_passed:
        return "## Results\n\nEvery job passed.\n"
    rows = [f"| {result.name} | {result.outcome} | {result.conclusion} |" for result in not_passed]
    return "\n".join(["## Results", "", "| Job | Outcome | Conclusion |", "|---|---|---|", *rows, ""])


def main(arguments: Sequence[str]) -> int:
    """Read the jobs from standard input, print the annotations, write the summary, and return 1 when a
    job failed."""
    (own_job,) = arguments
    results = job_results(json.load(sys.stdin), own_job)
    for line in annotations(results):
        print(line)
    with Path(os.environ[SUMMARY_VARIABLE]).open("a") as summary_file:
        summary_file.write(summary(results))
    failed = [result.name for result in results if result.outcome is Outcome.FAILED]
    if failed:
        print(f"These jobs failed: {', '.join(failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
