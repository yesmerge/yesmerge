"""The tests of the phase `upgrade` of `scripts/platform_check.py`."""

import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import platform_check
import pytest
from platform_check import Case, HookEntry, UpgradeContext

from yesmerge.models import YesMergeError
from yesmerge.origins.claude import Marketplace, PluginRow
from yesmerge.store.upgrade_state import SignInOutcome, UpgradeState

HOME_REPOSITORY = "http://127.0.0.1:8765/market.git"
#: The file that the fake guard touches at the start of each run, in the folder of the test.
GUARDED = "guarded"
#: The longest wait of a fake upgrade for the start of the guard, and of the fake guard for the end of
#: the install.
GUARD_WAIT_SECONDS = 60


def waited_for(path: Path, *, exists: bool) -> str:
    """The lines of a fake program that wait until `path` exists, or until it is gone, for up to
    `GUARD_WAIT_SECONDS`."""
    return (
        f"deadline = time.monotonic() + {GUARD_WAIT_SECONDS}\n"
        f"while pathlib.Path({str(path)!r}).exists() is not {exists} and time.monotonic() < deadline:\n"
        "    time.sleep(0.05)\n"
    )


def guard_wait(tmp_path: Path) -> str:
    """The lines of a fake upgrade that wait until the fake guard started, so that the install ends
    during the guard's run."""
    return waited_for(tmp_path / GUARDED, exists=True)


class FakeClaude:
    """The marketplace `yesmerge` and the installs of the plugin, as Claude Code keeps them. Each version
    of the plugin lies in a folder of `cache` whose `program-version` names the version."""

    def __init__(self, cache: Path, source: str | None) -> None:
        self.cache = cache
        self.source = source
        self.installs = dict[Path, str]()
        self.calls = list[str]()

    def marketplace(self, timeout: float) -> Marketplace | None:
        if self.source is None:
            return None
        address, _, ref = self.source.partition("#")
        return Marketplace(name="yesmerge", url=address, ref=ref or None)

    def has_marketplace(self, timeout: float) -> bool:
        return self.source is not None

    def remove_marketplace(self, folder: Path | None = None) -> None:
        self.calls.append("remove")
        self.source = None
        self.installs.clear()

    def add_marketplace(self, source: str, folder: Path) -> None:
        self.calls.append(f"add {source}")
        self.source = source

    def install_plugin_at(self, scope: str, folder: Path) -> None:
        assert self.source is not None
        self.calls.append(f"install {scope} {folder}")
        self.installs[folder] = self.source.rpartition("#v")[2]

    def plugin_rows(self, folder: Path, environment: Mapping[str, str] | None, timeout: float) -> list[PluginRow]:
        return [self._row(project, version) for project, version in self.installs.items()]

    def _row(self, project: Path, version: str) -> PluginRow:
        plugin = self.cache / version
        plugin.mkdir(parents=True, exist_ok=True)
        (plugin / "program-version").write_bytes(f"{version}\n".encode())
        fields = {"id": "yesmerge@yesmerge", "enabled": True, "scope": "project", "installPath": str(plugin)}
        return PluginRow.model_validate({**fields, "projectPath": str(project)})


@pytest.fixture
def context(tmp_path: Path) -> UpgradeContext:
    project = tmp_path / "project"
    project.mkdir()
    return UpgradeContext(project.resolve(), HOME_REPOSITORY, 1.0)


@pytest.fixture
def fake_claude(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeClaude:
    """Claude Code with no marketplace `yesmerge`, for each call of the phase."""
    fake = FakeClaude(tmp_path / "cache", None)
    for name in ("marketplace", "has_marketplace", "remove_marketplace", "add_marketplace", "install_plugin_at"):
        monkeypatch.setattr(platform_check.claude, name, getattr(fake, name))
    monkeypatch.setattr(platform_check.claude, "plugin_rows", fake.plugin_rows)
    return fake


@pytest.fixture
def database_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The folder of a database of its own, beside which the install marker and the state file lie."""
    folder = tmp_path / "state"
    folder.mkdir()
    monkeypatch.setenv("YESMERGE_DB", str(folder / "yesmerge.db"))
    return folder


def failing(*arguments: object) -> None:
    raise YesMergeError("claude exited 1")


def hooks_of(entries: list[HookEntry]) -> Callable[[Path, float], list[HookEntry]]:
    """A read of the plugin's hook entries that gives `entries`."""

    def plugin_entries(project: Path, timeout: float) -> list[HookEntry]:
        return entries

    return plugin_entries


def task_state(state: str | None) -> Callable[[float], str | None]:
    """A read of the upgrade task's state that gives `state`."""

    def upgrade_task_state(timeout: float) -> str | None:
        return state

    return upgrade_task_state


def passed_version(version: str, timeout: float) -> Case:
    return Case("version", True, version)


def built(failed: str) -> Callable[[str, Path], Case]:
    """A build of each release that fails only for the case named `failed`."""

    def build_case(version: str, packages: Path) -> Case:
        return Case(f"build {version}", f"build {version}" != failed, "")

    return build_case


def tagged(folder: Path) -> Case:
    return Case("release tags", True, "")


def upgraded(context: UpgradeContext) -> list[Case]:
    return [Case("upgrade", True, "")]


def pinned(failed: str) -> Callable[[UpgradeContext], list[Callable[[], Case]]]:
    """The steps up to the pin: one step, which fails when `failed` names it."""

    def pin_steps(context: UpgradeContext) -> list[Callable[[], Case]]:
        def pin() -> Case:
            return Case("pin", failed != "pin", "")

        return [pin]

    return pin_steps


def test_the_steps_run_up_to_the_first_that_fails() -> None:
    ran = list[str]()

    def step(name: str, passed: bool) -> Callable[[], Case]:
        def run() -> Case:
            ran.append(name)
            return Case(name, passed, "")

        return run

    cases = platform_check.until_failure([step("one", True), step("two", False), step("three", True)])

    assert [case.name for case in cases] == ["one", "two"]
    assert ran == ["one", "two"]


def test_a_build_takes_the_version_of_its_release_and_gives_the_variable_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = list[tuple[str, Sequence[str]]]()

    def recorded(name: str, command: Sequence[str], folder: Path | None) -> Case:
        seen.append((os.environ[platform_check.PRETEND_VERSION_VARIABLE], command))
        return Case(name, True, "exit 0")

    monkeypatch.setattr(platform_check, "command_case", recorded)

    case = platform_check.build_case("0.0.2", tmp_path)

    assert case == Case("build 0.0.2", True, "exit 0")
    assert seen == [("0.0.2", ["uv", "build", "--out-dir", str(tmp_path)])]
    assert platform_check.PRETEND_VERSION_VARIABLE not in os.environ


def git(*arguments: str) -> str:
    return subprocess.run(["git", *arguments], capture_output=True, text=True, check=True).stdout


def test_the_release_tags_name_their_versions_in_the_plugin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    (checkout / "plugin").mkdir(parents=True)
    (checkout / "plugin" / "program-version").write_text("0.1220.1\n", encoding="utf-8")
    git("init", "--quiet", str(checkout))
    git("-C", str(checkout), "add", ".")
    git(*platform_check.GIT_IDENTITY, "-C", str(checkout), "commit", "--quiet", "--message", "start")
    monkeypatch.setattr(platform_check, "REPOSITORY", checkout)
    folder = tmp_path / "phase"

    case = platform_check.release_tags_case(folder)

    assert case == Case("release tags", True, "tagged v0.0.1, v0.0.2 of this checkout's HEAD")
    bare = str(folder / platform_check.TAGS_REPOSITORY)
    for version in platform_check.RELEASES:
        assert git("-C", bare, "show", f"v{version}:plugin/program-version") == f"{version}\n"


def test_release_tags_of_a_folder_that_is_no_repository_fail(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(platform_check, "REPOSITORY", tmp_path / "missing")

    case = platform_check.release_tags_case(tmp_path / "phase")

    assert not case.passed
    assert case.name == "release tags"


def test_the_home_repository_goes_into_the_machine_config_beside_its_other_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = tmp_path / "config" / "config.toml"
    monkeypatch.setattr(platform_check, "MACHINE_CONFIG_PATH", config)
    assert platform_check.home_repository_case(HOME_REPOSITORY).passed
    assert config.read_text(encoding="utf-8") == f'[supervisor]\nhome_repository = "{HOME_REPOSITORY}"\n'
    config.write_text('call_timeout_seconds = 9\n[supervisor]\nhome_repository = "owner/name"\n', encoding="utf-8")

    case = platform_check.home_repository_case(HOME_REPOSITORY)

    assert case == Case("home repository", True, f"wrote [supervisor] home_repository = {HOME_REPOSITORY}")
    assert config.read_text(encoding="utf-8") == (
        f'call_timeout_seconds = 9\n[supervisor]\nhome_repository = "{HOME_REPOSITORY}"\n'
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (None, Case("earlier marketplace", True, "Claude Code knows no marketplace yesmerge")),
        ("/checkout", Case("earlier marketplace", True, "removed the marketplace yesmerge")),
    ],
)
def test_the_earlier_marketplace_goes_so_that_project_add_adds_the_tag(
    source: str | None, expected: Case, fake_claude: FakeClaude
) -> None:
    fake_claude.source = source

    assert platform_check.earlier_marketplace_case(1.0) == expected
    assert fake_claude.source is None


def test_a_failed_removal_of_the_earlier_marketplace_fails_its_case(
    fake_claude: FakeClaude, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_claude.source = "/checkout"
    monkeypatch.setattr(platform_check.claude, "remove_marketplace", failing)

    assert platform_check.earlier_marketplace_case(1.0) == Case("earlier marketplace", False, "claude exited 1")


@pytest.mark.parametrize("from_index", [True, False])
def test_the_index_receipt_passes_when_the_receipt_names_no_source(
    from_index: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(platform_check.uv_tool, "from_package_index", lambda: from_index)

    assert platform_check.index_receipt_case().passed is from_index


def test_an_unreadable_receipt_fails_its_case(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable() -> bool:
        raise YesMergeError("the receipt names no requirement yesmerge")

    monkeypatch.setattr(platform_check.uv_tool, "from_package_index", unreadable)

    assert platform_check.index_receipt_case() == Case(
        "index receipt", False, "the receipt names no requirement yesmerge"
    )


@pytest.mark.parametrize(
    ("source", "installed", "passed"),
    [
        (f"{HOME_REPOSITORY}#v0.0.1", "0.0.1", True),
        (f"{HOME_REPOSITORY}#v0.0.2", "0.0.1", False),
        (f"{HOME_REPOSITORY}#v0.0.1", "0.0.2", False),
        (f"{HOME_REPOSITORY}#v0.0.1", None, False),
    ],
)
def test_the_plugin_is_pinned_when_the_marketplace_and_the_project_name_the_release(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    source: str, installed: str | None, passed: bool, fake_claude: FakeClaude, context: UpgradeContext
) -> None:
    fake_claude.source = source
    if installed is not None:
        fake_claude.installs[context.project] = installed
    fake_claude.installs[context.project.parent / "other"] = "0.0.1"

    case = platform_check.pinned_case("pin", context, "0.0.1")

    assert case == Case(
        "pin", passed, f"the marketplace source is {source}, and the plugin of the project names {installed}"
    )


def test_a_failed_read_of_claude_code_fails_the_pinned_case(
    monkeypatch: pytest.MonkeyPatch, context: UpgradeContext
) -> None:
    monkeypatch.setattr(platform_check.claude, "marketplace", failing)

    assert platform_check.pinned_case("pin", context, "0.0.1") == Case("pin", False, "claude exited 1")


def test_the_hand_move_takes_the_marketplace_to_the_second_release_and_installs_again(
    fake_claude: FakeClaude, context: UpgradeContext
) -> None:
    fake_claude.source = f"{HOME_REPOSITORY}#v0.0.1"
    fake_claude.installs[context.project] = "0.0.1"

    case = platform_check.hand_move_case(context)

    source = f"{HOME_REPOSITORY}#v0.0.2"
    assert case == Case(
        "move by hand", True, f"moved the marketplace yesmerge to {source}, and installed yesmerge@yesmerge again"
    )
    assert fake_claude.calls == ["remove", f"add {source}", f"install project {context.project}"]
    assert platform_check.pinned_case("moved", context, "0.0.2").passed


def test_a_failed_hand_move_fails_its_case(
    fake_claude: FakeClaude, monkeypatch: pytest.MonkeyPatch, context: UpgradeContext
) -> None:
    monkeypatch.setattr(platform_check.claude, "add_marketplace", failing)

    assert platform_check.hand_move_case(context) == Case("move by hand", False, "claude exited 1")


def test_the_plugin_sample_runs_the_hooks_of_the_project_with_the_fields_of_its_input(
    monkeypatch: pytest.MonkeyPatch, context: UpgradeContext
) -> None:
    entry = HookEntry("SessionStart", "", {"command": "start"}, context.project)
    monkeypatch.setattr(platform_check, "plugin_entries", hooks_of([entry]))
    judged = list[tuple[dict[str, object], list[HookEntry]]]()

    def sample_case(sample: platform_check.Sample, entries: list[HookEntry], project: Path) -> Case:
        judged.append((dict(sample.fields), entries))
        return Case(sample.name, True, "exit 0")

    monkeypatch.setattr(platform_check, "sample_case", sample_case)
    sample = platform_check.Sample("session start", "SessionStart", None, {"source": "startup"}, "allow")

    assert platform_check.plugin_sample_case(sample, context) == Case("session start", True, "exit 0")
    assert judged == [
        (
            {
                "session_id": "platform-check",
                "cwd": str(context.project),
                "hook_event_name": "SessionStart",
                "source": "startup",
            },
            [entry],
        )
    ]


@pytest.mark.parametrize(("answers", "seconds", "passed"), [([False, True], 60.0, True), ([False, False], 0.0, False)])
def test_a_waited_case_runs_again_until_it_passes_or_the_time_passed(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    answers: list[bool], seconds: float, passed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(platform_check, "POLL_SECONDS", 0.0)
    left = iter(answers)

    case = platform_check.waited_case(lambda: Case("pin", next(left), ""), seconds)

    assert case.passed is passed


def test_the_pin_steps_run_the_setup_guide_install_the_hand_move_the_session_start_and_the_pin(
    monkeypatch: pytest.MonkeyPatch, context: UpgradeContext
) -> None:
    commands = list[Sequence[str]]()

    def recorded(name: str, command: Sequence[str], folder: Path | None) -> Case:
        commands.append(command)
        return Case(name, True, "exit 0")

    monkeypatch.setattr(platform_check, "command_case", recorded)

    steps = platform_check.pin_steps(context)

    assert len(steps) == 10
    steps[2]()
    steps[4]()
    tool = str(platform_check.TOOL_COMMAND)
    assert commands == [
        ["uv", "tool", "install", "--force", "--no-sources", "--python", "3.14", "yesmerge==0.0.1"],
        [tool, "project", "add", str(context.project)],
    ]


def test_the_phase_serves_the_tags_and_points_uv_at_the_built_releases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(platform_check, "build_case", built("none"))
    monkeypatch.setattr(platform_check, "release_tags_case", tagged)
    contexts = list[UpgradeContext]()
    find_links = list[str]()

    def pin_steps(context: UpgradeContext) -> list[Callable[[], Case]]:
        contexts.append(context)
        find_links.append(os.environ[platform_check.FIND_LINKS_VARIABLE])
        return [lambda: Case("pin", True, "")]

    monkeypatch.setattr(platform_check, "pin_steps", pin_steps)
    monkeypatch.setattr(platform_check, "upgrade_cases", upgraded)

    cases = platform_check.upgrade(tmp_path, 1.0)

    assert [case.name for case in cases] == ["build 0.0.1", "build 0.0.2", "release tags", "pin", "upgrade"]
    assert contexts[0].home_repository.startswith("http://127.0.0.1:")
    assert contexts[0].home_repository.endswith("/market.git")
    assert find_links[0].endswith("packages")
    assert platform_check.FIND_LINKS_VARIABLE not in os.environ


@pytest.mark.parametrize(
    ("failed", "names"),
    [
        ("build 0.0.1", ["build 0.0.1", "build 0.0.2", "release tags"]),
        ("pin", ["build 0.0.1", "build 0.0.2", "release tags", "pin"]),
    ],
)
def test_the_phase_ends_at_a_failed_build_or_a_failed_pin(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    failed: str, names: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(platform_check, "build_case", built(failed))
    monkeypatch.setattr(platform_check, "release_tags_case", tagged)
    monkeypatch.setattr(platform_check, "pin_steps", pinned(failed))
    monkeypatch.setattr(platform_check, "upgrade_cases", upgraded)

    assert [case.name for case in platform_check.upgrade(tmp_path, 1.0)] == names


def python_program(tmp_path: Path, name: str, text: str) -> Path:
    """A program that `TOOL_COMMAND` can name: a script that runs `text` with this Python."""
    script = tmp_path / f"{name}.py"
    script.write_text(text, encoding="utf-8")
    if sys.platform == "win32":
        program = tmp_path / f"{name}.cmd"
        program.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        program = tmp_path / name
        program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        program.chmod(0o755)
    return program


@pytest.fixture
def updating_guard(tmp_path: Path, database_folder: Path) -> list[HookEntry]:
    """The plugin's guard as it answers while the install marker stands: each run touches `GUARDED` of
    `tmp_path`, waits until the install removed the marker, and allows the call."""
    hook = tmp_path / "guard.py"
    hook.write_text(
        f"import pathlib, time\npathlib.Path({str(tmp_path / GUARDED)!r}).touch()\n"
        f"{waited_for(database_folder / 'installing', exists=False)}",
        encoding="utf-8",
    )
    return [HookEntry("PreToolUse", "Bash", {"command": sys.executable, "args": [str(hook)]}, None)]


def test_the_upgrade_off_windows_checks_the_guard_during_the_install_then_the_version_and_the_plugin(  # noqa: PLR0913 -- pytest passes each fixture
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    context: UpgradeContext,
    database_folder: Path,
    updating_guard: list[HookEntry],
    fake_claude: FakeClaude,
) -> None:
    marker = database_folder / "installing"
    upgrade = (
        "import pathlib, sys, time\n"
        f"marker = pathlib.Path({str(marker)!r})\n"
        "marker.touch()\n"
        f"{guard_wait(tmp_path)}"
        "marker.unlink()\n"
        "print('upgraded', sys.argv[1:])\n"
    )
    monkeypatch.setattr(platform_check, "TOOL_COMMAND", python_program(tmp_path, "yesmerge", upgrade))
    monkeypatch.setattr(platform_check, "current_platform", lambda: "linux")
    monkeypatch.setattr(platform_check, "plugin_entries", hooks_of(updating_guard))
    monkeypatch.setattr(platform_check, "version_case", passed_version)
    fake_claude.source = f"{HOME_REPOSITORY}#v0.0.2"
    fake_claude.installs[context.project] = "0.0.2"

    cases = platform_check.upgrade_cases(context)

    assert [case.name for case in cases if case.passed] == [
        "guard while updating",
        "upgrade",
        "version",
        "plugin after the upgrade",
    ]
    assert cases[1].reason == "exit 0: upgraded ['upgrade', '0.0.2']"


def test_an_upgrade_without_the_marker_fails_the_guard_case(  # noqa: PLR0913 -- pytest passes each fixture
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    context: UpgradeContext,
    database_folder: Path,
    updating_guard: list[HookEntry],
) -> None:
    monkeypatch.setattr(platform_check, "TOOL_COMMAND", python_program(tmp_path, "yesmerge", "import sys; sys.exit(1)"))
    monkeypatch.setattr(platform_check, "current_platform", lambda: "linux")
    monkeypatch.setattr(platform_check, "plugin_entries", hooks_of(updating_guard))

    cases = platform_check.upgrade_cases(context)

    assert cases == [
        Case(
            "guard while updating",
            False,
            f"the install marker {database_folder / 'installing'} did not stand during the upgrade",
        ),
        Case("upgrade", False, "exit 1: no output"),
    ]


def test_the_upgrade_on_windows_runs_the_task_waits_for_its_outcome_and_checks_the_guard_meanwhile(  # noqa: PLR0913 -- pytest passes each fixture
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    context: UpgradeContext,
    database_folder: Path,
    updating_guard: list[HookEntry],
    fake_claude: FakeClaude,
) -> None:
    """The yes and `--now` end at once, and the task installs later and writes its outcome."""
    marker = database_folder / "installing"
    state = UpgradeState(outcome=SignInOutcome(id="1", line="YesMerge upgraded from 0.0.1 to 0.0.2"))
    task = "import sys\nprint('installs at your next Windows sign-in', sys.argv[1:])\n"
    later = (
        "import pathlib, time\n"
        f"marker = pathlib.Path({str(marker)!r})\n"
        "marker.touch()\n"
        f"{guard_wait(tmp_path)}"
        f"pathlib.Path({str(database_folder / 'upgrade.json')!r}).write_text({state.model_dump_json()!r})\n"
        "marker.unlink()\n"
    )
    monkeypatch.setattr(platform_check, "TOOL_COMMAND", python_program(tmp_path, "yesmerge", task))
    background = subprocess.Popen([sys.executable, "-c", later])
    monkeypatch.setattr(platform_check, "current_platform", lambda: "windows")
    monkeypatch.setattr(platform_check.task_scheduler, "elevated", lambda: False)
    monkeypatch.setattr(platform_check, "plugin_entries", hooks_of(updating_guard))
    monkeypatch.setattr(platform_check.task_scheduler, "upgrade_task_state", task_state(None))
    monkeypatch.setattr(platform_check, "version_case", passed_version)
    monkeypatch.setattr(platform_check, "POLL_SECONDS", 0.1)
    fake_claude.source = f"{HOME_REPOSITORY}#v0.0.2"
    fake_claude.installs[context.project] = "0.0.2"

    try:
        cases = platform_check.upgrade_cases(context)
    finally:
        background.wait(GUARD_WAIT_SECONDS)

    assert [case.name for case in cases if case.passed] == [
        "upgrade yes",
        "guard while updating",
        "sign-in outcome",
        "version",
        "plugin after the upgrade",
    ]
    assert cases[0].reason == "exit 0: installs at your next Windows sign-in ['upgrade', '0.0.2', '--now']"
    assert cases[2].reason == "YesMerge upgraded from 0.0.1 to 0.0.2; no upgrade task exists"


def test_a_failed_yes_on_windows_ends_the_upgrade(  # noqa: PLR0913 -- pytest passes each fixture
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    context: UpgradeContext,
    database_folder: Path,
    updating_guard: list[HookEntry],
) -> None:
    failed = "import sys; print('no version of yesmerge==0.0.2'); sys.exit(1)"
    monkeypatch.setattr(platform_check, "TOOL_COMMAND", python_program(tmp_path, "yesmerge", failed))
    monkeypatch.setattr(platform_check, "current_platform", lambda: "windows")
    monkeypatch.setattr(platform_check.task_scheduler, "elevated", lambda: False)
    monkeypatch.setattr(platform_check, "plugin_entries", hooks_of(updating_guard))

    assert platform_check.upgrade_cases(context) == [
        Case("upgrade yes", False, "exit 1: no version of yesmerge==0.0.2")
    ]


@pytest.mark.parametrize(
    ("program", "task", "expected"),
    [
        (
            "import sys; print('runs as an elevated administrator'); sys.exit(1)",
            None,
            Case("elevated yes refused", True, "exit 1: runs as an elevated administrator; no upgrade task exists"),
        ),
        (
            "print('installs 0.0.2 at your next Windows sign-in')",
            "Ready",
            Case(
                "elevated yes refused",
                False,
                "exit 0: installs 0.0.2 at your next Windows sign-in; the upgrade task is Ready",
            ),
        ),
    ],
)
def test_an_elevated_process_on_windows_checks_only_the_refusal_of_its_yes(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    program: str,
    task: str | None,
    expected: Case,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    context: UpgradeContext,
) -> None:
    """GitHub's Windows runner runs elevated, so a test day on win-test runs the sign-in install."""
    monkeypatch.setattr(platform_check, "TOOL_COMMAND", python_program(tmp_path, "yesmerge", program))
    monkeypatch.setattr(platform_check, "current_platform", lambda: "windows")
    monkeypatch.setattr(platform_check.task_scheduler, "elevated", lambda: True)
    monkeypatch.setattr(platform_check.task_scheduler, "upgrade_task_state", task_state(task))
    monkeypatch.setattr(platform_check, "plugin_entries", hooks_of([]))

    assert platform_check.upgrade_cases(context) == [expected]


def test_an_upgrade_that_runs_too_long_is_killed(tmp_path: Path) -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; print('waits', flush=True); time.sleep(60)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    case = platform_check.ended_case("upgrade", process, 2.0)

    assert not case.passed
    assert case.reason.startswith("still ran after 2.0 seconds")
    assert process.returncode is not None


@pytest.mark.parametrize(
    ("state", "task", "expected"),
    [
        (None, None, Case("sign-in outcome", False, "the upgrade state file holds no outcome")),
        (UpgradeState(), None, Case("sign-in outcome", False, "the upgrade state file holds no outcome")),
        (
            UpgradeState(outcome=SignInOutcome(id="1", line="upgraded")),
            "Running",
            Case("sign-in outcome", False, "upgraded; the upgrade task is Running"),
        ),
        (
            UpgradeState(outcome=SignInOutcome(id="1", line="upgraded")),
            None,
            Case("sign-in outcome", True, "upgraded; no upgrade task exists"),
        ),
    ],
)
def test_the_sign_in_outcome_passes_once_the_task_wrote_it_and_deleted_itself(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    state: UpgradeState | None,
    task: str | None,
    expected: Case,
    database_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if state is not None:
        (database_folder / "upgrade.json").write_text(state.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(platform_check.task_scheduler, "upgrade_task_state", task_state(task))

    assert platform_check.outcome_case() == expected


@pytest.mark.parametrize(("printed", "passed"), [("0.0.2", True), ("0.0.1", False)])
def test_the_version_case_passes_when_the_tool_prints_the_release(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    printed: str, passed: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(platform_check, "TOOL_COMMAND", python_program(tmp_path, "yesmerge", f"print('{printed}')"))

    assert platform_check.version_case("0.0.2", 30.0) == Case("version", passed, f"yesmerge version printed {printed}")


def test_a_tool_that_does_not_answer_fails_the_version_case(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(platform_check, "TOOL_COMMAND", tmp_path / "missing")

    case = platform_check.version_case("0.0.2", 30.0)

    assert not case.passed
    assert case.name == "version"


def test_main_runs_the_phase_upgrade_on_the_project(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = list[tuple[Path, float]]()
    monkeypatch.setattr(
        platform_check, "load_machine_config", lambda: type("Config", (), {"call_timeout_seconds": 1.0})
    )

    def upgrade(project: Path, timeout: float) -> list[Case]:
        calls.append((project, timeout))
        return [Case("upgrade", True, "ok")]

    monkeypatch.setattr(platform_check, "upgrade", upgrade)

    assert platform_check.main(["upgrade", "--project", "p"]) == 0
    assert calls == [(Path("p").resolve(), 1.0)]
    assert capsys.readouterr().out == "pass upgrade: ok\n"


#: A fake guard that allows the call at once.
ALLOWING_GUARD = "import sys\nsys.exit(0)\n"
#: A fake guard that refuses the call as the launcher does after its wait for an install.
REFUSING_GUARD = (
    "import sys\nprint('YesMerge is updating: the install marker x has stood for 120 s.', file=sys.stderr)\n"
    "sys.exit(2)\n"
)


@pytest.mark.parametrize(
    ("guard", "passed"),
    [(ALLOWING_GUARD, False), (REFUSING_GUARD, True), ("import sys\nsys.exit(2)\n", False)],
    ids=["allowed-during-the-install", "refused-after-the-wait", "refused-without-the-line"],
)
def test_a_guard_run_that_ends_while_the_marker_stands_passes_only_with_the_refusal_after_the_wait(  # noqa: PLR0913 -- the fixtures and the cases
    database_folder: Path, tmp_path: Path, guard: str, passed: bool
) -> None:
    """A guard that allows the call while the install runs waited for no install."""
    (database_folder / "installing").touch()
    hook = tmp_path / "guard.py"
    hook.write_text(guard, encoding="utf-8")
    entries = [HookEntry("PreToolUse", "Bash", {"command": sys.executable, "args": [str(hook)]}, None)]

    case = platform_check.updating_case(entries, tmp_path, lambda: False)

    assert (case.name, case.passed) == ("guard while updating", passed)


@pytest.mark.parametrize(("status", "passed"), [(0, True), (2, False)])
def test_a_guard_run_during_which_the_install_ends_passes_when_the_guard_allows_the_call(  # noqa: PLR0913 -- the fixtures and the cases
    database_folder: Path, tmp_path: Path, status: int, passed: bool
) -> None:
    marker = database_folder / "installing"
    marker.touch()
    hook = tmp_path / "guard.py"
    hook.write_text(
        f"import pathlib, sys\npathlib.Path({str(marker)!r}).unlink()\nsys.exit({status})\n", encoding="utf-8"
    )
    entries = [HookEntry("PreToolUse", "Bash", {"command": sys.executable, "args": [str(hook)]}, None)]

    case = platform_check.updating_case(entries, tmp_path, lambda: False)

    assert (case.name, case.passed) == ("guard while updating", passed)
