"""The quote check and the approval state. The quote check
tests whether the words an agent quotes are a message the human typed, and finds which message."""

import re
from collections.abc import Callable, Collection, Iterable, Sequence
from datetime import datetime, timedelta
from itertools import groupby
from pathlib import Path

from pydantic import AwareDatetime

from yesmerge.domain.human_list import BUILT_IN_ITEMS
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.approvals import (
    ApprovalRecord,
    ApprovalResolution,
    ApprovalState,
    ApprovalStateName,
    Decision,
    HumanMessage,
    IssueApproval,
    QuotedMessages,
    ResolutionKind,
    WorkItemApproval,
)
from yesmerge.models.github import Issue, IssueReference

#: How far back the quote check looks for the human's message.
QUOTE_HOURS = 24
QUOTE_WINDOW = timedelta(hours=QUOTE_HOURS)
_STATE_OF_NEWEST: dict[Decision, ApprovalStateName] = {"yes": "approved", "hold": "held"}
#: A read of one issue, from GitHub or through a cache.
type IssueRead = Callable[[IssueReference], Issue]
#: The items of the tier-human list that a yes on an issue may cover.
APPROVABLE_ITEMS = tuple(item.number for item in BUILT_IN_ITEMS if item.issue_coverage != "never")
#: The items that every yes through `yesmerge approve --issue` covers: every approvable item but 6,
#: destructive or irreversible operations, and 7, the value of a secret sent to a new place.
DEFAULT_ITEMS = tuple(item.number for item in BUILT_IN_ITEMS if item.issue_coverage == "by default")
#: The flag of `yesmerge approve --issue` that adds each item that a yes on an issue covers only when
#: the human names it, with the item's key.
NAMED_ITEM_FLAGS = {"--include-destructive": "destructive_operations", "--include-secrets": "secrets"}
_WHITESPACE = re.compile(r"\s+")


class Quote(FrozenModel):
    """The words an agent quotes as the human's message, and the time of the message when the agent
    names one with `--said-at`."""

    words: str
    said_at: AwareDatetime | None


def matching_messages(messages: Iterable[HumanMessage], quote: Quote, now: datetime) -> list[HumanMessage]:
    """The messages whose whole text equals the quote, each run of whitespace read as one space,
    said within `QUOTE_WINDOW` before `now` and not after it, and at the quote's time when it names
    one. A message of a background session is among them, so that a refusal can say that such a
    message never counts as the human's words."""
    wanted = _one_line(quote.words)
    return [
        message
        for message in messages
        if _one_line(message.words) == wanted
        and now - QUOTE_WINDOW <= message.at <= now
        and quote.said_at in (None, message.at)
    ]


def split_by_place(
    messages: Iterable[HumanMessage], checkouts: Sequence[Path], calling_session: str | None
) -> QuotedMessages:
    """The messages split by whether their place counts. A message counts when the transcript of the
    calling session holds it, whatever its folder. A message of another session counts only in a
    folder of one of the `checkouts` of the command's projects, so that an agent cannot use a yes that
    the human gave in an unrelated project. `calling_session` is None outside a Claude session."""
    counted: list[HumanMessage] = []
    elsewhere: list[HumanMessage] = []
    for message in messages:
        in_checkout = any(message.folder.is_relative_to(checkout) for checkout in checkouts)
        (counted if calling_session in message.held_by or in_checkout else elsewhere).append(message)
    return QuotedMessages(counted=tuple(counted), elsewhere=tuple(elsewhere))


def interactive_messages(messages: Iterable[HumanMessage]) -> list[HumanMessage]:
    """The messages typed in an interactive session. A message of a background session never counts
    as the human's words."""
    return [message for message in messages if message.session_kind is None]


def the_quoted_message(quoted: QuotedMessages) -> HumanMessage:
    """The one interactive message whose place counts. Several refuse, and the refusal lists each
    message's local time, which `--said-at` accepts, and its session. When the human typed the words
    only in a place that does not count, the refusal names each folder."""
    typed = interactive_messages(quoted.counted)
    if len(typed) == 1:
        return typed[0]
    if typed:
        listed = "; ".join(
            f"{message.at.astimezone().isoformat()} in session {message.session_id}" for message in typed
        )
        raise YesMergeError(f"those words are {len(typed)} messages of the human; name one with --said-at: {listed}")
    if outside := interactive_messages(quoted.elsewhere):
        folders = listed_text([str(folder) for folder in dict.fromkeys(message.folder for message in outside)])
        raise YesMergeError(
            f"the human typed those words in {folders}, outside every checkout of the command's projects; run the "
            "command in the session that holds the message, or ask the human to say the words in the session that "
            "runs the command"
        )
    if quoted.counted or quoted.elsewhere:
        raise YesMergeError(
            "those words were typed only in a background session, and a message of a background session never "
            "counts as the human's words"
        )
    raise YesMergeError(
        f"those words are no whole message that the human typed in the last {QUOTE_HOURS} hours; quote the human's "
        "message whole, and only once the human said it"
    )


def approval_state(pr: int, rows: Sequence[ApprovalRecord]) -> ApprovalState:
    """The approval state of a PR from the rows of its work item, the oldest words first. The newest
    row decides whether a yes stands."""
    yes = next((row for row in reversed(rows) if row.decision == "yes"), None)
    hold = next((row for row in reversed(rows) if row.decision == "hold"), None)
    return ApprovalState(
        pr=pr,
        state=_STATE_OF_NEWEST[rows[-1].decision] if rows else "none",
        yes=yes,
        hold=hold,
    )


def approval_states(rows: Sequence[WorkItemApproval]) -> list[ApprovalState]:
    """The approval state of each PR, from the rows of every work item, grouped by work item."""
    groups = (list(group) for _, group in groupby(rows, key=lambda row: row.work_item_id))
    return [approval_state(group[0].pr_number, group) for group in groups]


def listed_text(names: Sequence[str]) -> str:
    """The names as a list, such as `a`, or `a and b`, or `a, b and c`."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _one_line(text: str) -> str:
    """The text with each run of whitespace as one space, stripped."""
    return _WHITESPACE.sub(" ", text).strip()


def standing_yes[Row: ApprovalRecord](rows: Sequence[Row]) -> Row | None:
    """The newest row of a work item when it is a yes: a standing approval. `rows` are oldest first."""
    return rows[-1] if rows and rows[-1].decision == "yes" else None


def covering_kinds(approve_every_pr: bool) -> frozenset[ResolutionKind]:
    """The kinds of resolution whose yes covers a PR: the PR's own yes, and a yes on an issue above the
    PR unless `approve_every_pr` is true."""
    return frozenset({"own yes"} if approve_every_pr else {"own yes", "issue yes"})


def is_held(rows: Sequence[ApprovalRecord]) -> bool:
    """Whether the newest row of a work item is a hold. `rows` are oldest first."""
    return bool(rows) and rows[-1].decision == "hold"


def approvable_items() -> tuple[tuple[int, str], ...]:
    """Each approvable item with its words of the tier-human list, as a dialog labels its checkbox."""
    return tuple((item.number, item.words) for item in BUILT_IN_ITEMS if item.number in APPROVABLE_ITEMS)


def checked_items(items: Sequence[int]) -> tuple[int, ...]:
    """The items of a yes on an issue, sorted and once each. An item outside `APPROVABLE_ITEMS` raises."""
    if outside := sorted(set(items) - set(APPROVABLE_ITEMS)):
        raise YesMergeError(
            f"a yes on an issue covers only the items {', '.join(map(str, APPROVABLE_ITEMS))}, "
            f"not {', '.join(map(str, outside))}"
        )
    return tuple(sorted(set(items)))


def issue_yes_items(named: Sequence[int]) -> tuple[int, ...]:
    """The items that a yes on an issue covers: `DEFAULT_ITEMS` and each item of `named`. An item
    outside `APPROVABLE_ITEMS` raises."""
    return checked_items([*DEFAULT_ITEMS, *named])


def walked_issues(
    start: IssueReference, read_issue: IssueRead, registered: Collection[str] | None
) -> list[IssueReference]:
    """`start`, its parent, the parent's parent and so on, nearest first. The walk follows a parent into
    a repository of `registered` and stops at a parent in any other repository, at the top, and at an
    issue already walked. With `registered` None, the walk follows a parent into every repository."""
    walked = [start]
    while True:
        issue = read_issue(walked[-1])
        above = issue.parent_reference(walked[-1].repo)
        if above is None or (registered is not None and above.repo not in registered) or above in walked:
            return walked
        walked.append(above)


def approval_resolution(
    own_rows: Sequence[ApprovalRecord], issue_rows: Sequence[tuple[IssueReference, IssueApproval | None]]
) -> ApprovalResolution:
    """What decides a PR's approval, from the PR's own rows, oldest first, and the newest row of each
    walked issue, nearest first: a hold of the PR or of any walked issue, then the PR's own yes, then
    the nearest issue's yes that covers one item or more, then nothing."""
    if own_rows and own_rows[-1].decision == "hold":
        return ApprovalResolution(kind="hold", row=own_rows[-1], issue=None)
    held = next(((issue, row) for issue, row in issue_rows if row is not None and row.decision == "hold"), None)
    if held is not None:
        return ApprovalResolution(kind="hold", row=held[1], issue=held[0])
    if own_rows:
        return ApprovalResolution(kind="own yes", row=own_rows[-1], issue=None)
    yes = next(((issue, row) for issue, row in issue_rows if row is not None and row.items), None)
    if yes is not None:
        return ApprovalResolution(kind="issue yes", row=yes[1], issue=yes[0])
    return ApprovalResolution(kind="none", row=None, issue=None)


def items_text(items: Sequence[int]) -> str:
    """The items as `item 8`, `items 1, 2 and 8`, or `no item`."""
    if not items:
        return "no item"
    return f"item{'s' if len(items) > 1 else ''} {listed_text([str(item) for item in items])}"
