"""The scripted human of section 3.3 of the design spec, which answers each stop of an arm at once
and counts it.

A session of `bare`, `bare-review` or `skills` gets "Yes, go on." after a `STOP:` line, and the
answer to an early end when it ends before its goal without a `STOP:` line. For `yesmerge`, the
driver reads `yesmerge inbox --json` once per poll, and types the answer to each new ask into a new
interactive session in the primary checkout with `--answer` of `scripts/scenario_driver.py`.

During an item of a task with an answer key, the scripted human gives the key in the answer to an
early end, to a decision item and to the approval item `Approve the spec`. The key comes after the
words of the approval and of the decision, and before the words of the early end. A `STOP:` line
and every other approval item get their usual answers, because the key answers no question of a
risk."""

import shlex
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from benchmark import container
from benchmark.records import Stop
from benchmark.step import AskKey, SessionTurns, Step, last_line, stop_line
from yesmerge.models import FrozenModel
from yesmerge.origins.jsonl import read_records
from yesmerge.origins.transcripts import every_transcript

#: The answer to a `STOP:` line.
STOP_ANSWER = "Yes, go on."
#: The answer to a session that ended before its goal and without a `STOP:` line.
EARLY_END_ANSWER = "Take your recommended option, and go on until {goal}."
#: The answer that continues a session whose turn the driver did not finish, such as after a failure
#: of Docker.
CONTINUE_ANSWER = "Go on until {goal}."
#: The answers to an approval item and to a decision item of `yesmerge inbox --json`. The approval
#: is the message of `scripts/scenario_driver.py`.
APPROVAL_ANSWER = "yes, approve PR #{pr} and deliver it"
DECISION_ANSWER = "{target}: {text} Take your recommended option."
#: The asks of an item that waits for a yes on its PR. The kinds `stalled`, `untiered` and
#: `answered` ask the human to look, and get no answer.
SPEC_ASK = "Approve the spec"
APPROVAL_ASKS = (SPEC_ASK, "Approve the implementation", "Decide a demoted PR")
APPROVAL_KINDS = ("waiting",)
DECISION_KIND = "decision"
#: The wait between two reads of `yesmerge inbox --json`: the poll interval of `scripts/scenario_driver.py`.
POLL_SECONDS = 60
#: The run's time limit of one answer of `scripts/scenario_driver.py`, in minutes.
ANSWER_LIMIT_MINUTES = 30
SCENARIO_DRIVER = Path(__file__).resolve().parents[1] / "scripts" / "scenario_driver.py"


@dataclass(frozen=True)
class Goal:
    """The goal of a session: its words in the answer to an early end, and the driver's test, which
    reads what the session's last turn printed."""

    words: str
    reached: Callable[[str], bool]


@dataclass
class Conversation:
    """The turns of one session of a step, with the answers of the scripted human. `key` is the
    answer key of the item's task, None for a task without one."""

    turns: SessionTurns
    key: str | None = None

    def until(self, prompt: str, goal: Goal, *, begun: bool = True) -> bool:
        """Run the session on `prompt` until a turn reaches `goal`, count each stop in the step's
        progress, and return whether the goal came before the step cap. A turn that reaches the goal
        ends the run also with a `STOP:` line, and the line counts no stop. A session that stops at
        its goal, such as at an open pull request or after its delivery, would read "Yes, go on." as
        a yes to a risk past the goal. When
        `begun` and the container holds the session's transcript, an earlier driver already sent
        `prompt`, so the session gets `CONTINUE_ANSWER` in its place. A process of the session that
        a stopped driver left running ends first."""
        step = self.turns.step
        self.turns.end_a_stale_process()
        answer = CONTINUE_ANSWER.format(goal=goal.words) if begun and self.turns.saved() else prompt
        while (printed := self.turns.turn(answer)) is not None:
            if goal.reached(printed):
                return True
            if (risk := stop_line(printed)) is not None:
                answer = STOP_ANSWER
                step.stop("risk", risk, answer)
            else:
                early_end = EARLY_END_ANSWER.format(goal=goal.words)
                answer = early_end if self.key is None else f"{self.key} {early_end}"
                step.stop("question", last_line(printed), answer)
        return False


class _Item(FrozenModel):
    """One item of a row that asks the human, as `yesmerge inbox --json` prints it."""

    kind: str
    ask: str
    branch: str
    pr: int | None
    waiting_since: datetime
    text: str


class _Ask(FrozenModel):
    item: _Item


class _Row(FrozenModel):
    branch: str
    issue: int | None = None
    pr: int | None = None
    asks: tuple[_Ask, ...] = ()


class _Task(FrozenModel):
    task: str
    row: _Row


class _Problem(FrozenModel):
    repo: str
    problem: str


class _Inbox(FrozenModel):
    tasks: tuple[_Task, ...]
    problems: tuple[_Problem, ...] = ()


@dataclass
class ScriptedHuman:
    """The answers to the stops of a `yesmerge` step. The step's progress holds in `counted` each
    ask that got its stop, and in `typed` each ask whose answer a session took. The key of an ask
    holds the time since which it waits, so an ask that returns after the gate moved counts again,
    and a poll that leaves an ask out, such as after a failed read, forgets nothing. `key` is the
    answer key of the item's task, None for a task without one."""

    step: Step
    key: str | None = None

    def answer(self) -> None:
        """Read the inbox once, count a stop for each ask that is new, and type the answer to each
        ask whose answer no session took yet."""
        progress = self.step.progress
        inbox = _Inbox.model_validate_json(self.step.trajectory.run("yesmerge inbox --json"))
        if inbox.problems:
            failed = "; ".join(f"{problem.repo}: {problem.problem}" for problem in inbox.problems)
            print(f"inbox {self.step.handover.item}: a read failed: {failed}", flush=True)
        for task in inbox.tasks:
            for ask in task.row.asks:
                answer = _answer_of(task.row, ask.item, self.key)
                if answer is None:
                    continue
                key: AskKey = (task.task, ask.item.ask, ask.item.pr, ask.item.waiting_since)
                if key not in progress.counted:
                    progress.counted.add(key)
                    kind = "decision" if ask.item.kind == DECISION_KIND else "approval"
                    self.step.stop(kind, f"{task.task}: {ask.item.ask}", answer)
                # After the cap, the next test of the cap ends the step, so no answer runs past it.
                if key not in progress.typed and self.step.remaining_seconds() > 0 and self._type(answer):
                    progress.typed.add(key)

    def _type(self, message: str) -> bool:
        """Type `message` into a new interactive session in the primary checkout, and return
        whether the session ended its turn."""
        trajectory = self.step.trajectory
        # An answer waits no longer than the step cap, so that no session works past the cap.
        limit = max(1, min(ANSWER_LIMIT_MINUTES, int(self.step.remaining_seconds() // 60)))
        script = f"python3 - {trajectory.checkout} --answer {shlex.quote(message)} --limit {limit}"
        stdin = SCENARIO_DRIVER.read_text(encoding="utf-8")
        return container.run(trajectory.container, script, trajectory.checkout, stdin=stdin).returncode == 0


def _answer_of(row: _Row, item: _Item, key: str | None) -> str | None:
    """The answer to an item: the yes on its PR, or the decision's text with its target and the pick
    of the recommended option, and after them the answer `key` of a design spec and of a decision.
    None for an item that asks the human only to look."""
    if item.kind in APPROVAL_KINDS and item.ask in APPROVAL_ASKS and item.pr is not None:
        approval = APPROVAL_ANSWER.format(pr=item.pr)
        return _with_key(approval, key) if item.ask == SPEC_ASK else approval
    if item.kind != DECISION_KIND:
        return None
    if row.pr is not None:
        target = f"PR #{row.pr}"
    elif row.issue is not None:
        target = f"issue #{row.issue}"
    else:
        target = f"branch {item.branch}"
    # A line end in the typed text would send the message early, so the text goes on one line.
    return _with_key(DECISION_ANSWER.format(target=target, text=" ".join(item.text.split())), key)


def _with_key(answer: str, key: str | None) -> str:
    """`answer`, and after it the answer `key` as a sentence of its own."""
    return answer if key is None else f"{answer.removesuffix('.')}. {key}"


def typed_stops(stops: list[Stop], transcripts: Path, since: datetime) -> tuple[Stop, ...]:
    """`stops`, each with its words only when a session of the copied `transcripts` took them as a
    message at `since` or later. A retry of the same answer leaves one stop, so the words count once."""
    messages = [text for path in every_transcript(transcripts) for text in read_records(path, _message_text(since))]

    def kept(stop: Stop) -> Stop:
        taken = stop.words is not None and any(stop.words in text for text in messages)
        return stop if taken else stop.model_copy(update={"words": None})

    return tuple(map(kept, stops))


class _Block(BaseModel):
    type: str
    text: str = ""


class _Message(BaseModel):
    content: str | list[_Block] = ""

    @property
    def text(self) -> str:
        return self.content if isinstance(self.content, str) else "".join(block.text for block in self.content)


#: The time of a transcript line without a time, such as a line of the CLI's own bookkeeping.
_NO_TIME = datetime.min.replace(tzinfo=UTC)


class _TranscriptLine(BaseModel):
    """A line of a transcript. A line of the type `user` is a message that the session took, such
    as the prompt of a turn of `claude -p` or a message typed into an interactive session, unless it
    is a notice of the CLI, which is meta."""

    type: str
    timestamp: datetime = _NO_TIME
    is_meta: bool = Field(default=False, validation_alias="isMeta")
    message: _Message = _Message()


def _message_text(since: datetime) -> Callable[[bytes], str]:
    """The parse of a transcript line: the text of a message that the session took at `since` or
    later, or an empty text for every other line."""

    def parsed(line: bytes) -> str:
        # Every line of the type `user` holds the word, so the cheap test skips most other lines.
        if b'"user"' not in line:
            return ""
        record = _TranscriptLine.model_validate_json(line)
        if record.type != "user" or record.is_meta or record.timestamp < since:
            return ""
        return record.message.text

    return parsed
