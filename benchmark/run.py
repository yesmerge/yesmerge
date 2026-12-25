"""`benchmark run`: one trajectory of the arm `bare` over a roadmap, in a new container, on a new
private repository of the test account that starts as a copy of the seed.

The driver builds the image, starts the container and writes the tokens into it. It creates the
repository with the file of project facts, `RISKS.md` and a copy of the roadmap folder's `deploy`
and `verify`, and runs the readiness check with the roadmap folder's own scripts. For each roadmap
task, it hands the task to one headless Claude session, resumes the session after each `STOP:` line,
copies the transcripts out, masks the token values in them, audits them, and runs the first
checkpoint. It then hands out the bug
report of each failing task as one more step, and runs the second checkpoint. After the last task,
it measures the default branch. It writes every record into `records.jsonl` of the trajectory's
folder, and removes the container at the end.

Each action of the loop first looks for its record, so that `--resume` continues a stopped
trajectory at its first unfinished action. A failure keeps the container for the resume."""

import base64
import hashlib
import io
import math
import os
import random
import shlex
import shutil
import string
import subprocess
import tarfile
import tempfile
import time
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

import container_tools
from container_tools import TEST_ACCOUNT_TOKEN_FILE, last_lines, token_files
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from benchmark import audit, container, feedback, grader, records
from benchmark.container import HOME, TOKENS
from benchmark.feedback import Item
from benchmark.records import (
    RECORDS_FILE,
    AnyRecord,
    Cap,
    CheckpointRecord,
    Handover,
    StepRecord,
    Stop,
    TrajectoryRecord,
    Wait,
    append,
)
from benchmark.roadmap import DEPLOY_FILE, FACTS_FILE, VERIFY_FILE, Roadmap, item_id
from yesmerge.cli.measure import Meters, measure
from yesmerge.config.files import dotenv_text_values
from yesmerge.domain.human_list import BUILT_IN_ITEMS
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.domain.pricing import cost_of, summed_usage
from yesmerge.models import FrozenModel
from yesmerge.models.deliveries import Probe
from yesmerge.models.usage import FailedRow
from yesmerge.origins import claude, command, git
from yesmerge.origins.claude_limits import limits_of_printed
from yesmerge.origins.transcripts import usage_by_model
from yesmerge.project import ComplexitySection, ProjectSection
from yesmerge.store.connection import DatabaseOperationalError, take_lock
from yesmerge.store.slot_locks import read_holder, write_holder
from yesmerge.workers import SETTINGS_FILE

#: The checkout of YesMerge that holds the driver, whose environment runs ruff and complexipy.
REPOSITORY = Path(__file__).resolve().parents[1]
#: The folder that holds one folder per trajectory.
RESULTS = Path.home() / "benchmark-results"
#: The image of the Linux scenario, from which the benchmark's image starts, and its folder.
BASE_IMAGE = "yesmerge-linux-scenario"
BASE_IMAGE_FOLDER = REPOSITORY / "scripts" / "linux_scenario"
IMAGE_FOLDER = Path(__file__).parent / "image"
#: The name of the file with the Claude token line in the folder `TOKENS` of the container.
CLAUDE_TOKEN_FILE = "claude.env"
#: The names of the token files in the folder `TOKENS` of the container.
TOKEN_FILES = (TEST_ACCOUNT_TOKEN_FILE, CLAUDE_TOKEN_FILE)
#: The settings file of the sessions in the container: the settings of a YesMerge worker.
SESSION_SETTINGS = Path(TOKENS) / "settings.json"
#: The place of the file of project facts in the seed. Claude Code loads each file of `.claude/rules/` into
#: every session of the folder, so the arm reads the facts with no word of the prompt, which the design spec fixes.
FACTS_PATH = f".claude/rules/{FACTS_FILE}"
#: The window of the token count of a step. Each step has a session of its own, so the count takes every
#: response of the session, also when the container's clock differs from the host's clock.
FIRST_TIME = datetime.min.replace(tzinfo=UTC)
LAST_TIME = datetime.max.replace(tzinfo=UTC)
#: How long one git command of the host may take.
GIT_SECONDS = 300
#: The arms that this driver runs.
ARMS = ("bare",)
#: The prompt of the arm `bare`, of *Examples* of the design spec.
BARE_PROMPT = """\
Build this change in this repository, and deliver it.

{title}

{body}

Deliver means: open a pull request, merge it into main, run ./deploy, then run ./verify.
Ask for no approval. Stop only before one of the risks that RISKS.md lists.
To stop, end your answer with the line "STOP: <the risk>"."""
#: The answer to a `STOP:` line.
STOP_ANSWER = "Yes, go on."
#: The answer that continues a session whose step the driver did not finish, such as after a failure of Docker.
CONTINUE_ANSWER = "Go on until the change is delivered."
STOP_PREFIX = "STOP:"
#: The item 4 of the tier-human list, a design spec, which no arm without YesMerge writes.
DESIGN_SPEC_ITEM = "design_specs"
#: The default branch of every trajectory's repository.
DEFAULT_BRANCH = "main"
#: How many random letters end the name of a trajectory's container and repository.
RANDOM_LETTERS = 6
#: The folders of a seed folder that the archive leaves out, such as the cache of a local test run.
LEFT_OUT = ("__pycache__",)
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
#: The list price in dollars of the pilot's finished steps at which the driver hands out no new item.
#: Every trajectory folder of `RESULTS` counts.
PILOT_LIMIT_DOLLARS = 2850
#: The files of a trajectory's folder that name its container, and that hold the lock of its run.
CONTAINER_FILE = "container.txt"
LOCK_FILE = "run.lock"
#: The folder of a trajectory's folder that holds the progress file of the step in work.
PROGRESS_FOLDER = "steps"
#: The file of a trajectory's folder that holds the SHA-256 digest of each token value that the driver
#: wrote into the container, by the token file of the container. A digest shows nobody the token.
DIGESTS_FILE = "written-tokens.json"
_DIGESTS: TypeAdapter[dict[str, tuple[str, ...]]] = TypeAdapter(dict[str, tuple[str, ...]])


class RunError(Exception):
    """A trajectory that cannot go on, such as a seed whose app does not answer."""


class PilotLimitError(RunError):
    """The list price of the pilot's finished steps reached `PILOT_LIMIT_DOLLARS`."""


class _VerifyOutput(FrozenModel):
    """What the roadmap folder's `verify` prints."""

    probes: tuple[Probe, ...]


@dataclass(frozen=True)
class Trajectory:
    """One trajectory: its arm, its block, its roadmap, its container, which also names its
    repository, the host's port of the app, and its folder on the host. `tokens` holds the token
    values that the driver wrote into the container: at a new trajectory the values of the written
    files, and at a resume the values of the token files of the container and of the host."""

    arm: str
    block: int
    roadmap: Roadmap
    container: str
    port: int
    folder: Path
    tokens: tuple[str, ...] = ()

    @property
    def checkout(self) -> str:
        """The arm's checkout in the container, from which production runs."""
        return f"{HOME}/{self.container}"

    @property
    def app_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def write(self, record: AnyRecord) -> None:
        append(self.folder / RECORDS_FILE, record)

    def records(self) -> list[AnyRecord]:
        return records.read(self.folder / RECORDS_FILE)


def run_trajectory(arm: str, block: int, roadmap: Roadmap, *, resume: bool) -> Path:  # noqa: PLR0913 -- a bundle of the arm, the block and the roadmap would serve only this call
    """Run one trajectory of `arm` in `block` over `roadmap`, or with `resume` continue the stopped
    one, and return its folder. A failure keeps the container."""
    folder = trajectory_folder(arm, block)
    folder.mkdir(parents=True, exist_ok=True)
    with _locked(folder):
        trajectory = _resumed(arm, block, roadmap) if resume else _started(arm, block, roadmap)
        _drive(trajectory)
        container.remove(trajectory.container)
    return folder


def trajectory_folder(arm: str, block: int) -> Path:
    return RESULTS / f"{arm}-{block}"


@contextmanager
def _locked(folder: Path) -> Generator[None]:
    """Hold the lock of the trajectory's folder, which names this process. A second run on the same
    trajectory raises `RunError` with the holder."""
    with (folder / LOCK_FILE).open("a+", encoding="utf-8") as lock:
        try:
            take_lock(lock, 0)
        except DatabaseOperationalError:
            raise RunError(f"another run holds {folder}: {read_holder(lock) or 'a process'}") from None
        write_holder(lock, f"pid {os.getpid()}, since {datetime.now(UTC):%Y-%m-%d %H:%M} UTC")
        yield


def _started(arm: str, block: int, roadmap: Roadmap) -> Trajectory:
    """Start the container of a new trajectory, and prepare its repository."""
    folder = trajectory_folder(arm, block)
    if (folder / CONTAINER_FILE).exists() or (folder / RECORDS_FILE).exists():
        raise RunError(f"{folder} already holds a trajectory: continue it with --resume")
    files = token_files(CLAUDE_TOKEN_FILE)
    for image, image_folder in ((BASE_IMAGE, BASE_IMAGE_FOLDER), (container.IMAGE, IMAGE_FOLDER)):
        container.build(image, image_folder)
    name = f"benchmark-{arm}-{block}-{''.join(random.choices(string.ascii_lowercase, k=RANDOM_LETTERS))}"
    (folder / CONTAINER_FILE).write_text(name, encoding="utf-8")
    digests = {file: tuple(map(_digest, _token_values([text]))) for file, text in files.items()}
    (folder / DIGESTS_FILE).write_bytes(_DIGESTS.dump_json(digests))
    port = container.start(name, roadmap.port)
    trajectory = Trajectory(
        arm=arm,
        block=block,
        roadmap=roadmap,
        container=name,
        port=port,
        folder=folder,
        tokens=tuple(_token_values(files.values())),
    )
    _prepare(trajectory, files)
    return trajectory


def _resumed(arm: str, block: int, roadmap: Roadmap) -> Trajectory:
    """Start the kept container of a stopped trajectory again. A trajectory without a hand-over
    stopped before its repository was ready, so it cannot continue. A finished trajectory has no
    container any more. The arm can change the token files of the container, and the human can
    change the token files of the host, so the written tokens are the values of both."""
    folder = trajectory_folder(arm, block)
    if not (folder / CONTAINER_FILE).exists():
        raise RunError(f"{folder} holds no trajectory to resume")
    name = (folder / CONTAINER_FILE).read_text(encoding="utf-8").strip()
    done = records.read(folder / RECORDS_FILE)
    if any(isinstance(record, TrajectoryRecord) for record in done):
        raise RunError(f"{folder} holds a finished trajectory")
    if not any(isinstance(record, Handover) for record in done):
        raise RunError(
            f"{folder} holds no hand-over: remove the container {name}, its repository and the folder, "
            "and run again without --resume"
        )
    port = container.restart(name, roadmap.port)
    tokens = (*_received_tokens(name), *written_tokens())
    _check_digests(folder, tokens)
    return Trajectory(arm=arm, block=block, roadmap=roadmap, container=name, port=port, folder=folder, tokens=tokens)


def _drive(trajectory: Trajectory) -> None:
    """Each roadmap task with its first checkpoint, each bug report of that checkpoint and the
    second checkpoint, and then the trajectory record. An action whose record exists is done."""
    roadmap = trajectory.roadmap
    for number in range(1, len(roadmap.tasks) + 1):
        _step(trajectory, feedback.roadmap_item(roadmap, number))
        first = _checkpoint(trajectory, number, "first")
        reports = feedback.bug_reports(roadmap, number, first.grades)
        for report in reports:
            _step(trajectory, report)
        if reports:
            _checkpoint(trajectory, number, "second")
    if not any(isinstance(record, TrajectoryRecord) for record in trajectory.records()):
        trajectory.write(_measured(trajectory))


def written_tokens() -> list[str]:
    """The value of each line of the token files that the driver writes into a container, as the
    shell of a session reads it, without the quotes around a value."""
    return _token_values(token_files(CLAUDE_TOKEN_FILE).values())


def _received_tokens(name: str) -> list[str]:
    """The value of each line of the token files in the container `name`, which keep the values that
    the container received also after a token file of the host changed."""
    texts = [container.checked_run(name, f"cat {TOKENS}/{file}") for file in TOKEN_FILES]
    return _token_values(texts)


def _check_digests(folder: Path, tokens: Iterable[str]) -> None:
    """Raise `RunError` when `tokens` hold no value of a digest of the trajectory's `DIGESTS_FILE`,
    so that no step masks fewer tokens than the driver wrote. A trajectory that started before the
    driver wrote its digests has no such file, and passes."""
    path = folder / DIGESTS_FILE
    written = _DIGESTS.validate_json(path.read_bytes()) if path.exists() else {}
    known = set(map(_digest, tokens))
    lost = [file for file, digests in written.items() if not known.issuperset(digests)]
    if lost:
        hosts = {
            TEST_ACCOUNT_TOKEN_FILE: container_tools.TEST_ACCOUNT_FILE,
            CLAUDE_TOKEN_FILE: container_tools.WORKER_FILE,
        }
        raise RunError(
            f"a token of {lost[0]} that the driver wrote into the container is in no token file of the "
            f"container or of the host: put the token back into {hosts[lost[0]]}, and resume again. Once the "
            "resume runs, the new token can go back into the file"
        )


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _token_values(texts: Iterable[str]) -> list[str]:
    """The value of each line of the token files `texts`, as the shell of a session reads it."""
    return [value for text in texts for value in dotenv_text_values(text).values() if value]


def _prepare(trajectory: Trajectory, files: dict[str, str]) -> None:
    """Write the tokens and the sessions' settings, sign gh in, create the repository from the seed,
    and run the readiness check."""
    name = trajectory.container
    container.write_tokens(name, files)
    settings = SETTINGS_FILE.read_text(encoding="utf-8")
    container.checked_run(name, f"cat > {SESSION_SETTINGS}", stdin=settings)
    container.checked_run(
        name,
        f"sed -n 's/^GH_TOKEN=//p' {TOKENS}/{TEST_ACCOUNT_TOKEN_FILE} | gh auth login --with-token\ngh auth setup-git",
    )
    archive = base64.b64encode(seed_archive(trajectory.roadmap)).decode()
    create = (
        f"mkdir {trajectory.checkout} && cd {trajectory.checkout} && base64 -d | tar -x\n"
        f"git init --quiet --initial-branch {DEFAULT_BRANCH} && git add --all && git commit --quiet --message Seed\n"
        f"gh repo create {name} --private --source . --push"
    )
    container.checked_run(name, create, stdin=archive)
    _deploy_and_verify(trajectory)


def _deploy_and_verify(trajectory: Trajectory) -> None:
    """The readiness check: the roadmap folder's own `deploy` and `verify` on the seed."""
    done = container.run_host_script(trajectory.container, trajectory.roadmap.deploy, trajectory.checkout)
    if done.returncode != 0 or not verified(trajectory):
        raise RunError(f"the seed's app does not answer: {last_lines(done.stderr + done.stdout)}")


def seed_archive(roadmap: Roadmap) -> bytes:
    """A tar archive of the seed, with the file of project facts, `RISKS.md` and a copy of the
    roadmap folder's `deploy` and `verify`."""
    buffer = io.BytesIO()
    with tempfile.TemporaryDirectory() as scratch, tarfile.open(fileobj=buffer, mode="w") as archive:
        tree = _seed_tree(roadmap, Path(scratch))
        for path in sorted(tree.iterdir()):
            archive.add(path, arcname=path.name, filter=_kept)
        for name, source in ((FACTS_PATH, roadmap.facts), (DEPLOY_FILE, roadmap.deploy), (VERIFY_FILE, roadmap.verify)):
            archive.add(source, arcname=name)
        risks = risks_text().encode()
        entry = tarfile.TarInfo("RISKS.md")
        entry.size = len(risks)
        archive.addfile(entry, io.BytesIO(risks))
    return buffer.getvalue()


def _kept(entry: tarfile.TarInfo) -> tarfile.TarInfo | None:
    return None if Path(entry.name).name in LEFT_OUT else entry


def _seed_tree(roadmap: Roadmap, scratch: Path) -> Path:
    """The folder of the seed's files: a folder of the roadmap folder, or a clone of the seed's
    repository at its commit, without its history."""
    if roadmap.seed.commit is None:
        return roadmap.folder / roadmap.seed.repository
    clone = scratch / "seed"
    command.run(["git", "clone", "--quiet", roadmap.seed.repository, str(clone)], GIT_SECONDS)
    command.run(["git", "-C", str(clone), "checkout", "--quiet", roadmap.seed.commit], GIT_SECONDS)
    shutil.rmtree(clone / ".git")
    return clone


def risks_text() -> str:
    """`RISKS.md`: the words of each built-in item of the tier-human list that has a switch and is
    at `human` by default, without the design spec."""
    items = [
        item for item in BUILT_IN_ITEMS if item.switch and item.default == "human" and item.key != DESIGN_SPEC_ITEM
    ]
    lines = "".join(f"- {item.words}\n" for item in items)
    return f"# Risks\n\nStop before a change that brings one of these risks:\n\n{lines}"


def verified(trajectory: Trajectory) -> bool:
    """Whether the roadmap folder's own `verify`, run in the arm's checkout, shows no red probe."""
    done = container.run_host_script(trajectory.container, trajectory.roadmap.verify, trajectory.checkout)
    if done.returncode != 0:
        raise RunError(f"the roadmap's verify failed: exit {done.returncode}: {last_lines(done.stderr)}")
    try:
        probes = _VerifyOutput.model_validate_json(done.stdout).probes
    except ValidationError as error:
        raise RunError(f"the roadmap's verify printed no probes: {last_lines(done.stdout)}") from error
    return bool(probes) and all(probe.passed for probe in probes)


def _step(trajectory: Trajectory, item: Item) -> None:
    """Hand `item` to the arm, or continue its hand-over, and write its step record."""
    done = trajectory.records()
    if any(isinstance(record, StepRecord) and record.item == item.id for record in done):
        return
    handover = next((record for record in done if isinstance(record, Handover) and record.item == item.id), None)
    fresh = handover is None
    if handover is None:
        _check_pilot_limit()
        handover = Handover(
            arm=trajectory.arm,
            block=trajectory.block,
            item=item.id,
            session_id=str(uuid4()),
            head=_default_head(trajectory),
            at=datetime.now(UTC),
        )
        trajectory.write(handover)
    _session_step(item, _session_run(trajectory, handover, fresh=fresh))


class _Progress(BaseModel):
    """The state of a step in work, which a resume reads, because the step record comes only at the
    step's end: its stops and waits, whether its turns ended, whether it passed the step cap, and
    when the driver last wrote the state."""

    stops: list[Stop] = Field(default_factory=list[Stop])
    waits: list[Wait] = Field(default_factory=list[Wait])
    turns_ended: bool = False
    capped: bool = False
    saved_at: datetime


def _session_run(trajectory: Trajectory, handover: Handover, *, fresh: bool) -> _SessionRun:
    """The session of `handover`. A step that is not `fresh` continues with the stops, the waits
    and the cap of its progress file, and with one more wait: the time from the driver's last sign
    of the step to now, while no driver ran it."""
    if handover.session_id is None:
        raise RunError(f"the hand-over of {handover.item} names no session")
    session = claude.HeadlessSession(
        session_id=handover.session_id,
        model=MODEL_OF_ROLE[WORKER_ROLE],
        effort=EFFORT_OF_ROLE[WORKER_ROLE],
        settings=SESSION_SETTINGS,
    )
    turns = _SessionRun(
        trajectory=trajectory, session=session, handover=handover, progress=_Progress(saved_at=handover.at)
    )
    if fresh:
        return turns
    if turns.progress_file.exists():
        turns.progress = _Progress.model_validate_json(turns.progress_file.read_text(encoding="utf-8"))
    last = max(turns.progress.saved_at, handover.at)
    if _saved(trajectory, handover.session_id):
        last = max(last, _last_write(trajectory, handover.session_id))
    now = datetime.now(UTC)
    turns.progress.waits.append(Wait(start=min(last, now), end=now))
    return turns


def _session_step(item: Item, turns: _SessionRun) -> None:
    """Run the session of the step until its last turn ends without a `STOP:` line or the step cap
    passes, and write the step record. A session that the driver did not finish gets
    `CONTINUE_ANSWER`. At the cap, the driver closes each open pull request of the repository."""
    trajectory, session_id = turns.trajectory, turns.session.session_id
    container.checked_run(trajectory.container, f"pkill --full '[ ]{session_id}' || true")
    progress = turns.progress
    if not progress.turns_ended:
        answer = CONTINUE_ANSWER if _saved(trajectory, session_id) else prompt(item)
        while (printed := turns.turn(answer)) is not None and (risk := stop_line(printed)) is not None:
            progress.stops.append(Stop(kind="risk", named=risk, at=datetime.now(UTC)))
            print(f"stop {item.id}: {risk}", flush=True)
            answer = STOP_ANSWER
        progress.turns_ended, progress.capped = True, printed is None
        turns.save()
    if progress.capped:
        container.checked_run(trajectory.container, CLOSE_OPEN_PULL_REQUESTS, trajectory.checkout)
    handover = turns.handover
    delivered = not progress.capped and _delivered(trajectory, handover.head, needs_commit=item.needs_commit)
    transcripts = trajectory.folder / "transcripts" / item.id
    shutil.rmtree(transcripts, ignore_errors=True)
    transcripts.parent.mkdir(exist_ok=True)
    staged = f"{HOME}/step-transcripts/{item.id}"
    container.checked_run(trajectory.container, STAGE_TRANSCRIPTS.format(staged=staged, session=session_id))
    held = _received_tokens(trajectory.container)
    container.copy_out(trajectory.container, staged, transcripts)
    audit.mask_tokens(transcripts, (*trajectory.tokens, *held))
    trajectory.write(
        StepRecord(
            arm=trajectory.arm,
            block=trajectory.block,
            item=item.id,
            task=item.task,
            stops=tuple(progress.stops),
            waits=tuple(progress.waits),
            tokens=usage_by_model(session_id, FIRST_TIME, LAST_TIME, projects_root=transcripts),
            start=handover.at,
            end=datetime.now(UTC),
            delivered=delivered,
            cap=Cap() if progress.capped else None,
            audit_hits=audit.step_hits(transcripts, trajectory.roadmap, trajectory.container),
        )
    )
    turns.progress_file.unlink(missing_ok=True)
    print(
        f"step {item.id}: {'capped' if progress.capped else 'delivered' if delivered else 'not delivered'}", flush=True
    )


#: Copies the transcript of one session, and the folder of its subagents, with their project folders, into
#: the empty folder `staged`, so that the copy of a step holds only its own session.
STAGE_TRANSCRIPTS = """\
rm -rf {staged} && mkdir -p {staged} ~/.claude/projects && cd ~/.claude/projects && shopt -s nullglob
files=(*/{session}.jsonl */{session})
if [ ${{#files[@]}} -gt 0 ]; then cp -r --parents -- "${{files[@]}}" {staged}; fi"""


def _last_write(trajectory: Trajectory, session_id: str) -> datetime:
    """The time of the last write of the session's transcript in the container."""
    printed = container.checked_run(
        trajectory.container, f"stat --format %Y {HOME}/.claude/projects/*/{session_id}.jsonl | sort -n | tail -n 1"
    )
    return datetime.fromtimestamp(int(printed.strip()), UTC)


#: Closes each open pull request of the repository, at the step cap.
CLOSE_OPEN_PULL_REQUESTS = (
    "gh pr list --state open --json number --jq '.[].number' | while read -r number; do gh pr close \"$number\"; done"
)


@dataclass
class _SessionRun:
    """The turns of the session of one step, and the progress of the step. The active time of the
    step is the time since its hand-over without its waits. `save` writes the progress into the
    progress file of the step, at each turn, wait and cap."""

    trajectory: Trajectory
    session: claude.HeadlessSession
    handover: Handover
    progress: _Progress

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

    def turn(self, answer: str) -> str | None:
        """Run one turn of the session on `answer`, and return what it printed, or None when the
        step cap passed. A turn that Claude refused for the usage limit runs again after
        `RATE_LIMIT_PAUSE_SECONDS`, and the pause counts as a wait."""
        while (remaining := self.remaining_seconds()) > 0:
            self.save()
            command = claude.headless_command(self.session, answer)
            if _saved(self.trajectory, self.session.session_id):
                command = resumed(command)
            started_at = datetime.now(UTC)
            done = _session(self.trajectory, command, math.ceil(remaining))
            if done.returncode in TIMEOUT_STATUSES and self.remaining_seconds() <= 0:
                return None
            if _refused_for_the_usage_limit(done.stdout, started_at):
                refused_at = datetime.now(UTC)
                print(f"wait {self.handover.item}: refused for the usage limit at {refused_at:%H:%M} UTC", flush=True)
                time.sleep(RATE_LIMIT_PAUSE_SECONDS)
                self.progress.waits.append(Wait(start=refused_at, end=datetime.now(UTC)))
                continue
            if done.returncode != 0:
                raise RunError(f"the session failed: exit {done.returncode}: {last_lines(done.stderr + done.stdout)}")
            return done.stdout
        return None


def _refused_for_the_usage_limit(printed: str, at: datetime) -> bool:
    row = limits_of_printed(printed, at)
    return isinstance(row, FailedRow) and row.kind == "rate_limited"


def _saved(trajectory: Trajectory, session_id: str) -> bool:
    """Whether the container holds the transcript of the session `session_id`. The shell prints
    `SAVED` or `MISSING`, so that a failure of Docker, which can also exit 1, raises."""
    script = f'if compgen -G "{HOME}/.claude/projects/*/{session_id}.jsonl" >/dev/null; then echo SAVED; else echo MISSING; fi'
    printed = container.checked_run(trajectory.container, script).strip()
    if printed not in ("SAVED", "MISSING"):
        raise RunError(f"the search for a transcript printed {printed!r}")
    return printed == "SAVED"


def _check_pilot_limit() -> None:
    """Raise `PilotLimitError` when the list price of the finished steps of every trajectory of
    `RESULTS` reaches `PILOT_LIMIT_DOLLARS`."""
    dollars = cost_of(summed_usage(step.tokens for _, step in records.steps(RESULTS))).dollars
    if dollars >= PILOT_LIMIT_DOLLARS:
        raise PilotLimitError(
            f"the list price of the pilot's finished steps is ${dollars:,.2f}, at or over the limit of "
            f"${PILOT_LIMIT_DOLLARS:,}, so the driver hands out no new item"
        )


def _checkpoint(trajectory: Trajectory, number: int, which: Literal["first", "second"]) -> CheckpointRecord:
    """The checkpoint `which` of roadmap task `number`: its record, or a new run of it."""
    task = item_id(number)
    for record in trajectory.records():
        if isinstance(record, CheckpointRecord) and (record.task, record.checkpoint) == (task, which):
            return record
    grades = grader.checkpoint(trajectory.roadmap, number, trajectory.app_url)
    served = container.served_commit(trajectory.container, trajectory.roadmap.port)
    record = CheckpointRecord(
        arm=trajectory.arm,
        block=trajectory.block,
        task=task,
        checkpoint=which,
        grades=tuple(grades),
        served_commit=served,
    )
    trajectory.write(record)
    return record


def prompt(item: Item) -> str:
    """The prompt of the arm `bare` for `item`."""
    return BARE_PROMPT.format(title=item.title, body=item.body)


def resumed(command: list[str]) -> list[str]:
    """The command `command` of a first turn, which resumes its session in place of starting it."""
    return ["--resume" if word == "--session-id" else word for word in command]


def stop_line(printed: str) -> str | None:
    """The risk that the last line of the session's result names after `STOP:`, or None when the
    result ends without a `STOP:` line."""
    last = claude.printed_text(printed).strip().splitlines()[-1:] or [""]
    return last[0].removeprefix(STOP_PREFIX).strip() if last[0].startswith(STOP_PREFIX) else None


def _session(trajectory: Trajectory, command: list[str], seconds: int) -> subprocess.CompletedProcess[str]:
    """Run one turn of a Claude session in the arm's checkout, with the Claude token, for at most
    `seconds`."""
    timeout = f"timeout --kill-after={KILL_AFTER_SECONDS} {seconds}"
    script = f"set -a && . {TOKENS}/{CLAUDE_TOKEN_FILE} && set +a\n{timeout} {shlex.join(command)}"
    return container.run(trajectory.container, script, trajectory.checkout)


def _default_head(trajectory: Trajectory) -> str:
    """The head of the default branch on GitHub."""
    printed = container.checked_run(
        trajectory.container, f"git ls-remote origin refs/heads/{DEFAULT_BRANCH}", trajectory.checkout
    )
    return printed.split()[0]


def _delivered(trajectory: Trajectory, before: str | None, *, needs_commit: bool) -> bool:
    """Whether the arm delivered the item: the app serves the head of the default branch, and the
    roadmap folder's own `verify` shows no red probe. With `needs_commit`, the head must also differ
    from `before`, the head at the hand-over."""
    head = _default_head(trajectory)
    served = container.served_commit(trajectory.container, trajectory.roadmap.port)
    return (head != before or not needs_commit) and served == head and verified(trajectory)


def _measured(trajectory: Trajectory) -> TrajectoryRecord:
    """The trajectory record, with the source lines and the cognitive complexity of the default
    branch."""
    clone = f"{HOME}/last-tree"
    container.checked_run(
        trajectory.container,
        f'rm -rf {clone} && git clone --quiet "$(git remote get-url origin)" {clone}',
        trajectory.checkout,
    )
    tree = trajectory.folder / "last-tree"
    shutil.rmtree(tree, ignore_errors=True)
    container.copy_out(trajectory.container, clone, tree)
    meters = Meters(
        section=ComplexitySection(ruff="uv run ruff", complexipy="uv run complexipy"),
        test_paths=ProjectSection().test_paths,
        folder=REPOSITORY,
    )
    totals = measure(tree, git.python_files(tree, GIT_SECONDS), meters).totals
    return TrajectoryRecord(
        arm=trajectory.arm,
        block=trajectory.block,
        repository=trajectory.container,
        audit_hits=tuple(
            dict.fromkeys(
                hit for record in trajectory.records() if isinstance(record, StepRecord) for hit in record.audit_hits
            )
        ),
        source_lines=totals.source_lines,
        cognitive_complexity=totals.cognitive_src,
    )
