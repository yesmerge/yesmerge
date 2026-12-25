"""Whether a change between two commits leaves the code as it was, so that the tests of the older
commit still hold at the newer one. Such a change touches only the comment lines, the blank lines
and the docstrings of Python files. A change of any other file, such as a `.md` file that a test
reads, counts as a change of the code."""

import ast
import io
import re
import tokenize
from collections.abc import Callable, Sequence
from typing import TypeGuard

#: A comment that a tool reads, such as `# noqa: PLR0913`, `# type: ignore`, `# pragma: no cover`, or
#: the declaration `# coding: latin-1`, by which Python decodes the file. A change of such a comment
#: can change what a check or a test finds, so it counts as code.
_DIRECTIVE_COMMENT = re.compile(
    r"\b(?:noqa|type:|pragma|fmt:|mypy:|pyright:|ruff:|isort:|pylint:|coding[:=])", re.IGNORECASE
)
#: The suffix of a Python file, whose code `same_code` compares.
_PYTHON_SUFFIX = ".py"
#: The nodes whose first statement can be a docstring.
_DocstringHolder = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
#: The prompt of a doctest example. A docstring that holds one is a test, so it counts as code.
_DOCTEST_PROMPT = ">>>"
#: The tokens that hold no code, so that a line that holds only such tokens holds no code.
_NO_CODE_TOKENS = frozenset(
    {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}
)

#: The text of one file at the older and at the newer commit, None where the commit lacks the file.
SourcePair = tuple[str | None, str | None]


def changes_no_code(changed_paths: Sequence[str], sources: Callable[[str], SourcePair]) -> bool:
    """Whether each changed path is a Python file that both commits hold with the same code, as
    `same_code` compares it. `sources` reads a Python file at both commits. No changed path means
    no change."""
    return all(path.endswith(_PYTHON_SUFFIX) and same_code(*sources(path)) for path in changed_paths)


def same_code(old_source: str | None, new_source: str | None) -> bool:
    """Whether both sources exist and hold the same code: the same syntax tree without docstrings,
    the same text of each line that holds code, its trailing comment included, and the same
    comments that a tool reads, each in the same place. The coverage of a changed line stays the
    same only when its text stays the same. A source that does not parse holds code that no
    comparison proves the same, so it counts as changed."""
    if old_source is None or new_source is None:
        return False
    old_form, new_form = _code_form(old_source), _code_form(new_source)
    return old_form is not None and old_form == new_form


def code_tree(source: str) -> str:
    """The syntax tree of the source as `same_code` compares it: without the docstrings that hold no
    doctest, as `ast.dump` prints it without line numbers. The tree holds no comment and no such
    docstring. So a test that searches the tree, in place of the raw text, cannot fail on a change
    that `same_code` accepts. Raises SyntaxError or ValueError when the source does not parse."""
    return ast.dump(_tree_without_docstrings(source)[0])


def code_line_count(source: str) -> int:
    """The count of the lines that hold code, as `same_code` finds them: each line that holds a token
    other than a comment, outside the docstrings that hold no doctest. Raises SyntaxError or
    ValueError when the source does not parse."""
    return len(_code_lines(source, _tree_without_docstrings(source)[1]))


def _code_form(source: str) -> tuple[str, list[str], list[tuple[int, bool, str]]] | None:
    """The syntax tree of the source as `code_tree` prints it, the lines that hold code, and the
    directive comments. None when the source does not parse."""
    try:
        tree, docstring_lines = _tree_without_docstrings(source)
    except SyntaxError, ValueError:
        return None
    return ast.dump(tree), _code_lines(source, docstring_lines), _directive_comments(source)


def _tree_without_docstrings(source: str) -> tuple[ast.Module, set[int]]:
    """The syntax tree of the source without the docstrings that hold no doctest, and the numbers of
    the lines of those docstrings."""
    tree = ast.parse(source)
    docstring_lines: set[int] = set()
    for node in ast.walk(tree):
        if _opens_with_plain_docstring(node):
            docstring = node.body[0]
            docstring_lines.update(range(docstring.lineno, (docstring.end_lineno or docstring.lineno) + 1))
            node.body = node.body[1:]
    return tree, docstring_lines


def _opens_with_plain_docstring(node: ast.AST) -> TypeGuard[_DocstringHolder]:
    """Whether the node opens with a docstring that holds no doctest."""
    if not isinstance(node, _DocstringHolder):
        return False
    docstring = ast.get_docstring(node, clean=False)
    return docstring is not None and _DOCTEST_PROMPT not in docstring


def _code_lines(source: str, docstring_lines: set[int]) -> list[str]:
    """The text of each line that holds a token of code outside the docstrings, in order."""
    numbers: set[int] = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type not in _NO_CODE_TOKENS and token.start[0] not in docstring_lines:
            numbers.update(range(token.start[0], token.end[0] + 1))
    lines = source.splitlines()
    return [lines[number - 1] for number in sorted(numbers)]


def _directive_comments(source: str) -> list[tuple[int, bool, str]]:
    """Each comment that `_DIRECTIVE_COMMENT` matches, with the count of the statements that end
    before it and whether it stands alone on its line, so that a directive that moves to another
    line counts as a change."""
    found: list[tuple[int, bool, str]] = []
    statements = 0
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.NEWLINE:
            statements += 1
        elif token.type == tokenize.COMMENT and _DIRECTIVE_COMMENT.search(token.string):
            stands_alone = not token.line[: token.start[1]].strip()
            found.append((statements, stands_alone, token.string))
    return found
