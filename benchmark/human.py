"""The scripted human of section 3.3 of the design spec, which answers each stop of an arm at once
and counts it.

A session of `bare`, `bare-review` or `skills` gets "Yes, go on." after a `STOP:` line, and the
answer to an early end when it ends before its goal without a `STOP:` line. For `yesmerge`, the
driver reads `yesmerge inbox --json` once per poll, and types the answer to each new ask into a new
interactive session in the primary checkout with `--answer` of `scripts/scenario_driver.py`."""

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from benchmark import container
from benchmark.step import AskKey, SessionTurns, Step, last_line, stop_line
from yesmerge.cli.inbox import TASK_READ_PROBLEMS
from yesmerge.models import FrozenModel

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


@dataclass
class Conversation:
    """The turns of one session of a step, with the answers of the scripted human."""

    turns: SessionTurns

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
                step.stop("risk", risk)
                answer = STOP_ANSWER
            else:
                step.stop("question", last_line(printed))
                answer = EARLY_END_ANSWER.format(goal=goal.words)
        return False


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


class _Problem(FrozenModel):
    repo: str
    problem: str


#: The problems of `yesmerge inbox --json` that leave every task in the inbox, each as a pattern of
#: its words with any text in place of each field. Each other problem can hide a task.
TASK_PROBLEMS = tuple(
    re.compile(re.sub(r"\\\{\w+\\\}", ".*", re.escape(text)), re.DOTALL) for text in TASK_READ_PROBLEMS
)


class _Inbox(FrozenModel):
    tasks: tuple[_Task, ...]
    problems: tuple[_Problem, ...] = ()

    @property
    def may_hide_a_task(self) -> bool:
        """Whether a problem is a failed read of a board, which can leave out a waiting task."""
        return any(
            not any(pattern.fullmatch(problem.problem) for pattern in TASK_PROBLEMS) for problem in self.problems
        )


@dataclass
class ScriptedHuman:
    """The answers to the stops of a `yesmerge` step. The step's progress holds in `counted` each
    ask that got its stop, and in `typed` each ask whose answer a session took. An ask that leaves
    the inbox leaves both, so that its return after the gate moved counts again."""

    step: Step

    def answer(self) -> None:
        """Read the inbox once, count a stop for each ask that is new, and type the answer to each
        ask whose answer no session took yet. A read of the inbox that failed can leave out a waiting
        task, so a poll with a problem keeps the asks of each task that it does not show."""
        progress = self.step.progress
        inbox = _Inbox.model_validate_json(self.step.trajectory.run("yesmerge inbox --json"))
        if inbox.problems:
            failed = "; ".join(f"{problem.repo}: {problem.problem}" for problem in inbox.problems)
            print(f"inbox {self.step.handover.item}: a read failed: {failed}", flush=True)
        answers: dict[AskKey, tuple[str, str]] = {
            (task.task, ask.item.ask, ask.item.pr): (ask.item.kind, answer)
            for task in inbox.tasks
            for ask in task.row.asks
            if (answer := _answer_of(task.row, ask.item)) is not None
        }
        # A task that the poll shows drops each ask that left it, also under a problem.
        shown = {task.task for task in inbox.tasks}
        hidden = inbox.may_hide_a_task
        kept = {key for key in progress.counted | progress.typed if key in answers or (hidden and key[0] not in shown)}
        progress.counted &= kept
        progress.typed &= kept
        for key, (kind, answer) in answers.items():
            if key not in progress.counted:
                progress.counted.add(key)
                self.step.stop("decision" if kind == DECISION_KIND else "approval", f"{key[0]}: {key[1]}")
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
