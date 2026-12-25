"""Whether a change between two commits leaves the code as it was."""

import pytest

from yesmerge.domain.code_change import SourcePair, changes_no_code, code_line_count, code_tree, same_code

FUNCTION = 'def total(a, b):\n    """The sum."""\n    # add them\n    return a + b\n'


@pytest.mark.parametrize(
    ("new_source", "same"),
    [
        (FUNCTION.replace("# add them", "# add both numbers"), True),
        (FUNCTION.replace('"""The sum."""', '"""The sum of\n    both numbers."""'), True),
        (FUNCTION.replace("    # add them\n", ""), True),
        (FUNCTION.replace("return a + b", "return (\n        a + b\n    )"), False),
        (FUNCTION.replace("return a + b", "return a + b  # the sum"), False),
        (FUNCTION.replace("a + b", "a - b"), False),
        (FUNCTION.replace('"""The sum."""', "'The sum, and a statement.'\n    1"), False),
        (FUNCTION.replace('    """The sum."""\n', ""), True),
        (FUNCTION.replace("# add them", "# noqa: E501"), False),
        (FUNCTION.replace("return a + b", "return a + b  # pragma: no cover"), False),
        (FUNCTION.replace("def total", "def total(:"), False),
        (None, False),
    ],
    ids=[
        "comment",
        "docstring",
        "removed-comment",
        "layout",
        "trailing-comment",
        "code",
        "docstring-to-code",
        "removed-docstring",
        "noqa-comment",
        "pragma-comment",
        "syntax-error",
        "removed-file",
    ],
)
def test_same_code_compares_the_code_without_comments_and_docstrings(new_source: str | None, same: bool) -> None:
    assert same_code(FUNCTION, new_source) is same


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("a = 1  # type: ignore\nb = 2\n", "a = 1\nb = 2  # type: ignore\n"),
        ("a = 1\n# pragma: no cover\nb = 2\n", "a = 1\nb = 2  # pragma: no cover\n"),
        ('# coding: utf-8\nm = "\u00e9"\n', '# coding: latin-1\nm = "\u00e9"\n'),
        ('def f():\n    """>>> f()\n    1\n    """\n', 'def f():\n    """>>> f()\n    2\n    """\n'),
    ],
    ids=["to-another-statement", "onto-its-statement", "another-encoding", "doctest"],
)
def test_a_change_of_a_directive_or_a_doctest_changes_the_code(old: str, new: str) -> None:
    assert not same_code(old, new)


@pytest.mark.parametrize(
    ("paths", "no_code"),
    [
        ([], True),
        (["src/app.py"], True),
        (["docs/guide.md", "src/app.py"], False),
        (["src/app.py", "pyproject.toml"], False),
        (["src/changed.py"], False),
    ],
    ids=["no-change", "comments", "markdown", "config", "code"],
)
def test_changes_no_code_accepts_only_python_files_with_the_same_code(paths: list[str], no_code: bool) -> None:
    def sources(path: str) -> SourcePair:
        return FUNCTION, FUNCTION.replace("# add them", "# add") if path == "src/app.py" else "x = 1\n"

    assert changes_no_code(paths, sources) is no_code


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ('"""Keeps yesmerge.dashboard out."""\nimport os\n', False),
        ("import os\n# yesmerge.dashboard stays out\n", False),
        ("import os  # yesmerge.dashboard stays out\n", False),
        ("from yesmerge.dashboard.server import run\n", True),
        ('importlib.import_module("yesmerge.dashboard")\n', True),
        ('def f():\n    """>>> import yesmerge.dashboard\n    """\n', True),
    ],
    ids=["docstring", "comment", "trailing-comment", "import", "string", "doctest"],
)
def test_code_tree_holds_the_code_without_comments_and_docstrings(source: str, found: bool) -> None:
    assert ("yesmerge.dashboard" in code_tree(source)) is found


def test_code_tree_raises_on_a_source_that_does_not_parse() -> None:
    with pytest.raises(SyntaxError):
        code_tree("def total(:\n")


@pytest.mark.parametrize(
    ("source", "count"),
    [
        (FUNCTION, 2),
        ('"""A module\nof two lines."""\n\nimport os\n', 1),
        ('TEXT = """one\ntwo"""\n', 2),
        ("call(\n    1,  # the first\n)\n", 3),
        ('def f():\n    """>>> f()\n    """\n', 3),
    ],
    ids=["function", "module-docstring", "multi-line-string", "call-with-comment", "doctest"],
)
def test_code_line_count_counts_the_lines_of_code_outside_comments_and_docstrings(source: str, count: int) -> None:
    assert code_line_count(source) == count
