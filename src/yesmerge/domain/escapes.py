"""The escape line of a repair PR: the reader of the line, the labels that make a backlog
issue's PR a repair PR, and the gate's check of the line. `models.escapes` holds the six causes and
the parsed line."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from yesmerge.domain.health import LOG_ERROR_LABEL
from yesmerge.domain.kinds import backlog_issue
from yesmerge.models.escapes import (
    CAUSES,
    FINDING_CLASSES,
    FINDING_URL,
    OTHER_CAUSE,
    OTHER_REPO_PR,
    REVIEW_CLASSES,
    STAGE_LETTERS,
    EscapeLine,
    MergedPr,
)
from yesmerge.models.gate import CheckOutcome
from yesmerge.models.github import BacklogIssue, PullRequestState
from yesmerge.models.tier_changes import TIER_ORDER, UNKNOWN_TIER

#: The label of a backlog issue that an agent files for a defect of a merged PR.
ESCAPE_LABEL = "escape"
#: The labels that make the PR of a `backlog/<n>` branch a repair PR.
REPAIR_LABELS = (ESCAPE_LABEL, LOG_ERROR_LABEL)
#: The longest text of a cause `other`.
CAUSE_NOTE_MAX_LENGTH = 200
#: The two forms of the line, which every problem prints.
FORMS = (
    "`Escape. Introduced by PR <pr>. Should have been caught by stage <stage>. Review <review class>. "
    "Cause <cause>.` or `Escape. None.`, where <pr> is `#<n>` of this repository or `<owner>/<repo>#<n>` of "
    f"another, <stage> is one letter from A to G, <review class> is one of {', '.join(REVIEW_CLASSES)}, "
    f"and <cause> is one of {', '.join(CAUSES)}. The classes {' and '.join(FINDING_CLASSES)} take a space "
    "and the URL of the finding on the causing PR"
)
#: The word of `yesmerge escapes` and of the weekly report for a row recorded before the review class.
REVIEW_CLASS_NOT_RECORDED = "not recorded"

_ESCAPE_LINE = re.compile(r"^escape\.", re.IGNORECASE)
_NONE_FORM = re.compile(r"^escape\.\s+none\.$", re.IGNORECASE)
_CAUSED_FORM = re.compile(
    r"^escape\.\s+introduced\s+by\s+pr\s+(?P<pr>\S+?)\.\s+should\s+have\s+been\s+caught\s+by\s+stage\s+"
    r"(?P<stage>\S+?)\.\s+(?:review\s+(?P<review>\S+?)(?:\s+(?P<finding>\S+?))?\.\s+)?cause\s+(?P<cause>.+?)\.$",
    re.IGNORECASE,
)
_PR_NUMBER = re.compile(r"#?(?P<number>\d+)")
_CAUSE = re.compile(r"(?P<name>[a-z-]+)\s*(?::\s*(?P<note>.*))?", re.IGNORECASE)


@dataclass(frozen=True)
class RepairFacts:
    """What `repair_reason` reads of a PR: its head branch, and the read of the open issues with the
    label `backlog`, which runs only for a backlog branch."""

    branch: str
    read_issues: Callable[[], Sequence[BacklogIssue]]


@dataclass(frozen=True)
class EscapeProblem:
    """What is wrong with the escape line of a PR body, in words that name what the reader expected."""

    words: str


def read_escape_line(body: str) -> EscapeLine | EscapeProblem | None:
    """The escape line of the PR body, a problem with it, or None when the body holds none."""
    lines = [text.strip() for text in body.splitlines() if _ESCAPE_LINE.match(text.strip())]
    if not lines:
        return None
    if len(lines) > 1:
        return _problem(f"the body holds {len(lines)} lines that start with `Escape.`, and a PR has one")
    return _parsed(lines[0])


def escape_line_of(body: str, pr: int) -> EscapeLine | EscapeProblem | None:
    """`read_escape_line`, and a problem when the line names the PR `pr` itself."""
    line = read_escape_line(body)
    if isinstance(line, EscapeLine) and line.introduced_pr == pr:
        return EscapeProblem("the line names the PR itself, and a PR cannot have caused the defect that the PR repairs")
    return line


def repair_reason(facts: RepairFacts) -> str | None:
    """Why the PR is a repair PR, or None when the PR is none."""
    issue = backlog_issue(facts.branch)
    if issue is None:
        return None
    labels = next((found.labels for found in facts.read_issues() if found.number == issue), ())
    label = next((label for label in REPAIR_LABELS if label in labels), None)
    return None if label is None else f"backlog issue {issue} carries the label {label}"


def causing_pr_name(line: EscapeLine) -> str | None:
    """The causing PR as `#<n>` or `<owner>/<repo>#<n>`, or None for the line `Escape. None.`."""
    if line.introduced_pr is not None:
        return f"#{line.introduced_pr}"
    return line.introduced_other_repo_pr


def escape_summary(line: EscapeLine) -> str:
    """The line in the words of the gate's table and of `yesmerge deliver`."""
    causing_pr = causing_pr_name(line)
    if causing_pr is None:
        return "no merged PR caused the defect"
    return f"introduced by {causing_pr}, stage {line.stage}, cause {line.cause}, review {review_class_words(line)}"


def recorded_review_class(line: EscapeLine) -> str:
    """The review class, or the word for a row recorded before the review class."""
    return line.review_class or REVIEW_CLASS_NOT_RECORDED


def review_class_words(line: EscapeLine) -> str:
    """The review class, with the finding's URL when the line names one."""
    review_class = recorded_review_class(line)
    return review_class if line.finding_url is None else f"{review_class} {line.finding_url}"


@dataclass(frozen=True)
class EscapeFacts:
    """What `escape_line_check` reads of a PR: its repository `<owner>/<repo>`, its number, its body, the
    read of why it is a repair PR or None when it is none, which runs only for a body without an escape
    line, and the read of the state of the PR of the same repository that the line names."""

    repo: str
    pr: int
    body: str
    repair_reason: Callable[[], str | None]
    state_of: Callable[[int], PullRequestState]


def escape_line_check(facts: EscapeFacts) -> CheckOutcome:
    """The gate's check `escape_line`. A repair PR needs a line, and every line must parse and name
    a merged PR other than the PR itself. The gate reads no PR of another repository."""
    line = escape_line_of(facts.body, facts.pr)
    if isinstance(line, EscapeProblem):
        return CheckOutcome(passed=False, detail=line.words)
    if line is None:
        reason = facts.repair_reason()
        if reason is None:
            return CheckOutcome(passed=True, detail="not an escape PR")
        return CheckOutcome(
            passed=False, detail=f"{reason}, so the PR is an escape PR and needs an escape line: {FORMS}"
        )
    if line.introduced_other_repo_pr is not None:
        repo, _, number = line.introduced_other_repo_pr.partition("#")
        if repo.lower() == facts.repo.lower():
            return CheckOutcome(passed=False, detail=f"the line names {repo}, this repository; write `#{number}`")
    if line.introduced_pr is not None and line.finding_url is not None:
        finding_repo = _finding_repository(line.finding_url)
        if finding_repo.lower() != facts.repo.lower():
            return CheckOutcome(
                passed=False,
                detail=f"the URL of the finding names {finding_repo}, and the causing PR is of {facts.repo}",
            )
    if line.introduced_pr is not None and (state := facts.state_of(line.introduced_pr)) != "MERGED":
        return CheckOutcome(
            passed=False, detail=f"the line names #{line.introduced_pr}, which is {state.lower()}, not merged"
        )
    return CheckOutcome(passed=True, detail=escape_summary(line))


def _finding_repository(finding_url: str) -> str:
    """The repository `<owner>/<repo>` of the PR whose comment the URL names."""
    url = FINDING_URL.fullmatch(finding_url)
    if url is None:
        raise ValueError(f"`{finding_url}` is no URL of a comment on a GitHub PR")
    return url["repo"]


def _parsed(line: str) -> EscapeLine | EscapeProblem:
    if _NONE_FORM.match(line):
        return EscapeLine()
    match = _CAUSED_FORM.match(line)
    if match is None:
        return _problem(f"`{line}` reads as neither form")
    pr = _causing_pr(match["pr"])
    if isinstance(pr, EscapeProblem):
        return pr
    stage = match["stage"].upper()
    if stage not in STAGE_LETTERS:
        return _problem(f"the stage is one letter from A to G, not `{match['stage']}`")
    review = review_fields(match["review"], match["finding"], pr)
    if isinstance(review, EscapeProblem):
        return review
    cause = _cause(match["cause"])
    if isinstance(cause, EscapeProblem):
        return cause
    name, note = cause
    return EscapeLine.model_validate(
        {
            "introduced_pr": pr if isinstance(pr, int) else None,
            "introduced_other_repo_pr": pr if isinstance(pr, str) else None,
            "stage": stage,
            "cause": name,
            "cause_note": note,
            **review,
        }
    )


def review_fields(
    review: str | None, finding: str | None, causing_pr: int | str
) -> dict[str, str | None] | EscapeProblem:
    """The review class and the finding's URL as the fields of the line. The URL must name a comment
    on the causing PR. `yesmerge escapes classify` checks its arguments with the same rules."""
    if review is None:
        return _problem("the line names no review class")
    review_class = review.lower()
    if review_class not in REVIEW_CLASSES:
        return _problem(f"the review class is one of {', '.join(REVIEW_CLASSES)}, not `{review}`")
    if review_class not in FINDING_CLASSES:
        if finding is not None:
            return _problem(f"the review class {review_class} takes no URL; only {' and '.join(FINDING_CLASSES)} do")
        return {"review_class": review_class, "finding_url": None}
    url = None if finding is None else FINDING_URL.fullmatch(finding)
    if url is None:
        return _problem(f"the review class {review_class} takes the URL of a comment on the causing PR")
    if not _names_causing_pr(url, causing_pr):
        return _problem(f"the URL `{finding}` names a comment on another PR than the causing PR")
    return {"review_class": review_class, "finding_url": finding}


def _names_causing_pr(url: re.Match[str], causing_pr: int | str) -> bool:
    """Whether the URL of a finding names a comment on the causing PR. The gate compares the
    repository of a causing PR of this repository."""
    if isinstance(causing_pr, int):
        return int(url["pr"]) == causing_pr
    return f"{url['repo']}#{url['pr']}".lower() == causing_pr.lower()


def _causing_pr(text: str) -> int | str | EscapeProblem:
    """The number of a causing PR of this repository, or `<owner>/<repo>#<n>` of another."""
    if OTHER_REPO_PR.fullmatch(text):
        return text
    match = _PR_NUMBER.fullmatch(text)
    if match is None or int(match["number"]) < 1:
        return _problem(f"the PR is `#<n>` of this repository or `<owner>/<repo>#<n>` of another, not `{text}`")
    return int(match["number"])


def _cause(text: str) -> tuple[str, str | None] | EscapeProblem:
    """The name of the cause and the text of a cause `other`. The model of the line checks the name
    again."""
    match = _CAUSE.fullmatch(text)
    if match is None or match["name"].lower() not in CAUSES:
        return _problem(f"the cause is one of {', '.join(CAUSES)}, the first that applies, not `{text}`")
    cause, note = match["name"].lower(), match["note"]
    if cause != OTHER_CAUSE:
        if note is not None:
            return _problem(f"the cause {cause} takes no text; only the cause `other` does")
        return cause, None
    if note is None or not 1 <= len(note.strip()) <= CAUSE_NOTE_MAX_LENGTH:
        return _problem(f"the cause `other` takes a colon and a text of 1 to {CAUSE_NOTE_MAX_LENGTH} characters")
    return cause, note.strip()


def _problem(what: str) -> EscapeProblem:
    return EscapeProblem(f"{what}; the escape line reads {FORMS}")


@dataclass(frozen=True)
class EscapeRate:
    """The escape rate of one tier: the PRs of the tier that merged, the escapes that name one of them
    as the causing PR, and the PRs that at least one escape names."""

    tier: str
    prs: int
    escapes: int
    causing_prs: int

    @property
    def rate(self) -> float:
        """The share of the PRs that caused an escape."""
        return self.causing_prs / self.prs


def escape_rates(merged: Sequence[MergedPr]) -> list[EscapeRate]:
    """The escape rate of each tier that holds a merged PR, in the order of `TIER_ORDER`."""
    rates: list[EscapeRate] = []
    for tier in TIER_ORDER:
        escape_counts = [pr.escape_count for pr in merged if (pr.tier or UNKNOWN_TIER) == tier]
        if escape_counts:
            causing = sum(1 for count in escape_counts if count)
            rates.append(EscapeRate(tier, len(escape_counts), sum(escape_counts), causing))
    return rates
