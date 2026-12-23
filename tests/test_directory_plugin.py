"""The plugin of one release for Anthropic's plugin directory, in `scripts/directory_plugin.py`."""

import json
import shlex
import shutil
import subprocess
from pathlib import Path

import directory_plugin
import pytest
import yaml
from conftest import git
from platform_marks import only_on_posix

REPOSITORY = Path(__file__).parents[1]
PLUGIN = REPOSITORY / "plugin"
BRANCH = "plugin-directory"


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


def test_a_newer_release_replaces_the_plugin_and_an_older_one_leaves_it(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory_plugin.main(["v0.9.1", str(release)])
    (release / "plugin" / "a-file-of-the-earlier-release").touch()
    directory_plugin.main(["v0.10.1", str(release)])
    newest = files_below(release)
    assert "plugin/a-file-of-the-earlier-release" not in newest
    assert directory_plugin.main(["v0.9.1", str(release)]) == 0
    assert "holds the plugin of 0.10.1, which is newer than 0.9.1" in capsys.readouterr().out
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


class ReleaseJobs:
    """The push step of the workflow's job `plugin-directory`, run against a local remote repository."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.remote = folder / "remote.git"
        git(folder, "init", "--quiet", "--bare", str(self.remote))
        workflow = yaml.safe_load((REPOSITORY / ".github/workflows/release.yml").read_text(encoding="utf-8"))
        self.step = folder / "step.sh"
        self.step.write_text(workflow["jobs"][BRANCH]["steps"][-1]["run"], encoding="utf-8")

    def command(self, tag: str) -> str:
        """The shell command that runs the step for `tag` in a checkout of its own."""
        checkout, runner_temp = self._checkout(tag), self.folder / f"temp-{tag}"
        runner_temp.mkdir()
        variables = {"BRANCH": BRANCH, "GITHUB_REF_NAME": tag, "RUNNER_TEMP": str(runner_temp)}
        assignments = " ".join(f"{name}={shlex.quote(value)}" for name, value in variables.items())
        return f"cd {shlex.quote(str(checkout))} && {assignments} bash -e {shlex.quote(str(self.step))}"

    def run(self, tag: str, before_the_first_push: str = "") -> subprocess.CompletedProcess[str]:
        """Run the step for `tag`, and run a command between the step's first fetch and its first push."""
        command = self.command(tag)
        if before_the_first_push:
            hook = self._checkout(tag) / ".git" / "hooks" / "pre-push"
            hook.parent.mkdir(exist_ok=True)
            lines = [
                "#!/bin/bash",
                "set -e",
                'rm "$0"',
                "unset $(git rev-parse --local-env-vars)",
                before_the_first_push,
            ]
            hook.write_text("\n".join(lines) + "\n", encoding="utf-8")
            hook.chmod(0o755)
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=False, timeout=60)

    def commits(self) -> list[str]:
        return git(self.remote, "log", "--format=%s", BRANCH).splitlines()

    def held_version(self) -> str:
        return json.loads(git(self.remote, "show", f"{BRANCH}:plugin/.claude-plugin/plugin.json"))["version"]

    def _checkout(self, tag: str) -> Path:
        checkout = self.folder / f"checkout-{tag}"
        if not checkout.exists():
            (checkout / "scripts").mkdir(parents=True)
            shutil.copy(REPOSITORY / "scripts" / "directory_plugin.py", checkout / "scripts")
            shutil.copytree(PLUGIN, checkout / "plugin")
            for name in directory_plugin.LICENSE_FILES:
                shutil.copy(REPOSITORY / name, checkout)
            git(checkout, "init", "--quiet")
            git(checkout, "remote", "add", "origin", str(self.remote))
            git(checkout, "add", "--all")
            git(checkout, "commit", "--quiet", "--message", "The repository")
        return checkout


@pytest.fixture
def release_jobs(tmp_path: Path) -> ReleaseJobs:
    folder = tmp_path / "jobs"
    folder.mkdir()
    return ReleaseJobs(folder)


@only_on_posix
@pytest.mark.parametrize("earlier_releases", [[], ["v0.2.1"]], ids=["no branch yet", "a branch"])
@pytest.mark.parametrize(
    "tags_by_push",
    [("v0.2.2", "v0.2.3"), ("v0.2.3", "v0.2.2")],
    ids=["the newer release pushes last", "the older release pushes last"],
)
def test_two_releases_at_the_same_moment_leave_the_newer_plugin(
    release_jobs: ReleaseJobs, earlier_releases: list[str], tags_by_push: tuple[str, str]
) -> None:
    for earlier in earlier_releases:
        assert release_jobs.run(earlier).returncode == 0
    first, last = tags_by_push
    ran = release_jobs.run(last, before_the_first_push=release_jobs.command(first))
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert "rejected]" in ran.stderr
    assert release_jobs.held_version() == "0.2.3"


@only_on_posix
def test_a_refused_push_of_an_unmoved_branch_fails_the_job(release_jobs: ReleaseJobs) -> None:
    assert release_jobs.run("v0.2.1").returncode == 0
    refusal = release_jobs.remote / "hooks" / "pre-receive"
    refusal.parent.mkdir(exist_ok=True)
    refusal.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    refusal.chmod(0o755)
    ran = release_jobs.run("v0.2.2")
    assert ran.returncode == 1
    assert ran.stderr.count("[remote rejected]") == 1
    assert release_jobs.commits() == ["The plugin of v0.2.1"]
