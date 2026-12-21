"""The row of `deliveries`: one delivery, from its start to its close. Also what the opening of a
delivery and the writes of a delivery take, the refusals they raise, and what the
authorisation of a production migration apply reads."""

from enum import IntEnum, StrEnum

from pydantic import AwareDatetime, model_validator

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.checkout import CheckoutState
from yesmerge.models.escapes import EscapeLine
from yesmerge.models.gate import CheckOutcome
from yesmerge.models.work import Closing, Outcome

#: The variable in which `yesmerge deliver` gives the deploy and verify commands the merge commit.
MERGE_SHA_VARIABLE = "YESMERGE_MERGE_SHA"
#: The variable in which `yesmerge deliver` gives the verify command the merge commit's first parent.
PREVIOUS_SHA_VARIABLE = "YESMERGE_PREVIOUS_SHA"
#: The variable in which `yesmerge deliver` gives the verify command the start of the deploy.
DEPLOYED_AT_VARIABLE = "YESMERGE_DEPLOYED_AT"


class DeliveryStep(IntEnum):
    """How far a delivery got. Each step is written after its command passed."""

    PREPARED = 0
    MERGED = 1
    DEPLOYED = 2
    MIGRATED = 3
    #: The probes passed, or the project names no verify command. A red verification leaves the row at `MIGRATED`.
    VERIFIED = 4


class Probe(FrozenModel):
    name: str
    passed: bool
    detail: str


class Verification(FrozenModel):
    """The probes' result. `measured_at` is None on a verification copied from the old tooling's
    records, which kept no time of the measurement."""

    measured_at: AwareDatetime | None
    probes: tuple[Probe, ...]

    @property
    def passed(self) -> bool:
        """At least one probe ran, and every probe passed."""
        return bool(self.probes) and all(probe.passed for probe in self.probes)


class Owner(FrozenModel):
    """The process that runs a delivery. Its start time tells it apart from a later process that
    reuses its pid."""

    pid: int
    started_at: AwareDatetime


class NewDelivery(FrozenModel):
    """A delivery without its id and its owner."""

    work_item_id: int
    evaluated_head: str
    stage: DeliveryStep
    merge_sha: str | None
    merged_at: AwareDatetime | None
    #: The start of the first run of the deploy step. A resume keeps it.
    deployed_at: AwareDatetime | None
    verification: Verification | None
    note: str | None
    closed_at: AwareDatetime | None
    #: The migration files of the evaluated head, written once before the merge. None only on a row
    #: that the import copied from the old ledger.
    migration_files: tuple[str, ...] | None


class Delivery(NewDelivery):
    """One delivery of one work item. `stage` holds the delivery's step, which counts up and never down."""

    id: int
    owner_pid: int | None
    owner_started_at: AwareDatetime | None


class DeliveryFacts(Delivery):
    """A delivery with the facts of its work item that a reader of the deliveries needs."""

    pr_number: int
    branch: str
    #: The work item's outcome, once it closed.
    outcome: Outcome | None


class StepWrite(FrozenModel):
    """A step a delivery reached, with what its command gave: the merge commit, the merge time and the
    escape line of a repair PR at step 1, and the verification from step 3 on."""

    stage: DeliveryStep
    merge_sha: str | None = None
    merged_at: AwareDatetime | None = None
    escape: EscapeLine | None = None
    verification: Verification | None = None

    @model_validator(mode="after")
    def _carries_what_its_step_means(self) -> StepWrite:
        if self.stage == DeliveryStep.MERGED and (self.merge_sha is None or self.merged_at is None):
            raise ValueError("step 1 carries the merge commit and the merge time")
        if self.stage != DeliveryStep.MERGED and self.escape is not None:
            raise ValueError("only step 1 carries an escape line")
        if self.stage == DeliveryStep.VERIFIED and self.verification is not None and not self.verification.passed:
            raise ValueError("a red verification leaves the delivery at step 3")
        return self


class DeliveryClosing(FrozenModel):
    """What closes an open delivery: the observation, or the reason of a resolve or a refusal, and the
    close of its work item in the same transaction, when the close ends the work."""

    note: str
    at: AwareDatetime
    work_item: Closing | None = None


class JudgedDelivery(FrozenModel):
    """An open row as the opening of a delivery judged it outside any transaction: whether its
    owner lives, and, for a step-0 row whose owner is gone, whether its PR merged at the row's head."""

    row: DeliveryFacts
    owner_alive: bool
    merged_at_head: bool


class OpeningPlan(FrozenModel):
    """What the opening of a delivery writes after its judgement: the step-0 rows it closes with
    `close_note`, and the PR's own row it resumes, or None for a new row. `judged` holds the open
    rows as the judgement read them."""

    judged: tuple[DeliveryFacts, ...]
    closes: tuple[DeliveryFacts, ...]
    close_note: str
    resume: DeliveryFacts | None


class DeliveryRequest(FrozenModel):
    """The delivery a process asks to open or resume: the project and the work item, the PR's head
    read live, the process, and the time."""

    project_id: int
    work_item_id: int
    evaluated_head: str
    owner: Owner
    at: AwareDatetime


class MigrationApplyFacts(FrozenModel):
    """What the authorisation of a production migration apply reads: the delivery that carries the
    migrations and its PR, the outcome of the gate's check `approval` on the PR, and the primary
    checkout."""

    delivery: Delivery
    pr: int
    approval: CheckOutcome
    default_branch: str
    checkout: CheckoutState
    now: AwareDatetime


def ways_out(pr: int) -> str:
    """The two ways to end the block of the delivery of PR `pr`."""
    return f'finish it with `yesmerge deliver {pr}`, or resolve it with `yesmerge resolve {pr} --reason "<why>"`'


def blocking_text(row: DeliveryFacts) -> str:
    """The sentence that names the delivery `row` that blocks the next merge, and the ways out."""
    return f"the delivery of #{row.pr_number} blocks at step {int(row.stage)}; {ways_out(row.pr_number)}"


class OpeningRefusal(StrEnum):
    """Why an open row of the project refuses the opening of a delivery."""

    OWNER_LIVES = "the delivery of #{pr} runs in process {pid}, started {started}"
    BLOCKS = "{blocking}"
    MERGED_UNFINISHED = "#{pr} merged at the head of a delivery whose owner is gone; `yesmerge deliver {pr}` resumes it"


class OpeningRefusedError(YesMergeError):
    """The opening of a delivery refused, because of the open row `row`."""

    def __init__(self, row: DeliveryFacts, refusal: OpeningRefusal) -> None:
        started = None if row.owner_started_at is None else row.owner_started_at.astimezone().isoformat()
        super().__init__(
            refusal.format(pr=row.pr_number, pid=row.owner_pid, started=started, blocking=blocking_text(row))
        )
        self.row = row
        self.refusal = refusal


class OpenDeliveriesChangedError(YesMergeError):
    """An open delivery of the project appeared or changed between the judgement and the opening."""

    def __init__(self) -> None:
        super().__init__("the open deliveries of the project changed since this command judged them; run it again")


class DeliveryChangedError(YesMergeError):
    """A delivery closed, moved on or took another owner between the command's read and its write."""

    def __init__(self, delivery: Delivery) -> None:
        super().__init__(f"delivery {delivery.id} changed since this command read it; run the command again")
