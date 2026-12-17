"""THIRD_PARTY_LICENSES.md names each runtime package of uv.lock, and no other package."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = "yesmerge"
TABLE_ROW = re.compile(r"^\| ([a-z0-9-]+) \| [A-Za-z0-9.-]+ \|$", re.MULTILINE)


def _runtime_packages() -> set[str]:
    """The packages that the project's runtime dependencies pull in, at any depth, from uv.lock."""
    packages = {package["name"]: package for package in tomllib.loads((ROOT / "uv.lock").read_text())["package"]}
    found: set[str] = set()
    waiting = [dependency["name"] for dependency in packages[PROJECT]["dependencies"]]
    while waiting:
        name = waiting.pop()
        if name not in found:
            found.add(name)
            waiting.extend(dependency["name"] for dependency in packages[name].get("dependencies", []))
    return found


def test_the_table_names_each_runtime_package() -> None:
    listed = TABLE_ROW.findall((ROOT / "THIRD_PARTY_LICENSES.md").read_text())

    assert sorted(listed) == sorted(_runtime_packages())
