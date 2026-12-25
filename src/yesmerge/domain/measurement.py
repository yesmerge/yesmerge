"""The measurement of one tree: the arguments YesMerge gives ruff and complexipy, the parser of
their output, the size counts of a source file, the lines of source files that hold code, and the
split of source files from test files."""

import ast
import importlib.util
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, TypeAdapter, ValidationError

from yesmerge.domain.code_change import code_line_count
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.complexity import MISSING_FILE, FileChange, FileTotals, Measurement, Totals

#: ruff reports each function's cyclomatic complexity as a C901 finding at a threshold of 0.
#: `--exit-zero` keeps a finding from failing the run, `--ignore-noqa` counts a suppressed
#: function, and `--isolated` keeps the project's ruff settings out of the count.
RUFF_ARGUMENTS = (
    "check", "--no-cache", "--isolated", "--ignore-noqa", "--exit-zero",
    "--select", "C901", "--config", "lint.mccabe.max-complexity=0", "--output-format", "json",
)  # fmt: skip
#: complexipy reports each function's cognitive complexity. The threshold sits out of reach, so a
#: non-zero exit means a file it could not parse. `--no-ignore` counts a suppressed function, and
#: `--check-script` counts the code at the top level of a file. YesMerge adds `--output <file>`.
COMPLEXIPY_ARGUMENTS = (
    "--quiet", "--snapshot-ignore", "--no-ignore", "--check-script",
    "--max-complexity-allowed", "999999", "--output-format", "json",
)  # fmt: skip
#: The one rule the ruff run selects. Any other code, such as `invalid-syntax`, names a file ruff
#: could not measure.
_COMPLEXITY_CODE = "C901"
#: The complexity in a C901 message, such as "`build` is too complex (12 > 0)".
_RUFF_COMPLEXITY = re.compile(r"\((?P<complexity>\d+) > \d+\)")


class ToolOutputs(FrozenModel):
    """What the two tools printed about one tree, and the bytes of each source file they measured.
    The tools ran in `folder` and were given absolute file names. ruff prints each name absolute,
    and complexipy prints a name under `folder` relative to it."""

    folder: Path
    #: The top folder of the measured tree. With `folder`, its symlinks are resolved.
    tree: Path
    ruff: str
    complexipy: str
    sources: dict[str, bytes]


class _RuffFinding(BaseModel):
    model_config = ConfigDict(extra="ignore")

    filename: StrictStr
    code: StrictStr | None
    message: StrictStr


class _ComplexipyRow(BaseModel):
    model_config = ConfigDict(extra="ignore")

    path: StrictStr
    complexity: StrictInt = Field(ge=0)


_RUFF_OUTPUT = TypeAdapter(list[_RuffFinding])
_COMPLEXIPY_OUTPUT = TypeAdapter(list[_ComplexipyRow])

EMPTY_MEASUREMENT = Measurement(
    totals=Totals(
        cognitive_src=0,
        cognitive_tests=0,
        cyclomatic_src=0,
        source_lines=0,
        source_functions=0,
        source_classes=0,
        source_parameters=0,
    ),
    per_file={},
)


def is_test_path(path: str, test_paths: Iterable[str]) -> bool:
    """Whether a path relative to the tree's top folder matches one of the glob patterns of
    `[project] test_paths`."""
    return any(PurePosixPath(path).full_match(pattern) for pattern in test_paths)


def parse_measurement(outputs: ToolOutputs, test_paths: Sequence[str]) -> Measurement:
    """The measurement of a tree from what the tools printed. Output this YesMerge cannot read
    raises, so that a changed tool never shrinks the numbers."""
    findings = _parsed(_RUFF_OUTPUT, outputs.ruff, "ruff")
    rows = _parsed(_COMPLEXIPY_OUTPUT, outputs.complexipy, "complexipy")
    cyclomatic = _cyclomatic_by_file(findings, outputs)
    cognitive = Counter[str]()
    for row in rows:
        cognitive[_tree_path(row.path, outputs, "complexipy")] += row.complexity
    counts = {path: _source_counts(path, source) for path, source in outputs.sources.items()}
    per_file = {
        path: _file_totals(cognitive[path], cyclomatic[path], counts.get(path))
        for path in cyclomatic.keys() | cognitive.keys() | counts.keys()
    }
    source_files = [file for path, file in per_file.items() if not is_test_path(path, test_paths)]
    test_files = [file for path, file in per_file.items() if is_test_path(path, test_paths)]
    sizes = sum(counts.values(), Counter[str]())
    totals = Totals(
        cognitive_src=sum(file.cognitive for file in source_files),
        cognitive_tests=sum(file.cognitive for file in test_files),
        cyclomatic_src=sum(file.cyclomatic for file in source_files),
        source_lines=sizes["lines"],
        source_functions=sizes["functions"],
        source_classes=sizes["classes"],
        source_parameters=sizes["parameters"],
    )
    return Measurement(totals=totals, per_file=per_file)


class LineSplit(FrozenModel):
    """The lines of a set of source files, and how many of them hold code."""

    lines: int
    code_lines: int

    @property
    def lines_per_code_line(self) -> float:
        """The lines of the files for each line of code, which counts the docstrings, the comments
        and the blank lines at the density that the files hold them."""
        if self.code_lines == 0:
            raise YesMergeError("the source files hold no line of code, so they give no lines per code line")
        return self.lines / self.code_lines


def line_split(sources: Mapping[str, bytes]) -> LineSplit:
    """The lines of the source files, counted as a checkpoint counts the source lines, and the lines
    among them that hold code, as `code_line_count` counts them. Python's own rules decode each file."""
    lines = code_lines = 0
    for path, source in sources.items():
        _parsed_source(path, source)
        lines += _line_count(source)
        code_lines += code_line_count(importlib.util.decode_source(source))
    return LineSplit(lines=lines, code_lines=code_lines)


def file_changes(
    base: Mapping[str, FileTotals], head: Mapping[str, FileTotals], changed: Iterable[str]
) -> dict[str, FileChange]:
    """Each changed file's totals at the merge base and at the head. A file missing from a side
    counts zero there."""
    return {
        path: FileChange(base=base.get(path, MISSING_FILE), head=head.get(path, MISSING_FILE))
        for path in sorted(changed)
    }


def _parsed[Row](adapter: TypeAdapter[list[Row]], output: str, tool: str) -> list[Row]:
    try:
        return adapter.validate_json(output)
    except ValidationError as error:
        raise YesMergeError(f"{tool} printed what this YesMerge cannot read: {error}") from error


def _cyclomatic_by_file(findings: Sequence[_RuffFinding], outputs: ToolOutputs) -> Counter[str]:
    by_file = Counter[str]()
    for finding in findings:
        match = _RUFF_COMPLEXITY.search(finding.message)
        if finding.code != _COMPLEXITY_CODE or match is None:
            raise YesMergeError(f"ruff could not measure {finding.filename}: {finding.code} {finding.message}")
        by_file[_tree_path(finding.filename, outputs, "ruff")] += int(match["complexity"])
    return by_file


def _tree_path(printed: str, outputs: ToolOutputs, tool: str) -> str:
    """A file name a tool printed, as a path relative to the top folder of the measured tree."""
    path = outputs.folder / printed
    if not path.is_relative_to(outputs.tree):
        raise YesMergeError(f"{tool} named {printed}, which is outside the measured tree {outputs.tree}")
    return path.relative_to(outputs.tree).as_posix()


def _file_totals(cognitive: int, cyclomatic: int, counts: Counter[str] | None) -> FileTotals:
    """The totals of one file. `counts` holds the size counts of a source file, and is None for a
    file whose sizes YesMerge does not count, such as a test file."""
    if counts is None:
        return FileTotals(cognitive=cognitive, cyclomatic=cyclomatic)
    return FileTotals(
        cognitive=cognitive,
        cyclomatic=cyclomatic,
        lines=counts["lines"],
        functions=counts["functions"],
        classes=counts["classes"],
        parameters=counts["parameters"],
    )


def _parsed_source(path: str, source: bytes) -> ast.Module:
    """The syntax tree of one source file. `ast` reads the bytes, so it applies the encoding rules
    Python itself applies to a source file."""
    try:
        return ast.parse(source)
    except SyntaxError as error:
        raise YesMergeError(f"{path} does not parse: {error}") from error


def _line_count(source: bytes) -> int:
    """The lines of one file, with a last line that lacks its newline."""
    return source.count(b"\n") + (1 if source and not source.endswith(b"\n") else 0)


def _source_counts(path: str, source: bytes) -> Counter[str]:
    """The lines, functions, classes and parameters of one source file."""
    tree = _parsed_source(path, source)
    counts = Counter[str](lines=_line_count(source))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            counts["classes"] += 1
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            arguments = node.args
            counts["functions"] += 1
            counts["parameters"] += len(arguments.posonlyargs) + len(arguments.args) + len(arguments.kwonlyargs)
            counts["parameters"] += (arguments.vararg is not None) + (arguments.kwarg is not None)
    return counts
