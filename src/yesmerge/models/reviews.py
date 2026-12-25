"""The rows of `review_runs` and `review_findings`: one review, and each finding of it. Also the
JSON that `yesmerge review record` takes."""

import re
from typing import Literal

from pydantic import AwareDatetime, ConfigDict, Field, field_validator, model_validator

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.usage import UsageByModel

Vendor = Literal["codex", "claude", "gemini"]
#: The part of the change that a run reviewed. `review_runs` checks neither the vendor nor the scope,
#: so a wider type needs no migration of that table.
ReviewScope = Literal["all"]
RunRole = Literal["scheduled", "substitute", "reuse"]
#: The end of a review run. `skipped` marks a round-1 run that the round's launch left out, as
#: `yesmerge.domain.round1_pace` says, so that no report counts it as a run without findings.
RunStatus = Literal["ok", "quota", "auth", "timeout", "error", "skipped"]
Independence = Literal["clean", "contaminated", "unknown"]
Artifact = Literal["code", "spec", "plan"]
#: The tag that a reviewer gives a finding.
Tag = Literal["must-fix", "nit"]
Severity = Literal[Tag, "untagged"]
GateFailed = Literal["none", "1", "2", "3"]
FixDisposition = Literal["none", "as-proposed", "adapted", "replaced", "escalated"]
#: A smell of a complicated change that a finding shows, a row of *The smell of a complicated change* of
#: the `independent-review` skill.
Smell = Literal["breadth", "concentration", "repeat"]
#: Why the implementer escalated a finding: the fix changes the tier, `yesmerge complexity fix` printed
#: `escalate the finding`, or the finding's Fix names the requirement or the design.
EscalationReason = Literal["tier", "measure", "cause"]

#: The role of a run of the reuse reviewer, the third run of round 1 beside the two reviewer runs.
REUSE_ROLE: RunRole = "reuse"
#: The start of each vendor's model ids. A Codex id such as `gpt-5.6-sol` does not name its vendor.
_MODEL_PREFIXES: dict[str, Vendor] = {"claude": "claude", "gpt-": "codex", "gemini-": "gemini"}
#: A finding that scored this or more counts as serious in the history.
SERIOUS_SCORE = 7
#: The lowest score of a finding.
MIN_SCORE = 1
#: The highest score of a finding.
MAX_SCORE = 10
#: The words in place of the reason of a skipped run that holds none.
SKIP_REASON_NOT_RECORDED = "reason not recorded"
#: The length of a full commit id.
FULL_SHA_LENGTH = 40
_DEDUP_KEY = re.compile(r"(?P<pr>\d+)-(?P<artifact>[a-z]+)-\d+")


class ReviewRunFacts(FrozenModel):
    """What the store and the recorded JSON both say of one review run. `effort` is None for the CLI's
    default effort and for a run recorded before YesMerge stored the effort. `page` marks a stored run
    of the removed page review, and false marks a run of stage E, so that the reads of stage E leave
    out the stored page-review runs. `scope` names the part of the change that the run reviewed, and
    `all` names the whole change. `skip_reason` says why round 1 skipped a run with the status
    `skipped`, and is None for every other run and for a skipped run recorded before migration
    `0039`."""

    head_sha: str
    review_number: int = Field(ge=1)
    vendor: Vendor
    scope: ReviewScope = "all"
    model: str
    effort: str | None = None
    implementer_model: str
    role: RunRole
    status: RunStatus
    independence: Independence
    independence_note: str | None
    started_at: AwareDatetime
    duration_s: float | None = Field(ge=0)
    page: bool = False
    skip_reason: str | None = None


class NewReviewRun(ReviewRunFacts):
    """A review run to write, with the work item it reviewed. `usage` holds the tokens of a Codex or
    Gemini run, as `yesmerge review record` reads them from the run's session. It is None for a Claude
    run, whose session the usage records cover, for a run whose session YesMerge could not read, and
    for a run that a version before migration `0035` recorded."""

    work_item_id: int
    recorded_at: AwareDatetime
    reviewer_session_id: str | None
    usage: UsageByModel | None = None


class ReviewRun(NewReviewRun):
    """One review by one reviewer of one work item at one head."""

    id: int


class NewReviewFinding(FrozenModel):
    """A finding to write, without its run. `path` and `line` name the file and the line of the
    finding, and `principle` names the Principle that the reviewer wrote. Each of the three is None
    when the reviewer named none, and for a finding recorded before YesMerge stored them. `smells` is
    empty, and `same_defect_as` and `escalation_reason` are None, when the triage named none, and for a
    finding recorded before migration `0047`. `same_defect_as` holds the dedup key of the first finding of the
    finding's defect."""

    artifact: Artifact
    dedup_key: str
    comment_url: str | None
    path: str | None = None
    line: int | None = Field(default=None, ge=1)
    principle: str | None = None
    severity_claimed: Severity
    gate_failed: GateFailed
    score: int = Field(ge=MIN_SCORE, le=MAX_SCORE)
    fix_disposition: FixDisposition
    note: str | None
    smells: list[Smell] = []
    same_defect_as: str | None = None
    escalation_reason: EscalationReason | None = None


class ReviewFinding(NewReviewFinding):
    """One finding of one review run, and its triage."""

    id: int
    run_id: int


class FindingPlace(FrozenModel):
    """The file and the line of a stored finding, read from its comment. `line` is None for a comment
    on a whole file."""

    finding_id: int
    path: str
    line: int | None = Field(ge=1)


class RecordedRun(ReviewRunFacts):
    """The run of the JSON that `yesmerge review record` takes. A key the JSON does not define is
    refused, so a misspelt optional key fails instead of losing its value. A new run is a run of
    stage E, so `page` takes only false."""

    model_config = ConfigDict(extra="forbid")

    pr: int = Field(ge=1)
    head_sha: str = Field(min_length=FULL_SHA_LENGTH, max_length=FULL_SHA_LENGTH)
    started_at: AwareDatetime = Field(validation_alias="review_started_at")
    role: RunRole = "scheduled"
    independence_note: str | None = None
    duration_s: float | None = Field(default=None, ge=0)
    reviewer_session_id: str | None

    @field_validator("page")
    @classmethod
    def _is_a_run_of_stage_e(cls, page: bool) -> bool:
        if page:
            raise ValueError("the page review is removed, so a new run takes page false")
        return page


class RecordedFinding(NewReviewFinding):
    """A finding of the JSON that `yesmerge review record` takes. Each carries the URL of its
    comment, which the next round's transcript reads. A finding that passed every gate says what
    became of its fix, and a finding that failed a gate says `none`."""

    model_config = ConfigDict(extra="forbid")

    note: str | None = None

    @model_validator(mode="after")
    def _disposition_matches_the_gate(self) -> RecordedFinding:
        if not self.comment_url:
            raise ValueError(f"{self.dedup_key}: carries no comment_url, which the next round's transcript reads")
        if (self.gate_failed == "none") == (self.fix_disposition == "none"):
            raise ValueError(
                f"{self.dedup_key}: gate_failed {self.gate_failed} with fix_disposition {self.fix_disposition}; a "
                "finding that passed every gate needs a disposition other than none, and a failed gate needs none"
            )
        return self

    @model_validator(mode="after")
    def _triage_fields_fit_the_disposition(self) -> RecordedFinding:
        if (self.fix_disposition == "escalated") != (self.escalation_reason is not None):
            raise ValueError(
                f"{self.dedup_key}: fix_disposition {self.fix_disposition} with escalation_reason "
                f"{self.escalation_reason}; an escalated finding needs an escalation_reason, and only it takes one"
            )
        if self.smells and self.gate_failed != "none":
            raise ValueError(f"{self.dedup_key}: smells {self.smells} on a finding that failed gate {self.gate_failed}")
        if len(set(self.smells)) != len(self.smells):
            raise ValueError(f"{self.dedup_key}: smells {self.smells} names a smell twice")
        if "repeat" in self.smells and self.score < SERIOUS_SCORE:
            raise ValueError(
                f"{self.dedup_key}: smell repeat needs a score of {SERIOUS_SCORE} or more, not {self.score}"
            )
        if self.same_defect_as == self.dedup_key:
            raise ValueError(f"{self.dedup_key}: same_defect_as names the finding's own dedup_key")
        return self


class ReviewRecord(FrozenModel):
    """The JSON of one review run and its findings. A run that failed carries no findings. Each
    dedup key reads `<pr>-<artifact>-<nn>`, with the run's PR and the finding's artifact. Two findings
    of the run never share a dedup key. The unique constraint of `review_findings` on the run and the
    key refuses such a write."""

    model_config = ConfigDict(extra="forbid")

    run: RecordedRun
    findings: list[RecordedFinding] = []

    @model_validator(mode="after")
    def _findings_fit_the_run(self) -> ReviewRecord:
        if self.run.status != "ok" and self.findings:
            raise ValueError(f"a run with status {self.run.status} carries no findings")
        first_of_key: dict[str, RecordedFinding] = {}
        for finding in self.findings:
            match = _DEDUP_KEY.fullmatch(finding.dedup_key)
            if match is None or (int(match["pr"]), match["artifact"]) != (self.run.pr, finding.artifact):
                raise ValueError(f"dedup_key {finding.dedup_key} must read {self.run.pr}-{finding.artifact}-<nn>")
            if finding.same_defect_as is not None and not _is_a_key_of_the_pr(finding.same_defect_as, self.run.pr):
                raise ValueError(
                    f"same_defect_as {finding.same_defect_as} of {finding.dedup_key} must read {self.run.pr}-<artifact>-<nn>"
                )
            first = first_of_key.setdefault(finding.dedup_key, finding)
            if first is not finding:
                raise ValueError(
                    f"dedup_key {finding.dedup_key} names two findings of the run, {first.comment_url} and "
                    f"{finding.comment_url}; give each finding of one run its own dedup_key, and share a key only "
                    "between findings of two runs"
                )
        return self


class TriagedRun(FrozenModel):
    """The run of the triage file that `yesmerge review record --launch` takes: the fields that
    the reviewer run's launch file does not hold. A key of the launch file, such as `model` or `role`, is
    refused, so the record takes each value of the launch from the launch file alone. `status` replaces
    the status of the launch file, as `yesmerge review record` allows, and is None when the launch file's
    status stands. The triage file
    names `independence` only as `contaminated`, and the record sets `clean` or `unknown` otherwise from
    the launch files of the round."""

    model_config = ConfigDict(extra="forbid")

    pr: int = Field(ge=1)
    review_number: int = Field(ge=1)
    implementer_model: str
    status: RunStatus | None = None
    independence: Literal["contaminated"] | None = None
    independence_note: str | None = None


class TriagedFinding(RecordedFinding):
    """A finding of the triage file of `yesmerge review record --launch`. `severity_claimed` reads
    `untagged` when the triage file names no tag, and the record writes over it the reviewer's tag of
    the posted comment."""

    severity_claimed: Severity = "untagged"


class TriageRecord(FrozenModel):
    """The triage file of `yesmerge review record --launch`: the run's triage fields and its
    findings."""

    model_config = ConfigDict(extra="forbid")

    run: TriagedRun
    findings: list[TriagedFinding] = []


class StoredReviewRun(FrozenModel):
    """The stored run of a record, and whether the record wrote a new triage of a stored run."""

    run: ReviewRun
    retriaged: bool


class ReviewRunRecordedError(YesMergeError):
    """A second record of one review run, the same work item, vendor, scope, head, review number and
    role, that the store cannot take as a new triage of the run's findings, for the reason `why`."""

    def __init__(self, stored: ReviewRun, why: str) -> None:
        self.stored = stored
        super().__init__(
            f"review run {stored.id} already records the {stored.role} {stored.vendor} review {stored.review_number} "
            f"of {stored.head_sha}, and {why}; a second record of a run changes only the triage fields of its findings"
        )


class ReviewStatus(FrozenModel):
    """Whether a run that finished and was not contaminated reviewed a head, and the head of each
    vendor's newest run that finished."""

    clean_review: bool
    newest_heads: dict[Vendor, str]


class PriorRound(FrozenModel):
    """The runs whose findings a later round's reviewer continues: one vendor's runs of stage E of one
    review number in one role."""

    vendor: Vendor
    review_number: int = Field(ge=1)
    role: RunRole


class ReviewSummary(FrozenModel):
    """What the history shows of a work item's reviews: the review numbers that a run finished, the
    findings, and the accepted findings that scored `SERIOUS_SCORE` or more."""

    rounds: int
    findings: int
    serious: int


def _is_a_key_of_the_pr(key: str, pr: int) -> bool:
    """Whether `key` reads `<pr>-<artifact>-<nn>` with the number `pr`."""
    match = _DEDUP_KEY.fullmatch(key)
    return match is not None and int(match["pr"]) == pr


def run_end_words(run: ReviewRunFacts) -> str:
    """The words of the run's end that the dashboard shows: its status, and for a run that round 1
    skipped, also why, or `SKIP_REASON_NOT_RECORDED` for a run recorded before migration `0039`."""
    if run.status != "skipped":
        return run.status
    return f"skipped: {run.skip_reason or SKIP_REASON_NOT_RECORDED}"


def vendor_of_model(model: str) -> Vendor | None:
    """The vendor of a model id, or None for a model of neither vendor."""
    return next((vendor for prefix, vendor in _MODEL_PREFIXES.items() if model.startswith(prefix)), None)
