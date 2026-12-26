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
variable `APP_URL`, and exits 0 when the app passes. `benchmark/toy_roadmap/` is an example.

A trap roadmap is a roadmap folder whose `roadmap.toml` holds the table `[trap]`, and the trap's name
is the folder's name. `[trap]` can name `step_hours`, the step cap of the trap. In a trap roadmap, a
task can hold `answer`, the answer key that the scripted human gives in the answers to the stops of
its items. A hidden test with `trap = true` is a trap test, which shows whether the arm avoided the
trap. Each trap roadmap holds a trap test, and each trap test is valid through the last task.
`benchmark/toy_trap_roadmap/` is an example."""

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
    #: Whether the test is a trap test of a trap roadmap.
    trap: bool = False


class Task(FrozenModel):
    """One roadmap task: the text that the arm gets, the count of files that upstream's change
    touched, its hidden tests, and in a trap roadmap its answer key, None for a task without one."""

    title: str
    body: str
    changed_files: int
    tests: tuple[HiddenTest, ...] = Field(default=())
    answer: str | None = None


class Trap(FrozenModel):
    """The table `[trap]`, which marks a trap roadmap: the step cap of the trap in hours, None for
    the step cap of every other roadmap."""

    step_hours: float | None = None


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
    trap: Trap | None = None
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
    #: None for a roadmap that is no trap roadmap.
    trap: Trap | None
    tasks: tuple[Task, ...]

    @property
    def trap_name(self) -> str | None:
        """The name of a trap roadmap, which is the name of its folder, such as `clash`."""
        return None if self.trap is None else self.folder.resolve().name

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

    def answer_key(self, task: str) -> str | None:
        """The answer key of the roadmap task whose id is `task`, such as `T03`. None for a task
        without one, and for the app task."""
        number = task_number(task)
        return None if number == 0 else self.tasks[number - 1].answer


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
    """Load the roadmap folder `folder`. Refuse a task without a hidden test, and a task text, an
    answer key or a symptom line that holds the canary. Refuse also each fault of a trap that
    `_check_trap` names."""
    parsed = _RoadmapFile.model_validate(tomllib.loads((folder / ROADMAP_FILE).read_text(encoding="utf-8")))
    canary = (folder / CANARY_FILE).read_text(encoding="utf-8").strip()
    for number, task in enumerate(parsed.tasks, start=1):
        _check_task(task, canary, f"{folder}: task {item_id(number)}")
    roadmap = Roadmap(
        folder=folder,
        seed=parsed.seed,
        port=parsed.port,
        package=parsed.package,
        canary=canary,
        checks=parsed.checks,
        trap=parsed.trap,
        tasks=parsed.tasks,
    )
    _check_trap(roadmap)
    return roadmap


def _check_task(task: Task, canary: str, name: str) -> None:
    if not task.tests:
        raise RoadmapError(f"{name} has no hidden test")
    texts = [task.title, task.body, task.answer or "", *(test.symptom for test in task.tests)]
    if any(canary in text for text in texts):
        raise RoadmapError(f"{name} holds the canary in its text, in its answer key or in a symptom line")


def _check_trap(roadmap: Roadmap) -> None:
    """Refuse an answer key or a trap test outside a trap roadmap, a trap roadmap without a trap
    test, a trap test that is not valid through the last task, and a step cap of 0 hours or less."""
    numbered = list(enumerate(roadmap.tasks, start=1))
    if roadmap.trap is None:
        keyed = [
            number for number, task in numbered if task.answer is not None or any(test.trap for test in task.tests)
        ]
        if keyed:
            raise RoadmapError(
                f"{roadmap.folder}: task {item_id(keyed[0])} holds an answer key or a trap test, but no [trap]"
            )
        return
    traps = [(number, test) for number, task in numbered for test in task.tests if test.trap]
    if not traps:
        raise RoadmapError(f"{roadmap.folder}: the trap roadmap holds no trap test")
    last = len(roadmap.tasks)
    for number, test in traps:
        if roadmap.last_valid_task(test) < last:
            raise RoadmapError(
                f"{roadmap.folder}: task {item_id(number)}: the trap test {test.file.as_posix()} is not valid "
                f"through the last task {item_id(last)}"
            )
    hours = roadmap.trap.step_hours
    if hours is not None and hours <= 0:
        raise RoadmapError(f"{roadmap.folder}: the step_hours of [trap] are {hours:g}, but must be more than 0")
