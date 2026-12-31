"""The quote check and the approval state."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from yesmerge.domain.approvals import (
    Quote,
    approval_resolution,
    approval_state,
    checked_items,
    covering_kinds,
    issue_yes_items,
    matching_messages,
    split_by_place,
    the_quoted_message,
    walked_issues,
)
from yesmerge.models import YesMergeError
from yesmerge.models.approvals import (
    ApprovalRecord,
    ApprovalResolution,
    Decision,
    HumanMessage,
    IssueApproval,
    QuotedMessages,
)
from yesmerge.models.github import Issue, IssueReference

NOW = datetime(2026, 9, 26, 9, 30, tzinfo=UTC)
WIDGET = Path("/src/widget")
CHECKOUTS = [WIDGET, Path("/src/worktrees/T1")]


def message(  # noqa: PLR0913
    words: str = "go ahead", minutes_ago: float = 5, folder: Path = WIDGET, kind: str | None = None
) -> HumanMessage:
    return HumanMessage(
        words=words,
        at=NOW - timedelta(minutes=minutes_ago),
        session_id="s-1",
        folder=folder,
        session_kind=kind,
        held_by=frozenset({"s-1", "s-fork"}),
    )


def found(typed: HumanMessage, quote: str = "go ahead") -> bool:
    return matching_messages([typed], Quote(words=quote, said_at=None), NOW) == [typed]


def counted(*messages: HumanMessage) -> QuotedMessages:
    return QuotedMessages(counted=messages, elsewhere=())


@pytest.mark.parametrize(
    ("quote", "matches"),
    [("go ahead", True), ("  go\nahead ", True), ("go ahead now", False), ("go", False), ("go  aheda", False)],
    ids=["equal", "whitespace", "one-word-more", "part-of-the-message", "one-word-differs"],
)
def test_a_quote_matches_a_message_whose_whole_text_equals_it(quote: str, matches: bool) -> None:
    assert found(message(), quote) == matches


@pytest.mark.parametrize(
    ("typed", "matches"),
    [
        (message(minutes_ago=24 * 60), True),
        (message(minutes_ago=24 * 60 + 1), False),
        (message(minutes_ago=-1), False),
    ],
    ids=["24-hours-ago", "older", "in-the-future"],
)
def test_a_message_matches_within_24_hours(typed: HumanMessage, matches: bool) -> None:
    assert found(typed) == matches


@pytest.mark.parametrize(
    ("folder", "calling_session", "counts"),
    [
        (WIDGET / "docs", "s-other", True),
        (Path("/src/worktrees/T1"), None, True),
        (Path("/src/widget-copy"), "s-other", False),
        (Path("/src"), "s-other", False),
        (Path("/src"), None, False),
        (Path("/src"), "s-1", True),
        (Path("/src"), "s-fork", True),
    ],
    ids=[
        "a-folder-of-a-checkout",
        "a-worktree",
        "a-sibling",
        "a-parent",
        "a-parent-outside-a-session",
        "a-parent-in-the-calling-session",
        "a-parent-in-the-first-session-of-the-calling-fork",
    ],
)
def test_a_message_counts_in_the_calling_session_or_in_a_checkout_of_the_project(
    folder: Path, calling_session: str | None, counts: bool
) -> None:
    typed = message(folder=folder)
    expected = (
        QuotedMessages(counted=(typed,), elsewhere=()) if counts else QuotedMessages(counted=(), elsewhere=(typed,))
    )
    assert split_by_place([typed], CHECKOUTS, calling_session) == expected


def test_several_messages_refuse_and_the_time_the_refusal_prints_picks_one(jerusalem_time: None) -> None:
    earlier, later = message(minutes_ago=30), message(minutes_ago=2)
    with pytest.raises(
        YesMergeError, match="those words are 2 messages of the human; name one with --said-at"
    ) as refusal:
        the_quoted_message(counted(earlier, later))
    printed = re.findall(r"(\S+) in session s-1", str(refusal.value))
    assert printed == ["2026-09-26T12:00:00+03:00", "2026-09-26T12:28:00+03:00"]
    quote = Quote(words="go ahead", said_at=datetime.fromisoformat(printed[1]))
    assert the_quoted_message(counted(*matching_messages([earlier, later], quote, NOW))) == later


def test_a_message_of_a_background_session_never_counts() -> None:
    background = message(kind="bg")
    with pytest.raises(YesMergeError, match="only in a background session.*never counts as the human's words"):
        the_quoted_message(counted(background))
    with pytest.raises(YesMergeError, match="only in a background session"):
        the_quoted_message(QuotedMessages(counted=(), elsewhere=(background,)))
    assert the_quoted_message(counted(background, message())) == message()


def test_words_that_match_no_message_refuse() -> None:
    with pytest.raises(YesMergeError, match="those words are no whole message that the human typed"):
        the_quoted_message(counted())


def test_words_typed_only_elsewhere_refuse_and_the_refusal_names_each_folder_once() -> None:
    outside = [message(folder=Path(folder), minutes_ago=ago) for folder, ago in (("/a", 3), ("/a", 2), ("/b", 1))]
    named = re.escape(f"typed those words in {Path('/a')} and {Path('/b')}, outside every")
    with pytest.raises(YesMergeError, match=named):
        the_quoted_message(QuotedMessages(counted=(message(kind="bg"),), elsewhere=tuple(outside)))
    assert the_quoted_message(QuotedMessages(counted=(message(),), elsewhere=tuple(outside))) == message()


def row(decision: Decision, minute: int) -> ApprovalRecord:
    return ApprovalRecord(
        work_item_id=1,
        decision=decision,
        said_at=NOW + timedelta(minutes=minute),
        words=f"{decision} {minute}",
        said_in_session="s-1",
        head_sha="abc" if decision == "yes" else None,
        recorded_at=NOW + timedelta(minutes=minute),
    )


@pytest.mark.parametrize(
    ("rows", "state", "yes_minute", "hold_minute"),
    [
        ([], "none", None, None),
        ([row("yes", 1)], "approved", 1, None),
        ([row("yes", 1), row("yes", 2), row("hold", 3)], "held", 2, 3),
        ([row("hold", 1), row("yes", 2)], "approved", 2, 1),
    ],
    ids=["no-row", "a-yes", "held-after-two-yeses", "a-yes-after-a-hold"],
)
def test_the_newest_row_decides_the_state(  # noqa: PLR0913
    rows: list[ApprovalRecord], state: str, yes_minute: int | None, hold_minute: int | None
) -> None:
    shown = approval_state(7, rows)
    assert (shown.pr, shown.state) == (7, state)
    assert (shown.yes and shown.yes.words) == (yes_minute and f"yes {yes_minute}")
    assert (shown.hold and shown.hold.words) == (hold_minute and f"hold {hold_minute}")


def _issue(parent: int | None = None, outside: IssueReference | None = None) -> Issue:
    return Issue(
        title="t",
        body="",
        created_at=datetime(2026, 11, 1, tzinfo=UTC),
        labels=(),
        state="open",
        pull_request=False,
        closing=None,
        closed_at=None,
        parent=parent,
        outside_parent=outside,
        author="acme",
        author_role="OWNER",
    )


def _reference(text: str) -> IssueReference:
    repo, number = text.split("#")
    return IssueReference(repo=repo, number=int(number))


@pytest.mark.parametrize(
    ("issues", "walked"),
    [
        ({"a/x#3": _issue(2), "a/x#2": _issue(outside=_reference("b/y#9")), "b/y#9": _issue()}, ["a/x#3", "a/x#2", "b/y#9"]),
        ({"a/x#3": _issue(outside=_reference("c/z#1"))}, ["a/x#3"]),
        ({"a/x#3": _issue(2), "a/x#2": _issue(3)}, ["a/x#3", "a/x#2"]),
    ],
    ids=["across-two-repositories", "stops-at-an-unregistered-repository", "stops-at-a-loop"],
)  # fmt: skip
def test_the_walk_climbs_the_parents_of_registered_repositories(issues: dict[str, Issue], walked: list[str]) -> None:
    found = walked_issues(_reference("a/x#3"), lambda reference: issues[str(reference)], {"a/x", "b/y"})
    assert [str(reference) for reference in found] == walked


def _own(decision: Decision) -> ApprovalRecord:
    return ApprovalRecord(
        said_at=datetime(2026, 11, 1, tzinfo=UTC),
        words="w",
        said_in_session="s",
        work_item_id=1,
        decision=decision,
        head_sha="abc" if decision == "yes" else None,
        recorded_at=datetime(2026, 11, 1, tzinfo=UTC),
    )


def _on_issue(decision: Decision, items: tuple[int, ...] = (8,)) -> IssueApproval:
    return IssueApproval(
        id=1,
        said_at=datetime(2026, 11, 1, tzinfo=UTC),
        words="",
        said_in_session="",
        project_id=1,
        issue_number=1,
        decision=decision,
        items=items if decision == "yes" else (),
        source="dashboard",
        recorded_at=datetime(2026, 11, 1, tzinfo=UTC),
    )


NEAR, FAR = _reference("a/x#2"), _reference("a/x#1")


@pytest.mark.parametrize(
    ("own", "issue_rows", "kind", "issue"),
    [
        ([_own("yes"), _own("hold")], [(NEAR, _on_issue("yes"))], "hold", None),
        ([_own("yes")], [(NEAR, None), (FAR, _on_issue("hold"))], "hold", FAR),
        ([_own("yes")], [(NEAR, _on_issue("yes"))], "own yes", None),
        ([], [(NEAR, _on_issue("yes", ())), (FAR, _on_issue("yes"))], "issue yes", FAR),
        ([], [(NEAR, _on_issue("yes")), (FAR, _on_issue("yes"))], "issue yes", NEAR),
        ([], [(NEAR, None)], "none", None),
    ],
    ids=["own-hold", "issue-hold-beats-own-yes", "own-yes", "empty-yes-passes-on", "nearest-yes", "none"],
)  # fmt: skip
def test_the_resolution_takes_a_hold_then_the_own_yes_then_the_nearest_issue_yes(  # noqa: PLR0913
    own: list[ApprovalRecord],
    issue_rows: list[tuple[IssueReference, IssueApproval | None]],
    kind: str,
    issue: IssueReference | None,
) -> None:
    resolution = approval_resolution(own, issue_rows)
    assert (resolution.kind, resolution.issue) == (kind, issue)


def test_the_items_of_a_yes_are_approvable_sorted_and_once_each() -> None:
    assert checked_items([8, 1, 8]) == (1, 8)
    assert checked_items([]) == ()
    with pytest.raises(YesMergeError, match="not 4, 9"):
        checked_items([9, 4, 1])


@pytest.mark.parametrize(
    ("named", "covered"),
    [
        ([], (1, 2, 3, 5, 8, 11)),
        ([7], (1, 2, 3, 5, 7, 8, 11)),
        ([6, 8, 6], (1, 2, 3, 5, 6, 8, 11)),
    ],
)
def test_a_yes_on_an_issue_adds_the_named_items_to_the_default_items(
    named: list[int], covered: tuple[int, ...]
) -> None:
    assert issue_yes_items(named) == covered


def test_a_yes_on_an_issue_refuses_an_item_that_it_never_covers() -> None:
    with pytest.raises(YesMergeError, match="not 4"):
        issue_yes_items([4, 6])


@pytest.mark.parametrize(
    ("kind", "row", "issue"),
    [("hold", None, None), ("own yes", None, None), ("issue yes", _own("yes"), NEAR), ("none", _own("yes"), None)],
    ids=["hold-without-a-row", "own-yes-without-a-row", "issue-yes-with-a-pr-row", "none-with-a-row"],
)
def test_a_resolution_refuses_a_row_that_does_not_fit_its_kind(
    kind: str, row: ApprovalRecord | None, issue: IssueReference | None
) -> None:
    with pytest.raises(ValidationError, match="carries the row"):
        ApprovalResolution.model_validate({"kind": kind, "row": row, "issue": issue})


@pytest.mark.parametrize(
    ("approve_every_pr", "kinds"), [(False, {"own yes", "issue yes"}), (True, {"own yes"})], ids=["off", "on"]
)
def test_a_yes_on_an_issue_covers_a_pr_only_while_approve_every_pr_is_false(
    approve_every_pr: bool, kinds: set[str]
) -> None:
    assert covering_kinds(approve_every_pr) == kinds
