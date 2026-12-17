"""The reader of the escape line and the reason a PR is a repair PR."""

from collections.abc import Sequence
from datetime import UTC, datetime

import pytest

from yesmerge.domain.escapes import (
    FORMS,
    EscapeProblem,
    RepairFacts,
    escape_line_of,
    read_escape_line,
    repair_reason,
    review_class_words,
)
from yesmerge.models.escapes import CAUSES, FINDING_CLASSES, REVIEW_CLASSES, Cause, EscapeLine, ReviewClass
from yesmerge.models.github import NO_SUB_ISSUES, BacklogIssue

NOW = datetime(2026, 10, 10, 9, 0, tzinfo=UTC)
INTAKE = 'Tier: auto — criterion 1: "a bug with a confirmed cause"'
CAUSED = "Escape. Introduced by PR 366. Should have been caught by stage D. Review missed. Cause failure-path."
#: A review comment on causing PR 366.
FINDING = "https://github.com/acme/widget/pull/366#discussion_r4469614626"


def caused(cause: Cause, note: str | None = None) -> EscapeLine:
    return EscapeLine(introduced_pr=366, stage="D", cause=cause, cause_note=note, review_class="missed")


def body(*lines: str) -> str:
    return "\n".join((INTAKE, "", *lines, "", "What the PR repairs."))


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (CAUSED, caused("failure-path")),
        ("Escape. None.", EscapeLine()),
        (
            "Escape. Introduced by PR #366. Should have been caught by stage D. Review missed. Cause failure-path.",
            caused("failure-path"),
        ),
        (
            "  escape.  introduced by  PR #366.   Should have been caught by stage d. Review missed.  cause No-Test.  ",
            caused("no-test"),
        ),
        (
            "Escape. Introduced by PR 366. Should have been caught by stage D. Review missed. Cause other: the tool's cache, see #12.",
            caused("other", "the tool's cache, see #12"),
        ),
        (
            "Escape. Introduced by PR acme/gadget#12. Should have been caught by stage D. Review missed. Cause no-test.",
            EscapeLine(introduced_other_repo_pr="acme/gadget#12", stage="D", cause="no-test", review_class="missed"),
        ),
    ],
    ids=["caused", "none", "hash-before-the-number", "small-letters-and-spaces", "other-with-text", "other-repository"],
)
def test_the_reader_parses_both_forms(line: str, expected: EscapeLine) -> None:
    assert read_escape_line(body(line)) == expected


@pytest.mark.parametrize("cause", CAUSES)
def test_the_reader_reads_each_of_the_six_causes(cause: Cause) -> None:
    note = "the tool's cache" if cause == "other" else None
    text = f"{cause}: {note}" if note else cause
    line = f"Escape. Introduced by PR 366. Should have been caught by stage D. Review missed. Cause {text}."
    assert read_escape_line(body(line)) == caused(cause, note)


@pytest.mark.parametrize("review_class", REVIEW_CLASSES)
def test_the_reader_reads_each_of_the_six_review_classes(review_class: ReviewClass) -> None:
    finding = FINDING if review_class in FINDING_CLASSES else None
    text = f"{review_class} {finding}" if finding else review_class
    line = f"Escape. Introduced by PR 366. Should have been caught by stage D. Review {text}. Cause no-test."
    expected = caused("no-test").model_copy(update={"review_class": review_class, "finding_url": finding})
    assert read_escape_line(body(line)) == expected


def test_the_reader_reads_a_finding_on_a_causing_pr_of_another_repository() -> None:
    finding = "https://github.com/Acme/Gadget/pull/12#issuecomment-7"
    line = (
        f"Escape. Introduced by PR acme/gadget#12. Should have been caught by stage E. Review declined {finding}. "
        "Cause failure-path."
    )
    assert read_escape_line(body(line)) == EscapeLine(
        introduced_other_repo_pr="acme/gadget#12",
        stage="E",
        cause="failure-path",
        review_class="declined",
        finding_url=finding,
    )


@pytest.mark.parametrize(
    ("line", "words"),
    [
        (caused("no-test"), "missed"),
        (
            caused("no-test").model_copy(update={"review_class": "declined", "finding_url": FINDING}),
            f"declined {FINDING}",
        ),
        (EscapeLine(introduced_pr=366, stage="D", cause="no-test"), "not recorded"),
    ],
    ids=["class", "class-with-finding", "row-before-the-review-class"],
)
def test_the_review_class_words_name_the_class_the_finding_or_a_row_without_a_class(
    line: EscapeLine, words: str
) -> None:
    assert review_class_words(line) == words


def caused_line(review: str, pr: str = "366") -> str:
    """A line of causing PR `pr`, cause no-test, with `review` after the word Review."""
    return f"Escape. Introduced by PR {pr}. Should have been caught by stage D. Review {review}. Cause no-test."


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        (
            "Escape. Introduced by PR 366. Should have been caught by stage D. Cause no-test.",
            "the line names no review class",
        ),
        (
            caused_line("lucky"),
            "the review class is one of none, declined, fix-incomplete, fix-caused, unseen, missed, not `lucky`",
        ),
        (caused_line(f"missed {FINDING}"), "the review class missed takes no URL; only declined and fix-incomplete do"),
        (caused_line("declined"), "the review class declined takes the URL of a comment on the causing PR"),
        (
            caused_line("fix-incomplete https://github.com/acme/widget/pull/366"),
            "the review class fix-incomplete takes the URL of a comment on the causing PR",
        ),
        (
            caused_line("declined https://github.com/acme/widget/pull/402#discussion_r9"),
            "the URL `https://github.com/acme/widget/pull/402#discussion_r9` names a comment on another PR than "
            "the causing PR",
        ),
        (
            caused_line(f"declined {FINDING}", pr="acme/gadget#366"),
            f"the URL `{FINDING}` names a comment on another PR than the causing PR",
        ),
    ],
    ids=[
        "no-review-class",
        "unknown-class",
        "url-on-a-class-without-a-finding",
        "finding-class-without-url",
        "url-of-the-pr-not-a-comment",
        "comment-on-another-pr",
        "comment-of-another-repository",
    ],
)
def test_a_review_class_that_does_not_parse_is_a_problem(line: str, problem: str) -> None:
    answer = read_escape_line(body(line))
    assert isinstance(answer, EscapeProblem)
    assert answer.words == f"{problem}; the escape line reads {FORMS}"


@pytest.mark.parametrize(
    ("lines", "problem"),
    [
        (
            ("Escape. Introduced by PR 366. Should have been caught by stage D. Review missed. Cause other.",),
            "the cause `other` takes a colon and a text of 1 to 200 characters",
        ),
        (
            (
                f"Escape. Introduced by PR 366. Should have been caught by stage D. Review missed. Cause other: {'x' * 201}.",
            ),
            "the cause `other` takes a colon and a text of 1 to 200 characters",
        ),
        (
            (
                "Escape. Introduced by PR 366. Should have been caught by stage D. Review missed. Cause no-test: the case was rare.",
            ),
            "the cause no-test takes no text; only the cause `other` does",
        ),
        (
            ("Escape. Introduced by PR 366. Should have been caught by stage D. Review missed. Cause luck.",),
            "the cause is one of requirement, environment, failure-path, no-test, weak-test, other, the first that "
            "applies, not `luck`",
        ),
        (
            (
                "Escape. Introduced by PR 366. Should have been caught by stage D. Review missed. Cause no-test, weak-test.",
            ),
            "the cause is one of requirement, environment, failure-path, no-test, weak-test, other, the first that "
            "applies, not `no-test, weak-test`",
        ),
        (
            ("Escape. Introduced by PR 366. Should have been caught by stage H. Review missed. Cause no-test.",),
            "the stage is one letter from A to G, not `H`",
        ),
        (
            ("Escape. Introduced by PR #0. Should have been caught by stage D. Review missed. Cause no-test.",),
            "the PR is `#<n>` of this repository or `<owner>/<repo>#<n>` of another, not `#0`",
        ),
        (
            (
                "Escape. Introduced by PR acme/gadget#0. Should have been caught by stage D. Review missed. Cause no-test.",
            ),
            "the PR is `#<n>` of this repository or `<owner>/<repo>#<n>` of another, not `acme/gadget#0`",
        ),
        (("Escape.",), "`Escape.` reads as neither form"),
        (("Escape. None",), "`Escape. None` reads as neither form"),
        (
            ("Escape. Introduced by PR 366. Should have been caught by stage D. Review missed. Cause no-test",),
            "`Escape. Introduced by PR 366. Should have been caught by stage D. Review missed. Cause no-test` reads as neither form",
        ),
        (("Escape. None.", CAUSED), "the body holds 2 lines that start with `Escape.`, and a PR has one"),
    ],
    ids=[
        "other-without-text",
        "other-with-a-long-text",
        "text-on-a-cause-that-takes-none",
        "unknown-cause",
        "two-causes",
        "stage-outside-a-to-g",
        "pr-zero",
        "other-repository-pr-zero",
        "nothing-after-escape",
        "none-without-the-final-period",
        "caused-without-the-final-period",
        "two-escape-lines",
    ],
)
def test_a_line_that_does_not_parse_is_a_problem_that_prints_both_forms(lines: Sequence[str], problem: str) -> None:
    answer = read_escape_line(body(*lines))
    assert isinstance(answer, EscapeProblem)
    assert answer.words.startswith(problem)
    assert answer.words.endswith(f"; the escape line reads {FORMS}")


def test_a_body_without_an_escape_line_has_none() -> None:
    assert read_escape_line(body("The escape of the quote is fixed.")) is None


def test_a_line_that_names_the_pr_itself_is_a_problem() -> None:
    assert escape_line_of(body(CAUSED), 366) == EscapeProblem(
        "the line names the PR itself, and a PR cannot have caused the defect that the PR repairs"
    )
    assert escape_line_of(body(CAUSED), 402) == caused("failure-path")


def issue(number: int, *labels: str) -> BacklogIssue:
    return BacklogIssue(
        number=number,
        title="a defect",
        body="",
        labels=("backlog", *labels),
        created_at=NOW,
        parent=None,
        sub_issues=NO_SUB_ISSUES,
        author="acme",
        author_role="OWNER",
    )


@pytest.mark.parametrize(
    ("labels", "reason"),
    [
        (("escape",), "backlog issue 402 carries the label escape"),
        (("log-error",), "backlog issue 402 carries the label log-error"),
        (("bug",), None),
    ],
    ids=["escape", "log-error", "neither"],
)
def test_a_backlog_branch_is_a_repair_pr_by_the_label_of_its_issue(labels: tuple[str, ...], reason: str | None) -> None:
    facts = RepairFacts(
        branch="backlog/402",
        read_issues=lambda: [issue(401, "escape"), issue(402, *labels)],
    )
    assert repair_reason(facts) == reason


def test_an_issue_outside_the_list_and_another_branch_make_no_repair_pr() -> None:
    def no_read() -> list[BacklogIssue]:
        raise AssertionError("a branch that is not backlog/<n> reads no issue")

    assert repair_reason(RepairFacts("backlog/403", lambda: [issue(402, "escape")])) is None
    assert repair_reason(RepairFacts("escape-line/T1", no_read)) is None
