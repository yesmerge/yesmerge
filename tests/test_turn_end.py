"""`domain.turn_end`: the six-form match of a turn-end line and the Stop hook's verdict on a turn's end."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import pytest

from yesmerge.domain.turn_end import (
    BARE_STOP_REASON,
    DEAD_LINK_REASON,
    NO_TURN_END_LINE_REASON,
    STALLED_WAIT_REASON,
    STDIN_READER_REASON,
    TURN_END_TABLE,
    YES_ARRIVED_REASON,
    StopVerdict,
    TurnEndLine,
    approval_pr,
    last_turn_end_line,
    newest_turn_end_line,
    standing_turn_end_line,
    stop_verdict,
    turn_end_line,
    waited_job,
    without_turn_end_line,
)
from yesmerge.models import ResponseText

AT = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
LATER = AT + timedelta(minutes=5)
CYCLE_STANDARD = Path(__file__).parents[1] / "src" / "yesmerge" / "standards" / "cycle-standards.md"
#: One row of the turn-end table of *Stops and the turn-end line*, such as
#: "| `GATE: hold` | the human asked you to stop, to wait or to hold |".
_TABLE_ROW = re.compile(r"^\| `([^`]+)` \| (.+) \|$", re.MULTILINE)


@pytest.mark.parametrize(
    ("responses", "newest", "last"),
    [
        (
            [ResponseText(text="Merged.\nGATE: done", at=AT, last_response=True)],
            TurnEndLine(line="GATE: done", text="Merged.\nGATE: done", at=AT, last_response=True),
            "GATE: done",
        ),
        (
            [
                ResponseText(text="GATE: waiting CI", at=AT, last_response=False),
                ResponseText(text="Reading the log.", at=LATER, last_response=True),
            ],
            TurnEndLine(line="GATE: waiting CI", text="GATE: waiting CI", at=AT, last_response=False),
            None,
        ),
        (
            [ResponseText(text="GATE: done", at=AT, last_response=False)],
            TurnEndLine(line="GATE: done", text="GATE: done", at=AT, last_response=False),
            None,
        ),
        ([ResponseText(text="No turn-end line here.", at=AT, last_response=True)], None, None),
        ([], None, None),
    ],
    ids=[
        "the-last-response",
        "an-earlier-response",
        "the-newest-response-was-refused",
        "no-turn-end-line",
        "no-response",
    ],
)
def test_the_newest_turn_end_line_and_the_last_turn_end_line_of_the_responses(
    responses: list[ResponseText], newest: TurnEndLine | None, last: str | None
) -> None:
    assert newest_turn_end_line(responses) == newest
    assert last_turn_end_line(responses) == last


#: A later time than `LATER`.
LATEST = LATER + timedelta(minutes=5)
REPLY = "Yes, it covers both.\nGATE: reply"


@pytest.mark.parametrize(
    ("earlier", "later", "standing"),
    [
        (["Brief.\nGATE: approval #9"], [REPLY], "GATE: approval #9"),
        (["Brief.\nGATE: decision"], [REPLY, REPLY], "GATE: decision"),
        (["Held.\nGATE: hold"], [REPLY], "GATE: hold"),
        (["Merged.\nGATE: done"], [REPLY], "GATE: reply"),
        (["GATE: waiting CI"], [REPLY], "GATE: reply"),
        ([], [REPLY], "GATE: reply"),
        ([REPLY], ["Brief.\nGATE: approval #9"], "GATE: approval #9"),
    ],
    ids=[
        "a-reply-keeps-an-approval",
        "replies-keep-a-decision",
        "a-reply-keeps-a-hold",
        "a-reply-after-done",
        "a-reply-after-a-wait",
        "a-reply-alone",
        "an-approval-after-a-reply",
    ],
)
def test_a_reply_keeps_an_earlier_stop_for_the_human_standing(
    earlier: list[str], later: list[str], standing: str
) -> None:
    """The kept stop keeps its text, and takes `last_response` from the newest turn-end line: true when
    the session rests after it, and false in a later turn."""
    ended = [
        *(ResponseText(text=text, at=AT, last_response=False) for text in earlier),
        *(ResponseText(text=text, at=LATER, last_response=False) for text in later),
    ]
    resting = [*ended[:-1], ended[-1].model_copy(update={"last_response": True})]
    in_a_turn = [*ended, ResponseText(text="Reading the log.", at=LATEST, last_response=True)]
    for responses, last_response in ((resting, True), (in_a_turn, False)):
        found = standing_turn_end_line(responses)
        assert found is not None
        assert (found.line, found.text.endswith(standing), found.last_response) == (standing, True, last_response)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Merged.\n\n  GATE: done  \n\n", "GATE: done"),
        ("Brief.\nGATE: approval #725", "GATE: approval #725"),
        ("Brief.\nGATE: approval [#725](https://github.com/acme/wid.get/pull/725)", "GATE: approval #725"),
        ("Brief.\nGATE: decision", "GATE: decision"),
        ("GATE: hold", "GATE: hold"),
        ("Yes, the hook reads it.\nGATE: reply", "GATE: reply"),
        ("GATE: waiting for the review round", "GATE: waiting for the review round"),
        ("GATE: done\nOne more thing.", None),
        ("The next line says GATE: done", None),
        ("GATE: done.", None),
        ("GATE: approval #", None),
        ("GATE: approval 725", None),
        ("GATE: approval [#725](https://github.com/acme/widget/pull/72)", None),
        ("GATE: approval [#725](https://github.com/acme/widget/issues/725)", None),
        ("GATE: approval [#725](pull/725)", None),
        ("GATE: waiting", None),
        ("GATE: waiting  twice spaced", None),
        ("GATE: continuing", None),
        ("gate: done", None),
        ("", None),
    ],
    ids=[
        "indented-with-blank-lines-after",
        "approval",
        "approval-with-a-link",
        "decision",
        "hold",
        "reply",
        "waiting",
        "text-after-the-gate",
        "gate-inside-a-line",
        "done-with-a-full-stop",
        "approval-without-a-number",
        "approval-without-the-hash",
        "approval-linked-to-another-pr",
        "approval-linked-to-an-issue",
        "approval-linked-to-no-address",
        "waiting-on-nothing",
        "waiting-on-a-space",
        "a-seventh-form",
        "lower-case",
        "empty",
    ],
)
def test_the_turn_end_line_is_the_last_non_blank_line_in_one_of_the_six_forms(
    message: str, expected: str | None
) -> None:
    assert turn_end_line(message) == expected


def test_the_turn_end_table_of_the_cycle_standard_holds_the_rows_of_the_code() -> None:
    text = CYCLE_STANDARD.read_text(encoding="utf-8")
    table = text.split("| Turn-end line | End the turn with this line when |\n|---|---|\n", 1)[1].split("\n\n", 1)[0]
    rows = tuple(_TABLE_ROW.findall(table))
    assert len(rows) == len(table.splitlines()), "a row of the table does not match _TABLE_ROW"
    assert rows == TURN_END_TABLE


@pytest.mark.parametrize(("declaration", "meaning"), TURN_END_TABLE)
def test_each_declaration_of_the_table_is_a_turn_end_line(declaration: str, meaning: str) -> None:
    line = declaration.replace("<pr>", "725").replace("<the job that still runs>", "CI")
    line = line.replace("<owner>", "acme").replace("<repo>", "widget")
    expected = "GATE: approval #725" if line.startswith("GATE: approval") else line
    assert turn_end_line(f"Report.\n{line}") == expected, meaning


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Report.\nANSWER: keep\n\nGATE: done\n", "Report.\nANSWER: keep\n"),
        ("Report.\nANSWER: keep", "Report.\nANSWER: keep"),
        ("Report.\nGATE: done\nANSWER: keep", "Report.\nGATE: done\nANSWER: keep"),
        ("GATE: done", ""),
        ("Brief.\n\nGATE: approval [#7](https://github.com/acme/widget/pull/7)", "Brief.\n"),
    ],
    ids=[
        "turn-end-line-last",
        "no-turn-end-line",
        "turn-end-line-not-last",
        "turn-end-line-only",
        "linked-approval-line-last",
    ],
)
def test_without_turn_end_line_drops_only_a_last_turn_end_line(message: str, expected: str) -> None:
    assert without_turn_end_line(message) == expected


@pytest.mark.parametrize(
    ("line", "expected"), [("GATE: approval #725", 725), ("GATE: decision", None), ("GATE: waiting #725", None)]
)
def test_the_pr_of_an_approval_line(line: str, expected: int | None) -> None:
    assert approval_pr(line) == expected


def verdict(verdict: Literal["allow", "would-block", "block"], line: str | None, reason: str = "") -> StopVerdict:
    return StopVerdict(verdict=verdict, turn_end_line=line, reason=reason)


APPROVAL = "GATE: approval #725"
WAITING = "GATE: waiting for T9's merge"


@pytest.mark.parametrize(
    ("message", "mode", "stalled_wait", "expected"),
    [
        (f"The brief.\n\n{APPROVAL}", "advisory", False, verdict("allow", APPROVAL)),
        (f"\n  {APPROVAL}  \n", "advisory", False, verdict("block", APPROVAL, BARE_STOP_REASON)),
        ("GATE: decision", "blocking", False, verdict("block", "GATE: decision", BARE_STOP_REASON)),
        ("GATE: hold", "advisory", False, verdict("allow", "GATE: hold")),
        ("GATE: reply", "blocking", False, verdict("allow", "GATE: reply")),
        ("GATE: done", "blocking", False, verdict("allow", "GATE: done")),
        ("Continuing…", "advisory", False, verdict("would-block", None, NO_TURN_END_LINE_REASON)),
        ("Continuing…", "blocking", False, verdict("block", None, NO_TURN_END_LINE_REASON)),
        (WAITING, "advisory", False, verdict("allow", WAITING)),
        (WAITING, "advisory", True, verdict("would-block", WAITING, STALLED_WAIT_REASON)),
        (WAITING, "blocking", True, verdict("block", WAITING, STALLED_WAIT_REASON)),
    ],
    ids=[
        "approval-with-a-brief",
        "bare-approval-in-advisory-mode",
        "bare-decision-in-blocking-mode",
        "a-bare-hold-needs-no-brief",
        "a-bare-reply-needs-no-brief",
        "done",
        "no-turn-end-line-in-advisory-mode",
        "no-turn-end-line-in-blocking-mode",
        "waiting-on-a-job",
        "stalled-wait-in-advisory-mode",
        "stalled-wait-in-blocking-mode",
    ],
)
def test_the_verdict_on_a_turn_end(  # noqa: PLR0913
    message: str, mode: Literal["advisory", "blocking"], stalled_wait: bool, expected: StopVerdict
) -> None:
    assert (
        stop_verdict(
            message,
            mode,
            stalled_wait=stalled_wait,
            stdin_reader=False,
            dead_link=False,
            yes_arrived=False,
            refused_once=False,
            refused_for_the_yes=False,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("mode", "stalled_wait", "dead_link", "refused_once", "expected"),
    [
        ("blocking", False, False, False, verdict("block", WAITING, STDIN_READER_REASON)),
        ("advisory", False, False, False, verdict("would-block", WAITING, STDIN_READER_REASON)),
        ("blocking", False, False, True, verdict("would-block", WAITING, STDIN_READER_REASON)),
        ("blocking", True, False, False, verdict("block", WAITING, STDIN_READER_REASON)),
        ("blocking", False, True, False, verdict("block", WAITING, STDIN_READER_REASON)),
    ],
    ids=["blocking-mode", "advisory-mode", "after-a-refusal", "before-a-stalled-wait", "before-a-dead-link"],
)
def test_a_stdin_reader_refuses_a_waiting_turn(  # noqa: PLR0913 -- one model of the case would hide the values that each case sets
    mode: Literal["advisory", "blocking"],
    stalled_wait: bool,
    dead_link: bool,
    refused_once: bool,
    expected: StopVerdict,
) -> None:
    assert (
        stop_verdict(
            WAITING,
            mode,
            stalled_wait=stalled_wait,
            stdin_reader=True,
            dead_link=dead_link,
            yes_arrived=False,
            refused_once=refused_once,
            refused_for_the_yes=False,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("message", "mode", "expected"),
    [
        (f"The brief.\n\n{APPROVAL}", "blocking", verdict("block", APPROVAL, DEAD_LINK_REASON)),
        ("Merged.\nGATE: done", "advisory", verdict("would-block", "GATE: done", DEAD_LINK_REASON)),
        (APPROVAL, "blocking", verdict("block", APPROVAL, BARE_STOP_REASON)),
        ("Continuing…", "blocking", verdict("block", None, NO_TURN_END_LINE_REASON)),
    ],
    ids=["blocking-mode", "advisory-mode", "a-bare-stop-comes-first", "a-missing-turn-end-line-comes-first"],
)
def test_a_dead_link_refuses_a_turn_end_that_is_otherwise_allowed(
    message: str, mode: Literal["advisory", "blocking"], expected: StopVerdict
) -> None:
    assert (
        stop_verdict(
            message,
            mode,
            stalled_wait=False,
            stdin_reader=False,
            dead_link=True,
            yes_arrived=False,
            refused_once=False,
            refused_for_the_yes=False,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("message", "stalled_wait", "dead_link", "expected"),
    [
        ("GATE: decision", False, False, verdict("would-block", "GATE: decision", BARE_STOP_REASON)),
        ("Continuing…", False, False, verdict("would-block", None, NO_TURN_END_LINE_REASON)),
        (WAITING, True, False, verdict("would-block", WAITING, STALLED_WAIT_REASON)),
        ("Merged.\nGATE: done", False, True, verdict("would-block", "GATE: done", DEAD_LINK_REASON)),
        ("GATE: done", False, False, verdict("allow", "GATE: done")),
    ],
    ids=["bare-decision", "no-turn-end-line", "stalled-wait", "dead-link", "done"],
)
def test_a_turn_end_that_went_on_after_a_refusal_is_not_refused_again(  # noqa: PLR0913 -- one model of the case would hide the values that each case sets
    message: str, stalled_wait: bool, dead_link: bool, expected: StopVerdict
) -> None:
    assert (
        stop_verdict(
            message,
            "blocking",
            stalled_wait=stalled_wait,
            stdin_reader=False,
            dead_link=dead_link,
            yes_arrived=False,
            refused_once=True,
            refused_for_the_yes=False,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("message", "mode", "refused", "expected"),
    [
        (f"The brief.\n\n{APPROVAL}", "advisory", (False, False), verdict("block", APPROVAL, YES_ARRIVED_REASON)),
        (f"The brief.\n\n{APPROVAL}", "blocking", (False, False), verdict("block", APPROVAL, YES_ARRIVED_REASON)),
        (f"The brief.\n\n{APPROVAL}", "blocking", (True, False), verdict("block", APPROVAL, YES_ARRIVED_REASON)),
        (
            f"The brief.\n\n{APPROVAL}",
            "blocking",
            (True, True),
            verdict("would-block", APPROVAL, YES_ARRIVED_REASON),
        ),
        (APPROVAL, "blocking", (False, False), verdict("block", APPROVAL, BARE_STOP_REASON)),
        (
            "Left to the session of the yes.\n\nGATE: done",
            "advisory",
            (False, False),
            verdict("block", "GATE: done", YES_ARRIVED_REASON),
        ),
        ("The brief.\n\nGATE: decision", "blocking", (False, False), verdict("allow", "GATE: decision")),
        ("Answered.\n\nGATE: reply", "blocking", (False, False), verdict("allow", "GATE: reply")),
    ],
    ids=[
        "advisory-mode",
        "blocking-mode",
        "after-a-refusal-for-another-reason",
        "after-a-refusal-for-the-yes",
        "a-bare-stop-comes-first",
        "a-done-line",
        "a-decision-line",
        "a-reply-line",
    ],
)
def test_a_yes_that_arrived_refuses_the_approval_or_done_stop_in_both_modes(  # noqa: PLR0913 -- one model of the case would hide the values that each case sets
    message: str, mode: Literal["advisory", "blocking"], refused: tuple[bool, bool], expected: StopVerdict
) -> None:
    """`refused` holds whether the turn went on after a refusal, and whether that refusal was for the
    arrived yes."""
    refused_once, refused_for_the_yes = refused
    assert (
        stop_verdict(
            message,
            mode,
            stalled_wait=False,
            stdin_reader=False,
            dead_link=False,
            yes_arrived=True,
            refused_once=refused_once,
            refused_for_the_yes=refused_for_the_yes,
        )
        == expected
    )


@pytest.mark.parametrize(
    "line", ["GATE: waiting for the full test suite", "GATE: waiting the full test suite"], ids=["for", "no-for"]
)
def test_the_waited_job_drops_the_prefix_and_a_leading_for(line: str) -> None:
    assert waited_job(line) == "the full test suite"
