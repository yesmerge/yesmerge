"""The row of `evidence_checks`: one check result at one head. Also the result that `yesmerge
evidence record` is given, and what `yesmerge evidence show` prints."""

from typing import Literal

from pydantic import AwareDatetime

from yesmerge.models import FrozenModel

CheckName = Literal["precommit", "tests", "stage_d"]


class CheckResult(FrozenModel):
    """One check result as the command line gives it."""

    check: CheckName
    passed: bool
    detail: str
    #: On `tests`: the command that ran the tests.
    test_command: str | None = None
    #: On `tests`: the share of the changed lines that the tests cover, 0 to 100.
    changed_line_coverage: float | None = None
    #: On `stage_d`, where it is required: the neighboring case that the check exercised, and the
    #: failure path when the check ran one.
    exercised: str | None = None


class EvidenceCheck(CheckResult):
    """One check result of one work item at one head."""

    work_item_id: int
    head_sha: str
    at: AwareDatetime


class Verdict(FrozenModel):
    """Whether the check results of one head let the PR merge, and why."""

    passed: bool
    reason: str


class EvidenceAtHead(FrozenModel):
    """The check results of a PR at one head, and their verdict."""

    pr: int
    head_sha: str
    checks: list[EvidenceCheck]
    verdict: Verdict
