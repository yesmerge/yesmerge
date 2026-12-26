"""The row of `challenges`: one run of the direction check that answered. The row of
`failed_challenge_runs`: one run of the direction check that failed. A run of either table as the Usage
tab reads it. Also the names of the signals and
the answers a run may give, the ranked list that a judge gives as data, the shadow run's ranked
list and its row of `shadow_rankings`, the entry of the judge's list that the human chose, and a report that a judge read, as the table *Inventors* counts it. Last, one
run of the judge as the panel *Inventors* of the dashboard lists it."""

from typing import Literal

from pydantic import AwareDatetime, Field, Json, NonNegativeInt, PositiveInt

from yesmerge.models import FrozenModel
from yesmerge.models.usage import UsageByModel

#: The signals on one pull request: the six signals of the direction check, in order, then the
#: signal `protected-change`, a tier-auto markdown change to a protected path, then the signal
#: `contradiction`, a pull request of another session that makes the opposite choice on a decision.
PullRequestSignal = Literal[
    "escalation",
    "forecast",
    "failed-fixes",
    "second-review",
    "complexity",
    "review-fixes",
    "protected-change",
    "contradiction",
]
#: The signals on one file, in order.
FileSignal = Literal["sequence", "same-cause", "repeated-problems"]
#: The signal `issue-count`, which YesMerge removed on 2026-10-29. The rows of its earlier answers still carry its name.
RemovedSignal = Literal["issue-count"]
Signal = Literal[PullRequestSignal, FileSignal, RemovedSignal]
ChallengeKind = Literal["pr", "file", "inventor", "judge"]
#: The stored answer of a challenger. An inventor and a judge store none.
Answer = Literal["keep", "keep-fix", "keep-without-fix", "change-rewrite", "change"]
#: The "keep" answers, which the list of keeps holds.
KEEP_ANSWERS: frozenset[Answer] = frozenset({"keep", "keep-fix", "keep-without-fix"})
#: Where a challenger finds the main cause: of a "change" on one file, and of what a signal on a pull
#: request measured.
Cause = Literal["requirement", "design", "code"]
#: The character between the kind of an event key and its value, such as `finding:12`.
KEY_SEPARATOR = ":"
#: The key of the event of the signal `second-review` that a row names when it was stored before each
#: cycle of stage E had an event of its own, and the start of each later key, which `second_review_key`
#: builds. No event of a later cycle holds this key alone.
SECOND_REVIEW_KEY = f"round{KEY_SEPARATOR}2"


def second_review_key(round_1_head: str) -> str:
    """The key of the event of the signal `second-review` of the cycle whose round 1 ran at `round_1_head`."""
    return f"{SECOND_REVIEW_KEY}{KEY_SEPARATOR}{round_1_head}"


def finding_key(finding_id: int) -> str:
    """The key of the event of an escalated finding."""
    return f"finding{KEY_SEPARATOR}{finding_id}"


def checkpoint_key(checkpoint_id: int) -> str:
    """The key of the event that a checkpoint fired."""
    return f"checkpoint{KEY_SEPARATOR}{checkpoint_id}"


def protected_key(fingerprint: str) -> str:
    """The key of the event of a protected change, the fingerprint of the protected texts."""
    return f"protected{KEY_SEPARATOR}{fingerprint}"


class ChallengeSubject(FrozenModel):
    """What a run of the direction check works on: the kind of the run, the work item, the signal and
    the event key of a run of the kind `pr`, and the path and the direction issue of a run of another
    kind."""

    project_id: int
    kind: ChallengeKind
    work_item_id: int | None
    signal: Signal | None
    path: str | None
    issue: int | None
    #: The key of the event that a run of the kind `pr` answers, such as `finding:12`, and None at the
    #: signals `failed-fixes` and `contradiction` and for a run of another kind.
    event_key: str | None = None


class NewChallenge(ChallengeSubject):
    """A run that answered, to write. A row of the kind `pr` names its work item and the key of the
    event it answers. A row of another kind names its path and its direction issue."""

    model: str
    session_id: str | None
    answer: Answer | None
    cause: Cause | None
    outside_path: str | None
    report: str
    started_at: AwareDatetime
    ended_at: AwareDatetime
    #: The tokens of a run that the usage records of Claude Code do not cover, such as a Codex run,
    #: as `run_usage` of `yesmerge.cli.headless_runs` counts them. None for a Claude run.
    usage: UsageByModel | None = None


class NewFailedChallengeRun(ChallengeSubject):
    """A run of the direction check that failed, to write: its model, its session, why it failed, its
    tokens as `NewChallenge.usage` says, and its times."""

    model: str
    session_id: str | None
    failure: str
    usage: UsageByModel | None
    started_at: AwareDatetime
    ended_at: AwareDatetime


class FailedChallengeRun(NewFailedChallengeRun):
    """One stored failed run, with the time at which the store wrote it."""

    id: int
    recorded_at: AwareDatetime


class ChallengeRun(FrozenModel):
    """One run of the direction check, answered or failed, as the Usage tab reads it. `work_item_id`
    is the run's work item, or else the newest work item of the branch of its direction issue, or None
    without such an item. `failed` marks a row of `failed_challenge_runs`."""

    kind: ChallengeKind
    work_item_id: int | None
    model: str
    session_id: str | None
    usage: UsageByModel | None
    started_at: AwareDatetime
    ended_at: AwareDatetime
    failed: bool


class Challenge(NewChallenge):
    """One stored run, with the time at which the store wrote it, which can lie after `ended_at`."""

    id: int
    recorded_at: AwareDatetime

    def names_event(self, signal: Signal, key: str) -> bool:
        """Whether the row answers the event of the signal with the key."""
        return self.signal == signal and self.event_key == key


class ListedChallenge(Challenge):
    """A row of the list of keeps, with the number of its pull request for the kind `pr`."""

    pr_number: int | None


#: The kind of an entry of the judge's ranked list: `symptom` changes only what the issues of the
#: path name, and `cause` changes what caused the issues.
EntryKind = Literal["symptom", "cause"]


class EntryReport(FrozenModel):
    """A report that proposed an entry of the judge's list, by its letter, and the place that the
    report itself gave the entry in its own order, or None for a report that gives no order."""

    letter: str
    place: PositiveInt | None


class RankedEntry(FrozenModel):
    """One entry of the judge's ranked list: its rank, its title, its kind, whether the judge marked
    it "untested", and each report that proposed it."""

    rank: PositiveInt
    title: str = Field(min_length=1)
    kind: EntryKind
    untested: bool
    reports: list[EntryReport] = Field(min_length=1)


class ShadowEntry(FrozenModel):
    """One entry of the shadow run's ranked list: its rank, its title and its kind."""

    rank: PositiveInt
    title: str = Field(min_length=1)
    kind: EntryKind


class ShadowList(FrozenModel):
    """The data that end the shadow run's report: each entry of its ranked list."""

    entries: list[ShadowEntry] = Field(min_length=1)


class NewShadowRanking(FrozenModel):
    """A shadow run that answered, to write beside the judge's row `judge_id` of the same case: its
    model, its session, its whole report, the first entry of its ranked list, its tokens as
    `NewChallenge.usage` says, and its times."""

    judge_id: int
    model: str
    session_id: str | None
    report: str
    first_title: str = Field(min_length=1)
    first_kind: EntryKind
    usage: UsageByModel | None
    started_at: AwareDatetime
    ended_at: AwareDatetime


class ClaimCounts(FrozenModel):
    """The claims of one report, by its letter, that the judge marked confirmed, wrong and not
    checkable."""

    letter: str
    confirmed: NonNegativeInt
    wrong: NonNegativeInt
    not_checkable: NonNegativeInt


class RankedList(FrozenModel):
    """The data that ends the judge's report: each entry of its ranked list, and the counts of the
    claims of each report."""

    entries: list[RankedEntry] = Field(min_length=1)
    claims: list[ClaimCounts]


class JudgedReportFact(FrozenModel):
    """One report that a judge read, as the table *Inventors* of `yesmerge weekly-report numbers` counts it:
    the row of the report, the claims that the judge marked, and the report's entries and how many of
    them the judge marked "untested"."""

    report_id: int
    claims_confirmed: NonNegativeInt
    claims_wrong: NonNegativeInt
    claims_not_checkable: NonNegativeInt
    entries: NonNegativeInt
    untested_entries: NonNegativeInt
    #: Whether the human's choice of the judge's list is recorded.
    chosen: bool
    #: Whether the human's choice is recorded and the report gave its designs an order.
    ordered_chosen: bool
    #: Whether the report held the entry that the human chose.
    held_chosen: bool
    #: Whether the report put the entry that the human chose first.
    first_choice: bool
    #: Whether the report held the entry that the human chose, and no other report held it.
    alone_held: bool


#: The word of the option `--entry` that says the human chose no entry of the judge's list, such as
#: when the human chose a design of their own.
NO_ENTRY = "none"


class ChosenEntry(FrozenModel):
    """The entry of a judge's ranked list that the human chose, by its rank, or None when the human
    chose no entry."""

    rank: PositiveInt | None

    @property
    def words(self) -> str:
        """The chosen entry as the command prints it."""
        return "no entry" if self.rank is None else f"the entry of rank {self.rank}"


class RankedChoice(ChosenEntry):
    """One row of `ranked_choices`: the judge's row, the chosen entry, and the time of the record."""

    judge_id: int
    chosen_at: AwareDatetime


class JudgedRun(FrozenModel):
    """One run of the judge, as the panel *Inventors* of the Reviews tab lists it: its project, its path,
    its direction issue, None for a run with `--path`, and its end. Also whether the store holds its
    ranked list, the human's choice of the list, and the reports that held the chosen entry. A judge
    that ran before migration 0030 stored no list."""

    project_id: int
    path: str
    issue: int | None
    ended_at: AwareDatetime
    ranked: bool
    #: Whether the human's choice of the judge's list is recorded.
    chosen: bool
    #: The rank of the chosen entry, None for no entry or while no choice is recorded.
    rank: PositiveInt | None
    #: The title of the chosen entry, None as `rank` is None.
    title: str | None
    #: The rows of `challenges` of the reports that held the chosen entry, empty while no entry is chosen.
    holder_ids: Json[list[int]]
