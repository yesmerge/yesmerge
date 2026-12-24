"""The install of the program as a tool of uv, in `yesmerge.origins.uv_tool`: the reading of the
receipt and the time limit of a command. `tests/test_release.py` runs the install through the
deploy, and `tests/test_upgrade.py` through `yesmerge upgrade <version>`."""

import subprocess
import sys
from pathlib import Path

import pytest

from yesmerge.models import YesMergeError
from yesmerge.origins import uv_tool
from yesmerge.origins.command import CommandTimedOutError

# The conftest replaces `from_package_index` of the module in each test, so the tests call the original.
from yesmerge.origins.uv_tool import from_package_index

#: A receipt of the tool whose core requirement is `{core}`, as uv writes it.
RECEIPT = """[tool]
requirements = [
    {core},
    {{ name = "yesmerge-alpha", git = "https://github.com/acme/parts?rev=main" }},
]
"""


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


def test_a_command_that_passes_its_time_limit_fails_with_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uv_tool, "COMMAND_TIMEOUT_SECONDS", 0.2)
    hung = [sys.executable, "-c", "import time; time.sleep(30)"]
    with pytest.raises(CommandTimedOutError, match=r"exited 124: the command passed its time limit of 0\.2 s"):
        uv_tool.required(uv_tool.run_command, hung)


@pytest.mark.parametrize(
    ("command", "timeout"),
    [
        (("uv", "run", "python", "scripts/release.py", "deploy"), None),
        (("uv", "tool", "install", "yesmerge==0.1250.0"), uv_tool.COMMAND_TIMEOUT_SECONDS),
        (("git", "push", "origin", "v0.1250.0"), uv_tool.COMMAND_TIMEOUT_SECONDS),
    ],
    ids=["program-run", "install", "git"],
)
def test_only_a_run_of_a_whole_program_runs_without_the_time_limit(
    monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...], timeout: float | None
) -> None:
    """The nested deploy of the merge commit runs longer than 300 s when it waits for a runner pass."""
    timeouts: list[float | None] = []

    def recorded_run(
        *_arguments: object, timeout: float | None, **_options: object
    ) -> subprocess.CompletedProcess[str]:
        timeouts.append(timeout)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", recorded_run)
    uv_tool.run_command(command)
    assert timeouts == [timeout]
