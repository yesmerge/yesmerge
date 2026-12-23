"""The verdict on the check results of one head, whether a `stage_d` result records a skip, and the
lines of the `[checks] coverage` command, diff-cover, that tell the changed-line coverage."""

import re
from collections.abc import Sequence
from typing import get_args

from yesmerge.models.evidence import CheckName, EvidenceCheck, Verdict
from yesmerge.project import ChecksSection

REQUIRED_CHECKS: tuple[CheckName, ...] = get_args(CheckName)
#: The start of the `--exercised` text of a recorded stage-D skip, as stage D of the cycle standard writes it.
STAGE_D_SKIP_PREFIX = "skipped:"
#: The line of the `[checks] coverage` command, diff-cover, that prints the changed-line coverage.
COVERAGE_LINE = re.compile(r"^Coverage: (?P<percent>\d+(?:\.\d+)?)%$", re.MULTILINE)
#: The line diff-cover prints in place of the coverage when the diff changes no measured line. It also
#: prints the line for a changed file that the coverage report leaves out.
NO_MEASURED_LINE = "No lines with coverage information in this diff."
#: A terminal control sequence, such as the colour codes pytest prints under `FORCE_COLOR`.
_CONTROL_SEQUENCE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def plain_text(printed: str) -> str:
    """The text that a command printed, without its terminal control sequences."""
    return _CONTROL_SEQUENCE.sub("", printed)


def is_stage_d_skip(check: EvidenceCheck) -> bool:
    """Whether the `stage_d` result records a skip of stage D, as stage D of the cycle standard writes one."""
    return check.passed and (check.exercised or "").startswith(STAGE_D_SKIP_PREFIX)


def coverage_shortfall(coverage: float, section: ChecksSection) -> str | None:
    """Why the changed-line coverage is below `[checks] min_changed_line_coverage`, or None when the
    coverage is at or above it."""
    minimum = section.min_changed_line_coverage
    if coverage >= minimum:
        return None
    return f"tests recorded {coverage:g}% changed-line coverage, below the [checks] min_changed_line_coverage of {minimum:g}%"


def coverage_problem(coverage: float | None, section: ChecksSection) -> str | None:
    """Why the changed-line coverage of a `tests` result keeps the PR from merging, or None when it
    does not. A project whose `[checks] coverage` is `NO_COMMAND` demands no coverage."""
    if section.coverage_command() is None:
        return None
    if coverage is None:
        return "tests recorded no changed-line coverage"
    return coverage_shortfall(coverage, section)


def evidence_verdict(checks: Sequence[EvidenceCheck], section: ChecksSection | None) -> Verdict:
    """Whether the check results of one head let the PR merge: all three checks exist and passed,
    `tests` ran the `[checks] tests` command of the project, and `coverage_problem` finds no problem
    in its changed-line coverage. `section` is None when the project has no `[checks]`. The table
    already refuses a `stage_d` row that names nothing it exercised, and a coverage outside 0 to
    100."""
    by_name = {check.check: check for check in checks}
    if missing := [name for name in REQUIRED_CHECKS if name not in by_name]:
        return Verdict(passed=False, reason=f"missing: {', '.join(missing)}")
    if failed := [name for name in REQUIRED_CHECKS if not by_name[name].passed]:
        return Verdict(passed=False, reason=f"failed: {', '.join(failed)}")
    tests = by_name["tests"]
    if section is None:
        return Verdict(passed=False, reason="the project's yesmerge.toml has no [checks] tests command")
    if tests.test_command != section.tests:
        ran = repr(tests.test_command) if tests.test_command else "no command"
        return Verdict(passed=False, reason=f"tests ran {ran}, not the [checks] tests command {section.tests!r}")
    if problem := coverage_problem(tests.changed_line_coverage, section):
        return Verdict(passed=False, reason=problem)
    return Verdict(passed=True, reason=", ".join(f"{name} passed" for name in REQUIRED_CHECKS))
