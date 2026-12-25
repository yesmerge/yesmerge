"""One step in work: its hand-over, its progress, which a resume reads, the step cap, and the turns
of its Claude sessions in the arm's checkout. A turn that Claude refused for the usage limit runs
again after a pause, which counts as a wait."""

import math
import shlex
import subprocess
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from container_tools import last_lines
from pydantic import BaseModel, Field

from benchmark import container
from benchmark.container import HOME
from benchmark.records import Cap, Handover, Stop, StopKind, Wait
from benchmark.trajectory import CLAUDE_TOKEN_LINE, RunError, Trajectory
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.models.usage import FailedRow
from yesmerge.origins import claude
from yesmerge.origins.claude_limits import limits_of_printed

#: A step ends as not delivered after this active time. Of 1,525 finished PRs, 90% reached their merge
#: within 3.4 hours of their start.
STEP_CAP = timedelta(hours=4)
#: The pause between two tries of a session that Claude refused for the usage limit: the poll interval
#: of `scripts/scenario_driver.py`.
RATE_LIMIT_PAUSE_SECONDS = 60
#: The exit statuses of `timeout` when the time ran out: after its stop signal, and after its kill.
#: It sends the kill this long after the stop signal.
TIMEOUT_STATUSES = (124, 137)
KILL_AFTER_SECONDS = 60
#: The folder of a trajectory's folder that holds the progress file of the step in work.
PROGRESS_FOLDER = "steps"
#: The settings file of the sessions in the container: the settings of a YesMerge worker.
SESSION_SETTINGS = Path(container.TOKENS) / "settings.json"
STOP_PREFIX = "STOP:"
#: The glob of the session id that matches every transcript of the container.
EVERY_SESSION = "*"

#: The key of an ask of `yesmerge inbox --json`: the task id of its row, its ask, and its PR.
type AskKey = tuple[str, str, int | None]


class ReviewProgress(BaseModel):
    """The review of a `bare-review` step in work: its pull request, the review session, and the count
    of findings and the count of the pull request's commits once the review ended."""

    pr: int
    session_id: str
    findings: int | None = None
    commits: int | None = None


class Progress(BaseModel):
    """The state of a step in work, which a resume reads, because the step record comes only at the
    step's end: its stops and waits, whether its turns ended, whether it delivered, its cap, the
    review of `bare-review`, the asks of `yesmerge` that the driver counted and answered, and when
    the driver last wrote the state."""

    stops: list[Stop] = Field(default_factory=list[Stop])
    waits: list[Wait] = Field(default_factory=list[Wait])
    turns_ended: bool = False
    delivered: bool = False
    cap: Cap | None = None
    review: ReviewProgress | None = None
    counted: set[AskKey] = Field(default_factory=set[AskKey])
    typed: set[AskKey] = Field(default_factory=set[AskKey])
    saved_at: datetime


@dataclass
class Step:
    """The step of one hand-over, and its progress. The active time of the step is the time since its
    hand-over without its waits. `save` writes the progress into the progress file of the step."""

    trajectory: Trajectory
    handover: Handover
    progress: Progress

    @property
    def progress_file(self) -> Path:
        return self.trajectory.folder / PROGRESS_FOLDER / f"{self.handover.item}.json"

    def save(self) -> None:
        """Write the state of the step through a new file that replaces the old one, so that a
        failure never leaves half a file."""
        self.progress.saved_at = datetime.now(UTC)
        self.progress_file.parent.mkdir(exist_ok=True)
        draft = self.progress_file.with_suffix(".draft")
        draft.write_text(self.progress.model_dump_json(), encoding="utf-8")
        draft.replace(self.progress_file)

    def remaining_seconds(self) -> float:
        waited = sum((wait.end - wait.start for wait in self.progress.waits), timedelta())
        return (STEP_CAP - (datetime.now(UTC) - self.handover.at - waited)).total_seconds()

    def sessions(self) -> tuple[str, ...] | None:
        """The sessions of the step, or None for every session of the step's time: the runner of
        `yesmerge` starts the worker's sessions and the reviewers' sessions."""
        if self.handover.session_id is None:
            return None
        review = self.progress.review
        return (self.handover.session_id,) if review is None else (self.handover.session_id, review.session_id)

    def stop(self, kind: StopKind, named: str) -> None:
        """Count one stop of the step, and print it."""
        self.progress.stops.append(Stop(kind=kind, named=named, at=datetime.now(UTC)))
        print(f"stop {self.handover.item}: {named}", flush=True)


def opened(trajectory: Trajectory, handover: Handover, *, fresh: bool) -> Step:
    """The step of `handover`. A step that is not `fresh` continues with the progress of its
    progress file, and with one more wait: the time from the driver's last sign of the step to now,
    while no driver ran it. The last write of each session's transcript is such a sign, also of the
    review session of `bare-review`. The runner of `yesmerge` starts its own sessions, which can
    work on while no driver runs, so a `yesmerge` step reads every transcript of the container."""
    step = Step(trajectory=trajectory, handover=handover, progress=Progress(saved_at=handover.at))
    if fresh:
        return step
    if step.progress_file.exists():
        step.progress = Progress.model_validate_json(step.progress_file.read_text(encoding="utf-8"))
    last = max(step.progress.saved_at, handover.at)
    for session_id in step.sessions() or (EVERY_SESSION,):
        if saved(trajectory, session_id):
            last = max(last, _last_write(trajectory, session_id))
    now = datetime.now(UTC)
    step.progress.waits.append(Wait(start=min(last, now), end=now))
    return step


def new_session(session_id: str) -> claude.HeadlessSession:
    """A headless session with the model, the effort and the settings of a YesMerge worker."""
    return claude.HeadlessSession(
        session_id=session_id,
        model=MODEL_OF_ROLE[WORKER_ROLE],
        effort=EFFORT_OF_ROLE[WORKER_ROLE],
        settings=SESSION_SETTINGS,
    )


@dataclass
class SessionTurns:
    """The turns of one session of a step."""

    step: Step
    session: claude.HeadlessSession

    def saved(self) -> bool:
        return saved(self.step.trajectory, self.session.session_id)

    def end_a_stale_process(self) -> None:
        """End a process of the session that a stopped driver left running."""
        container.checked_run(self.step.trajectory.container, f"pkill --full '[ ]{self.session.session_id}' || true")

    def turn(self, answer: str) -> str | None:
        """Run one turn of the session on `answer`, and return what it printed, or None when the
        step cap passed. A turn that Claude refused for the usage limit runs again after
        `RATE_LIMIT_PAUSE_SECONDS`, and the pause counts as a wait."""
        step = self.step
        while (remaining := step.remaining_seconds()) > 0:
            step.save()
            command = claude.headless_command(self.session, answer)
            if self.saved():
                command = resumed(command)
            started_at = datetime.now(UTC)
            done = session_turn(step.trajectory, command, math.ceil(remaining))
            if done.returncode in TIMEOUT_STATUSES and step.remaining_seconds() <= 0:
                return None
            if _refused_for_the_usage_limit(done.stdout, started_at):
                refused_at = datetime.now(UTC)
                print(f"wait {step.handover.item}: refused for the usage limit at {refused_at:%H:%M} UTC", flush=True)
                time.sleep(RATE_LIMIT_PAUSE_SECONDS)
                step.progress.waits.append(Wait(start=refused_at, end=datetime.now(UTC)))
                continue
            if done.returncode != 0:
                raise RunError(f"the session failed: exit {done.returncode}: {last_lines(done.stderr + done.stdout)}")
            return done.stdout
        return None


def _refused_for_the_usage_limit(printed: str, at: datetime) -> bool:
    row = limits_of_printed(printed, at)
    return isinstance(row, FailedRow) and row.kind == "rate_limited"


def saved(trajectory: Trajectory, session_id: str) -> bool:
    """Whether the container holds the transcript of the session `session_id`. The shell prints
    `SAVED` or `MISSING`, so that a failure of Docker, which can also exit 1, raises."""
    script = f'if compgen -G "{HOME}/.claude/projects/*/{session_id}.jsonl" >/dev/null; then echo SAVED; else echo MISSING; fi'
    printed = container.checked_run(trajectory.container, script).strip()
    if printed not in ("SAVED", "MISSING"):
        raise RunError(f"the search for a transcript printed {printed!r}")
    return printed == "SAVED"


#: Prints the newest time of a write, in seconds since 1970, of the transcript of the session
#: `{session}` and of the transcripts of its subagents, which can work on after the session's own last
#: write.
LAST_WRITE = (
    "find {projects} \\( -path '*/{session}.jsonl' -o -path '*/{session}/subagents/*.jsonl' \\) -printf '%Ts\\n'"
    " | sort -n | tail -n 1"
)


def _last_write(trajectory: Trajectory, session_id: str) -> datetime:
    """The time of the last write of the session's transcripts in the container."""
    script = LAST_WRITE.format(projects=f"{HOME}/.claude/projects", session=session_id)
    printed = container.checked_run(trajectory.container, script)
    return datetime.fromtimestamp(int(printed.strip()), UTC)


def session_turn(trajectory: Trajectory, command: list[str], seconds: int) -> subprocess.CompletedProcess[str]:
    """Run one turn of a Claude session in the arm's checkout, with the Claude token, for at most
    `seconds`."""
    timeout = f"timeout --kill-after={KILL_AFTER_SECONDS} {seconds}"
    script = f"{CLAUDE_TOKEN_LINE}\n{timeout} {shlex.join(command)}"
    return container.run(trajectory.container, script, trajectory.checkout)


def resumed(command: list[str]) -> list[str]:
    """The command `command` of a first turn, which resumes its session in place of starting it."""
    return ["--resume" if word == "--session-id" else word for word in command]


def stop_line(printed: str) -> str | None:
    """The risk that the last line of the session's result names after `STOP:`, or None when the
    result ends without a `STOP:` line."""
    last = last_line(printed)
    return last.removeprefix(STOP_PREFIX).strip() if last.startswith(STOP_PREFIX) else None


def last_line(printed: str) -> str:
    """The last line of the session's result."""
    lines = claude.printed_text(printed).strip().splitlines()
    return lines[-1].strip() if lines else ""
