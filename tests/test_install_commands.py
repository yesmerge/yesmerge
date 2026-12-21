"""Each install of YesMerge from PyPI that a document names asks uv for the Python that the package needs.

Without `--python`, uv installs the tool for the machine's own Python. On Python 3.12 or 3.13, uv then
picks the release 0.0.0, which only reserves the name on PyPI, and the install fails."""

import re
import tomllib
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).parents[1]
#: The documents that tell a human or an agent how to install the tool.
INSTALL_DOCUMENTS = ["README.md", "docs/manual.md", "docs/setup.md", "plugin/README.md", "plugin/hooks/yesmerge-hook"]
#: An install of the package from PyPI, with each option before the package name, such as
#: `uv tool install --python 3.14 yesmerge`.
_PACKAGE_INSTALL = re.compile(r"uv tool install (?:--\S+ \S+ )*yesmerge\b")
#: The one form of `requires-python` whose lowest version names one Python, such as `>=3.14`.
_LOWEST_PYTHON = re.compile(r">=(\d+\.\d+)")


def lowest_python() -> str:
    """The lowest Python that `pyproject.toml` allows, such as `3.14`."""
    project = tomllib.loads((CHECKOUT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    match = _LOWEST_PYTHON.fullmatch(project["requires-python"])
    if match is None:
        raise ValueError(f"requires-python {project['requires-python']!r} has no form >=X.Y")
    return match[1]


@pytest.mark.parametrize("document", INSTALL_DOCUMENTS)
def test_each_install_of_the_package_names_the_python_of_the_package(document: str) -> None:
    installs = _PACKAGE_INSTALL.findall((CHECKOUT / document).read_text(encoding="utf-8"))
    option = f"--python {lowest_python()}"
    assert (bool(installs), [install for install in installs if option not in install]) == (True, [])
