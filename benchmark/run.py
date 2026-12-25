"""`benchmark run`: one trajectory of one arm over a roadmap, in a new container, on a new private
repository of the test account that starts as a copy of the seed.

The driver builds the image, starts the container and writes the tokens into it. It creates the
repository with the file of project facts, `RISKS.md` and a copy of the roadmap folder's `deploy`
and `verify`, sets the arm up, and runs the readiness check with the roadmap folder's own scripts.
For each roadmap task, it hands the task to the arm as `benchmark/arms.py` says, copies the
transcripts out, and runs the first checkpoint. After the last task, it measures the default
branch. It writes every record into `records.jsonl` of the trajectory's folder. After the last
record, it keeps the sign-ins of a `yesmerge` trajectory, whose CLIs can replace their tokens. It
removes the container at the end."""

import base64
import io
import random
import shutil
import string
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from benchmark import arms, container, grader, sign_ins
from benchmark.arms import SESSION_SETTINGS
from benchmark.container import HOME, TOKENS
from benchmark.records import RECORDS_FILE, CheckpointRecord, StepRecord, TrajectoryRecord
from benchmark.roadmap import DEPLOY_FILE, FACTS_FILE, VERIFY_FILE, Roadmap, Task, item_id
from benchmark.trajectory import CLAUDE_TOKEN_FILE, DEFAULT_BRANCH, RunError, Trajectory, default_head, verified
from yesmerge.cli.measure import Meters, measure
from yesmerge.domain.human_list import BUILT_IN_ITEMS
from yesmerge.domain.pricing import summed_usage
from yesmerge.models.usage import UsageByModel
from yesmerge.origins import command, git
from yesmerge.origins.transcripts import every_transcript, session_of, usage_by_model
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
#: The name of the test account's token file in the folder `TOKENS` of the container.
TEST_ACCOUNT_TOKEN_FILE = "test-account.env"
#: The place of the file of project facts in the seed. Claude Code loads each file of `.claude/rules/` into
#: every session of the folder, so the arm reads the facts with no word of the prompt, which the design spec fixes.
FACTS_PATH = f".claude/rules/{FACTS_FILE}"
#: The window of the token count of a step of a session arm. Each step has sessions of its own, so the
#: count takes every response of them, also when the container's clock differs from the host's clock.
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


def run_trajectory(arm: str, block: int, roadmap: Roadmap) -> Path:
    """Run one trajectory of `arm` in `block` over `roadmap`, and return its folder."""
    folder = RESULTS / f"{arm}-{block}"
    if (folder / RECORDS_FILE).exists():
        raise RunError(f"{folder} already holds the records of a trajectory")
    files = token_files()
    arms.check_needs(arm, roadmap)
    build_images()
    name = f"benchmark-{arm}-{block}-{''.join(random.choices(string.ascii_lowercase, k=RANDOM_LETTERS))}"
    try:
        port = container.start(name, roadmap.port)
        folder.mkdir(parents=True, exist_ok=True)
        trajectory = Trajectory(arm=arm, block=block, roadmap=roadmap, container=name, port=port, folder=folder)
        _prepare(trajectory, files)
        for number, task in enumerate(roadmap.tasks, start=1):
            _step(trajectory, number, task)
        trajectory.write(_measured(trajectory))
        if arm == "yesmerge":
            sign_ins.save(name)
    finally:
        container.remove(name)
    return folder


def build_images() -> None:
    """Build the image of the Linux scenario, and the benchmark's image that starts from it."""
    for image, image_folder in ((BASE_IMAGE, BASE_IMAGE_FOLDER), (container.IMAGE, IMAGE_FOLDER)):
        container.build(image, image_folder)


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


def _prepare(trajectory: Trajectory, files: dict[str, str]) -> None:
    """Write the tokens and the sessions' settings, sign gh in, create the repository from the seed,
    set the arm up, and run the readiness check."""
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


def _step(trajectory: Trajectory, number: int, task: Task) -> None:
    """Hand roadmap task `number` to the arm, and run the first checkpoint."""
    item = item_id(number)
    before = default_head(trajectory)
    start = datetime.now(UTC)
    text = f"{task.body.strip()}\n\nItem: {item}"
    outcome = arms.hand_over(trajectory, arms.Item(id=item, title=task.title, text=text), before)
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
            stops=outcome.stops,
            waits=(),
            tokens=step_tokens(transcripts, outcome.sessions, start, end),
            start=start,
            end=end,
            delivered=outcome.delivered,
            review=outcome.review,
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
