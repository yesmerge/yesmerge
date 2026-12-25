"""The rules of the direction check: the events of each signal, the reader of the answer lines that
end a challenger's report, the sentence of a report that the list of keeps shows, the signals on a
file, and the pause of the backlog issues that name the file of an open direction issue."""

import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import takewhile
from pathlib import Path
from typing import Literal, get_args

from yesmerge.domain.backlog import numbers_text, parse_body, where_paths
from yesmerge.domain.complexity import (
    WARNING_MARK,
    Ladder,
    built_code_lines_of,
    forecast_note,
    overruns_forecast,
    review_fix_alarm,
)
from yesmerge.domain.human_list import built_in_item
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.challenges import (
    KEEP_ANSWERS,
    Answer,
    Cause,
    Challenge,
    FileSignal,
    PullRequestSignal,
    Signal,
    checkpoint_key,
    finding_key,
    protected_key,
    second_review_key,
)
from yesmerge.models.complexity import AlarmNumbers
from yesmerge.models.github import IssueSummary, ListedIssue
from yesmerge.models.reviews import MAX_SCORE, REUSE_ROLE, SERIOUS_SCORE, ReviewFinding, ReviewRun
from yesmerge.models.tier_changes import ChallengeDemotionTrigger, Tier
from yesmerge.names import TOOL_NAME

_PULL_REQUEST_SIGNALS: dict[Signal, PullRequestSignal] = {signal: signal for signal in get_args(PullRequestSignal)}
#: The trigger with which `yesmerge challenge pr` moves a tier-auto pull request to the human.
TRIGGER_OF_SIGNAL: dict[PullRequestSignal, ChallengeDemotionTrigger] = {
    "escalation": "escalation",
    "forecast": "forecast-overrun",
    "failed-fixes": "failed-fixes",
    "second-review": "challenge",
    "complexity": "challenge",
    "review-fixes": "challenge",
    "protected-change": "challenge",
    "contradiction": "challenge",
}
#: The signal of a tier-auto markdown change to a protected path.
PROTECTED_CHANGE: PullRequestSignal = "protected-change"
#: The signal of a pull request of another session that makes the opposite choice on a decision of
#: the pull request, which the agent finds by itself.
CONTRADICTION: PullRequestSignal = "contradiction"
#: The signals without an event, at which the implementer names in `--reason` what the event line
#: names at every other signal.
SIGNALS_WITHOUT_EVENT: frozenset[PullRequestSignal] = frozenset({"failed-fixes", CONTRADICTION})
#: The review round whose findings the signal `second-review` reads, and the round whose fixes they land on.
SECOND_ROUND, FIRST_ROUND = 2, 1
#: The `feature` checkpoint from which the signal `complexity` measures, the one after the simplification pass of stage C.
COMPLEXITY_FEATURE_CHECKPOINT = 2
#: The end of the label of the checkpoint after the simplification pass of stage E.
SIMPLIFIED_SUFFIX = "-simplified"
#: The answer "keep, leave the fix out" on a finding that scores this or more reaches the human.
HUMAN_SCORE = 9
#: The answers after which the pull request waits for the human.
HUMAN_ANSWERS: frozenset[Answer] = frozenset({"change"})
#: The text of an `OUTSIDE:` line that names no path.
NO_PATH = "none"
#: The text of an `ITEM:` line that names no item.
NO_ITEM = "none"
#: The item of the tier-human list, the process documents, that an `ITEM:` line names when the
#: `not small` of the small-change check rests on a change of any size that alters when an agent asks
#: the human, what the human approves or which commands the guard lets an agent run. Each `not small`
#: demotes the pull request on this item.
ANY_SIZE_ITEM = built_in_item("process_documents").number
#: The folder of the installed standards and skills, as a cause may name it.
_INSTALLED_FOLDER_TEXT = f"~/.local/share/{TOOL_NAME}/"
#: The folder of the checkout that holds the sources of the installed standards.
_STANDARDS_SOURCE_FOLDER = "src/yesmerge/standards"
#: The folder of the checkout that holds the installed folders of `_INSTALLED_SUBFOLDERS` and `_INSTALLED_HOOK`.
#: The package holds both as links into this folder.
_PACKAGE_SOURCE_FOLDER = "plugin"
#: The folders below the installed folder that `yesmerge standards install` copies whole from the package.
_INSTALLED_SUBFOLDERS = frozenset({"skills"})
#: The one file of the package's `hooks` folder that `yesmerge standards install` copies.
_INSTALLED_HOOK = "hooks/message_display_hook.sh"

#: Each answer as the `ANSWER:` line spells it.
ANSWER_OF_TEXT: dict[str, Answer] = {
    "keep": "keep",
    "keep, apply the fix": "keep-fix",
    "keep, leave the fix out": "keep-without-fix",
    "change, rewrite": "change-rewrite",
    "change": "change",
}
_TEXT_OF_ANSWER: dict[Answer, str] = {answer: text for text, answer in ANSWER_OF_TEXT.items()}
#: The name of the agent run at the signal `PROTECTED_CHANGE`, after the term "small change" of the
#: cycle standard, and the name of the run at every other signal.
SMALL_CHANGE_CHECK, CHALLENGER = "the small-change check", "the challenger"
#: Each answer of the signals with answer words of their own as the `ANSWER:` line spells it, with the
#: stored answer. The record keeps an existing answer, so that no migration renames the stored answers.
#: `SMALL_CHANGE_CHECK` answers `small` or `not small`. At `CONTRADICTION`, `keep` lets the pull request
#: go on with its own choice, `change-rewrite` changes the pull request to the other choice and lets it
#: go on, and `change` stops the pull request for the human.
_ANSWER_OF_OWN_TEXT: dict[Signal, dict[str, Answer]] = {
    PROTECTED_CHANGE: {"small": "keep", "not small": "change"},
    CONTRADICTION: {"keep this choice": "keep", "take the other choice": "change-rewrite", "ask the human": "change"},
}
_OWN_TEXT_OF_ANSWER: dict[Signal, dict[Answer, str]] = {
    signal: {answer: text for text, answer in texts.items()} for signal, texts in _ANSWER_OF_OWN_TEXT.items()
}
_KEEP_OR_CHANGE: frozenset[Answer] = frozenset({"keep", "change"})
#: The answers that fit a signal. Every signal that this table and `_ANSWER_OF_OWN_TEXT` leave out
#: takes `_KEEP_OR_CHANGE`. At `failed-fixes` the answer is advice, and the command stores `change`.
_ANSWERS_OF_SIGNAL: dict[Signal, frozenset[Answer]] = {
    "escalation": frozenset({"keep-fix", "keep-without-fix", "change"}),
    "second-review": frozenset({"keep", "change-rewrite", "change"}),
}
#: The answers with which a tier-auto pull request merges past an event of the signal.
#: The signals of `SIGNALS_WITHOUT_EVENT` have none, since they have no event.
MERGING_ANSWERS: dict[PullRequestSignal, frozenset[Answer]] = {
    "escalation": frozenset({"keep-fix", "keep-without-fix"}),
    "forecast": frozenset({"keep"}),
    "second-review": frozenset({"keep", "change-rewrite"}),
    "complexity": frozenset({"keep"}),
    "review-fixes": frozenset({"keep"}),
    "protected-change": frozenset({"keep"}),
}
#: The signals of the gate's check `direction`. The check `escalations_answered` reads the signal
#: `escalation`, and the check `protected_paths` reads the signal `protected-change`.
DIRECTION_CHECK_SIGNALS: tuple[PullRequestSignal, ...] = tuple(
    signal for signal in MERGING_ANSWERS if signal not in {"escalation", PROTECTED_CHANGE}
)
_ANSWER_LINE = re.compile(r"^(?P<key>ANSWER|OUTSIDE|ITEM|CAUSE|ISSUE #\d+):[ \t]*(?P<value>.*?)[ \t]*$")
_ANSWER_KEYS = ("ANSWER", "OUTSIDE", "CAUSE")
#: The prompt `challenger/protected_change.md` asks for no `OUTSIDE:` line.
_PROTECTED_CHANGE_KEYS = ("ANSWER", "ITEM")
_FILE_ANSWER_KEYS = ("ANSWER", "CAUSE")
#: The label of a direction issue, which asks a worker to check one file.
DIRECTION_LABEL = "direction"
#: The folders of the dated documents, such as a design spec, which the signal `same-cause` leaves out.
#: Such a document records one task, so an answer that names it as the cause points to that task.
DATED_DOCUMENT_FOLDERS = ("docs/history/", "docs/plans/", "docs/specs/")
#: What the challenger of one file says of a waiting issue.
Fate = Literal["go", "wait", "close"]
_FATE_OF_TEXT: dict[str, Fate] = {fate: fate for fate in get_args(Fate)}
#: The fate of every waiting issue on a "keep" of the challenger of a file.
_KEEP_FATE: Fate = "go"
#: Each cause as the `CAUSE:` line spells it. A "keep" names no cause.
_CAUSE_OF_TEXT: dict[str, Cause | None] = {cause: cause for cause in get_args(Cause)} | {NO_PATH: None}
_HUNK = re.compile(r"^@@ -(?P<old_start>\d+)(?:,(?P<old>\d+))? \+(?P<start>\d+)(?:,(?P<new>\d+))? @@")
#: The heading of the verdict of a challenger's report, as a Markdown heading, with or without a step number,
#: such as `## Verdict` of the prompt `challenger/pull_request.md`, or `## 8. Verdict` of the prompt `challenger/file.md`.
_VERDICT_HEADING = re.compile(r"^#+\s*(?:\d+\.\s*)?Verdict\b", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s")


class ReportRefusedError(YesMergeError):
    """A report whose answer lines are missing, or whose answer does not fit the signal."""


#: Why a run of the challenger exited with an error: Cloudflare blocked its request, the login of
#: Claude Code expired or its token was revoked, YesMerge killed the run at a limit, or another
#: error, such as a refused connection.
ExitCause = Literal["blocked", "login", "killed", "error"]
#: The text by which the Claude CLI names a request that Cloudflare blocked.
CLOUDFLARE_BLOCK = "Attention Required! | Cloudflare"
#: The text by which the output of a Claude run names the cause `blocked` or `login`. The texts come
#: from the transcripts of runs that Cloudflare blocked, of the expired login of 2026-11-01 and of
#: runs whose tokens were revoked. The cause `killed` comes from the report of the run, and
#: no text names it.
_EXIT_CAUSE_TEXTS: tuple[tuple[str, ExitCause], ...] = (
    (CLOUDFLARE_BLOCK, "blocked"),
    ("OAuth session expired", "login"),
    ("OAuth access token is invalid", "login"),
)
#: The command with which the human renews the login of the headless runs.
LOGIN_COMMAND = "claude setup-token"
#: What `yesmerge challenge pr` prints of each cause, for the decision brief.
EXIT_CAUSE_WORDS: dict[ExitCause, str] = {
    "blocked": (
        "Cloudflare blocked the request of the run, and in the past such a block also blocked each later run "
        "of the PR, so the command started no further run"
    ),
    "login": f"the login of Claude Code expired or its token was revoked, so the command started no further run; the human runs `{LOGIN_COMMAND}`",
    "killed": "yesmerge killed the run at its time limit or at its first-output limit, so the command started no further run",
    "error": "each run exited with an error, such as a refused connection",
}


def exit_cause(printed: str) -> ExitCause:
    """The cause of a run that exited with an error, by the text that the run printed."""
    for text, cause in _EXIT_CAUSE_TEXTS:
        if text in printed:
            return cause
    return "error"


class ReportAnswer(FrozenModel):
    """What the answer lines of a challenger's report say."""

    answer: Answer
    #: The one file of the cause outside the pull request, or None.
    outside_path: str | None
    #: Where the main cause of what the signal measured lies, or None when a "keep" names no cause
    #: and at the signal `protected-change`.
    cause: Cause | None = None
    #: The number of the item of the tier-human list on which a `change` at the signal
    #: `protected-change` rests, or None.
    list_item: int | None = None


class SignalEvent(FrozenModel):
    """One firing of a signal on a pull request, with the line that states its counts. The event is
    a finding at the signal `escalation`, a checkpoint at the signals `forecast`, `complexity` and
    `review-fixes`, round 2 at the signal `second-review`, and the pull request at the signal
    `protected-change`. Only the signal `escalation` carries a score."""

    signal: PullRequestSignal
    finding_id: int | None
    checkpoint_id: int | None
    score: int | None
    line: str
    #: The one name of the event, which its answer stores: `finding:<id>`, `checkpoint:<id>`,
    #: `protected:<fingerprint>` or `round:2:<round-1 head>`.
    key: str


class ProtectedMeasure(FrozenModel):
    """The gate's measure of a PR's markdown changes to protected paths that a small change may
    cover: its line, and the fingerprint of the texts it measured."""

    line: str
    fingerprint: str


class FindingPlace(FrozenModel):
    """A finding, the head its run reviewed, and the file and the line its comment names. A comment
    on the conversation names no file, and a comment on a whole file names no line."""

    finding: ReviewFinding
    head_sha: str
    path: str | None
    line: int | None


def escalation_events(findings: Sequence[ReviewFinding]) -> list[SignalEvent]:
    """The events of the signal `escalation`: each defect of the work item that the implementer recorded as
    escalated, oldest first. The escalated findings of one defect make one event. A finding names its defect by
    the root that `defect_roots` gives its `dedup_key`."""
    roots = defect_roots((finding.dedup_key, finding.same_defect_as) for finding in findings if finding.same_defect_as)
    defects: dict[str, list[ReviewFinding]] = {}
    for finding in findings:
        if finding.fix_disposition == "escalated":
            defects.setdefault(roots.get(finding.dedup_key, finding.dedup_key), []).append(finding)
    return [_escalation_event(defect) for defect in defects.values()]


def defect_roots(links: Iterable[tuple[str, str]]) -> dict[str, str]:
    """The root of each dedup key of `links`: the smallest key of the defect that holds it. A link joins a key and the
    `same_defect_as` that a finding gave it. The links join keys whatever their direction, so two runs that order the
    findings of one defect differently, or give one key two `same_defect_as`, still make one defect."""
    parent: dict[str, str] = {}

    def root(key: str) -> str:
        while parent.get(key, key) != key:
            key = parent[key]
        return key

    for key, first in links:
        low, high = sorted((root(key), root(first)))
        if low != high:
            parent[high] = low
    return {key: root(key) for key in [*parent, *parent.values()]}


def _escalation_event(defect: Sequence[ReviewFinding]) -> SignalEvent:
    """The event of the escalated findings of one defect, named by the oldest of them that scores `HUMAN_SCORE` or
    more, or else by the oldest of them. A later finding that reaches `HUMAN_SCORE` thus makes a new event, which
    gets a run of its own although an answer named the earlier event."""
    named = next((finding for finding in defect if finding.score >= HUMAN_SCORE), defect[0])
    others = ", ".join(
        f"{finding.id} at {finding.comment_url}" if finding.comment_url else str(finding.id)
        for finding in defect
        if finding is not named
    )
    return SignalEvent(
        signal="escalation",
        finding_id=named.id,
        checkpoint_id=None,
        score=named.score,
        key=finding_key(named.id),
        line="; ".join(
            part
            for part in (
                f"finding {named.id}, {named.dedup_key}, scores {named.score} and is escalated",
                others and f"the other findings of the defect: {others}",
                named.comment_url and f"its comment is {named.comment_url}",
                named.note and f"the implementer's note: {named.note}",
            )
            if part
        ),
    )


def forecast_events(ladders: Sequence[Ladder], forecast: int, overrun_multiple: float) -> list[SignalEvent]:
    """The event of the signal `forecast`: the first checkpoint whose built code lines reach the multiple of the forecast."""

    def fires(ladder: Ladder) -> str | None:
        built = built_code_lines_of(ladder.head, ladder.test_paths)
        overrun = built is not None and overruns_forecast(built, forecast, overrun_multiple)
        return forecast_note(ladder, forecast, overrun_multiple).removeprefix(WARNING_MARK) if overrun else None

    return _first_checkpoint("forecast", ladders, fires)


def complexity_events(ladders: Sequence[Ladder], tier: Tier | None, auto_budget: int) -> list[SignalEvent]:
    """The event of the signal `complexity`: at tier auto, the first checkpoint from the second `feature` checkpoint
    on whose head − baseline is over the tier-auto budget."""

    def fires(ladder: Ladder) -> str | None:
        features = sum(row.kind == "feature" for row in ladder.gate_rows)
        if tier != "auto" or features < COMPLEXITY_FEATURE_CHECKPOINT or ladder.budget_operand <= auto_budget:
            return None
        return (
            f"head − baseline {ladder.budget_operand:+d} cognitive at feature checkpoint {features}, "
            f"over the tier-auto budget of {auto_budget}"
        )

    return _first_checkpoint("complexity", ladders, fires)


def review_fix_events(ladders: Sequence[Ladder], numbers: AlarmNumbers) -> list[SignalEvent]:
    """The event of the signal `review-fixes`: the first `review_round` checkpoint with a `-simplified` label at which
    the review-fix alarm still fires."""

    def fires(ladder: Ladder) -> str | None:
        head = ladder.head
        if head.kind != "review_round" or not head.label.endswith(SIMPLIFIED_SUFFIX):
            return None
        alarm = review_fix_alarm(ladder, numbers)
        return None if alarm is None else f"{alarm.removeprefix(WARNING_MARK)} at {head.label}"

    return _first_checkpoint("review-fixes", ladders, fires)


def protected_change_events(tier: Tier | None, measure: ProtectedMeasure | None) -> list[SignalEvent]:
    """The event of the signal `protected-change`: at tier auto, markdown changes to protected paths
    that a small change may cover, at any size. `measure` is the gate's measure of those changes, or None when
    no such change needs the challenger. The event names no finding and no checkpoint. Its key is the
    fingerprint of the measured texts, so a later change to those texts is a new event."""
    if tier != "auto" or measure is None:
        return []
    return [
        SignalEvent(
            signal=PROTECTED_CHANGE,
            finding_id=None,
            checkpoint_id=None,
            score=None,
            line=measure.line,
            key=protected_key(measure.fingerprint),
        )
    ]


class SecondReviewFindings(FrozenModel):
    """The findings that the signal `second-review` reads: the serious accepted findings of round 2, which raise
    the event when they land on a fix of round 1, and the findings that carry a smell, which raise it wherever
    they stand."""

    serious: list[ReviewFinding] = []
    smelled: list[ReviewFinding] = []


def second_review_findings(runs: Sequence[ReviewRun], findings: Sequence[ReviewFinding]) -> SecondReviewFindings:
    """The findings that the signal `second-review` reads, once `runs` hold a round-2 run that finished: each accepted
    finding of a finished round-2 run that scores 7 or more and that is not escalated, and each finding of `runs`
    that carries a smell, whatever its round and its score. An escalated finding without a smell is an event of
    the signal `escalation`. `runs` are the runs of one cycle of stage E, and `findings` are the findings of
    stage E."""
    second = {run.id for run in runs if run.review_number == SECOND_ROUND and run.status == "ok"}
    if not second:
        return SecondReviewFindings()
    cycle = {run.id for run in runs}
    return SecondReviewFindings(
        serious=[finding for finding in findings if _is_serious_on_round_2(finding, second)],
        smelled=[finding for finding in findings if finding.run_id in cycle and finding.smells],
    )


def _is_serious_on_round_2(finding: ReviewFinding, second: Set[int]) -> bool:
    """Whether the finding is of a run of `second`, passed every gate, is not escalated and scores 7 or more."""
    return (
        finding.run_id in second
        and finding.gate_failed == "none"
        and finding.fix_disposition != "escalated"
        and finding.score >= SERIOUS_SCORE
    )


def newest_cycle(runs: Sequence[ReviewRun]) -> Sequence[ReviewRun]:
    """The runs of the newest cycle of stage E: the first round-1 reviewer run of stage E that finished at the head
    of the newest such run, and every later run. The cycle thus holds each reviewer run of its round 1. Without
    such a run the cycle holds no run. `runs` is ordered oldest first."""
    starts = [
        index
        for index, run in enumerate(runs)
        if run.review_number == FIRST_ROUND and run.status == "ok" and not run.page and run.role != REUSE_ROLE
    ]
    if not starts:
        return []
    head = runs[starts[-1]].head_sha
    return runs[next(index for index in starts if runs[index].head_sha == head) :]


def first_round_head(runs: Sequence[ReviewRun]) -> str | None:
    """The head of the newest round-1 reviewer run of stage E that finished, after which the fixes of
    round 1 start, or None without one. `runs` is ordered oldest first."""
    cycle = newest_cycle(runs)
    return cycle[0].head_sha if cycle else None


def second_review_events(  # noqa: PLR0913 -- a bundle of the places and the changed lines would serve this call alone
    places: Sequence[FindingPlace],
    smelled: Sequence[ReviewFinding],
    changed: Mapping[str, Mapping[str, Set[int]]],
    round_1_head: str,
) -> list[SignalEvent]:
    """The event of the signal `second-review`, round 2 of the cycle whose round 1 ran at `round_1_head`: the
    serious round-2 findings of `places` that land on a fix of round 1, and the findings of `smelled`, which carry a
    smell. `changed` holds, for the head of each place, the lines of each file that the commits since
    `round_1_head` changed. The key of the event names `round_1_head`, so that each cycle of stage E holds an event
    of its own."""
    landed = [place for place in places if lands_on_fix(place, changed[place.head_sha])]
    if not landed and not smelled:
        return []
    return [
        SignalEvent(
            signal="second-review",
            finding_id=None,
            checkpoint_id=None,
            score=None,
            line=second_review_line(landed, smelled),
            key=second_review_key(round_1_head),
        )
    ]


def second_review_line(landed: Sequence[FindingPlace], smelled: Sequence[ReviewFinding]) -> str:
    """The event line of the signal `second-review`: one sentence for the findings that land on a fix of round 1,
    and one for the findings that carry a smell. `landed` holds the places of the findings that land, each with a
    file and a line, and `smelled` holds the findings that carry a smell."""
    return ". ".join(
        sentence for sentence in (_landed_sentence(landed), _smelled_sentence(smelled)) if sentence is not None
    )


def _landed_sentence(landed: Sequence[FindingPlace]) -> str | None:
    """The sentence of the findings that land on a fix of round 1, such as "review round 2 found a finding on a
    line that a fix of round 1 changed: finding 12, on `src/a.py:10`, with the score 8 of 10". None without one."""
    if not landed:
        return None
    found = "a finding on a line" if len(landed) == 1 else f"{len(landed)} findings on lines"
    named = "; ".join(
        f"finding {place.finding.id}, on `{place.path}:{place.line}`, with the score {place.finding.score} of "
        f"{MAX_SCORE}"
        for place in landed
    )
    return f"review round 2 found {found} that a fix of round 1 changed: {named}"


def _smelled_sentence(smelled: Sequence[ReviewFinding]) -> str | None:
    """The sentence of the findings that carry a smell, such as "The triage of stage E recorded a smell on a
    finding: finding 7, the smells repeat, with the score 8 of 10". None without one."""
    if not smelled:
        return None
    carriers = "a finding" if len(smelled) == 1 else f"{len(smelled)} findings"
    named = "; ".join(
        f"finding {finding.id}, the smells {', '.join(finding.smells)}, with the score {finding.score} of {MAX_SCORE}"
        for finding in smelled
    )
    return f"The triage of stage E recorded a smell on {carriers}: {named}"


def lands_on_fix(place: FindingPlace, changed: Mapping[str, Set[int]]) -> bool:
    """Whether the file and the line of the finding fall inside the lines a fix of round 1 changed."""
    return place.path is not None and place.line is not None and place.line in changed.get(place.path, set())


def changed_lines(diff: str) -> dict[str, set[int]]:
    """The lines of the new side of each file that a diff in git's form adds or changes. A context
    line of a hunk is not changed."""
    return {paths.new: hunk.added for paths, hunk in hunks_by_file(diff).items()}


@dataclass(frozen=True, order=True)
class FilePaths:
    """The path of one file of a diff on the old side and on the new side, which differ after a rename."""

    old: str
    new: str


@dataclass(frozen=True)
class HunkLines:
    """The old-side numbers of the removed lines and the new-side numbers of the added lines. A
    context line of a hunk is neither."""

    removed: set[int] = field(default_factory=set)
    added: set[int] = field(default_factory=set)


def hunks_by_file(diff: str) -> dict[FilePaths, HunkLines]:
    """The removed and the added lines of each file of a diff in git's form, over all its hunks. An
    added or a deleted file has `/dev/null` as its path on the missing side."""
    by_file: dict[FilePaths, HunkLines] = {}
    old_path = new_path = ""
    lines = iter(diff.splitlines())
    for line in lines:
        if line.startswith("--- "):
            old_path = line.removeprefix("--- ").removeprefix("a/")
        elif line.startswith("+++ "):
            new_path = line.removeprefix("+++ ").removeprefix("b/")
        elif found := _HUNK.match(line):
            _read_hunk(found, lines, by_file.setdefault(FilePaths(old=old_path, new=new_path), HunkLines()))
    return by_file


def _read_hunk(hunk: re.Match[str], lines: Iterator[str], into: HunkLines) -> None:
    """Add the removed and the added lines of one hunk to `into`, read from `lines` up to the hunk's
    end. A diff that ends inside the hunk raises `YesMergeError`."""
    old_number, new_number = int(hunk["old_start"]), int(hunk["start"])
    old_left, new_left = int(hunk["old"] or 1), int(hunk["new"] or 1)
    while old_left or new_left:
        line = next(lines, None)
        if line is None:
            raise YesMergeError(f"the diff ends inside the hunk {hunk[0]}")
        if line.startswith("+"):
            into.added.add(new_number)
            new_number, new_left = new_number + 1, new_left - 1
        elif line.startswith("-"):
            into.removed.add(old_number)
            old_number, old_left = old_number + 1, old_left - 1
        elif not line.startswith("\\"):
            old_number, new_number = old_number + 1, new_number + 1
            old_left, new_left = old_left - 1, new_left - 1


def is_answered(event: SignalEvent, answers: Sequence[Challenge]) -> bool:
    """Whether a stored answer names the signal and the key of the event."""
    return any(answer.names_event(event.signal, event.key) for answer in answers)


def event_name(event: SignalEvent) -> str:
    """The event in a few words: its finding, its checkpoint, the protected change, or round 2."""
    if event.finding_id is not None:
        return f"finding {event.finding_id}"
    if event.checkpoint_id is not None:
        return f"checkpoint {event.checkpoint_id}"
    if event.signal == PROTECTED_CHANGE:
        return "the protected change"
    return f"round {SECOND_ROUND}"


def challenge_command(pr: int, signal: PullRequestSignal, finding_id: int | None) -> str:
    """The command that answers an event of the signal, with the escalated finding at the signal `escalation`.
    The command takes the line of the event, so it needs no `--reason`."""
    finding = "" if finding_id is None else f" --finding {finding_id}"
    return f"yesmerge challenge pr {pr} --signal {signal}{finding}"


def lets_merge(event: SignalEvent, answers: Sequence[Challenge]) -> bool:
    """Whether a stored answer of the event lets a tier-auto pull request merge."""
    return is_answered(event, [answer for answer in answers if answer.answer in MERGING_ANSWERS[event.signal]])


def verdict_text(report: str) -> str | None:
    """The section of the report under its last verdict heading, without the answer lines, or None
    when the report has no such heading."""
    lines = report.strip().splitlines()
    starts = [index for index, line in enumerate(lines) if _VERDICT_HEADING.match(line)]
    if not starts:
        return None
    kept = [line for line in lines[starts[-1] + 1 :] if not _ANSWER_LINE.match(line.strip().strip("`"))]
    return "\n".join(kept).strip()


class SignalOptions(FrozenModel):
    """The options of `yesmerge challenge pr` beside the signal: the escalated finding, the
    implementer's reason, and the pull request of another session that a contradiction names."""

    finding: int | None
    reason: str | None
    other: int | None


def challenged_signal(signal: Signal, options: SignalOptions) -> PullRequestSignal:
    """The signal as `yesmerge challenge pr` takes it. A signal on a file, and a `--finding`, a
    `--reason` or an `--other` that does not fit the signal, are refused. Only the signals of
    `SIGNALS_WITHOUT_EVENT` have no event whose line states the counts, so only there the implementer
    gives the reason."""
    pull_request_signal = _PULL_REQUEST_SIGNALS.get(signal)
    if pull_request_signal is None:
        raise YesMergeError(
            f"{signal} is a signal on a file, and `yesmerge challenge pr` takes a signal on a pull request"
        )
    if (pull_request_signal == "escalation") != (options.finding is not None):
        raise YesMergeError("--finding <id> names the escalated finding at the signal escalation, and only there")
    if (pull_request_signal == CONTRADICTION) != (options.other is not None):
        raise YesMergeError(
            "--other <pr> names the pull request of another session that makes the opposite choice, at the signal "
            "contradiction, and only there"
        )
    if (pull_request_signal in SIGNALS_WITHOUT_EVENT) != (options.reason is not None):
        raise YesMergeError(
            '--reason "<one line>" names the failure and its failing boundary at the signal failed-fixes, and the '
            "decision and the two choices at the signal contradiction, and only there; at every other signal the "
            "command takes the line of the event"
        )
    return pull_request_signal


def read_answer(report: str, signal: PullRequestSignal, checkout: Path) -> ReportAnswer:
    """The answer lines that end the report of a challenger of one pull request, run in `checkout`. A
    line counts when it stands alone, and a later line of the same key replaces an earlier one. A
    missing line, an unknown answer, an answer that does not fit the signal and an `OUTSIDE:` line
    that holds no file path and names no existing file are refused. At the signal `protected-change`,
    the `ANSWER:` line says `small` or `not small`, which the answer stores as `keep` or `change`.
    There the report needs an `ITEM:` line, which `_list_item` reads, in place of the `OUTSIDE:` and
    the `CAUSE:` lines. At the signal `contradiction`, the `ANSWER:` line says `keep this choice`,
    `take the other choice` or `ask the human`, which the answer stores as `keep`, `change-rewrite` or
    `change`. A `CAUSE:` line of `none` beside an answer other than a "keep" is refused. A line may sit
    in a list item or in backticks."""
    if signal == PROTECTED_CHANGE:
        values = _answer_values(report, _PROTECTED_CHANGE_KEYS)
        answer = _own_answer(values["ANSWER"], signal)
        return ReportAnswer(answer=answer, outside_path=None, list_item=_list_item(values["ITEM"], answer))
    values = _answer_values(report, _ANSWER_KEYS)
    answer = (
        _own_answer(values["ANSWER"], signal)
        if signal in _ANSWER_OF_OWN_TEXT
        else _answer(values["ANSWER"], _ANSWERS_OF_SIGNAL.get(signal, _KEEP_OR_CHANGE), f"the signal {signal}")
    )
    outside_path = _path_or_none(values["OUTSIDE"])
    cause = _cause(values["CAUSE"])
    if cause is None and answer not in KEEP_ANSWERS:
        raise ReportRefusedError(f"the answer {answer} names no cause")
    return ReportAnswer(
        answer=answer,
        outside_path=None if outside_path is None else _outside_cause_path(outside_path, checkout),
        cause=cause,
    )


def _own_answer(text: str, signal: Signal) -> Answer:
    """The stored answer of an `ANSWER:` line at a signal with answer words of its own. Any other text,
    such as `keep`, is refused, so that the retry asks again."""
    texts = _ANSWER_OF_OWN_TEXT[signal]
    answer = texts.get(text.lower())
    if answer is None:
        raise ReportRefusedError(f"the report answers {text!r}, which is none of {', '.join(texts)}")
    return answer


def answer_words(signal: Signal | None, answer: Answer) -> str:
    """The words of the stored `answer` at `signal`: the answer words of the signal at a signal with
    answer words of its own, such as `not small` at the signal `protected-change`, and the spelling
    of the `ANSWER:` line at every other signal and for a run on a file, whose row holds no signal."""
    own = None if signal is None else _OWN_TEXT_OF_ANSWER.get(signal)
    return _TEXT_OF_ANSWER[answer] if own is None else own[answer]


def run_name(signal: Signal | None) -> str:
    """The name of the agent run at `signal`: `SMALL_CHANGE_CHECK` at the signal `protected-change`,
    and `CHALLENGER` at every other signal."""
    return SMALL_CHANGE_CHECK if signal == PROTECTED_CHANGE else CHALLENGER


def stored_list_item(report: str) -> int | None:
    """The item that the `ITEM:` line of a stored report of `SMALL_CHANGE_CHECK` names, or None when
    the line names no item. A report from before 2026-11-08 holds no `ITEM:` line, and names no item.
    A text that names neither item raises `ReportRefusedError`, a bug, since `read_answer` refused such
    a report before the store."""
    values = _answer_values(report, ())
    return None if "ITEM" not in values else _item_of_text(values["ITEM"])


def _cause(text: str) -> Cause | None:
    """The cause of a `CAUSE:` line, or None for `none`. Any other text is refused."""
    if text.lower() not in _CAUSE_OF_TEXT:
        raise ReportRefusedError(f"the report names the cause {text!r}, which is no cause")
    return _CAUSE_OF_TEXT[text.lower()]


def _list_item(text: str, answer: Answer) -> int | None:
    """The item that the `ITEM:` line names: `ANY_SIZE_ITEM`, or None for `NO_ITEM`. Any other text,
    and `ANY_SIZE_ITEM` beside an answer other than `change`, are refused."""
    item = _item_of_text(text)
    if item is not None and answer != "change":
        raise ReportRefusedError(f"the ITEM: line names item {item} beside the answer {answer}")
    return item


def _item_of_text(text: str) -> int | None:
    """The item of the text of an `ITEM:` line: `ANY_SIZE_ITEM`, or None for `NO_ITEM`. Any other text is refused."""
    if text.lower() == NO_ITEM:
        return None
    if text != str(ANY_SIZE_ITEM):
        raise ReportRefusedError(f"the ITEM: line names {text!r}, which is neither {ANY_SIZE_ITEM} nor {NO_ITEM}")
    return ANY_SIZE_ITEM


def _outside_cause_path(named: str, checkout: Path) -> str:
    """The path of the cause that an `OUTSIDE:` line names. An installed file maps to its source in
    the checkout, since the challenger reads the installed copy that the standards name.
    Otherwise the first path that a Where line reads in the text counts, then the text itself when it
    names an existing file. Any other text is refused, so that the retry asks again."""
    cause = installed_cause(named)
    if cause is not None and (checkout / cause.source).is_file():
        return cause.source
    paths = where_paths(named)
    if paths:
        return paths[0]
    try:
        # A `~/` path, such as an installed file, stays below the home folder, outside the checkout.
        named_file = checkout / Path(named).expanduser()
    except RuntimeError as error:
        raise ReportRefusedError(f"the OUTSIDE: line names {named!r}, whose home folder is unknown") from error
    if named_file.is_file():
        return named
    raise ReportRefusedError(f"the OUTSIDE: line names {named!r}, which is no file path")


def _source_of_installed(installed: str) -> str | None:
    """The path in the checkout of the source of the file at `installed` below the installed folder, or
    None when `yesmerge standards install` writes no file at that path."""
    folder, _, below = installed.partition("/")
    if not below:
        return f"{_STANDARDS_SOURCE_FOLDER}/{installed}"
    copied = folder in _INSTALLED_SUBFOLDERS or installed == _INSTALLED_HOOK
    return f"{_PACKAGE_SOURCE_FOLDER}/{installed}" if copied else None


class InstalledCause(FrozenModel):
    """A cause outside a pull request that names a file that `yesmerge standards install` writes."""

    #: The path of the file's source in YesMerge's checkout, such as `src/yesmerge/standards/cycle-standards.md`.
    source: str
    #: The path of the installed file, such as `~/.local/share/yesmerge/cycle-standards.md`.
    installed: str


def installed_cause(path: str) -> InstalledCause | None:
    """The source and the installed path of the cause `path` when `path` names an installed file by
    either path, or None for any other cause."""
    installed = path.removeprefix(_INSTALLED_FOLDER_TEXT)
    if installed != path:
        source = _source_of_installed(installed)
    else:
        installed, source = _installed_of_source(path), path
    if installed is None or source is None:
        return None
    return InstalledCause(source=source, installed=f"{_INSTALLED_FOLDER_TEXT}{installed}")


def _installed_of_source(source: str) -> str | None:
    """The path below the installed folder of the file that `yesmerge standards install` writes from
    `source`, or None when the install writes no file from `source`."""
    for folder in (_STANDARDS_SOURCE_FOLDER, _PACKAGE_SOURCE_FOLDER):
        below = source.removeprefix(f"{folder}/")
        if below != source and _source_of_installed(below) == source:
            return below
    return None


def _source_of_cause(path: str) -> str:
    """The path that the signal `same-cause` counts for the cause `path`: the source of an installed file,
    otherwise `path` itself."""
    cause = installed_cause(path)
    return path if cause is None else cause.source


class FileAnswer(FrozenModel):
    """What the answer lines of the report of a challenger of one file say."""

    answer: Answer
    #: Where the cause of a "change" lies, and None on a "keep".
    cause: Cause | None
    #: What happens to each waiting issue.
    fates: dict[int, Fate]


def read_file_answer(report: str, waiting: Collection[int]) -> FileAnswer:
    """The answer lines that end the report of a challenger of one file, read as `read_answer` reads
    them. A "keep" names no cause and gives each waiting issue the fate `go`, so the report needs no
    ISSUE line on a "keep". A "change" names a cause, and its report gives each waiting issue one
    fate. A fate of an issue that does not wait, and a fate other than `go` on a "keep", are refused."""
    values = _answer_values(report, _FILE_ANSWER_KEYS)
    answer = _answer(values["ANSWER"], _KEEP_OR_CHANGE, "a file")
    cause = _cause(values["CAUSE"])
    if (answer == "keep") != (cause is None):
        raise ReportRefusedError(f"the answer {answer} names the cause {values['CAUSE'].lower()}")
    fates = {
        int(key.removeprefix("ISSUE #")): value.lower() for key, value in values.items() if key.startswith("ISSUE")
    }
    if unknown := sorted(set(fates) - set(waiting)):
        raise ReportRefusedError(f"the report names the fate of {numbers_text(unknown)}, which does not wait")
    if wrong := [fate for fate in fates.values() if fate not in _FATE_OF_TEXT]:
        raise ReportRefusedError(f"the report gives the fate {wrong[0]!r}, which is none of {', '.join(_FATE_OF_TEXT)}")
    if answer == "keep":
        if held := sorted(number for number, fate in fates.items() if fate != _KEEP_FATE):
            raise ReportRefusedError(f"the answer keep gives {numbers_text(held)} a fate other than {_KEEP_FATE}")
        fates = dict.fromkeys(waiting, _KEEP_FATE)
    if missing := sorted(set(waiting) - set(fates)):
        raise ReportRefusedError(f"the report has no ISSUE line for {numbers_text(missing)}")
    return FileAnswer(
        answer=answer, cause=cause, fates={number: _FATE_OF_TEXT[fates[number]] for number in sorted(fates)}
    )


def _answer_values(report: str, needed: Sequence[str]) -> dict[str, str]:
    """The value of each answer line of the report by its key. A line counts when it stands alone,
    and a later line of the same key replaces an earlier one. A line may sit in a list item or in
    backticks. A missing line of `needed` is refused."""
    values: dict[str, str] = {}
    for line in report.splitlines():
        found = _ANSWER_LINE.match(line.strip().removeprefix("- ").strip("`"))
        if found is not None:
            values[found["key"]] = found["value"].strip("`").strip()
    if missing := [key for key in needed if not values.get(key)]:
        raise ReportRefusedError(f"the report has no {', '.join(f'{key}:' for key in missing)} line")
    return values


def _answer(text: str, fitting: Collection[Answer], case: str) -> Answer:
    """The answer of an `ANSWER:` line. An unknown answer and one that does not fit `case` are refused."""
    answer = ANSWER_OF_TEXT.get(text.lower())
    if answer is None:
        raise ReportRefusedError(f"the report answers {text!r}, which is no answer")
    if answer not in fitting:
        raise ReportRefusedError(f"the answer {text!r} does not fit {case}")
    return answer


def stored_answer(signal: PullRequestSignal, answer: Answer, score: int | None) -> Answer:
    """The answer that the record keeps: `change` at `failed-fixes`, `change` in place of "keep, leave
    the fix out" on an event that scores `HUMAN_SCORE` or more, and otherwise the answer of the report.
    Only the human lets a pull request merge without the fix of such a finding."""
    leaves_out_high_score = answer == "keep-without-fix" and score is not None and score >= HUMAN_SCORE
    return "change" if signal == "failed-fixes" or leaves_out_high_score else answer


def verdict_sentence(report: str) -> str | None:
    """The first sentence of the first paragraph under the last Verdict heading of the report, the
    sentence that states the answer and its main reason. None when the report has no Verdict heading
    or nothing under it."""
    lines = [line.strip() for line in report.splitlines()]
    headings = [index for index, line in enumerate(lines) if _VERDICT_HEADING.match(line)]
    if not headings:
        return None
    under = lines[headings[-1] + 1 :]
    start = next((index for index, line in enumerate(under) if line), len(under))
    paragraph = " ".join(takewhile(bool, under[start:]))
    return _SENTENCE_END.split(paragraph, maxsplit=1)[0] or None


def _path_or_none(value: str) -> str | None:
    return None if value.lower() == NO_PATH else value


def _first_checkpoint(
    signal: PullRequestSignal, ladders: Sequence[Ladder], fires: Callable[[Ladder], str | None]
) -> list[SignalEvent]:
    """The event of a signal measured at a checkpoint: the head of the first ladder of
    `ladders_at_each_checkpoint`, in record order, at which `fires` returns the line of the counts. A
    later checkpoint that fires the signal again belongs to the same event."""
    for ladder in ladders:
        row = ladder.head
        line = fires(ladder)
        if line is not None:
            text = f"checkpoint {row.id}, {' '.join(filter(None, [row.kind, row.label]))} at {row.head_sha[:8]}: {line}"
            return [
                SignalEvent(
                    signal=signal,
                    finding_id=None,
                    checkpoint_id=row.id,
                    score=None,
                    line=text,
                    key=checkpoint_key(row.id),
                )
            ]
    return []


class FileFiring(FrozenModel):
    """A signal on one file that fired: the file, the signal and the line that states its counts."""

    path: str
    signal: FileSignal
    line: str


class SequenceLink(FrozenModel):
    """One step of the signal `sequence`: a pull request that worked on an agent-filed issue and filed a new issue."""

    worked_on: int
    pull_request: int
    filed: int


def counted_since(now: datetime, window: timedelta, closed_at: datetime | None) -> datetime:
    """The start of the counts of a signal on a file: the start of its window, or the close of the
    file's newest closed direction issue when that came later."""
    start = now - window
    return start if closed_at is None else max(start, closed_at)


def sequence_firing(path: str, first_pull_request: int, links: Sequence[SequenceLink]) -> FileFiring:
    """The signal `sequence` on `path`, with the sequence from the first pull request to the new issue. `links`
    run from the new issue back to the first agent-filed issue."""
    steps = [
        f"PR #{link.pull_request} worked on #{link.worked_on}, changed {path} and filed #{link.filed}"
        for link in reversed(links)
    ]
    return FileFiring(
        path=path, signal="sequence", line="; ".join((f"PR #{first_pull_request} filed #{links[-1].worked_on}", *steps))
    )


def same_cause_firing(path: str, rows: Sequence[Challenge], since: datetime, needed: int) -> FileFiring | None:  # noqa: PLR0913
    """The signal `same-cause` on `path`: `needed` answers or more of challengers of single pull requests, ended at
    `since` or later, that named the file as the cause outside their pull request. An answer that named
    an installed file counts for the file's source."""
    named = [
        row.id
        for row in rows
        if row.kind == "pr"
        and row.outside_path is not None
        and _source_of_cause(row.outside_path) == path
        and row.ended_at >= since
    ]
    if len(named) < needed:
        return None
    answers = ", ".join(map(str, named))
    line = f"{len(named)} challengers named {path} as the cause since {since:%Y-%m-%d %H:%M} UTC: answers {answers}"
    return FileFiring(path=path, signal="same-cause", line=line)


def open_checks(issues: Sequence[IssueSummary]) -> dict[str, int]:
    """The file of each open direction issue among `issues`, with the lowest such issue of the file."""
    checks: dict[str, int] = {}
    for issue in sorted(issues, key=lambda issue: issue.number):
        if DIRECTION_LABEL in issue.labels:
            for path in parse_body(issue.body).paths:
                checks.setdefault(path, issue.number)
    return checks


class DirectionHold(FrozenModel):
    """The open direction issue that holds a backlog issue back, and the file that both issues name."""

    issue: int
    path: str

    @property
    def reason(self) -> str:
        return f"waits while direction issue #{self.issue} checks {self.path}"


class Pause(FrozenModel):
    """The backlog issues that the open direction issues hold back. A waiting issue names the file of
    an open direction issue, and gets a note. A skipped issue is a direction issue whose file has an
    open direction issue with a lower number, and gets no note."""

    waiting: dict[int, DirectionHold]
    skipped: frozenset[int]


def pause_of(line: Sequence[IssueSummary], checks: dict[str, int]) -> Pause:
    """The pause of the issues of the backlog `line` under the open direction `checks` of `open_checks`."""
    waiting: dict[int, DirectionHold] = {}
    skipped: set[int] = set()
    for issue in line:
        paths = parse_body(issue.body).paths
        if DIRECTION_LABEL in issue.labels:
            if any(checks.get(path, issue.number) < issue.number for path in paths):
                skipped.add(issue.number)
        elif (path := next((path for path in paths if path in checks), None)) is not None:
            waiting[issue.number] = DirectionHold(issue=checks[path], path=path)
    return Pause(waiting=waiting, skipped=frozenset(skipped))


#: The pull request of a commit subject: a merge commit of GitHub, or a squashed commit that ends
#: with the number.
_PULL_REQUEST_OF_SUBJECT = re.compile(r"^Merge pull request #(\d+)|\(#(\d+)\)$")


def pull_requests_of_subjects(subjects: Sequence[str]) -> list[int]:
    """The pull requests that the commit `subjects` name, each once, in their order."""
    found = (_PULL_REQUEST_OF_SUBJECT.search(subject) for subject in subjects)
    return list(dict.fromkeys(int(match[1] or match[2]) for match in found if match is not None))


class PathHistory(FrozenModel):
    """The issues that name a path of the repository and the pull requests that changed it since
    `since`. A path is a file or a folder of the repository."""

    path: str
    since: datetime
    issues: tuple[ListedIssue, ...]
    pull_requests: tuple[int, ...]


class FileCase(PathHistory):
    """What the challenger of one file reads before its run: its history, the file's lines, the signal
    and its line, and the waiting issues: the issues of the runner's backlog line that the pause of
    the direction issue holds, whatever their age."""

    #: None when the checkout holds no such file.
    lines: int | None
    #: The lines of the file at `since`, before the pull requests of the history. None when the file
    #: did not exist then.
    lines_before: int | None
    signal: FileSignal
    signal_line: str
    waiting: tuple[IssueSummary, ...]


def names_path(paths: Sequence[str], target: str) -> bool:
    """Whether one of the paths of a Where line is the path `target` or lies inside it."""
    folder = target.rstrip("/") + "/"
    return any(path == target or path.startswith(folder) for path in paths)


def file_counts(case: FileCase) -> str:
    """The counts of the prompt `challenger/file.md`: the file and its lines now and at the start of
    the history, the signal, the history of the file, and the waiting issues."""
    since = f"{case.since:%Y-%m-%d}"
    return "\n".join(
        (
            f"- The file `{case.path}` "
            + ("does not exist in the checkout." if case.lines is None else f"has {case.lines} lines."),
            f"- On {since}, before the pull requests below, the file "
            + ("did not exist." if case.lines_before is None else f"had {case.lines_before} lines."),
            f"- The signal `{case.signal}` fired: {case.signal_line}",
            *_history_lines(case, "file"),
            f"- The open backlog issues that wait for this check of the file: {numbers_text([issue.number for issue in case.waiting]) or 'none'}",
        )
    )


def path_counts(history: PathHistory) -> str:
    """The counts of the prompt `challenger/inventor.md` on a path that no direction issue checks: the history of
    the path. The prompt names the path itself."""
    return "\n".join(_history_lines(history, "path"))


def _history_lines(history: PathHistory, noun: str) -> list[str]:
    """The issues that name the path with their times and how many are closed, the pull requests that
    changed it, and which pull request filed which issue."""
    since = f"{history.since:%Y-%m-%d}"
    closed = sum(issue.closed_at is not None for issue in history.issues)
    sources = {issue.number: parse_body(issue.body).from_pr for issue in history.issues}
    issue_lines = [
        f"  - #{issue.number}, created {issue.created_at:%Y-%m-%d %H:%M} UTC, "
        f"{'open' if issue.closed_at is None else 'closed'}"
        + ("" if sources[issue.number] is None else f", filed from PR #{sources[issue.number]}")
        for issue in history.issues
    ]
    filed = [f"PR #{source} filed #{number}" for number, source in sources.items() if source is not None]
    pull_requests = numbers_text(history.pull_requests) or "none"
    return [
        f"- {len(history.issues)} issues created since {since} name the {noun}, and {closed} of them are closed:",
        *issue_lines,
        f"- The pull requests merged since {since} that changed the {noun}: {pull_requests}",
        f"- Which pull request filed which issue: {'; '.join(filed) or 'no issue names the pull request it came from'}",
    ]
