"""The `[deliver]` commands of this repository in `scripts/release.py`, over a fake of git, uv, launchctl
and the installed tool."""

import json
import os
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import release
from conftest import MakeRepository, git
from platform_marks import only_on_posix
from release import Result

from yesmerge.cli import service
from yesmerge.config import MachineConfig
from yesmerge.entry import install_marker
from yesmerge.models import YesMergeError
from yesmerge.store.connection import open_database, open_read_only, take_lock
from yesmerge.store.migrate import schema_version
from yesmerge.store.projects import add_project

HEAD = "a" * 40
BASE = "c" * 40
ALLOW = json.dumps({"decision": "allow"})
#: The install command of a release, without the tag. The window is the one of `pyproject.toml`.
INSTALL = f"uv tool install --force --exclude-newer 7 days git+{release.REPOSITORY}@"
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


@pytest.fixture(autouse=True)
def fixed_gui_domain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(release, "gui_domain", lambda: GUI_DOMAIN)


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
    `package_changes` are the files of the package that `git diff` names. `runner_states`
    are the states that `launchctl print` gives the runner's job in turn, the last one from then on, and
    None when launchd holds no runner job. `runner_lingers` counts the prints after `launchctl bootout`
    that still show the job. A release in `failing_tool_install` fails its install. The guard of a
    release in `migrating` raises the schema of the test's database by one."""

    installed: str = "0.97.0"
    tags: dict[str, str] = field(default_factory=lambda: {"v0.97.0": BASE})
    package_changes: list[str] = field(default_factory=lambda: ["src/yesmerge/entry.py"])
    broken: set[str] = field(default_factory=set[str])
    without_standards_command: set[str] = field(default_factory=set[str])
    failing_standards_install: set[str] = field(default_factory=set[str])
    failing_tool_install: set[str] = field(default_factory=set[str])
    migrating: set[str] = field(default_factory=set[str])
    runner_states: list[str] | None = field(default_factory=lambda: ["not running"])
    runner_lingers: int = 0
    runner_unloaded: bool = False
    commands: list[str] = field(default_factory=list[str])
    #: The commands that ran while the install marker stood.
    marked_commands: list[str] = field(default_factory=list[str])
    #: The primary checkouts whose committed settings enable the plugin.
    #: Whether each `claude plugin` command fails.
    failing_plugin_step: bool = False

    def __call__(self, command: Sequence[str], stdin: str | None) -> Result:
        line = self._record(command)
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

    def _record(self, command: Sequence[str]) -> str:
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
        if command[1] == "print":
            return self._runner_description()
        if command[1] in ("bootout", "bootstrap"):
            self.runner_unloaded = command[1] == "bootout"
        return Result(0, "")

    def _runner_description(self) -> Result:
        if self.runner_states is None or (self.runner_unloaded and not self.runner_lingers):
            return Result(release.NO_SUCH_JOB, "", "Could not find service")
        if self.runner_unloaded:
            self.runner_lingers -= 1
        state = self.runner_states.pop(0) if len(self.runner_states) > 1 else self.runner_states[0]
        return Result(0, f"{release.RUNNER_LABEL} = {{\n\tpath = {RUNNER_PLIST}\n\tstate = {state}\n}}\n")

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
            self._record(command)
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
        line.rsplit("@", 1)[1] if line.startswith("uv tool install") else line.removeprefix(f"{release.TOOL} ")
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
    assert f"git -C {checkout} diff --name-only v0.97.0 HEAD -- src/ pyproject.toml addons/ plugin/" in machine.commands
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
    assert release.run_command([missing, "plugin"]) == Result(
        release.PROGRAM_MISSING, "", f"the program {missing} is not on PATH"
    )


def test_a_failed_plugin_step_stops_the_deploy_and_keeps_the_new_package(checkout: Path) -> None:
    machine = FakeMachine(failing_plugin_step=True)
    with pytest.raises(
        SystemExit, match=f"claude plugin marketplace add {HOME_REPOSITORY}` exited 1: network unreachable"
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
    files = {"pyproject.toml": '[project]\nname = "widget"\n', "src/widget.py": "VALUE = 1\n"}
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
    assert machine.commands.index(f"{release.TOOL} standards install") < machine.commands.index(DASHBOARD_RESTART)


def test_deploy_stops_when_git_fails(checkout: Path) -> None:
    def failing_fetch(command: Sequence[str], stdin: str | None) -> Result:
        return Result(1, "", "could not read from remote")

    with pytest.raises(SystemExit, match=f"--force origin {HEAD}` exited 1: could not read from remote"):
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


def test_main_gives_the_deploy_the_merge_commit_of_its_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_deploy(run: release.Run, folder: Path, merge_sha: str) -> int:
        calls.append(("deploy", merge_sha))
        return 0

    def fake_verify(run: release.Run, folder: Path) -> int:
        calls.append(("verify",))
        return 0

    monkeypatch.setenv("YESMERGE_MERGE_SHA", HEAD)
    monkeypatch.setattr(release, "deploy", fake_deploy)
    monkeypatch.setattr(release, "verify", fake_verify)
    assert (release.main(["deploy"]), release.main(["verify"])) == (0, 0)
    assert calls == [("deploy", HEAD), ("verify",)]


def test_deploy_stops_when_the_dashboard_restart_fails(checkout: Path) -> None:
    machine = FakeMachine()

    def failing_restart(command: Sequence[str], stdin: str | None) -> Result:
        if command[0] == "launchctl":
            return Result(113, "", "Could not find service")
        return machine(command, stdin)

    with pytest.raises(SystemExit, match="launchctl kickstart .* exited 113: Could not find service"):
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


def runner_steps(machine: FakeMachine) -> list[str]:
    """Each unload and load of the runner's job and each install of a release, in the order they ran."""
    return [
        line
        for line in machine.commands
        if line.startswith(("launchctl bootout", "launchctl bootstrap", "uv tool install"))
    ]


def test_deploy_unloads_the_runner_job_for_each_install_and_loads_it_again(checkout: Path) -> None:
    machine = FakeMachine(broken={"0.98.0"})
    assert release.deploy(machine, checkout, HEAD) == 1
    unload = f"launchctl bootout {GUI_DOMAIN}/{release.RUNNER_LABEL}"
    load = f"launchctl bootstrap {GUI_DOMAIN} {RUNNER_PLIST}"
    assert runner_steps(machine) == [
        unload,
        f"{INSTALL}v0.98.0",
        load,
        unload,
        f"{INSTALL}v0.97.0",
        load,
    ]


def test_deploy_installs_without_unloading_on_a_machine_without_a_runner_job(checkout: Path) -> None:
    machine = FakeMachine(runner_states=None)
    assert release.deploy(machine, checkout, HEAD) == 0
    assert runner_steps(machine) == [f"{INSTALL}v0.98.0"]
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


def test_deploy_waits_for_a_service_install_and_unloads_nothing_while_it_holds_the_lock(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release, "RUNNER_PASS_WAIT_SECONDS", 0.2)
    machine = FakeMachine()
    with service.MOVE_LOCK.open("a") as handle:
        take_lock(handle, 0)
        with pytest.raises(YesMergeError, match=f"another run holds {service.MOVE_LOCK} after 0.2 s"):
            release.deploy(machine, checkout, HEAD)
    assert not any(line.startswith(("launchctl bootout", "uv tool install")) for line in machine.commands)


def test_deploy_loads_the_runner_job_again_and_removes_the_install_marker_when_the_install_fails(
    checkout: Path,
) -> None:
    machine = FakeMachine(failing_tool_install={"0.98.0"})
    with pytest.raises(SystemExit, match="exited 2: network unreachable"):
        release.deploy(machine, checkout, HEAD)
    assert runner_steps(machine)[-1] == f"launchctl bootstrap {GUI_DOMAIN} {RUNNER_PLIST}"
    assert not install_marker().exists()


def test_deploy_holds_the_install_marker_from_the_fast_forward_through_the_install(checkout: Path) -> None:
    """The guard logs a failure under the marker as one of the install. The release installed before
    may refuse the `yesmerge.toml` of the fast-forward, as it once refused `[health]` without
    `reports_dir`. The setups and the probes run after the marker."""
    machine = FakeMachine()
    assert release.deploy(machine, checkout, HEAD) == 0
    marked = machine.marked_commands
    assert marked == machine.commands[: len(marked)]
    assert f"git merge --ff-only {HEAD}" in marked
    assert installs(machine) == ["v0.98.0"]
    assert any(line.startswith("uv tool install") for line in marked)
    assert not any("standards install" in line or "hook guard" in line for line in marked)
    assert not install_marker().exists()


def test_deploy_holds_the_install_marker_through_the_install_of_a_roll_back(checkout: Path) -> None:
    machine = FakeMachine(broken={"0.98.0"})
    assert release.deploy(machine, checkout, HEAD) == 1
    assert [line.rsplit("@", 1)[1] for line in machine.marked_commands if line.startswith("uv tool install")] == [
        "v0.98.0",
        "v0.97.0",
    ]
    assert not install_marker().exists()


@pytest.fixture
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    def skip(seconds: float) -> None:
        pass

    monkeypatch.setattr(release.time, "sleep", skip)


@pytest.mark.usefixtures("no_sleep")
def test_deploy_waits_for_a_running_runner_pass_before_it_unloads_the_job(checkout: Path) -> None:
    machine = FakeMachine(runner_states=["running", "running", "not running"])
    assert release.deploy(machine, checkout, HEAD) == 0
    launchctl = [line.split()[1] for line in machine.commands if line.startswith("launchctl")]
    assert launchctl[: launchctl.index("bootout") + 1] == ["print", "print", "print", "bootout"]


@pytest.mark.usefixtures("no_sleep")
def test_deploy_installs_only_after_launchd_drops_the_runner_job(checkout: Path) -> None:
    machine = FakeMachine(runner_lingers=2)
    assert release.deploy(machine, checkout, HEAD) == 0
    bootout = next(index for index, line in enumerate(machine.commands) if line.startswith("launchctl bootout"))
    install = next(index for index, line in enumerate(machine.commands) if line.startswith("uv tool install"))
    assert [line.split()[1] for line in machine.commands[bootout + 1 : install]] == ["print"] * 3


def test_deploy_stops_without_unloading_when_a_runner_pass_outlasts_the_wait(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release, "RUNNER_PASS_WAIT_SECONDS", 0.0)
    machine = FakeMachine(runner_states=["running"])
    with pytest.raises(SystemExit, match="still says, after 0 seconds"):
        release.deploy(machine, checkout, HEAD)
    assert runner_steps(machine) == []


def test_deploy_stops_when_launchctl_print_fails_for_another_reason(checkout: Path) -> None:
    machine = FakeMachine()

    def failing_print(command: Sequence[str], stdin: str | None) -> Result:
        if command[:2] == ["launchctl", "print"]:
            return Result(5, "", "Bad request")
        return machine(command, stdin)

    with pytest.raises(SystemExit, match="exited 5: Bad request"):
        release.deploy(failing_print, checkout, HEAD)
    assert installs(machine) == []


def test_deploy_installs_each_addon_folder_of_the_tag_with_the_tool(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    """A change under `addons/` makes a release. The install takes each folder of `addons/` that holds a
    `pyproject.toml` at the tag, and leaves out a deeper `pyproject.toml` and a folder without one."""
    checkout = clone_with_a_package_change(tmp_path, make_repository)
    machine = GitMachine(checkout=checkout)
    assert deploy_head(machine)[3] == ["v0.98.0"]
    for path in ("addons/zeta/pyproject.toml", "addons/alpha/pyproject.toml", "addons/alpha/tests/pyproject.toml"):
        (checkout / path).parent.mkdir(parents=True, exist_ok=True)
        (checkout / path).write_text('[project]\nname = "addon"\n')
    (checkout / "addons/notes").mkdir()
    commit_and_push(checkout, "addons/notes/README.md", "no package\n")
    assert deploy_head(machine)[3] == ["v0.99.0"]
    install = next(line for line in machine.commands if line.startswith("uv tool install"))
    source = f"git+{release.REPOSITORY}@v0.99.0"
    assert install == (
        f"{INSTALL}v0.99.0".replace(source, "")
        + f"--with {source}#subdirectory=addons/alpha --with {source}#subdirectory=addons/zeta {source}"
    )
