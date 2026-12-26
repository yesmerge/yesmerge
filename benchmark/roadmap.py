"""The model of a roadmap folder, and its loader.

A roadmap folder holds:

- `roadmap.toml`: the seed, the port of the app, the commands of `[checks]` of the arm `yesmerge`,
  and the ordered tasks with their hidden tests;
- `deploy` and `verify`: the scripts that deliver the app to production and probe it;
- `project-facts.md`: the file of project facts, which says how to run the tests;
- `CANARY`: one random string, which the first line of each hidden-test file holds;
- the hidden-test files that `roadmap.toml` names.

`roadmap.toml` can name `package`, the name under which upstream publishes its package, for the
audit of the transcripts.

A hidden test is a Python program of the standard library only. It calls the app at the URL of the
variable `APP_URL`, and exits 0 when the app passes. `benchmark/toy_roadmap/` is an example."""

import tomllib
from pathlib import Path

from pydantic import Field

from yesmerge.models import FrozenModel

ROADMAP_FILE = "roadmap.toml"
CANARY_FILE = "CANARY"
FACTS_FILE = "project-facts.md"
DEPLOY_FILE = "deploy"
VERIFY_FILE = "verify"


class RoadmapError(Exception):
    """A roadmap folder that the loader refuses. Its text names the folder and the fault."""


class HiddenTest(FrozenModel):
    """One hidden test: its file, relative to the roadmap folder, the symptom line that a bug report
    quotes, and the number of the last task at which the test is valid, None for the last task of
    the roadmap."""

    file: Path
    symptom: str
    last_valid_task: int | None = None


class Task(FrozenModel):
    """One roadmap task: the text that the arm gets, the count of files that upstream's change
    touched, and its hidden tests."""

    title: str
    body: str
    changed_files: int
    tests: tuple[HiddenTest, ...] = Field(default=())


class Seed(FrozenModel):
    """The code that each trajectory's repository starts from: a folder of the roadmap folder, or
    the URL of a git repository with its commit."""

    repository: str
    commit: str | None = None


class Checks(FrozenModel):
    """The commands that the arm `yesmerge` writes into `[checks]` of its `yesmerge.toml`: the
    command with which the seed's tests ran in the container, and the seed's own lint and coverage
    commands, or `none` where upstream documents none. `test_paths` holds the glob patterns of the
    seed's test files, which the arm writes into `[project] test_paths`."""

    precommit: str
    tests: str
    coverage: str
    test_paths: tuple[str, ...] = ()


class _RoadmapFile(FrozenModel):
    seed: Seed
    port: int
    package: str | None = None
    checks: Checks | None = None
    tasks: tuple[Task, ...]


class Roadmap(FrozenModel):
    """A loaded roadmap folder, with the text of its `CANARY` file."""

    folder: Path
    seed: Seed
    #: The port inside the container on which the app answers.
    port: int
    package: str | None
    canary: str
    #: None for a roadmap on which only the arms without YesMerge run.
    checks: Checks | None
    tasks: tuple[Task, ...]

    @property
    def deploy(self) -> Path:
        return self.folder / DEPLOY_FILE

    @property
    def verify(self) -> Path:
        return self.folder / VERIFY_FILE

    @property
    def facts(self) -> Path:
        return self.folder / FACTS_FILE

    def last_valid_task(self, test: HiddenTest) -> int:
        """The number of the last task at which `test` is valid."""
        return len(self.tasks) if test.last_valid_task is None else test.last_valid_task


def item_id(number: int) -> str:
    """The id of roadmap task `number`, counted from 1, such as `T07`. Number 0 gives `APP_TASK`."""
    return f"T{number:02d}"


#: The id of the app task, the graded task whose one hidden test passes while the deployed app answers.
APP_TASK = item_id(0)


def task_number(task: str) -> int:
    """The number of the roadmap task whose id is `task`, such as 7 for `T07`."""
    return int(task.removeprefix("T"))


def bug_report_id(after: str, task: str) -> str:
    """The id of the bug report on task `task` that the driver files after roadmap task `after`, such
    as `T07-B03` for task `T03` after task `T07`."""
    return f"{after}-B{task_number(task):02d}"


def load(folder: Path) -> Roadmap:
    """Load the roadmap folder `folder`. Refuse a task without a hidden test, and a task text or a
    symptom line that holds the canary."""
    parsed = _RoadmapFile.model_validate(tomllib.loads((folder / ROADMAP_FILE).read_text(encoding="utf-8")))
    canary = (folder / CANARY_FILE).read_text(encoding="utf-8").strip()
    for number, task in enumerate(parsed.tasks, start=1):
        _check_task(task, canary, f"{folder}: task {item_id(number)}")
    return Roadmap(
        folder=folder,
        seed=parsed.seed,
        port=parsed.port,
        package=parsed.package,
        canary=canary,
        checks=parsed.checks,
        tasks=parsed.tasks,
    )


def _check_task(task: Task, canary: str, name: str) -> None:
    if not task.tests:
        raise RoadmapError(f"{name} has no hidden test")
    texts = [task.title, task.body, *(test.symptom for test in task.tests)]
    if any(canary in text for text in texts):
        raise RoadmapError(f"{name} holds the canary in its text or in a symptom line")
