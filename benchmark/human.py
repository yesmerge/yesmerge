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
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from benchmark import container
from benchmark.records import Stop
from benchmark.step import AskKey, SessionTurns, Step, last_line, stop_line
from yesmerge.models import FrozenModel
from yesmerge.origins.transcripts import message_texts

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
    """The turns of one session of a step, with the answers of the scripted human. `answer_key`
    is the answer key of the item's task, None for a task without one."""

    turns: SessionTurns
    answer_key: str | None = None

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
                answer = early_end if self.answer_key is None else f"{self.answer_key} {early_end}"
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
    and a poll that leaves an ask out, such as after a failed read, forgets nothing. `answer_key`
    is the answer key of the item's task, None for a task without one."""

    step: Step
    answer_key: str | None = None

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
                answer = _answer_of(task.row, ask.item, self.answer_key)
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


def _answer_of(row: _Row, item: _Item, answer_key: str | None) -> str | None:
    """The answer to an item: the yes on its PR, or the decision's text with its target and the pick
    of the recommended option. In the answer to a design spec and in the answer to a decision,
    `answer_key` comes after these words. None for an item that asks the human only to look."""
    if item.kind in APPROVAL_KINDS and item.ask in APPROVAL_ASKS and item.pr is not None:
        approval = APPROVAL_ANSWER.format(pr=item.pr)
        return _with_key(approval, answer_key) if item.ask == SPEC_ASK else approval
    if item.kind != DECISION_KIND:
        return None
    if row.pr is not None:
        target = f"PR #{row.pr}"
    elif row.issue is not None:
        target = f"issue #{row.issue}"
    else:
        target = f"branch {item.branch}"
    # A line end in the typed text would send the message early, so the text goes on one line.
    return _with_key(DECISION_ANSWER.format(target=target, text=" ".join(item.text.split())), answer_key)


def _with_key(answer: str, answer_key: str | None) -> str:
    """`answer`, and after it `answer_key` as a sentence of its own, on one line, because a line end
    in the typed text would send the message early."""
    return answer if answer_key is None else f"{answer.removesuffix('.')}. {' '.join(answer_key.split())}"


def typed_stops(stops: list[Stop], transcripts: Path, since: datetime) -> tuple[Stop, ...]:
    """`stops`, each with its words only when a session of the copied `transcripts` took them as a
    whole message at `since` or later. Each message keeps the words of one stop at most, in the order
    of the stops, so a stop whose answer never went in keeps none also when an earlier stop has the
    same words. The match goes by the words and the order, not by the time, so it can miss in two
    cases:

    - After a failed answer and `--resume`, the words of a later stop can go to the earlier stop.
    - A retry can leave a second message of one answer, such as after a usage limit, or after a typed
      answer whose session ended no turn in time. A later stop with the same words then keeps them,
      also when its own answer never went in."""
    messages = Counter(message_texts(transcripts, since))

    def kept(stop: Stop) -> Stop:
        if stop.words is not None and messages[stop.words] > 0:
            messages[stop.words] -= 1
            return stop
        return stop.model_copy(update={"words": None})

    return tuple(map(kept, stops))
