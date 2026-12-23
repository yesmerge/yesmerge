"""The measurement of a tree: the project's ruff and complexipy commands, run over one list of its
Python files."""

import shlex
import tempfile
from collections.abc import Sequence
from pathlib import Path

from yesmerge.domain.measurement import (
    COMPLEXIPY_ARGUMENTS,
    EMPTY_MEASUREMENT,
    RUFF_ARGUMENTS,
    ToolOutputs,
    is_test_path,
    parse_measurement,
)
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.complexity import Measurement
from yesmerge.project import ComplexitySection, Step
from yesmerge.project.commands import run_step


class Meters(FrozenModel):
    """The project's measuring commands, its test patterns, and the worktree whose environment runs
    the commands. A command such as `uv run ruff` finds the tool in the environment of the folder it
    runs in."""

    section: ComplexitySection
    #: The patterns of `[project] test_paths`, which tell a test file from a source file.
    test_paths: list[str]
    folder: Path


def measure(tree: Path, files: Sequence[str], meters: Meters) -> Measurement:
    """Measure `files`, paths relative to the top folder `tree`, with both tools over the same list,
    so that both numbers describe the same code. The tools run in `meters.folder`, which may be
    another worktree than `tree`, so each gets absolute file names. No file measures zero without
    running a tool."""
    if not files:
        return EMPTY_MEASUREMENT
    section, top = meters.section, tree.resolve()
    paths = [str(top / path) for path in files]
    ruff_command = _command(section.ruff, [*RUFF_ARGUMENTS, *paths])
    ruff = run_step(Step(name="ruff", run=ruff_command, timeout=section.timeout), meters.folder)
    with tempfile.TemporaryDirectory() as scratch:
        output = Path(scratch) / "complexipy.json"
        complexipy_command = _command(section.complexipy, [*COMPLEXIPY_ARGUMENTS, "--output", str(output), *paths])
        run_step(Step(name="complexipy", run=complexipy_command, timeout=section.timeout), meters.folder)
        if not output.is_file():
            raise YesMergeError(f"`{section.complexipy}` wrote no output in {meters.folder}")
        complexipy = output.read_text(encoding="utf-8")
    sources = {path: (top / path).read_bytes() for path in files if not is_test_path(path, meters.test_paths)}
    outputs = ToolOutputs(folder=meters.folder.resolve(), tree=top, ruff=ruff, complexipy=complexipy, sources=sources)
    return parse_measurement(outputs, meters.test_paths)


def _command(program: str, arguments: Sequence[str]) -> str:
    """The configured command that starts a tool, followed by the arguments, quoted for `bash`."""
    return f"{program} {shlex.join(arguments)}"
