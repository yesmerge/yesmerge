"""`benchmark run`: one trajectory of one arm over a roadmap, in a new container, on a new private
repository of the test account that starts as a copy of the seed.

The driver builds the image, starts the container and writes the tokens into it. It creates the
repository with the file of project facts, `RISKS.md` and a copy of the roadmap folder's `deploy`
and `verify`, sets the arm up, and runs the readiness check with the roadmap folder's own scripts.
For each roadmap task, it hands the task to the arm as `benchmark/arms.py` says, copies the
transcripts out, masks the token values in them, audits them, and runs the first checkpoint. It
then hands out the bug report of each failing task as one more step, and runs the second
checkpoint. After the last task, it measures the default branch. It writes every record into
`records.jsonl` of the trajectory's folder. Before the last record, it keeps the sign-ins of a
`yesmerge` trajectory, whose CLIs can replace their tokens. It removes the container at the end.

Each action of the loop first looks for its record, so that `--resume` continues a stopped
trajectory at its first unfinished action. A failure keeps the container for the resume."""

import base64
import hashlib
import io
import os
import random
import shutil
import string
import tarfile
import tempfile
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import container_tools
from container_tools import TEST_ACCOUNT_TOKEN_FILE, last_lines, token_files
from pydantic import TypeAdapter

from benchmark import arms, audit, container, feedback, grader, human, records, sign_ins, yesmerge_step
from benchmark.container import HOME, TOKENS
from benchmark.feedback import Item
from benchmark.records import RECORDS_FILE, CheckpointRecord, Handover, StepRecord, TrajectoryRecord
from benchmark.roadmap import DEPLOY_FILE, FACTS_FILE, VERIFY_FILE, Roadmap, item_id
from benchmark.step import SESSION_SETTINGS, Step, opened
from benchmark.trajectory import CLAUDE_TOKEN_FILE, DEFAULT_BRANCH, RunError, Trajectory, verified
from yesmerge.cli.measure import Meters, measure
from yesmerge.config.files import dotenv_text_values
from yesmerge.domain.human_list import BUILT_IN_ITEMS
from yesmerge.domain.pricing import cost_of, summed_usage
from yesmerge.models.usage import UsageByModel
from yesmerge.origins import command, git
from yesmerge.origins.transcripts import every_transcript, session_of, usage_by_model
from yesmerge.project import ComplexitySection, ProjectSection
from yesmerge.store.connection import DatabaseOperationalError, take_lock
from yesmerge.store.slot_locks import read_holder, write_holder
from yesmerge.workers import SETTINGS_FILE

#: The checkout of YesMerge that holds the driver, whose environment runs ruff and complexipy.
REPOSITORY = Path(__file__).resolve().parents[1]
#: The folder that holds one folder per trajectory of a roadmap that is no trap roadmap.
RESULTS = Path.home() / "benchmark-results"
#: The folder that holds one folder per trap roadmap, which holds one folder per trajectory, and the
#: pattern of the trajectories' folders below it.
TRAPS = Path.home() / "benchmark-traps"
TRAP_TRAJECTORIES = "*/*"
#: The image of the Linux scenario, from which the benchmark's image starts, and its folder.
BASE_IMAGE = "yesmerge-linux-scenario"
BASE_IMAGE_FOLDER = REPOSITORY / "scripts" / "linux_scenario"
IMAGE_FOLDER = Path(__file__).parent / "image"
#: The names of the token files in the folder `TOKENS` of the container.
TOKEN_FILES = (TEST_ACCOUNT_TOKEN_FILE, CLAUDE_TOKEN_FILE)
#: The place of the file of project facts in the seed. Claude Code loads each file of `.claude/rules/` into
#: every session of the folder, so the arm reads the facts with no word of the prompt, which the design spec fixes.
FACTS_PATH = f".claude/rules/{FACTS_FILE}"
#: The window of the token count of a step. Each step has a session of its own, so the count takes every
#: response of the session, also when the container's clock differs from the host's clock.
FIRST_TIME = datetime.min.replace(tzinfo=UTC)
LAST_TIME = datetime.max.replace(tzinfo=UTC)
#: How long one git command of the host may take.
GIT_SECONDS = 300
#: The item 4 of the tier-human list, a design spec, which no arm without YesMerge writes.
DESIGN_SPEC_ITEM = "design_specs"
#: How many random letters end the name of a trajectory's container and repository.
RANDOM_LETTERS = 6
#: The folders of a seed folder that the archive leaves out, such as the cache of a local test run.
LEFT_OUT = ("__pycache__",)
#: The paths of a seed that the archive leaves out. GitHub refuses a push of a workflow file with the
#: test account's token, which lacks the scope `workflow`, and a workflow of upstream would run in
#: GitHub Actions on each push of an arm.
LEFT_OUT_PATHS = (".github/workflows",)
#: The list price in dollars of the pilot's finished steps at which the driver hands out no new item.
#: Every trajectory folder of `RESULTS` counts.
PILOT_LIMIT_DOLLARS = 2850
#: The list price in dollars of the finished steps of the traps' pilot blocks at which the driver hands
#: out no new item of a pilot block of a trap roadmap. Every pilot block of `TRAPS` counts.
TRAP_PILOT_LIMIT_DOLLARS = 510
#: The pilot block of the trap roadmaps, and the first block that replaces a void block of the pilot.
#: Every block from that one up counts as a pilot block.
TRAP_PILOT_BLOCK = 1
FIRST_REPLACEMENT_BLOCK = 101
#: The files of a trajectory's folder that name its container, and that hold the lock of its run.
CONTAINER_FILE = "container.txt"
LOCK_FILE = "run.lock"
#: The file of a trajectory's folder that holds the SHA-256 digest of each token value that the driver
#: wrote into the container, by the token file of the container. A digest shows nobody the token.
DIGESTS_FILE = "written-tokens.json"
_DIGESTS: TypeAdapter[dict[str, tuple[str, ...]]] = TypeAdapter(dict[str, tuple[str, ...]])


class PilotLimitError(RunError):
    """The list price of the pilot's finished steps reached `PILOT_LIMIT_DOLLARS`, or for a pilot
    block of a trap roadmap the list price of the traps' pilot blocks reached
    `TRAP_PILOT_LIMIT_DOLLARS`."""


def run_trajectory(arm: str, block: int, roadmap: Roadmap, *, resume: bool, claude_alone: bool = False) -> Path:  # noqa: PLR0913 -- a bundle of the arm, the block and the roadmap would serve only this call
    """Run one trajectory of `arm` in `block` over `roadmap`, or with `resume` continue the stopped
    one, and return its folder. `claude_alone` starts a test run of `yesmerge` with the Claude
    reviewer alone, and a resume reads it from the hand-over records, so `resume` refuses it. A
    failure keeps the container."""
    if resume and claude_alone:
        raise RunError("--claude-alone starts a new test run: resume without it, from the hand-over records")
    folder = trajectory_folder(arm, block, roadmap)
    folder.mkdir(parents=True, exist_ok=True)
    with _locked(folder):
        trajectory = (
            _resumed(arm, block, roadmap) if resume else _started(arm, block, roadmap, claude_alone=claude_alone)
        )
        _drive(trajectory)
        container.remove(trajectory.container)
    return folder


def trajectory_folder(arm: str, block: int, roadmap: Roadmap) -> Path:
    """The folder of the trajectory: in `RESULTS`, or for a trap roadmap in the trap's folder of `TRAPS`."""
    results = RESULTS if roadmap.trap_name is None else TRAPS / roadmap.trap_name
    return results / f"{arm}-{block}"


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


def _started(arm: str, block: int, roadmap: Roadmap, *, claude_alone: bool) -> Trajectory:  # noqa: PLR0913 -- a bundle of the arm, the block and the roadmap would serve only this call
    """Start the container of a new trajectory, and prepare its repository."""
    folder = trajectory_folder(arm, block, roadmap)
    if (folder / CONTAINER_FILE).exists() or (folder / RECORDS_FILE).exists():
        raise RunError(f"{folder} already holds a trajectory: continue it with --resume")
    files = token_files(CLAUDE_TOKEN_FILE)
    arms.check_needs(arm, roadmap, claude_alone=claude_alone)
    build_images()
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
        claude_alone=claude_alone,
    )
    _prepare(trajectory, files)
    return trajectory


def build_images() -> None:
    """Build the image of the Linux scenario, and the benchmark's image on top of it."""
    for image, image_folder in ((BASE_IMAGE, BASE_IMAGE_FOLDER), (container.IMAGE, IMAGE_FOLDER)):
        container.build(image, image_folder)


def _resumed(arm: str, block: int, roadmap: Roadmap) -> Trajectory:
    """Start the kept container of a stopped trajectory again. A trajectory without a hand-over
    stopped before its repository was ready, so it cannot continue. A finished trajectory has no
    container any more. The arm can change the token files of the container, and the human can
    change the token files of the host, so the written tokens are the values of both."""
    folder = trajectory_folder(arm, block, roadmap)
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
    claude_alone = any(isinstance(record, Handover) and record.claude_alone for record in done)
    trajectory = Trajectory(
        arm=arm, block=block, roadmap=roadmap, container=name, port=port, folder=folder, claude_alone=claude_alone
    )
    if trajectory.signed_in:
        sign_ins.unlock(name)
    tokens = (*_received_tokens(name), *written_tokens())
    _check_digests(folder, tokens)
    return replace(trajectory, tokens=tokens)


def _drive(trajectory: Trajectory) -> None:
    """Each roadmap task with its first checkpoint, each bug report of that checkpoint and the
    second checkpoint, and then the trajectory record. An action whose record exists is done. A
    `yesmerge` trajectory keeps its sign-ins before its record, because a resume refuses a
    trajectory with a record."""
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
        if trajectory.signed_in:
            sign_ins.save(trajectory.container)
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
    arms.prepare(trajectory)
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
    left_out = Path(entry.name).name in LEFT_OUT or entry.name in LEFT_OUT_PATHS
    return None if left_out else entry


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


def _step(trajectory: Trajectory, item: Item) -> None:
    """Hand `item` to the arm, or continue its hand-over, and write its step record."""
    done = trajectory.records()
    if any(isinstance(record, StepRecord) and record.item == item.id for record in done):
        return
    handover = next((record for record in done if isinstance(record, Handover) and record.item == item.id), None)
    fresh = handover is None
    if handover is None:
        _check_pilot_limit(trajectory)
        handover = arms.hand_over(trajectory, item)
    step = opened(trajectory, handover, fresh=fresh)
    arms.work(step, item)
    _record(step, item)


def _record(step: Step, item: Item) -> None:
    """Copy the transcripts of the step out, and write its step record. The tokens of a `yesmerge`
    step add the tokens of its Codex and Gemini runs, of the reviews and of the direction check. The
    token window of a step starts at the end of the trajectory's newest step record, so that the
    windows of consecutive steps meet and the time of a checkpoint between them counts too. The first
    step's window starts at its hand-over. The copy of a session arm holds only the step's own
    sessions, so `typed_stops` reads every message of the copy, whatever the container's clock says.
    The copy of `yesmerge` holds every session, so `typed_stops` reads the messages since the
    hand-over."""
    trajectory, handover, progress = step.trajectory, step.handover, step.progress
    transcripts = trajectory.folder / "transcripts" / item.id
    shutil.rmtree(transcripts, ignore_errors=True)
    transcripts.parent.mkdir(exist_ok=True)
    staged = f"{HOME}/step-transcripts/{item.id}"
    sessions = step.sessions()
    patterns = "*" if sessions is None else " ".join(f"*/{session}.jsonl */{session}" for session in sessions)
    container.checked_run(trajectory.container, STAGE_TRANSCRIPTS.format(staged=staged, patterns=patterns))
    held = _received_tokens(trajectory.container)
    container.copy_out(trajectory.container, staged, transcripts)
    audit.mask_tokens(transcripts, (*trajectory.tokens, *held))
    end = datetime.now(UTC)
    since = max((record.end for record in trajectory.records() if isinstance(record, StepRecord)), default=handover.at)
    tokens = step_tokens(transcripts, sessions, since, end)
    if trajectory.arm == "yesmerge":
        tokens = summed_usage([tokens, yesmerge_step.codex_and_gemini_tokens(trajectory, since, end)])
    trajectory.write(
        StepRecord(
            arm=trajectory.arm,
            block=trajectory.block,
            item=item.id,
            task=item.task,
            stops=human.typed_stops(progress.stops, transcripts, handover.at if sessions is None else FIRST_TIME),
            waits=tuple(progress.waits),
            tokens=tokens,
            start=handover.at,
            end=end,
            delivered=progress.delivered,
            cap=progress.cap,
            audit_hits=(
                *audit.step_hits(transcripts, trajectory.roadmap, trajectory.container),
                *dict.fromkeys(progress.session_hits),
                *audit.remote_settings_hits(container.checked_run(trajectory.container, audit.REMOTE_SETTINGS)),
            ),
            review=arms.review_of(step),
            interrupted=progress.interrupted,
        )
    )
    step.progress_file.unlink(missing_ok=True)
    ended = "capped" if progress.cap is not None else "delivered" if progress.delivered else "not delivered"
    print(f"step {item.id}: {ended}", flush=True)


#: Copies the transcripts of the step's sessions, and the folders of their subagents, with their
#: project folders, into the empty folder `staged`, so that the copy of a step holds only its own
#: sessions. The pattern `*` copies every project folder.
STAGE_TRANSCRIPTS = """\
rm -rf {staged} && mkdir -p {staged} ~/.claude/projects && cd ~/.claude/projects && shopt -s nullglob
files=({patterns})
if [ ${{#files[@]}} -gt 0 ]; then cp -r --parents -- "${{files[@]}}" {staged}; fi"""


def step_tokens(transcripts: Path, sessions: tuple[str, ...] | None, start: datetime, end: datetime) -> UsageByModel:  # noqa: PLR0913 -- a bundle of the window would serve only this call
    """The tokens of a step in the copied `transcripts`: every response of the step's `sessions`, or
    with None, of every session from `start` up to `end`. A `yesmerge` step names no session,
    because the runner starts the worker's sessions and the reviewers' sessions."""
    if sessions is not None:
        return summed_usage(
            usage_by_model(session, FIRST_TIME, LAST_TIME, projects_root=transcripts) for session in sessions
        )
    every_session = {session for path in every_transcript(transcripts) if (session := session_of(path)) is not None}
    return summed_usage(
        usage_by_model(session, start, end, projects_root=transcripts) for session in sorted(every_session)
    )


def _check_pilot_limit(trajectory: Trajectory) -> None:
    """Raise `PilotLimitError` when the list price of the finished steps reaches the limit: of every
    trajectory of `RESULTS` for a roadmap that is no trap roadmap, and of every pilot block of `TRAPS`
    for a pilot block of a trap roadmap. A later block of a trap roadmap has no limit here."""
    if trajectory.roadmap.trap is None:
        steps = [step for _, step in records.steps(RESULTS)]
        _check_limit(steps, PILOT_LIMIT_DOLLARS, "the pilot's finished steps")
    elif _pilot_block(trajectory.block):
        steps = [step for _, step in records.steps(TRAPS, TRAP_TRAJECTORIES) if _pilot_block(step.block)]
        _check_limit(steps, TRAP_PILOT_LIMIT_DOLLARS, "the finished steps of the traps' pilot blocks")


def _check_limit(steps: list[StepRecord], limit: int, spent: str) -> None:
    """Raise `PilotLimitError` when the list price of `steps`, which `spent` names, reaches `limit`."""
    dollars = cost_of(summed_usage(step.tokens for step in steps)).dollars
    if dollars >= limit:
        raise PilotLimitError(
            f"the list price of {spent} is ${dollars:,.2f}, at or over the limit of ${limit:,}, so the driver "
            "hands out no new item"
        )


def _pilot_block(block: int) -> bool:
    """Whether `block` is a pilot block of the trap roadmaps: the pilot block, or a block that
    replaces a void block of the pilot."""
    return block == TRAP_PILOT_BLOCK or block >= FIRST_REPLACEMENT_BLOCK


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


def _measured(trajectory: Trajectory) -> TrajectoryRecord:
    """The trajectory record, with the source lines and the cognitive complexity of the default
    branch, and for `yesmerge` the catches of the cycle."""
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
        catches=yesmerge_step.catches(trajectory) if trajectory.arm == "yesmerge" else {},
    )
