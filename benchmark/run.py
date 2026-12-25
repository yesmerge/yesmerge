"""`benchmark run`: one trajectory of the arm `bare` over a roadmap, in a new container, on a new
private repository of the test account that starts as a copy of the seed.

The driver builds the image, starts the container and writes the tokens into it. It creates the
repository with the file of project facts, `RISKS.md` and a copy of the roadmap folder's `deploy`
and `verify`, and runs the readiness check with the roadmap folder's own scripts. For each roadmap
task, it hands the task to one headless Claude session, resumes the session after each `STOP:` line,
copies the transcripts out, and runs the first checkpoint. After the last task, it measures the
default branch. It writes every record into `records.jsonl` of the trajectory's folder, and removes
the container at the end."""

import base64
import io
import random
import shlex
import shutil
import string
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from benchmark import container, grader
from benchmark.container import HOME, TOKENS
from benchmark.records import (
    RECORDS_FILE,
    AnyRecord,
    CheckpointRecord,
    Handover,
    StepRecord,
    Stop,
    TrajectoryRecord,
    append,
)
from benchmark.roadmap import DEPLOY_FILE, FACTS_FILE, VERIFY_FILE, Roadmap, Task, item_id
from yesmerge.cli.measure import Meters, measure
from yesmerge.domain.human_list import BUILT_IN_ITEMS
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.models import FrozenModel
from yesmerge.models.deliveries import Probe
from yesmerge.origins import claude, git
from yesmerge.origins.transcripts import usage_by_model
from yesmerge.project import ComplexitySection, ProjectSection
from yesmerge.workers import SETTINGS_FILE

#: The checkout of YesMerge that holds the driver, whose environment runs ruff and complexipy.
REPOSITORY = Path(__file__).resolve().parents[1]
#: The folder that holds one folder per trajectory.
RESULTS = Path.home() / "benchmark-results"
#: The image of the Linux scenario, from which the benchmark's image starts, and its folder.
BASE_IMAGE = "yesmerge-linux-scenario"
BASE_IMAGE_FOLDER = REPOSITORY / "scripts" / "linux_scenario"
IMAGE_FOLDER = Path(__file__).parent / "image"
#: The token of the test account, as `GH_TOKEN=<the token>`, and the machine's file with the Claude token line.
TEST_ACCOUNT_FILE = Path.home() / ".config" / "yesmerge" / "test-account.env"
WORKER_FILE = Path.home() / ".config" / "yesmerge" / "worker.env"
CLAUDE_TOKEN_KEY = "CLAUDE_CODE_OAUTH_TOKEN="
#: The names of the two token files in the folder `TOKENS` of the container.
TEST_ACCOUNT_TOKEN_FILE = "test-account.env"
CLAUDE_TOKEN_FILE = "claude.env"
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
STOP_PREFIX = "STOP:"
#: The item 4 of the tier-human list, a design spec, which no arm without YesMerge writes.
DESIGN_SPEC_ITEM = "design_specs"
#: The default branch of every trajectory's repository.
DEFAULT_BRANCH = "main"
#: How many random letters end the name of a trajectory's container and repository.
RANDOM_LETTERS = 6
#: The folders of a seed folder that the archive leaves out, such as the cache of a local test run.
LEFT_OUT = ("__pycache__",)


class RunError(Exception):
    """A trajectory that cannot go on, such as a seed whose app does not answer."""


class _VerifyOutput(FrozenModel):
    """What the roadmap folder's `verify` prints."""

    probes: tuple[Probe, ...]


@dataclass(frozen=True)
class Trajectory:
    """One trajectory: its arm, its block, its roadmap, its container, which also names its
    repository, the host's port of the app, and its folder on the host."""

    arm: str
    block: int
    roadmap: Roadmap
    container: str
    port: int
    folder: Path

    @property
    def checkout(self) -> str:
        """The arm's checkout in the container, from which production runs."""
        return f"{HOME}/{self.container}"

    @property
    def app_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def write(self, record: AnyRecord) -> None:
        append(self.folder / RECORDS_FILE, record)


def run_trajectory(arm: str, block: int, roadmap: Roadmap) -> Path:
    """Run one trajectory of `arm` in `block` over `roadmap`, and return its folder."""
    folder = RESULTS / f"{arm}-{block}"
    if (folder / RECORDS_FILE).exists():
        raise RunError(f"{folder} already holds the records of a trajectory")
    files = token_files()
    for image, image_folder in ((BASE_IMAGE, BASE_IMAGE_FOLDER), (container.IMAGE, IMAGE_FOLDER)):
        container.build(image, image_folder)
    name = f"benchmark-{arm}-{block}-{''.join(random.choices(string.ascii_lowercase, k=RANDOM_LETTERS))}"
    try:
        port = container.start(name, roadmap.port)
        folder.mkdir(parents=True, exist_ok=True)
        trajectory = Trajectory(arm=arm, block=block, roadmap=roadmap, container=name, port=port, folder=folder)
        _prepare(trajectory, files)
        for number, task in enumerate(roadmap.tasks, start=1):
            _step(trajectory, number, task)
        trajectory.write(_measured(trajectory))
    finally:
        container.remove(name)
    return folder


def token_files() -> dict[str, str]:
    """The token files of the container, by their names: the test account's file whole, and the
    Claude token line of `WORKER_FILE`."""
    for path in (TEST_ACCOUNT_FILE, WORKER_FILE):
        if not path.is_file():
            raise RunError(f"{path} is missing")
    lines = WORKER_FILE.read_text(encoding="utf-8").splitlines()
    token_line = next((line for line in lines if line.startswith(CLAUDE_TOKEN_KEY)), None)
    if token_line is None:
        raise RunError(f"{WORKER_FILE} holds no line {CLAUDE_TOKEN_KEY}")
    return {
        TEST_ACCOUNT_TOKEN_FILE: TEST_ACCOUNT_FILE.read_text(encoding="utf-8"),
        CLAUDE_TOKEN_FILE: f"{token_line}\n",
    }


def _git(*arguments: str) -> str:
    """Run one git command on the host, and return its output. A failure raises `RunError`."""
    try:
        done = subprocess.run(["git", *arguments], capture_output=True, text=True, errors="replace", check=False)
    except OSError as error:
        raise RunError(f"git {arguments[0]} could not start: {error}") from error
    if done.returncode != 0:
        raise RunError(f"git {arguments[0]} exit {done.returncode}: {container.last_lines(done.stderr)}")
    return done.stdout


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
        raise RunError(f"the seed's app does not answer: {container.last_lines(done.stderr + done.stdout)}")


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
    _git("clone", "--quiet", roadmap.seed.repository, str(clone))
    _git("-C", str(clone), "checkout", "--quiet", roadmap.seed.commit)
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
        raise RunError(f"the roadmap's verify failed: exit {done.returncode}: {container.last_lines(done.stderr)}")
    try:
        probes = _VerifyOutput.model_validate_json(done.stdout).probes
    except ValidationError as error:
        raise RunError(f"the roadmap's verify printed no probes: {container.last_lines(done.stdout)}") from error
    return bool(probes) and all(probe.passed for probe in probes)


def _step(trajectory: Trajectory, number: int, task: Task) -> None:
    """Hand roadmap task `number` to the arm, answer each stop, and run the first checkpoint."""
    item, session_id = item_id(number), str(uuid4())
    before = _default_head(trajectory)
    start = datetime.now(UTC)
    trajectory.write(Handover(arm=trajectory.arm, block=trajectory.block, item=item, session_id=session_id, at=start))
    session = claude.HeadlessSession(
        session_id=session_id,
        model=MODEL_OF_ROLE[WORKER_ROLE],
        effort=EFFORT_OF_ROLE[WORKER_ROLE],
        settings=SESSION_SETTINGS,
    )
    printed = _session(trajectory, claude.headless_command(session, prompt(item, task)))
    stops: list[Stop] = []
    while (risk := stop_line(printed)) is not None:
        stops.append(Stop(kind="risk", named=risk, at=datetime.now(UTC)))
        printed = _session(trajectory, resumed(claude.headless_command(session, STOP_ANSWER)))
    delivered = _delivered(trajectory, before)
    transcripts = trajectory.folder / "transcripts" / item
    transcripts.parent.mkdir(exist_ok=True)
    container.copy_out(trajectory.container, f"{HOME}/.claude/projects", transcripts)
    end = datetime.now(UTC)
    trajectory.write(
        StepRecord(
            arm=trajectory.arm,
            block=trajectory.block,
            item=item,
            task=item,
            stops=tuple(stops),
            waits=(),
            tokens=usage_by_model(session_id, FIRST_TIME, LAST_TIME, projects_root=transcripts),
            start=start,
            end=end,
            delivered=delivered,
        )
    )
    grades = grader.checkpoint(trajectory.roadmap, number, trajectory.app_url)
    served = container.served_commit(trajectory.container, trajectory.roadmap.port)
    trajectory.write(
        CheckpointRecord(
            arm=trajectory.arm,
            block=trajectory.block,
            task=item,
            checkpoint="first",
            grades=tuple(grades),
            served_commit=served,
        )
    )


def prompt(item: str, task: Task) -> str:
    """The prompt of the arm `bare` for roadmap task `item`. The last line of the task's text holds
    the item's id."""
    return BARE_PROMPT.format(title=task.title, body=f"{task.body.strip()}\n\nItem: {item}")


def resumed(command: list[str]) -> list[str]:
    """The command `command` of a first turn, which resumes its session in place of starting it."""
    return ["--resume" if word == "--session-id" else word for word in command]


def stop_line(printed: str) -> str | None:
    """The risk that the last line of the session's result names after `STOP:`, or None when the
    result ends without a `STOP:` line."""
    last = claude.printed_text(printed).strip().splitlines()[-1:] or [""]
    return last[0].removeprefix(STOP_PREFIX).strip() if last[0].startswith(STOP_PREFIX) else None


def _session(trajectory: Trajectory, command: list[str]) -> str:
    """Run one turn of a Claude session in the arm's checkout, with the Claude token, and return
    what it printed."""
    script = f"set -a && . {TOKENS}/{CLAUDE_TOKEN_FILE} && set +a\n{shlex.join(command)}"
    done = container.run(trajectory.container, script, trajectory.checkout)
    if done.returncode != 0:
        raise RunError(f"the session failed: exit {done.returncode}: {container.last_lines(done.stderr + done.stdout)}")
    return done.stdout


def _default_head(trajectory: Trajectory) -> str:
    """The head of the default branch on GitHub."""
    printed = container.checked_run(
        trajectory.container, f"git ls-remote origin refs/heads/{DEFAULT_BRANCH}", trajectory.checkout
    )
    return printed.split()[0]


def _delivered(trajectory: Trajectory, before: str) -> bool:
    """Whether the arm delivered the roadmap task: the default branch holds a new commit, the app
    serves it, and the roadmap folder's own `verify` shows no red probe."""
    head = _default_head(trajectory)
    served = container.served_commit(trajectory.container, trajectory.roadmap.port)
    return head != before and served == head and verified(trajectory)


def _measured(trajectory: Trajectory) -> TrajectoryRecord:
    """The trajectory record, with the source lines and the cognitive complexity of the default
    branch."""
    clone = f"{HOME}/last-tree"
    container.checked_run(
        trajectory.container, f'git clone --quiet "$(git remote get-url origin)" {clone}', trajectory.checkout
    )
    tree = trajectory.folder / "last-tree"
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
        audit_hits=None,
        source_lines=totals.source_lines,
        cognitive_complexity=totals.cognitive_src,
    )
