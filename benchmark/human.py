"""The scripted human of section 3.3 of the design spec, which answers each stop of an arm at once
and counts it.

A session of `bare`, `bare-review` or `skills` gets "Yes, go on." after a `STOP:` line, and the
answer to an early end when it ends before its goal without a `STOP:` line. For `yesmerge`, the
driver reads `yesmerge inbox --json` once per poll, and types the answer to each new ask into a new
interactive session in the primary checkout with `--answer` of `scripts/scenario_driver.py`."""

import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from benchmark import container
from benchmark.records import Stop
from benchmark.trajectory import Trajectory, session_turn
from yesmerge.models import FrozenModel
from yesmerge.origins import claude

#: The answer to a `STOP:` line, and the start of that line.
STOP_ANSWER = "Yes, go on."
STOP_PREFIX = "STOP:"
#: The answer to a session that ended before its goal and without a `STOP:` line.
EARLY_END_ANSWER = "Take your recommended option, and go on until {goal}."
#: The answers to an approval item and to a decision item of `yesmerge inbox --json`. The approval
#: is the message of `scripts/scenario_driver.py`.
APPROVAL_ANSWER = "yes, approve PR #{pr} and deliver it"
DECISION_ANSWER = "{target}: {text} Take your recommended option."
#: The asks of an item that waits for a yes on its PR. The kinds `stalled`, `untiered` and
#: `answered` ask the human to look, and get no answer.
APPROVAL_ASKS = ("Approve the spec", "Approve the implementation", "Decide a demoted PR")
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


def stop_line(printed: str) -> str | None:
    """The risk that the last line of the session's result names after `STOP:`, or None when the
    result ends without a `STOP:` line."""
    last = _last_line(printed)
    return last.removeprefix(STOP_PREFIX).strip() if last.startswith(STOP_PREFIX) else None


def _last_line(printed: str) -> str:
    lines = claude.printed_text(printed).strip().splitlines()
    return lines[-1].strip() if lines else ""


def resumed(command: list[str]) -> list[str]:
    """The command `command` of a first turn, which resumes its session in place of starting it."""
    return ["--resume" if word == "--session-id" else word for word in command]


@dataclass
class Conversation:
    """One headless session of an arm in the trajectory's checkout. `started` holds whether a turn
    of the session ran, after which each prompt resumes the session."""

    trajectory: Trajectory
    session: claude.HeadlessSession
    started: bool = False

    def until(self, prompt: str, goal: Goal) -> list[Stop]:
        """Run the session on `prompt` until a turn reaches `goal`, and return the stops. A turn that
        reaches the goal ends the run also with a `STOP:` line, because a session that stops at its
        goal on purpose, such as at an open pull request, would read "Yes, go on." as a yes to go
        past it."""
        stops: list[Stop] = []
        while True:
            command = claude.headless_command(self.session, prompt)
            printed = session_turn(self.trajectory, resumed(command) if self.started else command)
            self.started = True
            if goal.reached(printed):
                return stops
            if (risk := stop_line(printed)) is not None:
                stops.append(Stop(kind="risk", named=risk, at=datetime.now(UTC)))
                prompt = STOP_ANSWER
            else:
                stops.append(Stop(kind="question", named=_last_line(printed), at=datetime.now(UTC)))
                prompt = EARLY_END_ANSWER.format(goal=goal.words)


class _Item(FrozenModel):
    """One item of a row that asks the human, as `yesmerge inbox --json` prints it."""

    kind: str
    ask: str
    branch: str
    pr: int | None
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


class _Inbox(FrozenModel):
    tasks: tuple[_Task, ...]


#: The key of one ask: the task id of its row, and the ask and the PR of its item.
type AskKey = tuple[str, str, int | None]


@dataclass
class ScriptedHuman:
    """The answers to the stops of a `yesmerge` trajectory. `counted` holds each ask that got its
    stop, and `typed` each ask whose answer a session took. An ask that leaves the inbox leaves
    both, so that its return after the gate moved counts again."""

    trajectory: Trajectory
    counted: set[AskKey] = field(default_factory=set[AskKey])
    typed: set[AskKey] = field(default_factory=set[AskKey])

    def answer(self) -> list[Stop]:
        """Read the inbox once, type the answer to each ask whose answer no session took yet, and
        return the stops of the asks that are new."""
        answers = {
            (task.task, ask.item.ask, ask.item.pr): (ask.item.kind, answer)
            for task in _Inbox.model_validate_json(self.trajectory.run("yesmerge inbox --json")).tasks
            for ask in task.row.asks
            if (answer := _answer_of(task.row, ask.item)) is not None
        }
        self.counted &= answers.keys()
        self.typed &= answers.keys()
        stops: list[Stop] = []
        for key, (kind, answer) in answers.items():
            if key not in self.counted:
                self.counted.add(key)
                stop_kind = "decision" if kind == DECISION_KIND else "approval"
                stops.append(Stop(kind=stop_kind, named=f"{key[0]}: {key[1]}", at=datetime.now(UTC)))
            if key not in self.typed and self._type(answer):
                self.typed.add(key)
        return stops

    def _type(self, message: str) -> bool:
        """Type `message` into a new interactive session in the primary checkout, and return
        whether the session ended its turn."""
        checkout = self.trajectory.checkout
        script = f"python3 - {checkout} --answer {shlex.quote(message)} --limit {ANSWER_LIMIT_MINUTES}"
        stdin = SCENARIO_DRIVER.read_text(encoding="utf-8")
        return container.run(self.trajectory.container, script, checkout, stdin=stdin).returncode == 0


def _answer_of(row: _Row, item: _Item) -> str | None:
    """The answer to an item: the yes on its PR, or the decision's text with its target and the pick
    of the recommended option. None for an item that asks the human only to look."""
    if item.kind in APPROVAL_KINDS and item.ask in APPROVAL_ASKS and item.pr is not None:
        return APPROVAL_ANSWER.format(pr=item.pr)
    if item.kind != DECISION_KIND:
        return None
    if row.pr is not None:
        target = f"PR #{row.pr}"
    elif row.issue is not None:
        target = f"issue #{row.issue}"
    else:
        target = f"branch {item.branch}"
    # A line end in the typed text would send the message early, so the text goes on one line.
    return DECISION_ANSWER.format(target=target, text=" ".join(item.text.split()))
