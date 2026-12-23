"""`yesmerge backlog picks <the checkup issue> <the findings file> --picked <id> ...`: log each finding
of a checkup with whether the human picked it, then post the picks on the checkup issue. The log
`checkup-picks` holds one INFO line per finding. A rerun writes every line again, so a reader of the log
keeps the newest line of each `repo`, `issue` and `finding`."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import ConfigDict, Field, ValidationError, model_validator

from yesmerge.cli.backlog import live_backlog_issue, repository_and_timeout
from yesmerge.domain.backlog import CHECKUP_TITLE
from yesmerge.models import FrozenModel, YesMergeError, validation_problems
from yesmerge.origins import github
from yesmerge.store.logs import append_log_line

CHECKUP_PICKS_LOG = "checkup-picks"
#: The dimensions along which the worker of a checkup issue reads a project.
Dimension = Literal["tests", "structure", "standards gap", "instruction documents", "toolchain", "reliability"]
FindingKind = Literal["quick win", "long run"]


class CheckupFinding(FrozenModel):
    """One finding of the findings file, which the decision brief of the checkup names by its id."""

    model_config = ConfigDict(frozen=True, defer_build=True, extra="forbid")

    id: str = Field(pattern=r"^F[0-9]+$")
    title: str = Field(min_length=1)
    dimension: Dimension
    kind: FindingKind


class CheckupFindings(FrozenModel):
    """The findings file of a checkup: its findings, each id once."""

    model_config = ConfigDict(frozen=True, defer_build=True, extra="forbid")

    findings: tuple[CheckupFinding, ...]

    @model_validator(mode="after")
    def _ids_once(self) -> CheckupFindings:
        ids = [finding.id for finding in self.findings]
        repeated = sorted({finding_id for finding_id in ids if ids.count(finding_id) > 1})
        if repeated:
            raise ValueError(f"the findings repeat the ids {', '.join(repeated)}")
        return self


class CheckupPickLine(FrozenModel):
    """One line of the log `checkup-picks`: a finding of the checkup issue, and whether the human picked it."""

    repo: str
    issue: int
    finding: str
    title: str
    dimension: Dimension
    kind: FindingKind
    picked: bool


def picks(number: int, findings_file: Path, picked: Sequence[str]) -> int:
    """Log each finding of `findings_file` with whether `picked` names it, then post the picks on the
    checkup issue `number`. Refuses a picked id that the file lacks, and an issue that is closed or is
    no checkup issue, before any write."""
    findings = _read_findings(findings_file).findings
    unknown = sorted(set(picked) - {finding.id for finding in findings})
    if unknown:
        raise YesMergeError(f"{findings_file} holds no finding {', '.join(unknown)}")
    repo, timeout = repository_and_timeout()
    issue = live_backlog_issue(repo, number, timeout)
    if issue.state != "open" or issue.title != CHECKUP_TITLE:
        raise YesMergeError(f"{repo}#{number} is no open issue titled {CHECKUP_TITLE!r}")
    now = datetime.now(UTC)
    for finding in findings:
        line = CheckupPickLine(
            repo=repo,
            issue=number,
            finding=finding.id,
            title=finding.title,
            dimension=finding.dimension,
            kind=finding.kind,
            picked=finding.id in picked,
        )
        append_log_line(CHECKUP_PICKS_LOG, now, "INFO", line)
    comment = _picks_comment([finding.id for finding in findings], picked)
    github.add_comment(repo, number, comment, timeout)
    print(f"posted on {repo}#{number}: {comment}")
    return 0


def _read_findings(findings_file: Path) -> CheckupFindings:
    """The findings file as `CheckupFindings`. Raises on a file that is missing, is no YAML or breaks the model."""
    try:
        return CheckupFindings.model_validate(yaml.safe_load(findings_file.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError) as error:
        raise YesMergeError(f"cannot read the findings file {findings_file}: {error}") from error
    except ValidationError as error:
        raise YesMergeError(f"the findings file {findings_file} is refused: {validation_problems(error)}") from error


def _picks_comment(ids: Sequence[str], picked: Sequence[str]) -> str:
    """The comment `The picks of the checkup: F2, F5. Not picked: F1, F3, F4.`, each list in the order
    of the findings file, and `none` for an empty list."""
    chosen = [finding_id for finding_id in ids if finding_id in picked]
    others = [finding_id for finding_id in ids if finding_id not in picked]
    return f"The picks of the checkup: {', '.join(chosen) or 'none'}. Not picked: {', '.join(others) or 'none'}."
