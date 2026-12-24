"""The install of the program as a tool of uv, in `yesmerge.origins.uv_tool`: the reading of the receipt
and the stop of an upgrade to a release that is not newer. `tests/test_release.py` runs the install
through the deploy, and `tests/test_upgrade.py` through `yesmerge upgrade <version>`."""

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest

from yesmerge.cli import upgrade
from yesmerge.models import YesMergeError
from yesmerge.origins import uv_tool

# The conftest replaces `from_package_index` of the module in each test, so the tests call the original.
from yesmerge.origins.uv_tool import InstallRequest, Result, from_package_index

#: A receipt of the tool whose core requirement is `{core}`, as uv writes it.
RECEIPT = """[tool]
requirements = [
    {core},
    {{ name = "yesmerge-alpha", git = "https://github.com/acme/parts?rev=main" }},
]
"""
INDEX = upgrade.INDEX_SOURCE


@pytest.fixture
def receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "uv-receipt.toml"
    monkeypatch.setattr(uv_tool, "RECEIPT", path)
    return path


@pytest.mark.parametrize(
    ("core", "from_index"),
    [
        ('{ name = "yesmerge" }', True),
        ('{ name = "yesmerge", specifier = "==0.1220.1" }', True),
        ('{ name = "yesmerge", git = "https://github.com/yesmerge/yesmerge?rev=v0.1246.0" }', False),
        ('{ name = "yesmerge", directory = "/Users/me/yesmerge" }', False),
        ('{ name = "yesmerge", editable = "/Users/me/yesmerge" }', False),
        ('{ name = "yesmerge", path = "/tmp/yesmerge-0.1-py3-none-any.whl" }', False),
        ('{ name = "yesmerge", url = "https://example.com/yesmerge-0.1.tar.gz" }', False),
    ],
    ids=["index", "index-with-a-version", "git", "directory", "editable", "path", "url"],
)
def test_the_core_comes_from_the_package_index_only_when_the_receipt_names_no_source(
    receipt: Path, core: str, from_index: bool
) -> None:
    receipt.write_text(RECEIPT.format(core=core), encoding="utf-8")
    assert from_package_index() is from_index


def test_a_machine_without_the_receipt_has_no_program_from_the_package_index(receipt: Path) -> None:
    assert from_package_index() is False


def test_a_receipt_without_the_core_raises(receipt: Path) -> None:
    receipt.write_text('[tool]\nrequirements = [{ name = "yesmerge-alpha", git = "x" }]\n', encoding="utf-8")
    with pytest.raises(YesMergeError, match="names no requirement yesmerge"):
        from_package_index()


class InstalledTool:
    """A tool of the release `installed`, which records each command."""

    def __init__(self, installed: str) -> None:
        self.installed = installed
        self.commands: list[str] = []

    def __call__(self, command: Sequence[str], stdin: str | None) -> Result:
        self.commands.append(" ".join(command))
        return Result(0, f"{self.installed}\n") if command[-1] == "version" else Result(0, "")


@contextmanager
def no_pause() -> Generator[None]:
    pytest.fail("the install paused the jobs")
    yield


@pytest.mark.parametrize("installed", ["0.1227.1", "0.1230.0"], ids=["same", "newer"])
def test_an_upgrade_to_a_release_that_is_not_newer_installs_nothing(
    receipt: Path, tmp_path: Path, installed: str
) -> None:
    tool = InstalledTool(installed)
    request = InstallRequest(tag="v0.1227.1", source=INDEX, newer_only=True, paused=no_pause)
    assert uv_tool.install_checked(tool, tmp_path, request) == "current"
    assert not any(line.startswith("uv tool install") for line in tool.commands)
