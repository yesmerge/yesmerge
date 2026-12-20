"""The plugin of one release for Anthropic's plugin directory, in `scripts/directory_plugin.py`."""

import json
import subprocess
from pathlib import Path

import directory_plugin
import pytest

PLUGIN = Path(__file__).parents[1] / "plugin"


@pytest.fixture
def release(tmp_path: Path) -> Path:
    """The folder that the script writes. `tmp_path` itself holds the files of the test's home."""
    return tmp_path / "release"


def files_below(folder: Path) -> dict[str, bytes]:
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_the_written_plugin_is_the_plugin_with_the_version_of_the_tag(release: Path) -> None:
    assert directory_plugin.main(["v0.2.1", str(release)]) == 0
    written, source = files_below(release / "plugin"), files_below(PLUGIN)
    manifest = ".claude-plugin/plugin.json"
    assert json.loads(written.pop(manifest)) == json.loads(source.pop(manifest)) | {"version": "0.2.1"}
    assert written == source


def test_the_folder_holds_only_the_plugin_and_its_license_files(release: Path) -> None:
    """A `.gitattributes` in the folder could stop the validation of the directory."""
    directory_plugin.main(["v0.2.1", str(release)])
    assert sorted(path.name for path in release.iterdir()) == ["LICENSE", "NOTICE", "plugin"]


def test_a_newer_release_replaces_the_plugin_and_an_older_one_stops(release: Path) -> None:
    directory_plugin.main(["v0.9.1", str(release)])
    (release / "plugin" / "a-file-of-the-earlier-release").touch()
    directory_plugin.main(["v0.10.1", str(release)])
    newest = files_below(release)
    assert "plugin/a-file-of-the-earlier-release" not in newest
    with pytest.raises(SystemExit, match="holds the plugin of 0.10.1, which is newer than 0.9.1"):
        directory_plugin.main(["v0.9.1", str(release)])
    assert files_below(release) == newest


def test_a_call_without_a_folder_is_refused() -> None:
    with pytest.raises(SystemExit, match="usage: directory_plugin.py"):
        directory_plugin.main(["v0.2.1"])


@pytest.mark.contract
def test_the_written_plugin_passes_the_directory_checks_of_claude_code(release: Path) -> None:
    directory_plugin.main(["v0.2.1", str(release)])
    command = ["claude", "plugin", "validate", str(release / "plugin"), "--strict", "--profile", "directory"]
    validated = subprocess.run(command, capture_output=True, text=True, check=False, timeout=60)
    assert validated.returncode == 0, validated.stdout + validated.stderr
