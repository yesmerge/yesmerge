"""The turn-end line of a turn and the Stop hook's verdict on the turn's end. The readers of a
transcript's responses and the Stop hook read a turn-end line through the same match."""

import re
from collections.abc import Sequence
from typing import Literal, TypeGuard

from yesmerge.models import FrozenModel, ResponseText

#: The six forms of a turn-end line. A line matches only as a whole.
_TURN_END_FORMS = re.compile(r"GATE: (?:approval #(?P<pr>[0-9]+)|decision|hold|reply|done|waiting [^ ].*)")
#: An approval line whose PR is a markdown link, which the human can click in every session. The Claude
#: app links a bare `#<pr>` only in some sessions. The number of the link's text and of its address agree.
_LINKED_APPROVAL = re.compile(
    r"GATE: approval \[#(?P<pr>[0-9]+)\]\(https://github\.com/[\w.-]+/[\w.-]+/pull/(?P=pr)\)", re.ASCII
)
DECISION_TURN_END_LINE = "GATE: decision"
HOLD_TURN_END_LINE = "GATE: hold"
#: The turn-end line of an answer to the human's message, which sends no stop notice.
REPLY_TURN_END_LINE = "GATE: reply"
#: The turn-end line on which the holder's lease ends.
DONE_TURN_END_LINE = "GATE: done"
WAITING_PREFIX = "GATE: waiting "
#: The table of *Stops and the turn-end line* of `cycle-standards.md`: each form of a turn-end line,
#: with when a turn ends with the form.
#: A test keeps the standard's table equal to these rows, and the Stop hook prints them on a refusal.
TURN_END_TABLE: tuple[tuple[str, str], ...] = (
    (
        "GATE: approval [#<pr>](https://github.com/<owner>/<repo>/pull/<pr>)",
        "you sent the approval request of that PR and wait for the human's yes",
    ),
    (
        DECISION_TURN_END_LINE,
        "you sent a decision brief, or asked for a step that only the human can take and the work waits for",
    ),
    (HOLD_TURN_END_LINE, "the human asked you to stop, to wait or to hold"),
    (
        REPLY_TURN_END_LINE,
        "you answered a message of the human, and the answer asks for no blocking decision and no step that the work waits for",
    ),
    (
        f"{WAITING_PREFIX}<the job that still runs>",
        "a Bash call or a background subagent of this session still runs, and you can take no other step",
    ),
    (DONE_TURN_END_LINE, "this session has nothing left to do, and no job of the task still runs"),
)
#: The reasons of a refusal that the stop log records.
STALLED_WAIT_REASON = "waiting with no job under this session"
STDIN_READER_REASON = "waiting on a Bash call that reads its standard input"
BARE_STOP_REASON = "a stop for the human declared with no brief"
NO_TURN_END_LINE_REASON = "the turn has no turn-end line"
DEAD_LINK_REASON = "the message holds a link that leads nowhere in the Claude app"
YES_ARRIVED_REASON = "the PR already holds the human's yes at the session's commit"

type StopMode = Literal["advisory", "blocking", "off"]
#: `would-block` is a refusal that the hook only logs, in advisory mode or on a turn end that went
#: on after a refusal.
type Verdict = Literal["allow", "would-block", "block"]


class TurnEndLine(ResponseText):
    """The turn-end line of a model response, with the response's text and time."""

    line: str


class StopVerdict(FrozenModel):
    verdict: Verdict
    turn_end_line: str | None
    #: Empty when the verdict is `allow`.
    reason: str


def turn_end_line(message: str) -> str | None:
    """The last non-blank line of a message, stripped, when it has one of the six forms. An approval
    line with a linked PR reads as `GATE: approval #<pr>`, so every reader sees one form."""
    lines = _non_blank_lines(message)
    last_line = lines[-1] if lines else ""
    if (linked := _LINKED_APPROVAL.fullmatch(last_line)) is not None:
        return f"GATE: approval #{linked['pr']}"
    return last_line if _TURN_END_FORMS.fullmatch(last_line) else None


def newest_turn_end_line(responses: Sequence[ResponseText]) -> TurnEndLine | None:
    """The turn-end line of the newest response that carries one, so a turn in progress reads the
    turn-end line its session ended its last turn with."""
    for response in reversed(responses):
        if (line := turn_end_line(response.text)) is not None:
            return TurnEndLine(line=line, text=response.text, at=response.at, last_response=response.last_response)
    return None


def standing_turn_end_line(responses: Sequence[ResponseText]) -> TurnEndLine | None:
    """The turn-end line on which the session waits. It is the newest turn-end line, except after
    `GATE: reply`. Then it is the newest line before the trailing replies, when that line is
    `GATE: decision`, `GATE: hold` or `GATE: approval #<pr>`. An answer to a question of the human ends
    no wait for the human. The kept line takes `last_response` of the newest reply."""
    newest = newest_turn_end_line(responses)
    if newest is None or newest.line != REPLY_TURN_END_LINE:
        return newest
    earlier = newest_turn_end_line([response for response in responses if turn_end_line(response.text) != newest.line])
    if earlier is None or not (asks_for_a_brief(earlier.line) or earlier.line == HOLD_TURN_END_LINE):
        return newest
    return earlier.model_copy(update={"last_response": newest.last_response})


def last_turn_end_line(responses: Sequence[ResponseText]) -> str | None:
    """The turn-end line of the last response. None while that response holds no text, such as a tool
    call in the middle of a turn, and None when a Stop hook refused its turn."""
    turn_end = newest_turn_end_line(responses)
    return turn_end.line if turn_end is not None and turn_end.last_response else None


def without_turn_end_line(message: str) -> str:
    """The message without its turn-end line and the blank lines around that line, or the message as it
    is when its last non-blank line is no turn-end line."""
    if turn_end_line(message) is None:
        return message
    kept = message.rstrip().rpartition("\n")[0].rstrip()
    return f"{kept}\n" if kept else ""


def waited_job(line: str) -> str:
    """The job that a `GATE: waiting <the job that still runs>` line names, without a leading `for`."""
    return line.removeprefix(WAITING_PREFIX).removeprefix("for ")


def approval_pr(line: str) -> int | None:
    """The PR of a `GATE: approval #<pr>` line, or None for another line."""
    match = _TURN_END_FORMS.fullmatch(line)
    return None if match is None or match["pr"] is None else int(match["pr"])


def leaves_a_yes_undelivered(line: str) -> bool:
    """Whether a turn that ends with the line leaves an approved PR undelivered: a
    `GATE: approval #<pr>` line, or `GATE: done` on the branch of the PR."""
    return line == DONE_TURN_END_LINE or approval_pr(line) is not None


def asks_for_a_brief(line: str | None) -> TypeGuard[str]:
    """Whether the turn-end line hands the human something to read, a yes or a decision."""
    return line is not None and (line == DECISION_TURN_END_LINE or approval_pr(line) is not None)


def stop_verdict(  # noqa: PLR0913 -- one model of the six flags would serve only this one call
    message: str,
    mode: Literal["advisory", "blocking"],
    *,
    stalled_wait: bool,
    stdin_reader: bool,
    dead_link: bool,
    yes_arrived: bool,
    refused_once: bool,
    refused_for_the_yes: bool,
) -> StopVerdict:
    """The verdict on a turn that ends with `message`. A turn-end line that asks for a brief and is the
    whole message is refused in both modes. `yes_arrived` says that the PR of a `GATE: approval #<pr>`
    line, or the open PR of the session's branch at a `GATE: done` line, already holds the human's
    yes at the session's commit. Such a turn end is refused in both modes too, because the refusal
    carries the PR to its delivery. `stalled_wait` says that a `GATE: waiting`
    turn has no job under the session's process. `stdin_reader` says that a Bash call of a
    `GATE: waiting` turn waits on its standard input, so that the call never ends. `dead_link` says
    that the message holds a link that leads nowhere in the Claude app. The verdict judges a stdin
    reader before a stalled wait, whose refusal would hide the hung call, and a dead link last.
    `refused_once` says that the turn went on after a refusal, so the verdict refuses nothing again,
    except an arrived yes. `refused_for_the_yes` says that the turn went on after a refusal by an
    arrived yes, so the verdict refuses no arrived yes again. An earlier refusal for another reason
    thus leaves the arrived yes one refusal."""
    line = turn_end_line(message)
    if asks_for_a_brief(line) and len(_non_blank_lines(message)) == 1:
        return _refusal(line, BARE_STOP_REASON, logged_only=refused_once)
    if yes_arrived and line is not None and leaves_a_yes_undelivered(line):
        return _refusal(line, YES_ARRIVED_REASON, logged_only=refused_for_the_yes)
    if line is None:
        reason = NO_TURN_END_LINE_REASON
    elif stdin_reader:
        reason = STDIN_READER_REASON
    elif stalled_wait:
        reason = STALLED_WAIT_REASON
    elif dead_link:
        reason = DEAD_LINK_REASON
    else:
        return StopVerdict(verdict="allow", turn_end_line=line, reason="")
    return _refusal(line, reason, logged_only=refused_once or mode == "advisory")


def _refusal(line: str | None, reason: str, logged_only: bool) -> StopVerdict:
    return StopVerdict(verdict="would-block" if logged_only else "block", turn_end_line=line, reason=reason)


def _non_blank_lines(message: str) -> list[str]:
    return [line.strip() for line in message.splitlines() if line.strip()]
