"""A `# noqa: PLR0913` line needs the comment that *Few parameters* of the coding standard asks for.

The comment follows the code on the line that declares the function, such as
`# noqa: PLR0913 -- one model of the four would serve only the one caller`, and names the rejected
alternative with fewer parameters. A first exemption covered each function that was over the limit
then, until a PR changes its signature. Later commits added more bare lines, and a second exemption
covered every bare line of its day. `parameter_exemptions.txt` lists the exempt functions, each by its file, its
name and its parameters, so that a change of the signature ends the exemption. Each add-on lists its own
exempt functions in its own `tests/parameter_exemptions.txt`, so that the core's tests pass in a copy
without `addons/`.
"""

import ast
import re
from functools import cache
from pathlib import Path

import pytest

TOP = Path(__file__).parent.parent
#: The folders whose Python files ruff checks.
CHECKED_FOLDERS = ("src", "tests", "scripts", "addons")
EXEMPTIONS = Path(__file__).parent / "parameter_exemptions.txt"
#: The exemption file of each add-on, relative to the top folder.
ADDON_EXEMPTIONS = "addons/*/tests/parameter_exemptions.txt"
#: A `noqa` comment with its codes, which ruff lets commas or spaces separate, and the text after the codes.
NOQA = re.compile(r"#\s*noqa:\s*(?P<codes>[A-Z]+\d+(?:[\s,]+[A-Z]+\d+)*)(?P<after>.*)$")
PARAMETER_CODE = "PLR0913"


def lacks_its_comment(line: str) -> bool:
    """Whether the line holds a `noqa` for PLR0913 with no text after its codes."""
    match = NOQA.search(line)
    if match is None:
        return False
    codes = set(re.split(r"[\s,]+", match["codes"]))
    return PARAMETER_CODE in codes and not match["after"].strip()


def signature(function: ast.FunctionDef | ast.AsyncFunctionDef, qualified_name: str) -> str:
    """The function's qualified name with the names of its parameters, such as `Fake.add(self, repo)`."""
    arguments = function.args
    parameters = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
    names = [parameter.arg for parameter in parameters]
    if arguments.vararg is not None:
        names.append(f"*{arguments.vararg.arg}")
    if arguments.kwarg is not None:
        names.append(f"**{arguments.kwarg.arg}")
    return f"{qualified_name}({', '.join(names)})"


def signatures_by_line(tree: ast.Module) -> dict[int, str]:
    """The signature of each function of the module, by the number of the line that holds its `def`."""
    found: dict[int, str] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                found[child.lineno] = signature(child, prefix + child.name)
                visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    return found


def bare_lines_of(path: str, source: str) -> set[str]:
    """Each function of the source whose `noqa` for PLR0913 lacks its comment, as `<path>: <signature>`.

    A bare `noqa` on a line that declares no function stands as `<path>: <the line>`.
    """
    signatures = signatures_by_line(ast.parse(source))
    return {
        f"{path}: {signatures.get(number, line.strip())}"
        for number, line in enumerate(source.splitlines(), start=1)
        if lacks_its_comment(line)
    }


@cache
def bare_lines() -> frozenset[str]:
    """The bare `noqa` lines for PLR0913 of every Python file that ruff checks."""
    found: set[str] = set()
    for folder in CHECKED_FOLDERS:
        for file in sorted((TOP / folder).rglob("*.py")):
            found |= bare_lines_of(file.relative_to(TOP).as_posix(), file.read_text(encoding="utf-8"))
    return frozenset(found)


def exemptions() -> set[str]:
    """The exempt functions that the core's `parameter_exemptions.txt` and the exemption file of each add-on
    list, without their comment lines."""
    files = [EXEMPTIONS, *sorted(TOP.glob(ADDON_EXEMPTIONS))]
    lines = [line for file in files for line in file.read_text(encoding="utf-8").splitlines()]
    return {line for line in lines if line and not line.startswith("#")}


@pytest.mark.parametrize(
    ("line", "bare"),
    [
        ("def f(a, b, c, d):  # noqa: PLR0913", True),
        ("def f(  # noqa: PLR0913   ", True),
        ("def f(a, b, c, d):  # noqa: E501, PLR0913", True),
        ("def f(a, b, c, d):  # noqa: E501 PLR0913", True),
        ("def f(a, b, c, d):  # noqa: PLR0913 PLR0917", True),
        ("def f(a, b, c, d):  # noqa: PLR0913 -- one model of the four would serve only this call", False),
        ("def f(a, b, c, d):  # noqa: PLR0913 - a bundle would hide the names", False),
        ("def f(a, b):  # noqa: E501", False),
        ("def f(a, b):", False),
    ],
)
def test_a_noqa_for_the_parameter_count_lacks_its_comment_when_no_text_follows_its_codes(line: str, bare: bool) -> None:
    assert lacks_its_comment(line) is bare


def test_a_bare_line_names_the_function_by_its_class_and_its_parameters() -> None:
    source = (
        "class Fake:\n"
        "    def add(  # noqa: PLR0913\n"
        "        self, repo: str, *, body: str, timeout: float, **rest: str\n"
        "    ) -> None: ...\n"
        "    def kept(self, a: int, b: int, c: int):  # noqa: PLR0913 -- a bundle would serve this call alone\n"
        "        ...\n"
        "VALUE = 1  # noqa: PLR0913\n"
    )

    assert bare_lines_of("tests/fake.py", source) == {
        "tests/fake.py: Fake.add(self, repo, body, timeout, **rest)",
        "tests/fake.py: VALUE = 1  # noqa: PLR0913",
    }


def test_each_new_noqa_for_the_parameter_count_names_the_rejected_alternative() -> None:
    new = sorted(bare_lines() - exemptions())

    assert not new, (
        "Write after each `# noqa: PLR0913` below a comment that names the rejected alternative with "
        "fewer parameters, such as `# noqa: PLR0913 -- one model of the four would serve only this call`:\n"
        + "\n".join(new)
    )


def test_the_exemptions_list_only_functions_that_still_lack_the_comment() -> None:
    stale = sorted(exemptions() - bare_lines())

    assert not stale, (
        f"Delete these lines from the {EXEMPTIONS.name} that holds them, because each function now has the comment, has a new "
        "signature or is gone. A function with a new signature needs the comment:\n" + "\n".join(stale)
    )
