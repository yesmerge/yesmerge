"""`yesmerge project trial`: the readiness trial of a project. The trial runs each `[setup]` step and
each `[checks]` command of the project's `yesmerge.toml` in a new worktree at the default branch of
`origin`, in two rounds, in the environment of a worker. It reports each failure, each command that
passed in one round and failed in the other, the run time of each command, and the time and the disk
size of a new worktree. It stores the result in the git folder of the primary checkout, where
`yesmerge doctor --project` reads it as a setup step of the project.

The tool stays blind to the project's language, so the trial judges each command by its exit status
only. A flaky test shows as a command that passed in one round and failed in the other, and the error
of its failed run names the test."""

import os
import shlex
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Literal, NamedTuple

from pydantic import ValidationError

from yesmerge.cli.test_slots import READINESS_TRIAL, test_slot
from yesmerge.cli.worker_start import claude_environment
from yesmerge.config import load_machine_config
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.origins import git
from yesmerge.project import ProjectConfig, Step, default_branch_of, load_project_config
from yesmerge.project.commands import run_step

#: The file, inside the git folder of the primary checkout, that holds the result of the last trial.
RESULT_FILE = "yesmerge-trial.json"
#: The rounds of the trial. The second round runs every command again in the same worktree, as a
#: worker's retry does, so that a flaky test or a step that does not survive a rerun shows.
ROUNDS = (1, 2)
#: The names of the `[checks]` commands, in the order of `yesmerge evidence run`.
PRECOMMIT = "precommit"
TESTS = "tests"
COVERAGE = "coverage"
#: The name of the check that the worktree holds no file that differs from `HEAD` after a round.
CLEAN_WORKTREE = "clean worktree"
_BYTES_PER_MEGABYTE = 1_000_000

#: Whether a command is a `[setup]` step or a `[checks]` command.
CommandKind = Literal["setup step", "check"]


class TrialRun(FrozenModel):
    """One run of one command in one round. `passed` is None when the command did not run, because an
    earlier command of the round failed. `failure` holds the error of a failed run."""

    round: int
    kind: CommandKind
    name: str
    passed: bool | None
    seconds: float
    failure: str | None = None


class TrialResult(FrozenModel):
    """The result of one trial: when it ran, the commit of the default branch that it ran on, the tried
    commands as `tried_commands` writes them, the seconds that git took to make the worktree, the
    seconds of the `[setup]` steps of round 1, the disk size of the worktree after them, and each run."""

    at: datetime
    head: str
    commands: list[str]
    worktree_seconds: float
    setup_seconds: float
    worktree_bytes: int
    runs: list[TrialRun]

    def passed(self) -> bool:
        """Whether every command ran and passed in every round."""
        return all(run.passed for run in self.runs)


class _Place(NamedTuple):
    """Where the commands of the trial run: the worktree, the environment of a worker, and the time limit
    of a git call."""

    worktree: Path
    environment: dict[str, str]
    timeout: float


class _Command(NamedTuple):
    """One command of one round."""

    round: int
    kind: CommandKind
    step: Step


def trial(folder: Path) -> int:
    """Run the readiness trial of the project whose repository holds `folder`, print one line per run
    and then the report of `report_lines`, and store the result. Exit 1 when a command failed or did
    not run. A project without `[checks]` refuses."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = git.primary_checkout(folder.expanduser().resolve(), timeout)
    config = load_project_config(checkout)
    checks = _check_steps(config)
    default_branch = default_branch_of(config.project, checkout, timeout)
    git.fetch(checkout, default_branch, timeout)
    head = git.commit_of(checkout, f"origin/{default_branch}", timeout)
    environment = claude_environment(checkout, config.runner.environment_file)
    print(f"readiness trial of {checkout} at {default_branch} {head[:8]}, in {len(ROUNDS)} rounds")
    started = monotonic()
    with git.detached_worktree(checkout, head, timeout) as worktree:
        worktree_seconds = monotonic() - started
        place = _Place(worktree, environment, timeout)
        runs: list[TrialRun] = []
        worktree_bytes = 0
        for number in ROUNDS:
            setup = _runs_after([], [_Command(number, "setup step", step) for step in config.setup.steps], place)
            if number == ROUNDS[0]:
                worktree_bytes = folder_bytes(worktree)
            runs += setup + _runs_after(setup, [_Command(number, "check", step) for step in checks], place)
            runs.append(_clean_worktree_run(number, place))
    result = TrialResult(
        at=datetime.now(UTC),
        head=head,
        commands=tried_commands(config),
        worktree_seconds=worktree_seconds,
        setup_seconds=sum(run.seconds for run in runs if run.round == ROUNDS[0] and run.kind == "setup step"),
        worktree_bytes=worktree_bytes,
        runs=runs,
    )
    path = result_path(checkout, timeout)
    # A whole new file takes the place of the old one, so that a reader never sees half a result, and
    # of two trials that end at once, the last one stays.
    partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
    partial.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    partial.replace(path)
    for line in report_lines(result):
        print(line)
    print(f"stored the result in {path}")
    return 0 if result.passed() else 1


def tried_commands(config: ProjectConfig) -> list[str]:
    """The commands that a trial of `config` runs, one line each with its kind and its name, such as
    `check tests: uv run pytest`. A stored result counts only while these lines stay as they were."""
    steps = [("setup step", step) for step in config.setup.steps]
    steps += [("check", step) for step in _check_steps(config)]
    return [f"{kind} {step.name}: {step.run}" for kind, step in steps]


def trial_passed(checkout: Path, config: ProjectConfig, timeout: float) -> bool:
    """Whether the stored result of the last trial of the primary checkout `checkout` passed, and tried
    the commands of `config`. False without `[checks]` and without a stored result. A stored file that
    holds no result refuses, naming the file. The head of the stored result does not count, so a later
    commit of the default branch needs no new trial."""
    path = result_path(checkout, timeout)
    if config.checks is None or not path.is_file():
        return False
    try:
        result = TrialResult.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as error:
        raise YesMergeError(
            f"{path} holds no result of a readiness trial: {error}. Run `yesmerge project trial {shlex.quote(str(checkout))}` again"
        ) from error
    return result.passed() and result.commands == tried_commands(config)


def result_path(checkout: Path, timeout: float) -> Path:
    """The file of the stored result of the primary checkout `checkout`."""
    return git.git_folder(checkout, timeout) / RESULT_FILE


def report_lines(result: TrialResult) -> list[str]:
    """The time and the disk size of a new worktree, a line for each failed run, a line for each command
    that passed in one round and failed in the other, and the outcome."""
    lines = [
        f"a new worktree: git made it in {result.worktree_seconds:.0f}s, the [setup] steps of round 1 took "
        f"{result.setup_seconds:.0f}s, and then the worktree held {result.worktree_bytes / _BYTES_PER_MEGABYTE:.0f} MB"
    ]
    lines += [f"failed: round {run.round}, {run.kind} {run.name}: {run.failure}" for run in result.runs if run.failure]
    lines += [
        f"passed in one round and failed in the other: {kind} {name}, by a flaky test or by a step that does not "
        "survive a rerun"
        for kind, name in flaky_commands(result.runs)
    ]
    if result.passed():
        return [*lines, "result: passed"]
    return [*lines, "result: failed; fix each failed command above, and run the trial again"]


def flaky_commands(runs: Sequence[TrialRun]) -> list[tuple[CommandKind, str]]:
    """The kind and the name of each command that passed in one round and failed in another, in the
    order of the first round."""
    outcomes: dict[tuple[CommandKind, str], set[bool]] = {}
    for run in runs:
        if run.passed is not None:
            outcomes.setdefault((run.kind, run.name), set()).add(run.passed)
    return [command for command, seen in outcomes.items() if seen == {True, False}]


def folder_bytes(folder: Path) -> int:
    """The size of each file below `folder`, summed. The walk follows no link to a folder, and a link to a
    file counts by its own size, so that no file counts twice."""
    return sum((Path(root) / name).lstat().st_size for root, _folders, files in os.walk(folder) for name in files)


def _check_steps(config: ProjectConfig) -> list[Step]:
    """The `[checks]` commands as steps, in the order of `yesmerge evidence run`, each with the time that
    `[deliver] merge_result timeout` gives a check. A command of `NO_COMMAND` is no step. A project
    without `[checks]` refuses."""
    checks = config.checks
    if checks is None:
        raise YesMergeError(
            "yesmerge.toml has no [checks]; write the precommit, tests and coverage commands first, as the setup "
            "step of [checks] of `yesmerge doctor --project` says"
        )
    limit = config.deliver.merge_result.timeout
    commands = {PRECOMMIT: checks.precommit_command(), TESTS: checks.tests, COVERAGE: checks.coverage_command()}
    return [Step(name=name, run=command, timeout=limit) for name, command in commands.items() if command is not None]


def _runs_after(earlier: Sequence[TrialRun], commands: Sequence[_Command], place: _Place) -> list[TrialRun]:
    """The run of each command, in order, after the `earlier` runs of the round. After a failed run, no
    later command of the round runs, as in `yesmerge work start` and in `yesmerge evidence run`."""
    runs: list[TrialRun] = []
    for command in commands:
        ready = all(run.passed for run in [*earlier, *runs])
        runs.append(_timed_run(command, place) if ready else _not_run(command))
    return runs


@contextmanager
def _held_slot(command: _Command, place: _Place) -> Generator[tuple[int, ...]]:
    """The descriptors that the command inherits: the one of the machine's test slot, held while the
    block runs, for the `tests` check, as in `yesmerge evidence run`, and none for every other command."""
    if (command.kind, command.step.name) != ("check", TESTS):
        yield ()
        return
    with test_slot(READINESS_TRIAL, None, place.worktree) as slot:
        yield (slot,)


def _timed_run(command: _Command, place: _Place) -> TrialRun:
    """Run the command in the worktree, as `run_step` runs a step, print its line, and return its run. A
    check runs at low OS priority, as in `yesmerge evidence run`. The run time leaves out the wait for the
    test slot."""
    failure = None
    with _held_slot(command, place) as descriptors:
        started = monotonic()
        try:
            run_step(
                command.step,
                place.worktree,
                environment=place.environment,
                low_priority=command.kind == "check",
                inherited_descriptors=descriptors,
            )
        except YesMergeError as error:
            failure = str(error)
        seconds = monotonic() - started
    outcome = "passed" if failure is None else "failed"
    print(f"round {command.round}, {command.kind} {command.step.name}: {outcome} in {seconds:.0f}s", flush=True)
    return TrialRun(
        round=command.round,
        kind=command.kind,
        name=command.step.name,
        passed=failure is None,
        seconds=seconds,
        failure=failure,
    )


def _clean_worktree_run(number: int, place: _Place) -> TrialRun:
    """The check that the worktree holds no file that differs from `HEAD` and that git does not ignore,
    such as a `coverage.xml` that the tests write, after the commands of the round. `yesmerge evidence run`
    refuses such a checkout, so the trial fails on it."""
    files = git.changed_files_matching(place.worktree, "**", place.timeout)
    failure = f"the worktree holds files that differ from HEAD: {', '.join(files)}" if files else None
    print(f"round {number}, check {CLEAN_WORKTREE}: {'failed' if files else 'passed'}")
    return TrialRun(round=number, kind="check", name=CLEAN_WORKTREE, passed=not files, seconds=0.0, failure=failure)


def _not_run(command: _Command) -> TrialRun:
    """The run of a command that did not run, because an earlier command of the round failed."""
    print(f"round {command.round}, {command.kind} {command.step.name}: not run, because a command before it failed")
    return TrialRun(round=command.round, kind=command.kind, name=command.step.name, passed=None, seconds=0.0)
