import json
from pathlib import Path

import pytest

from yesmerge.domain.measurement import (
    LineSplit,
    ToolOutputs,
    file_changes,
    is_test_path,
    line_split,
    parse_measurement,
)
from yesmerge.models import YesMergeError
from yesmerge.models.complexity import MISSING_FILE, FileChange, FileTotals

TREE = Path("/src/widget")
TEST_PATHS = ["**/tests/**", "**/test_*.py", "**/conftest.py"]


def ruff_finding(path: str, complexity: int, code: str = "C901") -> dict[str, object]:
    return {"filename": (TREE / path).as_posix(), "code": code, "message": f"`f` is too complex ({complexity} > 0)"}


def complexipy_row(path: str, function: str, complexity: object) -> dict[str, object]:
    return {"path": path, "function_name": function, "complexity": complexity, "file_name": Path(path).name}


def outputs(ruff: object, complexipy: object, sources: dict[str, bytes] | None = None) -> ToolOutputs:
    """What the tools printed when they ran in the measured tree itself."""
    return ToolOutputs(
        folder=TREE, tree=TREE, ruff=json.dumps(ruff), complexipy=json.dumps(complexipy), sources=sources or {}
    )


def test_the_numbers_split_source_from_tests_and_the_module_row_counts_in_its_file() -> None:
    measured = parse_measurement(
        outputs(
            [ruff_finding("app/a.py", 4), ruff_finding("app/a.py", 1), ruff_finding("tests/test_a.py", 2)],
            [
                complexipy_row("app/a.py", "build", 6),
                complexipy_row("app/a.py", "<module>", 9),
                complexipy_row("app/b.py", "K::m", 3),
                complexipy_row("tests/test_a.py", "test_build", 1),
            ],
        ),
        TEST_PATHS,
    )
    totals = measured.totals
    assert (totals.cognitive_src, totals.cognitive_tests, totals.cyclomatic_src) == (18, 1, 5)
    assert measured.per_file == {
        "app/a.py": FileTotals(cognitive=15, cyclomatic=5),
        "app/b.py": FileTotals(cognitive=3, cyclomatic=0),
        "tests/test_a.py": FileTotals(cognitive=1, cyclomatic=2),
    }


def test_the_size_counts_parse_each_source_file_and_each_source_file_holds_its_own() -> None:
    source = b"class K:\n    def m(self, a, /, b, *c, d, **e):\n        pass\n\nasync def f():\n    pass"
    measured = parse_measurement(
        outputs([ruff_finding("tests/test_a.py", 1)], [], {"app/a.py": source, "app/b.py": b"x = 1\n"}), TEST_PATHS
    )
    totals = measured.totals
    assert (totals.source_lines, totals.source_functions, totals.source_classes, totals.source_parameters) == (
        7,
        2,
        1,
        6,
    )
    assert measured.per_file == {
        "app/a.py": FileTotals(lines=6, functions=2, classes=1, parameters=6),
        "app/b.py": FileTotals(lines=1, functions=0, classes=0, parameters=0),
        "tests/test_a.py": FileTotals(cyclomatic=1),
    }


@pytest.mark.parametrize(
    ("ruff", "complexipy", "refusal"),
    [
        ([ruff_finding("a.py", 1, code="invalid-syntax")], [], "ruff could not measure /src/widget/a.py"),
        ([{"filename": "/elsewhere/a.py", "code": "C901", "message": "`f` is too complex (1 > 0)"}], [], "outside"),
        ([{"filename": "/src/widget/a.py", "code": "C901", "message": "reworded"}], [], "ruff could not measure"),
        ([{"filename": 123, "code": "C901", "message": "(1 > 0)"}], [], "ruff printed what this YesMerge cannot read"),
        ([], [complexipy_row("a.py", "f", -1)], "complexipy printed what this YesMerge cannot read"),
        ([], [complexipy_row("a.py", "f", True)], "complexipy printed what this YesMerge cannot read"),
    ],
    ids=["other-code", "outside-tree", "no-number", "wrong-type", "negative", "boolean"],
)
def test_output_yesmerge_cannot_read_is_refused(ruff: object, complexipy: object, refusal: str) -> None:
    with pytest.raises(YesMergeError, match=refusal):
        parse_measurement(outputs(ruff, complexipy), TEST_PATHS)


def test_the_tools_may_run_in_another_folder_than_the_measured_tree() -> None:
    elsewhere = outputs([ruff_finding("app/a.py", 2)], [complexipy_row(f"{TREE}/app/a.py", "f", 3)])
    elsewhere = elsewhere.model_copy(update={"folder": Path("/src/other")})
    measured = parse_measurement(elsewhere, TEST_PATHS)
    assert measured.per_file == {"app/a.py": FileTotals(cognitive=3, cyclomatic=2)}
    relative_to_the_folder = elsewhere.model_copy(
        update={"complexipy": json.dumps([complexipy_row("app/a.py", "f", 3)])}
    )
    with pytest.raises(YesMergeError, match="complexipy named app/a.py, which is outside the measured tree"):
        parse_measurement(relative_to_the_folder, TEST_PATHS)


def test_a_source_file_that_does_not_parse_is_refused() -> None:
    with pytest.raises(YesMergeError, match="app/a.py does not parse"):
        parse_measurement(outputs([], [], {"app/a.py": b"def (:\n"}), TEST_PATHS)


@pytest.mark.parametrize(
    ("path", "is_test"),
    [
        ("tests/test_a.py", True),
        ("apps/web/tests/helpers.py", True),
        ("conftest.py", True),
        ("src/test_utils.py", True),
        ("src/app.py", False),
        ("src/contest.py", False),
        ("src/testing.py", False),
    ],
)
def test_the_test_path_rule_matches_the_glob_patterns(path: str, is_test: bool) -> None:
    assert is_test_path(path, TEST_PATHS) is is_test


def test_a_changed_file_that_is_missing_on_one_side_counts_zero_there() -> None:
    base = {"old.py": FileTotals(cognitive=2)}
    head = {"new.py": FileTotals(cyclomatic=3)}
    assert file_changes(base, head, ["old.py", "new.py"]) == {
        "new.py": FileChange(base=MISSING_FILE, head=FileTotals(cyclomatic=3)),
        "old.py": FileChange(base=FileTotals(cognitive=2), head=MISSING_FILE),
    }


def test_the_line_split_sums_the_lines_and_the_code_lines_of_each_source_file() -> None:
    documented = b'"""A module."""\n\n# A comment.\nx = 1\ny = 2'
    split = line_split({"app/a.py": documented, "app/b.py": b"z = 3\n"})
    assert split == LineSplit(lines=6, code_lines=3)
    assert split.lines_per_code_line == 2


@pytest.mark.parametrize("source", [b"def f(:\n", b"# coding: hex\nx = 1\n"], ids=["syntax", "encoding"])
def test_the_line_split_refuses_a_file_that_does_not_parse(source: bytes) -> None:
    with pytest.raises(YesMergeError, match="app/a.py does not parse"):
        line_split({"app/a.py": source})


def test_files_without_code_give_no_lines_per_code_line() -> None:
    with pytest.raises(YesMergeError, match="no line of code"):
        _ = line_split({"app/a.py": b"# only a comment\n"}).lines_per_code_line
