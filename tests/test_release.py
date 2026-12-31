"""The `[deliver]` commands of this repository in `scripts/release.py`, over a fake of git, uv, launchctl,
the pause of the scheduled jobs and the installed tool. The tests of the add-ons that end in
`with_real_uv` run uv itself."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

import pytest
import release
from conftest import MakeRepository, git
from platform_marks import only_on_posix

from yesmerge.cli import service
from yesmerge.config import MachineConfig
from yesmerge.config.github_apps import app_variables, apps_folder
from yesmerge.entry import install_marker
from yesmerge.models import YesMergeError
from yesmerge.origins import uv_tool
from yesmerge.origins.uv_tool import Result
from yesmerge.store.connection import DatabaseOperationalError, open_database, open_read_only, take_lock
from yesmerge.store.migrate import schema_version
from yesmerge.store.projects import add_project

HEAD = "a" * 40
BASE = "c" * 40
ALLOW = json.dumps({"decision": "allow"})
#: The install command of a release, without the tag. The window is the one of `pyproject.toml`.
INSTALL_OPTIONS = "uv tool install --force --no-sources --exclude-newer 7 days"
INSTALL = f"{INSTALL_OPTIONS} git+{release.REPOSITORY}@"
RUNNER_PLIST = "/Users/someone/Library/LaunchAgents/com.yesmerge.runner.plist"
#: The commands of the plugin step that add and update the marketplace of the home repository.
HOME_REPOSITORY = MachineConfig().supervisor.home_repository
PLUGIN_MARKETPLACE_STEPS = [
    f"claude plugin marketplace add {HOME_REPOSITORY}",
    "claude plugin marketplace update yesmerge",
]
# The deploy of this repository runs launchd on the Mac of the maintainer, and its commands and paths are
# POSIX ones.
pytestmark = only_on_posix
#: The launchd domain of the jobs, which `release.gui_domain` reads from the user id on the machine.
GUI_DOMAIN = "gui/501"
DASHBOARD_RESTART = f"launchctl kickstart -k {GUI_DOMAIN}/{release.DASHBOARD_LABEL}"


#: The lines that the fake pause of the scheduled jobs records.
PAUSE = "pause the jobs"
RESUME = "resume the jobs"


@pytest.fixture(autouse=True)
def fixed_gui_domain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(release, "gui_domain", lambda: GUI_DOMAIN)


@pytest.fixture(autouse=True)
def recorded_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pause of the scheduled jobs records its start and its end among the commands of the newest
    fake machine. The tests of `paused` of each scheduler show the pause itself."""

    @contextmanager
    def paused() -> Generator[None]:
        FakeMachine.newest.record((PAUSE,))
        try:
            yield
        finally:
            FakeMachine.newest.record((RESUME,))

    monkeypatch.setattr(service, "jobs_paused", paused)


def schema() -> int:
    """`PRAGMA user_version` of the test's database."""
    with open_read_only() as connection:
        return schema_version(connection)


def set_schema(version: int) -> None:
    """Set `PRAGMA user_version` of the test's database, and create the database when it is missing."""
    path = Path(os.environ["YESMERGE_DB"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(f"PRAGMA user_version = {version}")


@dataclass
class FakeMachine:
    """The installed version, the tags that exist with the commit each names, and each command run.
    `HEAD` reaches every tag. An install that the tests mark broken leaves a tool whose guard fails. A
    release that the tests mark so lacks the command `standards install`, or fails the command.
    `package_changes` are the files of the package that `git diff` names. `runner_job` says whether
    launchd holds the runner's job. A release in `failing_tool_install` fails its install. The guard of
    a release in `migrating` raises the schema of the test's database by one."""

    #: The machine that a test made last, whose commands the fake pause of the jobs records.
    newest: ClassVar[FakeMachine]

    installed: str = "0.97.0"
    tags: dict[str, str] = field(default_factory=lambda: {"v0.97.0": BASE})
    package_changes: list[str] = field(default_factory=lambda: ["src/yesmerge/entry.py"])
    broken: set[str] = field(default_factory=set[str])
    without_standards_command: set[str] = field(default_factory=set[str])
    failing_standards_install: set[str] = field(default_factory=set[str])
    failing_tool_install: set[str] = field(default_factory=set[str])
    migrating: set[str] = field(default_factory=set[str])
    runner_job: bool = True
    commands: list[str] = field(default_factory=list[str])
    #: The commands that ran while the install marker stood.
    marked_commands: list[str] = field(default_factory=list[str])
    #: The primary checkouts whose committed settings enable the plugin.
    #: Whether each `claude plugin` command fails.
    failing_plugin_step: bool = False

    def __post_init__(self) -> None:
        FakeMachine.newest = self

    def __call__(self, command: Sequence[str], stdin: str | None) -> Result:
        line = self.record(command)
        if line.startswith("git "):
            return self._git(command, line)
        if " ".join(release.CLAUDE_PLUGIN) in line and self.failing_plugin_step:
            return Result(1, "", "network unreachable")
        if line.startswith("launchctl "):
            return self._launchctl(command)
        if line.startswith("uv tool install"):
            if line.rsplit("@v", 1)[1] in self.failing_tool_install:
                return Result(2, "", "network unreachable")
            self.installed = line.rsplit("@v", 1)[1]
        return self._tool(line)

    def _tool(self, line: str) -> Result:
        """A command of the installed tool, or any other command, which passes."""
        if line.endswith("yesmerge version"):
            return Result(0, f"{self.installed}\n")
        if "hook guard --dry-run" in line:
            return self._guard()
        if line.endswith("yesmerge standards install --help"):
            return Result(2 if self.installed in self.without_standards_command else 0, "")
        if line.endswith("yesmerge standards install") and self.installed in self.failing_standards_install:
            return Result(1, "", "yesmerge: a skill path exists")
        return Result(0, "")

    def record(self, command: Sequence[str]) -> str:
        """Record the command's line, also as one that ran under the install marker when the marker
        stands, and return the line."""
        line = " ".join(command)
        self.commands.append(line)
        if install_marker().exists():
            self.marked_commands.append(line)
        return line

    def _guard(self) -> Result:
        """The dry run of the installed release's guard, which opens and so migrates the database."""
        if self.installed in self.migrating:
            set_schema(schema() + 1)
        return Result(1, "", "Traceback") if self.installed in self.broken else Result(0, ALLOW)

    def _git(self, command: Sequence[str], line: str) -> Result:
        if line == "git rev-parse HEAD":
            return Result(0, f"{HEAD}\n")
        if " tag --points-at HEAD " in line:
            return self._listed([tag for tag, commit in self.tags.items() if commit == HEAD])
        if " tag --merged HEAD " in line:
            return self._listed(list(self.tags))
        if " rev-parse " in line:
            return Result(0, f"{self.tags[command[-1].removesuffix('^{commit}')]}\n")
        if " diff --name-only " in line:
            return Result(0, "".join(f"{name}\n" for name in self.package_changes))
        if " tag " in line:
            *_, tag, commit = command
            self.tags[tag] = commit
        return Result(0, "")

    def _launchctl(self, command: Sequence[str]) -> Result:
        if command[1] == "print" and not self.runner_job:
            return Result(release.NO_SUCH_JOB, "", "Could not find service")
        if command[1] == "print":
            return Result(0, f"{release.RUNNER_LABEL} = {{\n\tpath = {RUNNER_PLIST}\n\tstate = not running\n}}\n")
        return Result(0, "")

    @staticmethod
    def _listed(tags: list[str]) -> Result:
        """The tags as `git tag --sort=-v:refname` lists them, the highest version first."""
        ordered = sorted(
            tags, key=lambda tag: tuple(int(number) for number in tag.removeprefix("v").split(".")), reverse=True
        )
        return Result(0, "".join(f"{tag}\n" for tag in ordered))


@dataclass
class GitMachine(FakeMachine):
    """The fake machine, except that git runs for real in `checkout`."""

    checkout: Path = field(kw_only=True)

    def _git(self, command: Sequence[str], line: str) -> Result:
        done = subprocess.run(command, cwd=self.checkout, capture_output=True, text=True, check=False)
        return Result(done.returncode, done.stdout, done.stderr)


@dataclass
class BehindMachine(FakeMachine):
    """The fake machine, where `HEAD` is `BASE` until the fast-forward, and where the deploy of the
    merge commit's script ends with `deployed`."""

    deployed: Result = field(default_factory=lambda: Result(0, ""))
    fast_forwarded: bool = False

    def __call__(self, command: Sequence[str], stdin: str | None) -> Result:
        if tuple(command) == release.DEPLOY_OF_HEAD:
            self.record(command)
            return self.deployed
        return super().__call__(command, stdin)

    def _git(self, command: Sequence[str], line: str) -> Result:
        if line.startswith("git merge --ff-only"):
            self.fast_forwarded = True
        if line == "git rev-parse HEAD" and not self.fast_forwarded:
            return Result(0, f"{BASE}\n")
        return super()._git(command, line)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "yesmerge"\nversion = "0.98.0"\n')
    return tmp_path


def installs(machine: FakeMachine) -> list[str]:
    return [line.rsplit("@", 1)[1] for line in machine.commands if line.startswith("uv tool install")]


def steps(machine: FakeMachine) -> list[str]:
    """Each install of a release and of its standards, in the order they ran."""
    return [
        line.rsplit("@", 1)[1] if line.startswith("uv tool install") else line.removeprefix(f"{uv_tool.TOOL} ")
        for line in machine.commands
        if line.startswith("uv tool install") or line.endswith("yesmerge standards install")
    ]


def created_tags(machine: FakeMachine) -> list[str]:
    return [line for line in machine.commands if line.startswith("git ") and " tag v" in line]


def test_deploy_tags_the_next_version_of_a_package_change_installs_it_and_restarts_the_dashboard(
    checkout: Path,
) -> None:
    machine = FakeMachine()
    assert release.deploy(machine, checkout, HEAD) == 0
    assert (
        f"git -C {checkout} diff --name-only v0.97.0 HEAD -- src/ pyproject.toml plugin/ :(exclude)plugin/program-version"
        in machine.commands
    )
    assert machine.tags == {"v0.97.0": BASE, "v0.98.0": HEAD}
    assert "git push origin v0.98.0" in machine.commands
    assert installs(machine) == ["v0.98.0"]
    assert DASHBOARD_RESTART in machine.commands


def test_deploy_pushes_and_installs_a_tag_that_names_the_merge_commit_already(checkout: Path) -> None:
    machine = FakeMachine(tags={"v0.97.0": BASE, "v0.98.0": HEAD})
    assert release.deploy(machine, checkout, HEAD) == 0
    assert created_tags(machine) == []
    assert "git push origin v0.98.0" in machine.commands
    assert installs(machine) == ["v0.98.0"]


def test_deploy_stops_when_the_merge_commit_reaches_no_tag(checkout: Path) -> None:
    machine = FakeMachine(tags={})
    with pytest.raises(SystemExit, match="HEAD reaches no release tag vX.Y.Z"):
        release.deploy(machine, checkout, HEAD)
    assert (created_tags(machine), installs(machine)) == ([], [])


def test_deploy_installs_nothing_when_the_package_is_unchanged_since_the_newest_tag(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    machine = FakeMachine(package_changes=[])
    assert release.deploy(machine, checkout, HEAD) == 0
    assert (created_tags(machine), installs(machine)) == ([], [])
    assert not any(line.startswith(("git push", "launchctl")) for line in machine.commands)
    assert f"unchanged since v0.97.0 at {BASE[:12]}" in capsys.readouterr().out


@pytest.mark.parametrize(("installed", "held"), [("0.97.0", "v0.97.0"), ("", "no release")])
def test_a_delivery_of_documents_after_the_tag_of_a_release_on_pypi_passes_its_probes(  # noqa: PLR0913 -- the fixtures and the case
    checkout: Path, capsys: pytest.CaptureFixture[str], installed: str, held: str
) -> None:
    """The maintainer pushes such a tag by hand, on a merge commit that is already delivered."""
    tags = {"v0.97.0": BASE, "v0.97.1": "d" * 40}
    machine = FakeMachine(installed=installed, tags=tags, package_changes=[])
    assert release.deploy(machine, checkout, HEAD) == 0
    assert (created_tags(machine), installs(machine)) == ([], ["v0.97.1"])
    assert f"unchanged since v0.97.1, and the machine holds {held}" in capsys.readouterr().out
    assert release.verify(machine, checkout) == 0
    probes = json.loads(capsys.readouterr().out)["probes"]
    assert [(probe["name"], probe["passed"]) for probe in probes] == [("version", True), ("guard", True)]


def plugin_steps(machine: FakeMachine) -> list[str]:
    return [line for line in machine.commands if " ".join(release.CLAUDE_PLUGIN) in line]


def install_in(checkout: Path) -> list[str]:
    """The install and the update of the plugin in the primary checkout `checkout`."""
    return [
        f"env -C {checkout} claude plugin {action} {release.PLUGIN_ID} --scope project"
        for action in ("install", "update")
    ]


@pytest.mark.parametrize("package_changes", [["src/yesmerge/entry.py"], []], ids=["a new package", "no new package"])
def test_deploy_updates_the_marketplace_and_the_plugin_of_each_project_that_enables_it(  # noqa: PLR0913 -- the fixtures and the case
    checkout: Path, tmp_path: Path, make_repository: MakeRepository, package_changes: list[str]
) -> None:
    enabling_settings = json.dumps({"enabledPlugins": {release.PLUGIN_ID: True}})
    enabling = make_repository.cloned(tmp_path / "enabling", {".claude/settings.json": enabling_settings})
    other = make_repository.cloned(tmp_path / "other", {"README.md": "other\n"})
    with open_database() as connection:
        add_project(connection, "acme/enabling", enabling)
        add_project(connection, "acme/other", other)
    machine = FakeMachine(package_changes=package_changes)
    assert release.deploy(machine, checkout, HEAD) == 0
    assert plugin_steps(machine) == [*PLUGIN_MARKETPLACE_STEPS, *install_in(enabling)]


def test_deploy_skips_a_registered_checkout_whose_folder_is_gone(checkout: Path, tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    with open_database() as connection:
        add_project(connection, "acme/gone", gone)
    machine = FakeMachine(package_changes=[])
    assert release.deploy(machine, checkout, HEAD) == 0
    assert plugin_steps(machine) == PLUGIN_MARKETPLACE_STEPS


def test_deploy_installs_the_plugin_in_no_project_on_a_machine_without_a_database(checkout: Path) -> None:
    machine = FakeMachine(package_changes=[])
    assert release.deploy(machine, checkout, HEAD) == 0
    assert plugin_steps(machine) == PLUGIN_MARKETPLACE_STEPS


def test_a_program_that_path_lacks_exits_with_the_code_of_a_missing_program(tmp_path: Path) -> None:
    missing = str(tmp_path / "claude")
    assert uv_tool.run_command([missing, "plugin"]) == Result(
        uv_tool.PROGRAM_MISSING, "", f"the program {missing} is not on PATH"
    )


def test_only_an_install_runs_without_the_github_app_of_a_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The App of this repository's owner cannot read a private repository of another owner, and the
    push of the tag needs the App."""
    uv = tmp_path / "uv"
    uv.write_text('#!/bin/sh\necho "${GH_CONFIG_DIR:-none} ${GIT_CONFIG_COUNT:-none}"\n')
    uv.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    gh_folder = apps_folder() / "acme/gh"
    for name, value in app_variables(gh_folder).items():
        monkeypatch.setenv(name, value)
    assert uv_tool.run_command([*uv_tool.TOOL_INSTALL, "git+x"]).stdout == "none none\n"
    assert uv_tool.run_command(["uv", "run"]).stdout == f"{gh_folder} {os.environ['GIT_CONFIG_COUNT']}\n"


def test_a_failed_plugin_step_stops_the_deploy_and_keeps_the_new_package(checkout: Path) -> None:
    machine = FakeMachine(failing_plugin_step=True)
    with pytest.raises(
        uv_tool.CommandFailedError,
        match=f"claude plugin marketplace add {HOME_REPOSITORY}` exited 1: network unreachable",
    ):
        release.deploy(machine, checkout, HEAD)
    assert (installs(machine), machine.installed) == (["v0.98.0"], "0.98.0")
    assert f"launchctl kickstart {GUI_DOMAIN}/{release.RUNNER_LABEL}" not in machine.commands


@pytest.mark.parametrize(("tag", "expected"), [("v0.97.0", "v0.98.0"), ("v0.88.1", "v0.89.0"), ("v0.9.0", "v0.10.0")])
def test_the_next_tag_raises_the_middle_number_and_sets_the_last_to_zero(tag: str, expected: str) -> None:
    assert release.next_tag(tag) == expected


def commit_and_push(checkout: Path, path: str, text: str) -> None:
    (checkout / path).write_text(text)
    git(checkout, "add", "--all")
    git(checkout, "commit", "--quiet", "--message", f"change {path}")
    git(checkout, "push", "--quiet", "origin", "HEAD")


def clone_with_a_package_change(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A clone whose `origin` holds the tag v0.97.0 and, on top of it, one pushed change of the package."""
    files = {
        "pyproject.toml": '[project]\nname = "widget"\n',
        "src/widget.py": "VALUE = 1\n",
        "plugin/program-version": "0.97.0\n",
    }
    checkout = make_repository.cloned(tmp_path, files)
    git(checkout, "tag", "v0.97.0")
    git(checkout, "push", "--quiet", "origin", "v0.97.0")
    commit_and_push(checkout, "src/widget.py", "VALUE = 2\n")
    return checkout


def deploy_head(machine: GitMachine) -> tuple[int, list[str], list[str], list[str]]:
    """The exit of a deploy of `HEAD`, the tags on `HEAD`, the tags of `origin`, and the installs."""
    machine.commands.clear()
    exit_code = release.deploy(machine, machine.checkout, git(machine.checkout, "rev-parse", "HEAD"))
    head_tags = git(machine.checkout, "tag", "--points-at", "HEAD").split()
    origin_tags = sorted(git(machine.checkout.parent / "origin.git", "tag").split())
    return exit_code, head_tags, origin_tags, installs(machine)


def test_deploy_chooses_the_tag_in_a_real_repository(tmp_path: Path, make_repository: MakeRepository) -> None:
    checkout = clone_with_a_package_change(tmp_path, make_repository)
    machine = GitMachine(checkout=checkout)
    assert deploy_head(machine) == (0, ["v0.98.0"], ["v0.97.0", "v0.98.0"], ["v0.98.0"])
    assert deploy_head(machine) == (0, ["v0.98.0"], ["v0.97.0", "v0.98.0"], ["v0.98.0"])
    commit_and_push(checkout, "README.md", "documents only\n")
    commit_and_push(checkout, "plugin/program-version", "0.98.1\n")
    (checkout / "src/widget.py").write_text("VALUE = 3\n")
    assert deploy_head(machine) == (0, [], ["v0.97.0", "v0.98.0"], [])
    git(checkout, "checkout", "--quiet", "--", "src/widget.py")
    commit_and_push(checkout, "pyproject.toml", '[project]\nname = "widget"\nversion = "0.99.0"\n')
    assert deploy_head(machine) == (0, ["v0.99.0"], ["v0.97.0", "v0.98.0", "v0.99.0"], ["v0.99.0"])


def test_deploy_fast_forwards_past_a_fetch_head_that_another_fetch_wrote(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    checkout = clone_with_a_package_change(tmp_path, make_repository)
    merge_sha = git(checkout, "rev-parse", "HEAD").strip()
    git(checkout, "reset", "--quiet", "--hard", "HEAD~1")
    # The ref and the two for-merge lines of `main` that other fetches, which run meanwhile, write.
    git(checkout, "update-ref", "refs/remotes/origin/main", "HEAD")
    other_fetch = f"{merge_sha}\t\tbranch 'main' of origin\n" * 2
    (checkout / ".git/FETCH_HEAD").write_text(other_fetch)
    origin_main = git(checkout, "rev-parse", "refs/remotes/origin/main").strip()
    machine = GitMachine(checkout=checkout)
    assert release.deploy(machine, checkout, merge_sha) == 0
    assert git(checkout, "rev-parse", "HEAD").strip() == merge_sha
    assert git(checkout, "rev-parse", "refs/remotes/origin/main").strip() == origin_main
    assert (checkout / ".git/FETCH_HEAD").read_text() == other_fetch
    assert machine.commands[-1] == " ".join(release.DEPLOY_OF_HEAD)


@pytest.mark.parametrize(
    "deployed", [Result(0, "installed v0.98.0\n"), Result(1, "", "rolled back to v0.97.0\n")], ids=["passed", "failed"]
)
def test_deploy_hands_a_moved_head_to_the_deploy_of_the_merge_commit(
    checkout: Path, deployed: Result, capsys: pytest.CaptureFixture[str]
) -> None:
    """The script that `yesmerge deliver` started is the one of the commit before the merge. So after a
    fast-forward that moved `HEAD`, only the deploy of the merge commit's script tags and installs."""
    machine = BehindMachine(deployed=deployed)
    assert release.deploy(machine, checkout, HEAD) == deployed.returncode
    deploy_of_head = " ".join(release.DEPLOY_OF_HEAD)
    assert machine.commands[-1] == deploy_of_head
    assert deploy_of_head in machine.marked_commands
    assert (installs(machine), created_tags(machine)) == ([], [])
    printed = capsys.readouterr()
    assert printed.out.endswith(deployed.stdout)
    assert printed.err == deployed.stderr
    assert not install_marker().exists()


#: The steps of a deploy that installs v0.98.0 with its standards, then rolls back to v0.97.0 with its
#: standards.
ROLLED_BACK = ["v0.98.0", "standards install", "v0.97.0", "standards install"]


@pytest.mark.parametrize(
    ("make_machine", "expected_steps", "printed_lines"),
    [
        (
            lambda: FakeMachine(broken={"0.98.0"}),
            ROLLED_BACK,
            ["exited 1 with decision None and wrote to stderr: Traceback"],
        ),
        (
            lambda: FakeMachine(failing_standards_install={"0.98.0"}),
            ROLLED_BACK,
            ["`yesmerge standards install` exited 1: yesmerge: a skill path exists"],
        ),
        (
            lambda: FakeMachine(failing_standards_install={"0.98.0"}, without_standards_command={"0.97.0"}),
            ["v0.98.0", "standards install", "v0.97.0"],
            [],
        ),
    ],
    ids=[
        "probe-fails",
        "standards-install-fails",
        "earlier-release-without-the-standards-command",
    ],
)
def test_deploy_rolls_back_the_release_and_its_standards_to_the_release_installed_before(  # noqa: PLR0913
    checkout: Path,
    capsys: pytest.CaptureFixture[str],
    make_machine: Callable[[], FakeMachine],
    expected_steps: list[str],
    printed_lines: list[str],
) -> None:
    machine = make_machine()
    assert release.deploy(machine, checkout, HEAD) == 1
    assert (steps(machine), machine.installed) == (expected_steps, "0.97.0")
    assert not any(line.startswith("launchctl kickstart") for line in machine.commands)
    printed = capsys.readouterr().err
    for line in [*printed_lines, "rolled back to v0.97.0"]:
        assert line in printed


def test_deploy_keeps_the_new_release_when_a_probe_fails_after_a_migration(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The release installed before refuses the database that the new release migrated."""
    set_schema(5)
    machine = FakeMachine(broken={"0.98.0"}, migrating={"0.98.0"})
    assert release.deploy(machine, checkout, HEAD) == 1
    assert installs(machine) == ["v0.98.0"]
    assert machine.installed == "0.98.0"
    assert not any(line.startswith("launchctl kickstart") for line in machine.commands)
    printed = capsys.readouterr().err
    assert "wrote to stderr: Traceback" in printed
    assert "kept the new release: the database moved from schema 5 to 6, which v0.97.0 refuses" in printed


def test_deploy_rolls_back_when_a_probe_fails_and_the_schema_stands(checkout: Path) -> None:
    set_schema(5)
    machine = FakeMachine(broken={"0.98.0"})
    assert release.deploy(machine, checkout, HEAD) == 1
    assert installs(machine) == ["v0.98.0", "v0.97.0"]
    assert schema() == 5


def test_deploy_installs_the_standards_of_the_release_before_it_restarts_the_dashboard(checkout: Path) -> None:
    machine = FakeMachine()
    assert release.deploy(machine, checkout, HEAD) == 0
    assert steps(machine) == ["v0.98.0", "standards install"]
    assert machine.commands.index(f"{uv_tool.TOOL} standards install") < machine.commands.index(DASHBOARD_RESTART)


def test_deploy_stops_when_git_fails(checkout: Path) -> None:
    def failing_fetch(command: Sequence[str], stdin: str | None) -> Result:
        return Result(1, "", "could not read from remote")

    with pytest.raises(
        uv_tool.CommandFailedError, match=f"--force origin {HEAD}` exited 1: could not read from remote"
    ):
        release.deploy(failing_fetch, checkout, HEAD)


def test_deploy_tags_and_installs_nothing_when_head_is_not_the_merge_commit(checkout: Path) -> None:
    machine = FakeMachine()
    with pytest.raises(SystemExit, match=f"HEAD is {HEAD[:8]}, not the merge commit {'d' * 8}"):
        release.deploy(machine, checkout, "d" * 40)
    assert machine.commands[-1] == "git rev-parse HEAD"


def test_main_refuses_a_deploy_without_the_merge_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("YESMERGE_MERGE_SHA", raising=False)
    with pytest.raises(SystemExit, match="YESMERGE_MERGE_SHA is unset"):
        release.main(["deploy"])


def test_main_refuses_an_unknown_command() -> None:
    with pytest.raises(SystemExit, match="usage: release.py deploy"):
        release.main(["ship"])


def test_main_exits_with_the_message_of_a_failed_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed command of a step ends the script with its message, in place of a traceback."""

    def failing_verify(run: release.Run, folder: Path) -> int:
        raise uv_tool.CommandFailedError("`git fetch` exited 1: network unreachable")

    monkeypatch.setattr(release, "verify", failing_verify)
    with pytest.raises(SystemExit, match="^`git fetch` exited 1: network unreachable$"):
        release.main(["verify"])


def test_main_gives_the_deploy_the_merge_commit_of_its_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_deploy(run: release.Run, folder: Path, merge_sha: str) -> int:
        calls.append(("deploy", merge_sha))
        return 0

    def fake_verify(run: release.Run, folder: Path) -> int:
        calls.append(("verify",))
        return 0

    def fake_reinstall(run: release.Run, folder: Path) -> int:
        calls.append(("reinstall",))
        return 0

    monkeypatch.setenv("YESMERGE_MERGE_SHA", HEAD)
    monkeypatch.setattr(release, "deploy", fake_deploy)
    monkeypatch.setattr(release, "verify", fake_verify)
    monkeypatch.setattr(release, "reinstall", fake_reinstall)
    assert [release.main([command]) for command in ("deploy", "verify", "reinstall")] == [0, 0, 0]
    assert calls == [("deploy", HEAD), ("verify",), ("reinstall",)]


def test_deploy_stops_when_the_dashboard_restart_fails(checkout: Path) -> None:
    machine = FakeMachine()

    def failing_restart(command: Sequence[str], stdin: str | None) -> Result:
        if command[0] == "launchctl":
            return Result(113, "", "Could not find service")
        return machine(command, stdin)

    with pytest.raises(uv_tool.CommandFailedError, match="launchctl kickstart .* exited 113: Could not find service"):
        release.deploy(failing_restart, checkout, HEAD)
    assert installs(machine) == ["v0.98.0"]


def test_verify_expects_the_version_of_the_newest_tag_of_head(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    machine = FakeMachine(tags={"v0.97.0": BASE, "v0.98.0": "d" * 40})
    assert release.verify(machine, checkout) == 0
    probes = json.loads(capsys.readouterr().out)["probes"]
    assert [(probe["name"], probe["passed"]) for probe in probes] == [("version", False), ("guard", True)]
    assert probes[0]["detail"] == "installed 0.97.0, expected 0.98.0"


def pause_steps(machine: FakeMachine) -> list[str]:
    """Each pause and resume of the scheduled jobs and each install of a release, in the order they ran."""
    return [line for line in machine.commands if line in (PAUSE, RESUME) or line.startswith("uv tool install")]


def test_deploy_keeps_the_jobs_paused_through_the_probes_and_the_roll_back(checkout: Path) -> None:
    machine = FakeMachine(broken={"0.98.0"})
    assert release.deploy(machine, checkout, HEAD) == 1
    assert pause_steps(machine) == [PAUSE, f"{INSTALL}v0.98.0", f"{INSTALL}v0.97.0", RESUME]
    paused = machine.commands[machine.commands.index(PAUSE) : machine.commands.index(RESUME)]
    assert any("hook guard" in line for line in paused)


def test_deploy_starts_no_runner_pass_on_a_machine_without_a_runner_job(checkout: Path) -> None:
    machine = FakeMachine(runner_job=False)
    assert release.deploy(machine, checkout, HEAD) == 0
    assert not any(line.startswith(f"launchctl kickstart {GUI_DOMAIN}/") for line in machine.commands)


def test_deploy_starts_a_runner_pass_after_it_restarts_the_dashboard(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each load of the runner's job starts its interval again, so the deploy starts the pass itself."""
    machine = FakeMachine()
    assert release.deploy(machine, checkout, HEAD) == 0
    assert machine.commands[-5:] == [
        DASHBOARD_RESTART,
        *PLUGIN_MARKETPLACE_STEPS,
        f"launchctl print {GUI_DOMAIN}/{release.RUNNER_LABEL}",
        f"launchctl kickstart {GUI_DOMAIN}/{release.RUNNER_LABEL}",
    ]
    assert capsys.readouterr().out.splitlines()[-1] == f"started a pass of {release.RUNNER_LABEL}"


def test_deploy_waits_for_a_service_install_and_pauses_nothing_while_it_holds_the_lock(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "PAUSE_WAIT_SECONDS", 0.2)
    machine = FakeMachine()
    with service.MOVE_LOCK.open("a") as handle:
        take_lock(handle, 0)
        with pytest.raises(YesMergeError, match=f"another run holds {service.MOVE_LOCK} after 0.2 s"):
            release.deploy(machine, checkout, HEAD)
    assert not any(line == PAUSE or line.startswith("uv tool install") for line in machine.commands)


@dataclass
class LockReadingMachine(FakeMachine):
    """The fake machine, which also records each command that ran while no run held `MOVE_LOCK`."""

    unlocked_commands: list[str] = field(default_factory=list[str])

    def record(self, command: Sequence[str]) -> str:
        line = super().record(command)
        with service.MOVE_LOCK.open("a") as handle, suppress(DatabaseOperationalError):
            take_lock(handle, 0)
            self.unlocked_commands.append(line)
        return line


def deploy_the_head(machine: FakeMachine, checkout: Path) -> int:
    return release.deploy(machine, checkout, HEAD)


@pytest.mark.parametrize("run_release", [deploy_the_head, release.reinstall], ids=["deploy", "reinstall"])
def test_a_release_holds_the_lock_from_its_install_to_its_last_start_of_a_job(
    checkout: Path, run_release: Callable[[FakeMachine, Path], int]
) -> None:
    """Another release that takes the lock before the restart unloads the dashboard, and
    `launchctl kickstart` then exits 113."""
    machine = LockReadingMachine()
    assert run_release(machine, checkout) == 0
    assert DASHBOARD_RESTART in machine.commands
    assert machine.commands[-1] == f"launchctl kickstart {GUI_DOMAIN}/{release.RUNNER_LABEL}"
    assert [line for line in machine.unlocked_commands if not line.startswith("git ")] == []


def test_deploy_resumes_the_jobs_and_removes_the_install_marker_when_the_install_fails(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    machine = FakeMachine(failing_tool_install={"0.98.0"})
    assert release.deploy(machine, checkout, HEAD) == 1
    assert "exited 2: network unreachable" in capsys.readouterr().err
    assert pause_steps(machine)[-1] == RESUME
    assert not install_marker().exists()


def test_deploy_holds_the_install_marker_from_the_fast_forward_through_the_probes(checkout: Path) -> None:
    """The guard logs a failure under the marker as one of the install. The release installed before
    may refuse the `yesmerge.toml` of the fast-forward, as it once refused `[health]` without
    `reports_dir`."""
    machine = FakeMachine()
    assert release.deploy(machine, checkout, HEAD) == 0
    marked = machine.marked_commands
    assert marked == machine.commands[: len(marked)]
    assert f"git merge --ff-only {HEAD}" in marked
    assert installs(machine) == ["v0.98.0"]
    assert any(line.startswith("uv tool install") for line in marked)
    assert any("standards install" in line for line in marked)
    assert any("hook guard" in line for line in marked)
    assert DASHBOARD_RESTART not in marked
    assert not install_marker().exists()


def test_deploy_holds_the_install_marker_through_the_install_of_a_roll_back(checkout: Path) -> None:
    machine = FakeMachine(broken={"0.98.0"})
    assert release.deploy(machine, checkout, HEAD) == 1
    assert [line.rsplit("@", 1)[1] for line in machine.marked_commands if line.startswith("uv tool install")] == [
        "v0.98.0",
        "v0.97.0",
    ]
    assert not install_marker().exists()


ADDON_REPOSITORY = "https://github.com/acme/parts"
#: The receipt of a tool with two add-ons, as uv writes it: one at a branch in a subdirectory, and one
#: without a ref.
RECEIPT = f"""[tool]
requirements = [
    {{ name = "yesmerge", git = "{release.REPOSITORY}?rev=v0.97.0" }},
    {{ name = "yesmerge-alpha", git = "{ADDON_REPOSITORY}?subdirectory=addons%2Falpha&rev=feat%2Fnew" }},
    {{ name = "yesmerge-beta", git = "ssh://git@github.com/acme/beta" }},
]
entrypoints = [
    {{ name = "yesmerge", install-path = "/bin/yesmerge", from = "yesmerge" }},
]

[tool.options]
exclude-newer = "2026-12-12T14:05:01.767894Z"
no-sources = true
"""
FOLLOWED = f"--with git+{ADDON_REPOSITORY}@feat/new#subdirectory=addons/alpha --with git+ssh://git@github.com/acme/beta"
COMMITS = (
    f"git+{ADDON_REPOSITORY}@{'1' * 40}#subdirectory=addons/alpha",
    f"git+ssh://git@github.com/acme/beta@{'2' * 40}",
)
FROZEN = f"""pydantic==2.12.0
yesmerge @ git+{release.REPOSITORY}@{"3" * 40}
yesmerge-alpha @ {COMMITS[0]}
yesmerge-beta @ {COMMITS[1]}
"""


@pytest.fixture
def tool_folder() -> Iterator[Path]:
    """The folder of the installed tool below the test's home folder, empty, and removed after the test."""
    uv_tool.TOOL_FOLDER.mkdir(parents=True)
    yield uv_tool.TOOL_FOLDER
    shutil.rmtree(uv_tool.TOOL_FOLDER)


@dataclass
class AddonMachine(FakeMachine):
    """The fake machine, where `uv pip freeze` prints `frozen`, and where each install writes a receipt
    that names the installed release."""

    frozen: str = FROZEN

    def __call__(self, command: Sequence[str], stdin: str | None) -> Result:
        done = super().__call__(command, stdin)
        if command[:3] == ["uv", "tool", "install"] and done.returncode == 0:
            uv_tool.RECEIPT.write_text(f"the receipt of {self.installed}")
        if command[:3] == ["uv", "pip", "freeze"]:
            return Result(0, self.frozen)
        return done


def install_lines(machine: FakeMachine) -> list[str]:
    return [line for line in machine.commands if line.startswith("uv tool install")]


def test_deploy_installs_the_addons_of_the_receipt_with_the_new_release(
    checkout: Path, tool_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    uv_tool.RECEIPT.write_text(RECEIPT)
    machine = AddonMachine()
    assert release.deploy(machine, checkout, HEAD) == 0
    assert install_lines(machine) == [f"{INSTALL_OPTIONS} {FOLLOWED} git+{release.REPOSITORY}@v0.98.0"]
    assert "installed v0.98.0 with 2 add-ons" in capsys.readouterr().out


def test_a_roll_back_installs_the_commits_of_the_addons_and_keeps_the_refs_in_the_receipt(
    checkout: Path, tool_folder: Path
) -> None:
    uv_tool.RECEIPT.write_text(RECEIPT)
    machine = AddonMachine(broken={"0.98.0"})
    assert release.deploy(machine, checkout, HEAD) == 1
    at_commits = " ".join(f"--with {commit}" for commit in COMMITS)
    assert install_lines(machine)[1:] == [f"{INSTALL_OPTIONS} {at_commits} git+{release.REPOSITORY}@v0.97.0"]
    assert uv_tool.RECEIPT.read_text() == RECEIPT


@pytest.mark.parametrize(
    ("receipt", "frozen", "message"),
    [
        (RECEIPT, "yesmerge-alpha @ git+x\n", "names add-ons that .* does not hold: yesmerge-beta"),
        (
            '[tool]\nrequirements = [{ name = "gamma", specifier = ">=2" }]\n',
            FROZEN,
            "names the add-on gamma in a form",
        ),
        (
            '[tool]\nrequirements = [{ name = "gamma", git = "https://x/y?lfs=true" }]\n',
            FROZEN,
            "names the add-on gamma in a form",
        ),
    ],
    ids=["an add-on that the tool lacks", "an add-on of a package index", "an unknown part of a git URL"],
)
def test_deploy_installs_nothing_when_it_cannot_keep_each_addon(  # noqa: PLR0913 -- the fixtures and the case
    checkout: Path, tool_folder: Path, receipt: str, frozen: str, message: str
) -> None:
    uv_tool.RECEIPT.write_text(receipt)
    machine = AddonMachine(frozen=frozen)
    with pytest.raises(YesMergeError, match=message):
        release.deploy(machine, checkout, HEAD)
    assert install_lines(machine) == []


def test_reinstall_installs_the_installed_release_again_and_restarts_the_dashboard(
    checkout: Path, tool_folder: Path
) -> None:
    uv_tool.RECEIPT.write_text(RECEIPT)
    machine = AddonMachine()
    assert release.reinstall(machine, checkout) == 0
    install = f"{INSTALL_OPTIONS} {FOLLOWED} git+{release.REPOSITORY}@v0.97.0"
    assert install_lines(machine) == [install]
    assert install in machine.marked_commands
    assert DASHBOARD_RESTART in machine.commands
    assert machine.commands[-1] == f"launchctl kickstart {GUI_DOMAIN}/{release.RUNNER_LABEL}"
    assert not any(line.startswith("git ") for line in machine.commands)


def test_reinstall_rolls_back_and_restarts_nothing_when_a_probe_fails(checkout: Path) -> None:
    machine = FakeMachine(broken={"0.97.0"})
    assert release.reinstall(machine, checkout) == 1
    assert installs(machine) == ["v0.97.0", "v0.97.0"]
    assert not any(line.startswith("launchctl kickstart") for line in machine.commands)


def test_reinstall_stops_on_a_machine_without_the_tool(checkout: Path) -> None:
    machine = FakeMachine(installed="")
    with pytest.raises(YesMergeError, match="names no installed release"):
        release.reinstall(machine, checkout)
    assert installs(machine) == []


def test_reinstall_reads_the_installed_release_only_under_the_lock(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deploy that ends while a reinstall waits can install a newer release, which the reinstall keeps."""
    monkeypatch.setattr(service, "PAUSE_WAIT_SECONDS", 0.2)
    machine = FakeMachine()
    with service.MOVE_LOCK.open("a") as handle:
        take_lock(handle, 0)
        with pytest.raises(YesMergeError, match="another run holds"):
            release.reinstall(machine, checkout)
    assert machine.commands == []


#: A build backend without a requirement, so that uv builds a package without a network. The wheel holds
#: the module `<the package>.py`, and the command `yesmerge` when the package is the core.
BUILD_BACKEND = """
import pathlib, tomllib, zipfile

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    name = tomllib.loads(pathlib.Path("pyproject.toml").read_text())["project"]["name"]
    module = name.replace("-", "_")
    info = f"{module}-1.0.dist-info"
    files = {
        f"{module}.py": pathlib.Path("module.py").read_text(),
        f"{info}/METADATA": f"Metadata-Version: 2.1\\nName: {name}\\nVersion: 1.0\\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n",
    }
    if name == "yesmerge":
        files[f"{info}/entry_points.txt"] = "[console_scripts]\\nyesmerge = yesmerge:main\\n"
    files[f"{info}/RECORD"] = "".join(f"{path},,\\n" for path in [*files, f"{info}/RECORD"])
    wheel = f"{module}-1.0-py3-none-any.whl"
    with zipfile.ZipFile(pathlib.Path(wheel_directory) / wheel, "w") as archive:
        for path, text in files.items():
            archive.writestr(path, text)
    return wheel
"""
#: The core of the tests with the real uv. Its guard fails when the add-on says so.
CORE_MODULE = """
import sys

def main():
    import yesmerge_alpha
    if "version" in sys.argv:
        print("0.97.0")
    elif "guard" in sys.argv:
        print('{"decision": "%s"}' % yesmerge_alpha.DECISION)
"""


def write_package(folder: Path, name: str, module: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "1.0"\n'
        '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n'
    )
    (folder / "backend.py").write_text(BUILD_BACKEND)
    (folder / "module.py").write_text(module)


def commit_all(repository: Path) -> str:
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "--message", "change")
    return git(repository, "rev-parse", "HEAD")


@dataclass
class UvMachine(FakeMachine):
    """The fake machine, except that uv and the installed tool run for real."""

    def _tool(self, line: str) -> Result:
        raise AssertionError(f"the fake ran {line}")

    def __call__(self, command: Sequence[str], stdin: str | None) -> Result:
        if command[0] in ("uv", str(uv_tool.TOOL)):
            self.record(command)
            return uv_tool.run_command(command, stdin)
        return super().__call__(command, stdin)


@pytest.fixture
def addon_repository(
    tmp_path: Path, make_repository: MakeRepository, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """The repository of one add-on on a branch, whose add-on the real uv installed beside a core v0.97.0."""
    core = make_repository(tmp_path / "core", None)
    write_package(core, "yesmerge", CORE_MODULE)
    commit_all(core)
    git(core, "tag", "v0.97.0")
    addons = make_repository(tmp_path / "addons", None)
    write_package(addons / "addons/alpha", "yesmerge-alpha", "DECISION = 'allow'\n")
    commit_all(addons)
    git(addons, "checkout", "--quiet", "-b", "feat/new")
    monkeypatch.setattr(release, "REPOSITORY", core.as_uri())
    monkeypatch.setenv("UV_TOOL_DIR", str(uv_tool.TOOL_FOLDER.parent))
    monkeypatch.setenv("UV_TOOL_BIN_DIR", str(uv_tool.TOOL.parent))
    monkeypatch.setenv("UV_PYTHON", sys.executable)
    addon = f"git+{addons.as_uri()}@feat/new#subdirectory=addons/alpha"
    installed = uv_tool.run_command(
        [*uv_tool.TOOL_INSTALL, *release.GIT_SOURCE.options, "--with", addon, f"git+{core.as_uri()}@v0.97.0"]
    )
    assert installed.returncode == 0, installed.stderr
    yield addons
    shutil.rmtree(uv_tool.TOOL_FOLDER)
    uv_tool.TOOL.unlink()


def installed_addon_commit() -> str:
    """The commit of the installed add-on, as the real uv prints it."""
    frozen = uv_tool.run_command(["uv", "pip", "freeze", "--python", str(uv_tool.TOOL_FOLDER)]).stdout
    addon = next(line for line in frozen.splitlines() if line.startswith("yesmerge-alpha @ "))
    return addon.rsplit("@", 1)[1].split("#")[0]


def change_addon(addons: Path, module: str) -> str:
    (addons / "addons/alpha/module.py").write_text(module)
    return commit_all(addons)


def test_reinstall_brings_the_newest_commit_of_the_addon_branch_with_real_uv(
    addon_repository: Path, checkout: Path
) -> None:
    newest = change_addon(addon_repository, "DECISION = 'allow'  # newer\n")
    assert installed_addon_commit() != newest
    assert release.reinstall(UvMachine(), checkout) == 0
    assert installed_addon_commit() == newest


def test_a_roll_back_returns_to_the_commit_before_and_the_next_install_follows_the_branch_with_real_uv(
    addon_repository: Path, checkout: Path
) -> None:
    before = installed_addon_commit()
    change_addon(addon_repository, "DECISION = 'refuse'\n")
    assert release.reinstall(UvMachine(), checkout) == 1
    assert installed_addon_commit() == before
    repaired = change_addon(addon_repository, "DECISION = 'allow'  # repaired\n")
    assert release.reinstall(UvMachine(), checkout) == 0
    assert installed_addon_commit() == repaired


def test_an_addon_that_uv_cannot_fetch_leaves_the_installed_tool_as_it_was_with_real_uv(
    addon_repository: Path, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = (installed_addon_commit(), uv_tool.RECEIPT.read_text())
    addon_repository.rename(addon_repository.with_name("gone"))
    assert release.reinstall(UvMachine(), checkout) == 1
    assert re.search(r"uv tool install .* exited", capsys.readouterr().err)
    assert (installed_addon_commit(), uv_tool.RECEIPT.read_text()) == before
    assert uv_tool.run_command([str(uv_tool.TOOL), "version"]).stdout == "0.97.0\n"
