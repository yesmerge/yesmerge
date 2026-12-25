"""The body of a backlog item, in both directions: the text that `yesmerge backlog file` writes, with
an optional quote of the human's words, the recurrence line that `yesmerge backlog seen` adds, the
`after` line that names the items the issue waits for, the not-before line, the Forecast line of a
plan task, the From line that names the pull request the issue came from, the Replaces line that names
the issue whose place a new issue takes, and the parser that reads a body back. The module also holds
the labels of a backlog issue, the waits that keep a runner pass from starting an issue, and the order in which
passes start the issues."""

import re
from collections.abc import Collection, Iterable, Sequence
from datetime import date, datetime, time
from itertools import chain
from typing import Literal

from pydantic import AwareDatetime

from yesmerge.domain.kinds import backlog_branch
from yesmerge.domain.markdown import markdown_quote
from yesmerge.models import FrozenModel
from yesmerge.models.github import BacklogIssue, BranchPullRequest, NamedItemState, SubIssueCount

#: The label of an issue that the runner never starts.
HOLD_LABEL = "hold"
#: The label of an issue that only the human can finish, which the runner never starts either.
HUMAN_ACTION_LABEL = "human-action"
#: The label of a health issue of an urgent signature, which a pass starts before every other backlog
#: issue, also past the daily cap.
URGENT_LABEL = "urgent"
#: The title of the checkup issue, the backlog issue on which a worker reads a project once after its setup.
CHECKUP_TITLE = "Checkup of the project"
#: The heading of the recurrence lines, one line per recurrence, the newest last.
RECURRENCE_HEADING = "## Recurrence"
#: The line of the recurrence heading. A carriage return of GitHub's web editor may end the line.
_RECURRENCE_HEADING_LINE = re.compile(rf"^{RECURRENCE_HEADING}[ \t\r]*$", re.MULTILINE)
#: The heading of the human's words, which open the body as a quote. Every other text of the body is
#: the filer's proposal.
HUMAN_WORDS_HEADING = "## The human's words"
_SOURCE = re.compile(r"^\*\*Source:\*\*[ \t]*(.*?)[ \t]*$", re.MULTILINE)
#: The Why text, which may hold blank lines, runs up to the Where line.
_WHY = re.compile(r"^\*\*Why:\*\*[ \t]*(.*?)\s*^\*\*Where:\*\*", re.MULTILINE | re.DOTALL)
_RECURRENCE = re.compile(r"- (\d{4}-\d{2}-\d{2}), (.+)")
_AFTER = re.compile(r"^\*\*After:\*\*(.*)$", re.MULTILINE)
#: The label of a not-before line, in bold or plain.
_NOT_BEFORE_LABEL = r"^(?:\*\*)?Not before:(?:\*\*)?"
#: The not-before line, `Not before: YYYY-MM-DD` or `Not before: YYYY-MM-DD HH:MM`, in bold or plain.
_NOT_BEFORE = re.compile(rf"{_NOT_BEFORE_LABEL}[ \t]*(.*?)[ \t]*$", re.MULTILINE)
#: The local time that `item_body` writes in the not-before line, `YYYY-MM-DD HH:MM`.
_NOT_BEFORE_FORMAT = "%Y-%m-%d %H:%M"
#: The line of an issue that a runner pass filed in place of an issue whose PR merged.
_REPLACES = re.compile(r"^\*\*Replaces:\*\* #(\d+)\..*$", re.MULTILINE)
#: The Replaces line with the blank lines before it, which `with_replaces` replaces.
_REPLACES_WITH_BLANKS = re.compile(r"\n*^\*\*Replaces:\*\*.*$", re.MULTILINE)
_FROM = re.compile(r"^\*\*From:\*\* #(\d+)[ \t]*$", re.MULTILINE)
#: The Forecast line, in code lines, or in net source lines on an issue filed before 2026-12-25.
_FORECAST = re.compile(r"^\*\*Forecast:\*\*[ \t]*(\d+) (?:code|net source) lines[ \t]*$", re.MULTILINE)
_WHERE = re.compile(r"^\*\*Where:\*\*(.*)$", re.MULTILINE)
#: A file path of a Where line: folders and a name with an extension, a name alone with one dot
#: and an extension of two characters or more, so a dotted module name is no path, or a dot-file
#: such as `.gitignore`. A line number after a colon is no part of the path, and the extension of a
#: glob such as `docs/*.md` is no path.
_PATH = re.compile(
    r"(?<![\w./<>*-])((?:[\w.-]+/)+[\w.-]*\.\w+|[\w-]+\.[A-Za-z]\w+|\.[A-Za-z][\w-]*(?:\.[A-Za-z]\w+)?)(?![\w/-]|\.\w)"
)
#: The `after` line with the blank lines before it, which `with_after` removes.
_AFTER_WITH_BLANKS = re.compile(r"\n*^\*\*After:\*\*.*$", re.MULTILINE)
#: The Done-when line with the blank lines before it, which `with_done_when` replaces.
_DONE_WHEN_WITH_BLANKS = re.compile(r"\n*^\*\*Done when:\*\*.*$", re.MULTILINE)
#: Each not-before line that `_NOT_BEFORE` reads, with the blank lines before it, which
#: `with_not_before` replaces.
_NOT_BEFORE_WITH_BLANKS = re.compile(rf"\n*{_NOT_BEFORE_LABEL}.*$", re.MULTILINE)


class Recurrence(FrozenModel):
    """One more time a source saw the finding, on a local day."""

    day: date
    source: str


class BacklogBody(FrozenModel):
    """The lines of a body that YesMerge reads back: the recurrences, the `after` line, the not-before
    line, the From line, the Replaces line, the paths of the Where line, the Why text, the Source line
    and the Forecast line."""

    recurrences: tuple[Recurrence, ...]
    #: The named items of the `after` line, the issues and PRs that the issue waits for.
    after: tuple[int, ...] = ()
    #: The local time of the not-before line, before which the runner starts no work on the issue. A
    #: line that holds a day alone gives 00:00 of the day.
    not_before: AwareDatetime | None = None
    #: Why the not-before line holds neither a day nor a time, when the body has such a line.
    not_before_problem: str | None = None
    #: The pull request of the From line, from whose work an agent filed the issue.
    from_pr: int | None = None
    #: The issue of the Replaces line, whose place this issue takes.
    replaces: int | None = None
    #: The file paths that the Where line names, in their order.
    paths: tuple[str, ...] = ()
    why: str | None = None
    source: str | None = None
    #: The code lines of the Forecast line of a plan task, None without the line.
    forecast: int | None = None


class ItemText(FrozenModel):
    """The fields of the body that `yesmerge backlog file` writes."""

    why: str
    where: str
    source: str
    #: The items of the `after` line.
    after: tuple[int, ...] = ()
    #: The pull request of the From line. None writes no From line.
    from_pr: int | None = None
    #: The code lines of the Forecast line of a plan task. None writes no Forecast line.
    forecast: int | None = None
    #: The time of the not-before line, before which the runner starts no work on the issue. None
    #: writes no not-before line.
    not_before: AwareDatetime | None = None
    #: The human's words that ask for the change, word for word. None writes no section of them.
    quote: str | None = None


def item_body(text: ItemText) -> str:
    """The body that `yesmerge backlog file` writes. The quote of the human's words opens the body,
    under `HUMAN_WORDS_HEADING`. The Forecast line follows the Source line, then the not-before line
    in local time, then the From line."""
    human_words = "" if text.quote is None else f"{HUMAN_WORDS_HEADING}\n\n{markdown_quote(text.quote)}\n\n"
    forecast_line = "" if text.forecast is None else f"\n**Forecast:** {text.forecast} code lines\n"
    not_before_line = "" if text.not_before is None else f"\n{_not_before_line(text.not_before)}\n"
    from_line = "" if text.from_pr is None else f"\n**From:** #{text.from_pr}\n"
    fields = (
        f"{human_words}**Why:** {text.why}\n\n**Where:** {text.where}\n\n**Source:** {text.source}\n"
        f"{forecast_line}{not_before_line}{from_line}"
    )
    return with_after(fields, text.after)


def task_source(task: str, plan: str, origin: str) -> str:
    """The Source line of the sub-issue of task `task` of the plan `plan`, which `origin` added, such
    as `spec PR #12`."""
    return f"task {task} of the plan {plan} of {origin}"


def numbers_text(numbers: Sequence[int]) -> str:
    """The numbers as GitHub links them, such as `#125, #150`."""
    return ", ".join(f"#{number}" for number in numbers)


def with_after(body: str, after: Sequence[int]) -> str:
    """The body with its `after` line naming `after`, or without an `after` line when `after` is
    empty. A new line goes after the Source line, or after the last field when the body has none."""
    return _with_line(body, _AFTER_WITH_BLANKS, f"**After:** {numbers_text(after)}" if after else None)


def with_replaces(body: str, issue: int, pr: int) -> str:
    """The body of open issue `issue`, whose PR `pr` merged, as the body of the new issue that takes
    its place: with one Replaces line, which tells the worker which steps to build, and with `issue` in
    the `after` line, so that no worker starts on the new issue before `issue` closes."""
    line = (
        f"**Replaces:** #{issue}. #{pr} merged, but #{issue} stayed open, and no worker starts on the branch of a "
        f"merged PR. Read #{issue} with its comments, and build only the steps of #{issue} that the default branch "
        f"does not hold yet. File every other change as an issue of its own. When no step is left, drop this issue."
    )
    after = dict.fromkeys((*parse_body(body).after, issue))
    return _with_line(with_after(body, tuple(after)), _REPLACES_WITH_BLANKS, line)


def after_with_replacements(after: Sequence[int], dropped: int, replacements: Sequence[int]) -> tuple[int, ...]:
    """The items of an `after` line with the item `dropped` replaced in place by `replacements`, each
    item once, in its first place."""
    items = (replacements if item == dropped else (item,) for item in after)
    return tuple(dict.fromkeys(chain.from_iterable(items)))


def with_done_when(body: str, done_when: str) -> str:
    """The body with one Done-when line that reads `done_when`, in place of any earlier Done-when
    line, after the Source line, or after the last field when the body has none."""
    return _with_line(body, _DONE_WHEN_WITH_BLANKS, f"**Done when:** {done_when}")


def with_not_before(body: str, not_before: datetime) -> str:
    """The body with one not-before line that reads `not_before` in local time, in place of each
    earlier not-before line, after the Source line, or after the last field when the body has none."""
    return _with_line(body, _NOT_BEFORE_WITH_BLANKS, _not_before_line(not_before))


def _not_before_line(not_before: datetime) -> str:
    """The not-before line of `not_before` in local time, `**Not before:** YYYY-MM-DD HH:MM`."""
    return f"**Not before:** {not_before.astimezone():{_NOT_BEFORE_FORMAT}}"


def _with_line(body: str, old: re.Pattern[str], line: str | None) -> str:
    """The body without the lines that `old` matches, and with `line` after the Source line, or
    after the last field when the body has none. None adds no line."""
    fields, heading, recurrences = _at_recurrences(old.sub("", body.replace("\r\n", "\n")))
    if line is not None:
        source = _SOURCE.search(fields)
        end = len(fields.rstrip()) if source is None else source.end()
        fields = f"{fields[:end]}\n\n{line}{fields[end:]}"
    return f"{fields}{heading}{recurrences}"


def _at_recurrences(text: str) -> tuple[str, str, str]:
    """`text` split at the line of `RECURRENCE_HEADING`: the fields, the heading and the recurrence
    lines, or the whole text and two empty texts without the line. A quoted heading, such as one in
    the human's words, is no line of the heading."""
    heading = _RECURRENCE_HEADING_LINE.search(text)
    if heading is None:
        return text, "", ""
    return text[: heading.start()], heading[0], text[heading.end() :]


def with_recurrence(body: str, recurrence: Recurrence) -> str | None:
    """The body with the recurrence's line added under `RECURRENCE_HEADING`, which the first
    recurrence adds, or None when the body holds that recurrence already."""
    if recurrence in parse_body(body).recurrences:
        return None
    line = f"- {recurrence.day.isoformat()}, {recurrence.source}"
    if _RECURRENCE_HEADING_LINE.search(body):
        return f"{body.rstrip()}\n{line}\n"
    return f"{body.rstrip()}\n\n{RECURRENCE_HEADING}\n\n{line}\n"


def where_paths(text: str) -> tuple[str, ...]:
    """The file paths that the text of a Where line names, each once, in their order."""
    return tuple(dict.fromkeys(_PATH.findall(text)))


def parse_body(body: str) -> BacklogBody:
    """The fields of `BacklogBody` that a body holds. GitHub's web editor ends each line with a
    carriage return too. The not-before line counts below `RECURRENCE_HEADING` too, because a hand
    edit that appends the line to a body with recurrences puts the line there."""
    text = body.replace("\r\n", "\n")
    fields, _, section = _at_recurrences(text)
    matches = (match for match in map(_RECURRENCE.fullmatch, section.splitlines()) if match)
    found = tuple(Recurrence(day=date.fromisoformat(match[1]), source=match[2].strip()) for match in matches)
    after = _AFTER.search(fields)
    named = () if after is None else tuple(int(number) for number in re.findall(r"\d+", after[1]))
    not_before, not_before_problem = _not_before(text)
    from_line = _FROM.search(fields)
    replaces = _REPLACES.search(fields)
    where = _WHERE.search(fields)
    why = _WHY.search(fields)
    source = _SOURCE.search(fields)
    forecast = _FORECAST.search(fields)
    return BacklogBody(
        recurrences=found,
        after=named,
        not_before=not_before,
        not_before_problem=not_before_problem,
        from_pr=None if from_line is None else int(from_line[1]),
        replaces=None if replaces is None else int(replaces[1]),
        paths=() if where is None else where_paths(where[1]),
        why=None if why is None else why[1],
        source=None if source is None else source[1],
        forecast=None if forecast is None else int(forecast[1]),
    )


def _not_before(text: str) -> tuple[datetime | None, str | None]:
    """The local time of the last not-before line of `text`, the line that the newest edit appended,
    and why `datetime.fromisoformat` cannot read the line. The worker writes the day `YYYY-MM-DD` or
    the time `YYYY-MM-DD HH:MM`. Both are None without a line."""
    lines: list[str] = _NOT_BEFORE.findall(text)
    if not lines:
        return None, None
    line = lines[-1]
    try:
        return not_before_time(line), None
    except ValueError:
        return None, f"the line `Not before: {line}` holds no date YYYY-MM-DD or YYYY-MM-DD HH:MM"


def not_before_time(text: str) -> datetime:
    """The local time of the text of a not-before line, `YYYY-MM-DD` or `YYYY-MM-DD HH:MM`. A day
    alone gives 00:00 of the day. Raises ValueError for a text that `datetime.fromisoformat` cannot read."""
    return datetime.fromisoformat(text).astimezone()


#: What holds a backlog issue back: the hold label or a not-before line without a day, the label of a
#: step that only the human can do, a not-before time to come, a sub-issue, or a blocking item of its
#: `after` line.
BacklogWaitKind = Literal["held", "human action", "not before", "sub-issues", "after"]


class BacklogWait(FrozenModel):
    """Why a runner pass may not start a backlog issue: its kind, and the words that follow the kind."""

    kind: BacklogWaitKind
    reason: str


#: The states of an issue or a PR whose work was done.
DONE_STATES: frozenset[NamedItemState] = frozenset({"merged", "closed as completed"})
#: The states of an item of an `after` line that a worker counts as undone: the item closed without
#: being done, or GitHub holds no issue and no PR under its number.
UNDONE_STATES: frozenset[NamedItemState] = frozenset(
    {"closed without a merge", "closed as not planned", "not on GitHub"}
)


def backlog_wait(  # noqa: PLR0913
    issue: BacklogIssue, body: BacklogBody, blocking: Collection[int], now: datetime
) -> BacklogWait | None:
    """Why a runner pass at the aware time `now` may not start a backlog issue, or None when a pass
    may start it: the issue carries the hold label or the label of an issue that only the human can
    finish, its not-before line holds neither a day nor a time, its not-before time has not come, it
    has a sub-issue, open or closed, because a parent holds no work of its own, or an item that its `after` line names
    is among `blocking`, the numbers of the open items. An issue that only the human can finish waits
    for the open items of its `after` line first, because the human's step needs their result."""
    waited = [number for number in body.after if number in blocking]
    after = BacklogWait(kind="after", reason=numbers_text(waited)) if waited else None
    if HOLD_LABEL in issue.labels:
        return BacklogWait(kind="held", reason=f"the issue carries the label {HOLD_LABEL}")
    if HUMAN_ACTION_LABEL in issue.labels:
        return after or BacklogWait(kind="human action", reason=f"the issue carries the label {HUMAN_ACTION_LABEL}")
    if body.not_before_problem is not None:
        return BacklogWait(kind="held", reason=body.not_before_problem)
    if body.not_before is not None and now < body.not_before:
        return BacklogWait(kind="not before", reason=not_before_text(body.not_before))
    if issue.sub_issues.total > 0:
        return BacklogWait(kind="sub-issues", reason=open_sub_issues_text(issue.sub_issues))
    return after


def closes_at_the_merge(merge_text: str, repo: str, number: int) -> bool:
    """Whether `merge_text` names issue `number` of `repo` with a word that makes GitHub close the issue at
    the merge, such as `Closes #12` or `fixes: acme/widget#12`. `merge_text` holds the texts of a PR whose
    closing words GitHub follows."""
    names = (f"#{number}", f"{repo}#{number}", f"https://github.com/{repo}/issues/{number}")
    named = "|".join(re.escape(name) for name in names)
    return (
        re.search(rf"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+(?:{named})\b", merge_text, re.IGNORECASE)
        is not None
    )


def open_sub_issues_text(count: SubIssueCount) -> str:
    """The open sub-issues of a parent issue, such as `3 open sub-issues of 5`."""
    noun = "sub-issue" if count.open == 1 else "sub-issues"
    return f"{count.open} open {noun} of {count.total}"


def newest_merged_pull_request(pulls: Iterable[BranchPullRequest]) -> int | None:
    """The number of the newest merged PR of `pulls`, or None when none merged. GitHub numbers PRs in
    the order they open, so the newest PR has the highest number."""
    return max((pull.number for pull in pulls if pull.merged_at is not None), default=None)


def merged_pull_request_text(issue: int, pr: int) -> str:
    """Why no pass starts the open issue `issue`, whose PR `pr` merged, what replaces the issue, and the
    way out for the issue that no pass replaces."""
    return (
        f"its PR #{pr} merged, so the issue cannot start. A runner pass that may start the issues of the backlog files "
        "a new issue in its place, once nothing else holds the issue back. When its parent is in another repository, "
        "file the steps that are left as a new issue yourself. Then run "
        f'`yesmerge backlog drop {issue} --reason "<why>" --replaced-by <the new issue>`'
    )


def not_before_text(not_before: datetime) -> str:
    """The not-before time in local time: the day alone at 00:00, else the day and the minute."""
    local = not_before.astimezone()
    return local.date().isoformat() if local.time() == time() else local.strftime("%Y-%m-%d %H:%M")


def backlog_line(issues: Iterable[BacklogIssue], taken: Collection[str]) -> list[BacklogIssue]:
    """The backlog issues in the order that runner passes start them, one a pass: each issue whose
    branch is not in `taken`, the issues with the urgent label first, then the sub-issues of a plan,
    then the rest, each group oldest first."""
    waiting = [issue for issue in issues if backlog_branch(issue.number) not in taken]
    return sorted(waiting, key=lambda issue: (_backlog_group(issue), issue.created_at))


def _backlog_group(issue: BacklogIssue) -> int:
    """The place of the issue's group in the backlog line: 0 urgent, 1 a sub-issue of a plan, 2 the rest."""
    if URGENT_LABEL in issue.labels:
        return 0
    return 1 if issue.parent is not None else 2
