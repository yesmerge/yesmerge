"""`yesmerge project trial`: the readiness trial of a project. The trial runs each `[setup]` step and
each `[checks]` command of the project's `yesmerge.toml` in a new worktree at the default branch of
`origin`, in two rounds, in the environment of a worker. It reports each failure, each command that
passed in one round and failed in the other, the run time of each command, and the time and the disk
size of a new worktree. After the rounds, the coverage probe tests whether the coverage report lists a
new source file that no test loads. The trial stores the result in the git folder of the primary
checkout, where `yesmerge doctor --project` reads it as a setup step of the project.

The tool stays blind to the project's language, so the trial judges each command by its exit status
only. A flaky test shows as a command that passed in one round and failed in the other, and the error
of its failed run names the test. Only the coverage probe knows three languages, by the suffixes of
`PROBE_TEXTS`."""

import os
import shlex
from collections import Counter
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from time import monotonic
from typing import Literal, NamedTuple

from pydantic import ValidationError

from yesmerge.cli.test_slots import READINESS_TRIAL, test_slot
from yesmerge.cli.worker_start import claude_environment
from yesmerge.config import load_machine_config
from yesmerge.domain.evidence import COVERAGE_LINE, NO_MEASURED_LINE, plain_text
from yesmerge.domain.measurement import is_test_path
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.origins import git
from yesmerge.project import NO_COMMAND, ProjectConfig, Step, default_branch_of, load_project_config
from yesmerge.project.commands import run_step

#: The file, inside the git folder of the primary checkout, that holds the result of the last trial.
RESULT_FILE = "yesmerge-trial.json"
#: The rounds of the trial. Round 1 runs the `[setup]` steps and then the checks. Round 2 runs the
#: checks again in the same worktree, as a worker's rerun of the checks does, and then the `[setup]`
#: steps again, as a new launch of a worker on the branch does. So a flaky test, a test that fails on
#: its second run and a step that does not survive a rerun each show.
ROUNDS = (1, 2)
#: The names of the `[checks]` commands, in the order of `yesmerge evidence run`.
PRECOMMIT = "precommit"
TESTS = "tests"
COVERAGE = "coverage"
#: The name of the check that the worktree holds no file that differs from `HEAD` after the checks of a
#: round.
CLEAN_WORKTREE = "clean worktree"
#: The name of the same check after the `[setup]` steps of round 2.
CLEAN_WORKTREE_AFTER_SETUP = "clean worktree after setup"
_BYTES_PER_MEGABYTE = 1_000_000
#: The name of the source file that the coverage probe adds, without its suffix.
PROBE_STEM = "yesmerge_coverage_probe"
#: The text of the probe file by its suffix: one function that no test calls. The probe tries only
#: these languages, because a new file of them needs no line in another file, such as the `mod` line
#: of a Rust file, and no name that another file holds too, such as the package of a Go file.
PROBE_TEXTS = {
    ".py": "def yesmerge_coverage_probe():\n    return 1\n",
    ".ts": "export function yesmergeCoverageProbe(): number {\n  return 1;\n}\n",
    ".js": "export function yesmergeCoverageProbe() {\n  return 1;\n}\n",
}
#: Every exit status, the negative status of a signal included. The probe reads the output of the
#: coverage command also when the command fails, as diff-cover does under `--fail-under`.
_EVERY_EXIT_STATUS = range(-256, 256)
#: The warning of a coverage report that leaves out the probe file, filled with the probe file and the
#: primary checkout.
LEFT_OUT_LINE = (
    "warning: the coverage report left out {file}, a new source file that no test loads. diff-cover skips such a "
    "file, so a PR that adds a source file without a test can pass [checks] min_changed_line_coverage. Let the "
    "report list each source file, such as with a test that loads each one, and run "
    "`yesmerge project trial {checkout}` again."
)

#: What the coverage probe found: the coverage report lists the probe file, the report leaves it out, or
#: the probe could not tell.
ProbeOutcome = Literal["listed", "left out", "not run"]

#: Whether a command is a `[setup]` step or a `[checks]` command.
CommandKind = Literal["setup step", "check"]


class TrialRun(FrozenModel):
    """One run of one command in one round. `passed` is None when the command did not run, because an
    earlier command failed. `failure` holds the error of a failed run."""

    round: int
    kind: CommandKind
    name: str
    passed: bool | None
    seconds: float
    failure: str | None = None


class CoverageProbe(FrozenModel):
    """What the coverage probe of a trial found, as `ProbeOutcome` says, with the probe file that it
    added, or None when it added none. `detail` says why the outcome is `not run`."""

    file: str | None
    outcome: ProbeOutcome
    detail: str | None = None


class TrialResult(FrozenModel):
    """The result of one trial: when it ran, the commit of the default branch that it ran on, the tried
    commands as `tried_commands` writes them, the seconds that git took to make the worktree, the
    seconds of the `[setup]` steps of round 1, the disk size of the worktree after them, each run, and
    the coverage probe. `coverage_probe` is None in a result that a trial stored before the probe
    existed."""

    at: datetime
    head: str
    commands: list[str]
    worktree_seconds: float
    setup_seconds: float
    worktree_bytes: int
    runs: list[TrialRun]
    coverage_probe: CoverageProbe | None = None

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
    """Run the readiness trial of the project whose repository holds `folder`, print one line per run,
    run the coverage probe of `coverage_probe`, print the report of `report_lines`, and store the
    result. Exit 1 when a command failed or did not run. The outcome of the probe leaves the exit
    status as it is. A project without `[checks]` refuses."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = git.primary_checkout(folder.expanduser().resolve(), timeout)
    config = load_project_config(checkout)
    commands = tried_commands(config)
    default_branch = default_branch_of(config.project, checkout, timeout)
    git.fetch(checkout, default_branch, timeout)
    head = git.commit_of(checkout, f"origin/{default_branch}", timeout)
    environment = claude_environment(checkout, config.runner.environment_file)
    print(f"readiness trial of {checkout} at {default_branch} {head[:8]}, in {len(ROUNDS)} rounds")
    started = monotonic()
    with git.detached_worktree(checkout, head, timeout) as worktree:
        worktree_seconds = monotonic() - started
        place = _Place(worktree, environment, timeout)
        setup = _runs_after([], _commands(ROUNDS[0], "setup step", config.setup.steps), place)
        worktree_bytes = folder_bytes(worktree)
        runs = [*setup, *_runs_after_first_setup(setup, config, place)]
        probe = coverage_probe(config, place, runs)
    result = TrialResult(
        at=datetime.now(UTC),
        head=head,
        commands=commands,
        worktree_seconds=worktree_seconds,
        setup_seconds=sum(run.seconds for run in runs if run.round == ROUNDS[0] and run.kind == "setup step"),
        worktree_bytes=worktree_bytes,
        runs=runs,
        coverage_probe=probe,
    )
    path = result_path(checkout, timeout)
    # A whole new file takes the place of the old one, so that a reader never sees half a result, and
    # of two trials that end at once, the last one stays.
    partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
    partial.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    partial.replace(path)
    for line in report_lines(result, checkout):
        print(line)
    print(f"stored the result in {path}")
    return 0 if result.passed() else 1


def tried_commands(config: ProjectConfig) -> list[str]:
    """The commands that a trial of `config` runs, one line each with its kind and its name, such as
    `check tests: uv run pytest`. A stored result counts only while these lines stay as they were."""
    steps = [("setup step", step) for step in config.setup.steps]
    steps += [("check", step) for step in _check_steps(config)]
    return [f"{kind} {step.name}: {step.run}" for kind, step in steps]


def current_result(checkout: Path, config: ProjectConfig, timeout: float) -> TrialResult | None:
    """The stored result of the last trial of the primary checkout `checkout` while it tried the commands
    of `config`. None without `[checks]`, without a stored result, and for a result of other commands. A
    stored file that holds no result refuses, naming the file. The head of the stored result does not
    count, so a later commit of the default branch needs no new trial."""
    path = result_path(checkout, timeout)
    if config.checks is None or not path.is_file():
        return None
    try:
        result = TrialResult.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as error:
        raise YesMergeError(
            f"{path} holds no result of a readiness trial: {error}. Run `yesmerge project trial {shlex.quote(str(checkout))}` again"
        ) from error
    return result if result.commands == tried_commands(config) else None


def result_path(checkout: Path, timeout: float) -> Path:
    """The file of the stored result of the primary checkout `checkout`."""
    return git.git_folder(checkout, timeout) / RESULT_FILE


def report_lines(result: TrialResult, checkout: Path) -> list[str]:
    """The time and the disk size of a new worktree, a line for each failed run, a line for each command
    that passed in one round and failed in the other, the line of `probe_line`, and the outcome, for a
    trial of the primary checkout `checkout`."""
    lines = [
        f"a new worktree: git made it in {result.worktree_seconds:.0f}s, the [setup] steps of round 1 took "
        f"{result.setup_seconds:.0f}s, and then the worktree held {result.worktree_bytes / _BYTES_PER_MEGABYTE:.0f} MB"
    ]
    lines += [f"failed: round {run.round}, {run.kind} {run.name}: {run.failure}" for run in result.runs if run.failure]
    lines += [
        f"passed in one round and failed in the other: {kind} {name}, by a flaky test or by a command that does not "
        "survive a rerun"
        for kind, name in flaky_commands(result.runs)
    ]
    if result.coverage_probe is not None:
        lines.append(probe_line(result.coverage_probe, checkout))
    if result.passed():
        return [*lines, "result: passed"]
    return [*lines, "result: failed; fix each failed command above, and run the trial again"]


def probe_line(probe: CoverageProbe, checkout: Path) -> str:
    """The line on what the coverage probe of a trial of the primary checkout `checkout` found."""
    if probe.outcome == "left out":
        return LEFT_OUT_LINE.format(file=probe.file, checkout=shlex.quote(str(checkout)))
    if probe.outcome == "listed":
        return f"coverage probe: the coverage report lists {probe.file}, a new source file that no test loads"
    return f"coverage probe: not run, because {probe.detail}"


def coverage_probe(config: ProjectConfig, place: _Place, runs: Sequence[TrialRun]) -> CoverageProbe:
    """Stage the probe file of `probe_file` in the worktree, run the `tests` command and the `coverage`
    command, and judge from the output of the coverage command whether the coverage report lists the
    file, as `probe_outcome` says. diff-cover reads the staged files too, so the file needs no commit.
    The probe runs only after rounds whose `runs` all passed, with a coverage command, and in a worktree
    that holds a source file of a suffix of `PROBE_TEXTS`."""
    steps = {step.name: step for step in _check_steps(config)}
    if not all(run.passed for run in runs):
        return CoverageProbe(file=None, outcome="not run", detail="a command of the rounds failed")
    if COVERAGE not in steps:
        return CoverageProbe(file=None, outcome="not run", detail=f"[checks] coverage is {NO_COMMAND}")
    file = probe_file(git.tracked_files(place.worktree, place.timeout), config.test_paths)
    if file is None:
        detail = f"the default branch tracks no {', '.join(PROBE_TEXTS)} file outside [project] test_paths"
        return CoverageProbe(file=None, outcome="not run", detail=detail)
    print(f"coverage probe: runs the tests and the coverage command with the new file {file}", flush=True)
    try:
        (place.worktree / file).write_text(PROBE_TEXTS[PurePosixPath(file).suffix], encoding="utf-8", newline="\n")
        git.stage_files(place.worktree, [file], place.timeout)
        with test_slot(READINESS_TRIAL, None, place.worktree) as slot:
            run_step(
                steps[TESTS],
                place.worktree,
                environment=place.environment,
                low_priority=True,
                inherited_descriptors=(slot,),
            )
        printed = run_step(
            steps[COVERAGE], place.worktree, _EVERY_EXIT_STATUS, environment=place.environment, low_priority=True
        )
    except YesMergeError as error:
        return CoverageProbe(file=file, outcome="not run", detail=f"a step of the probe failed: {error}")
    return probe_outcome(file, printed)


def probe_file(tracked: Sequence[str], test_paths: Sequence[str]) -> str | None:
    """The path of the probe file: `PROBE_STEM` with the suffix of `PROBE_TEXTS` that the most source
    files have, in the folder that holds the most source files of that suffix. A source file is a file
    of `tracked` outside `[project] test_paths`. A tie goes to the suffix that `tracked` names first,
    and to the folder first in sorted order. None when no source file has a suffix of `PROBE_TEXTS`."""
    sources = [
        PurePosixPath(path)
        for path in tracked
        if PurePosixPath(path).suffix in PROBE_TEXTS and not is_test_path(path, test_paths)
    ]
    if not sources:
        return None
    suffix = Counter(path.suffix for path in sources).most_common(1)[0][0]
    folders = Counter(path.parent for path in sources if path.suffix == suffix)
    folder = max(sorted(folders), key=lambda candidate: folders[candidate])
    return (folder / f"{PROBE_STEM}{suffix}").as_posix()


def probe_outcome(file: str, printed: str) -> CoverageProbe:
    """What the coverage probe found from the output of the coverage command: `listed` when diff-cover
    printed a changed-line coverage, because the probe file is the one changed file, `left out` when it
    printed `NO_MEASURED_LINE`, and `not run` when it printed neither."""
    text = plain_text(printed)
    if COVERAGE_LINE.search(text):
        return CoverageProbe(file=file, outcome="listed")
    if NO_MEASURED_LINE in text:
        return CoverageProbe(file=file, outcome="left out")
    detail = f"the coverage command printed no `Coverage: <n>%` line and no {NO_MEASURED_LINE!r}"
    return CoverageProbe(file=file, outcome="not run", detail=detail)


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


def _commands(number: int, kind: CommandKind, steps: Sequence[Step]) -> list[_Command]:
    """The command of each step in round `number`, as a command of `kind`."""
    return [_Command(number, kind, step) for step in steps]


def _runs_after_first_setup(setup: Sequence[TrialRun], config: ProjectConfig, place: _Place) -> list[TrialRun]:
    """The runs of the rounds after the `setup` runs of round 1, as `ROUNDS` says. The checks of each
    round run only after every step of `setup` passed. The `[setup]` steps of round 2 run also after a
    failed check, as a new launch of a worker runs them. The check of `_clean_worktree_run` follows the
    checks of each round and the `[setup]` steps of round 2."""
    checks = _check_steps(config)
    first, second = ROUNDS
    runs = _runs_after(setup, _commands(first, "check", checks), place)
    runs.append(_clean_worktree_run(first, CLEAN_WORKTREE, place))
    runs += _runs_after(setup, _commands(second, "check", checks), place)
    runs.append(_clean_worktree_run(second, CLEAN_WORKTREE, place))
    runs += _runs_after([], _commands(second, "setup step", config.setup.steps), place)
    runs.append(_clean_worktree_run(second, CLEAN_WORKTREE_AFTER_SETUP, place))
    return runs


def _runs_after(earlier: Sequence[TrialRun], commands: Sequence[_Command], place: _Place) -> list[TrialRun]:
    """The run of each command, in order, after the `earlier` runs. After a failed run, no later command
    runs, as in `yesmerge work start` and in `yesmerge evidence run`."""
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


def _clean_worktree_run(number: int, name: str, place: _Place) -> TrialRun:
    """The check of `name` in round `number` that the worktree holds no file that differs from `HEAD`
    and that git does not ignore, such as a `coverage.xml` that the tests write. `yesmerge evidence run`
    refuses such a checkout, so the trial fails on it."""
    files = git.changed_files_matching(place.worktree, "**", place.timeout)
    failure = f"the worktree holds files that differ from HEAD: {', '.join(files)}" if files else None
    print(f"round {number}, check {name}: {'failed' if files else 'passed'}")
    return TrialRun(round=number, kind="check", name=name, passed=not files, seconds=0.0, failure=failure)


def _not_run(command: _Command) -> TrialRun:
    """The run of a command that did not run, because an earlier command failed."""
    print(f"round {command.round}, {command.kind} {command.step.name}: not run, because a command before it failed")
    return TrialRun(round=command.round, kind=command.kind, name=command.step.name, passed=None, seconds=0.0)
