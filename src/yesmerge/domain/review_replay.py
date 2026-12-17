"""The replay of round 1 on merged PRs, for a blind comparison of reviewers: the reviewers that a
replay names, the record of one replayed reviewer run, and the blind findings of one PR. A blind
finding carries an id that hides its reviewer, and the key of the PR maps each id back to the reviewer.
`yesmerge review replay` of `yesmerge.cli.review_replay` runs the replay."""

import random
from collections import Counter
from collections.abc import Sequence
from typing import Literal

from pydantic import AwareDatetime

from yesmerge.domain.review_launch import ReviewerFinding, without_identity
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.reviews import Vendor, vendor_of_model

#: The character that parts the model and the effort in a reviewer of `--reviewer`.
EFFORT_SEPARATOR = ":"
#: The word that stands for the CLI's default effort in the label of a reviewer without an effort.
DEFAULT_EFFORT_WORD = "default"
#: The start of the id of each blind finding, such as F01.
BLIND_ID_PREFIX = "F"
#: Where the head of a replayed run comes from: the head of the newest round 1 in `review_runs`, or the
#: PR's final head when the database holds no such round or the round's head is gone.
HeadSource = Literal["round 1", "final"]


class ReplayReviewer(FrozenModel):
    """One reviewer of a replay: `model` at `effort`, None for the CLI's default effort. `label` names
    the reviewer in the files of the replay, and tells apart two reviewers of the same model and effort."""

    vendor: Vendor
    model: str
    effort: str | None
    label: str


def replay_reviewers(specs: Sequence[str]) -> list[ReplayReviewer]:
    """The reviewers of `specs`, each `MODEL` or `MODEL:EFFORT`, in their order. The label of a reviewer
    is the model, the effort and the count of the same spec so far, such as `gpt-6.2-sol-high-2` for
    the second spec `gpt-6.2-sol:high`. The function refuses a model of no vendor."""
    seen: Counter[tuple[str, str]] = Counter()
    reviewers: list[ReplayReviewer] = []
    for spec in specs:
        model, _, effort = spec.partition(EFFORT_SEPARATOR)
        vendor = vendor_of_model(model)
        if vendor is None:
            raise YesMergeError(f"the reviewer {spec} names the model {model}, which is a model of no vendor")
        seen[model, effort] += 1
        label = f"{model}-{effort or DEFAULT_EFFORT_WORD}-{seen[model, effort]}"
        reviewers.append(ReplayReviewer(vendor=vendor, model=model, effort=effort or None, label=label))
    return reviewers


class ReplayedHead(FrozenModel):
    """The commits of one replayed PR: `head`, the commit under review, `base`, the commit that the
    reviewer's diff starts from, and where the head comes from."""

    pr: int
    head: str
    base: str
    head_source: HeadSource


class ReplayRun(FrozenModel):
    """One replayed reviewer run on one PR. `failure` says why the run gave no findings, such as an
    exit status other than 0, and is None for a run whose findings file the replay read."""

    reviewer: ReplayReviewer
    replayed: ReplayedHead
    started_at: AwareDatetime
    duration_s: float
    exit_status: int
    session_id: str | None
    failure: str | None
    findings: list[ReviewerFinding]


class BlindFinding(ReviewerFinding):
    """One finding of a replayed PR under an id that hides its reviewer."""

    id: str


class BlindFindings(FrozenModel):
    """The pooled findings of every reviewer that gave findings on one replayed PR, in an order that
    hides the reviewer. The file names no reviewer, so that a judge who reads it learns no reviewer."""

    replayed: ReplayedHead
    findings: list[BlindFinding]


class ReplayKey(FrozenModel):
    """The key of the blind findings of one PR: the label of the reviewer of each blind id, and the
    labels of the reviewers whose run failed and gave no findings."""

    reviewer_of_id: dict[str, str]
    failed_reviewers: list[str]


def blind_findings(replayed: ReplayedHead, runs: Sequence[ReplayRun]) -> tuple[BlindFindings, ReplayKey]:
    """The pooled findings of `runs` on the PR of `replayed`, and their key. The order is random,
    seeded by the PR and its head, so that a second pooling of the same runs gives each finding the
    same id. The ids run F01, F02 and so on in that order. A failed run holds no findings. Each body
    loses the provider identity at its start, which would name the vendor."""
    pooled = [(run.reviewer.label, finding) for run in runs for finding in run.findings]
    random.Random(f"{replayed.pr}:{replayed.head}").shuffle(pooled)
    findings: list[BlindFinding] = []
    reviewer_of_id: dict[str, str] = {}
    for index, (label, finding) in enumerate(pooled, start=1):
        blind_id = f"{BLIND_ID_PREFIX}{index:02d}"
        fields = finding.model_dump() | {"id": blind_id, "body": without_identity(finding.body)}
        findings.append(BlindFinding.model_validate(fields))
        reviewer_of_id[blind_id] = label
    failed = [run.reviewer.label for run in runs if run.failure is not None]
    blind = BlindFindings(replayed=replayed, findings=findings)
    return blind, ReplayKey(reviewer_of_id=reviewer_of_id, failed_reviewers=failed)
