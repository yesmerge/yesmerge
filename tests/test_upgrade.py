"""The pin of the plugin to the program: the session start that starts `yesmerge upgrade --pin` while
the plugin and the program differ, and the pin's steps, which resume from the upgrade state file."""

import io
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from yesmerge.cli import main, service, upgrade
from yesmerge.config import MachineConfig
from yesmerge.hooks import upgrade_steps
from yesmerge.hooks.upgrade_steps import PIN_COMMAND, PLUGIN_ROOT_VARIABLE, read_program_version
from yesmerge.models import YesMergeError
from yesmerge.origins import claude
from yesmerge.store.connection import take_lock
from yesmerge.store.upgrade_state import (
    Pin,
    PinStep,
    PluginInstall,
    UpgradeState,
    read_state,
    state_file,
    write_state,
)

#: The version of the running program in each test.
VERSION = "0.1244.0"
HOME_REPOSITORY = MachineConfig().supervisor.home_repository
#: The marketplace source of the program's release tag.
PINNED = f"{HOME_REPOSITORY}#v{VERSION}"

HookLog = Callable[[], list[dict[str, str]]]


def unread_marketplace(_timeout: float) -> claude.Marketplace | None:
    """A read of the marketplace that the test refuses."""
    pytest.fail("the session start read the marketplace")


def plugin_install(scope: str, folder: Path | None = None) -> claude.PluginRow:
    """The row of an install of the plugin at `scope`, in the project folder `folder`."""
    return claude.PluginRow.model_validate(
        {"id": "yesmerge@yesmerge", "enabled": True, "scope": scope, "projectPath": folder}
    )


class FakeClaude:
    """The `claude plugin` commands of the pin and of the session start: the marketplace `yesmerge`,
    the plugin's rows, and each command that the pin runs, in order."""

    def __init__(self) -> None:
        #: The source of the marketplace `yesmerge`, such as `yesmerge/yesmerge#release`, or None.
        self.source: str | None = f"{HOME_REPOSITORY}#release"
        self.rows: list[claude.PluginRow] = []
        #: The folder of each install that fails.
        self.failing: set[Path] = set()
        self.commands: list[tuple[str, ...]] = []

    def marketplace(self, _timeout: float) -> claude.Marketplace | None:
        if self.source is None:
            return None
        repo, _, ref = self.source.partition("#")
        return claude.Marketplace(name="yesmerge", repo=repo, ref=ref or None)

    def plugin_rows(self, folder: Path, _environment: object, _timeout: float) -> list[claude.PluginRow]:
        self.commands.append(("list", str(folder)))
        return self.rows

    def remove_marketplace(self, folder: Path | None = None) -> None:
        self.commands.append(("remove", str(folder)))
        self.source = None

    def add_marketplace(self, source: str, folder: Path) -> None:
        self.commands.append(("add", source, str(folder)))
        self.source = source

    def has_marketplace(self, timeout: float) -> bool:
        return self.marketplace(timeout) is not None

    def install_plugin_at(self, scope: str, folder: Path) -> None:
        if folder in self.failing:
            raise YesMergeError(f"`claude plugin install` exited 1 in {folder}")
        self.commands.append(("install", scope, str(folder)))


@pytest.fixture
def fake_claude(monkeypatch: pytest.MonkeyPatch) -> FakeClaude:
    fake = FakeClaude()
    names = (
        "marketplace",
        "has_marketplace",
        "plugin_rows",
        "remove_marketplace",
        "add_marketplace",
        "install_plugin_at",
    )
    for name in names:
        monkeypatch.setattr(claude, name, getattr(fake, name))
    return fake


@pytest.fixture
def started_pins(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """The program of an installed release, from the package index, and each pin that a session start
    started."""
    monkeypatch.setattr(upgrade_steps, "installed_from_index", lambda: True)
    monkeypatch.setattr(upgrade_steps, "tool_version", lambda: VERSION)
    monkeypatch.setattr(upgrade, "tool_version", lambda: VERSION)
    started: list[tuple[str, ...]] = []

    def start(command: tuple[str, ...], folder: Path, output: Path, *, purpose: object) -> None:  # noqa: PLR0913 -- the fake takes the options of `start_detached`
        assert folder == Path.home()
        started.append(command)

    monkeypatch.setattr(upgrade_steps, "start_detached", start)
    return started


@pytest.fixture
def hook_log(temporary_state: Path) -> HookLog:
    """Every line of every hook log, in the `logs` folder beside the test's database."""

    def lines() -> list[dict[str, str]]:
        return [
            json.loads(line)
            for path in sorted((temporary_state.parent / "logs").glob("hooks-*.jsonl"))
            for line in path.read_text().splitlines()
        ]

    return lines


def session_start(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *flags: str) -> str:
    """Run the SessionStart hook, with `--plugin` for the plugin's run, check that it exits 0, and
    return the message for the human that it printed, or an empty text."""
    hook_input = json.dumps({"session_id": "session-1", "hook_event_name": "SessionStart", "source": "startup"})
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(hook_input.encode()), encoding="ascii"))
    assert main(["hook", "session-start", *flags]) == 0
    out = capsys.readouterr().out
    if not out:
        return ""
    printed = json.loads(out)
    assert printed["hookSpecificOutput"]["additionalContext"] == printed["systemMessage"]
    return printed["systemMessage"]


def plugin_root(tmp_path: Path, marketplace: str, program_version: str | None) -> Path:
    """A plugin in the plugin cache of `marketplace`, whose `program-version` names `program_version`,
    or that has no such file."""
    root = tmp_path / "plugins" / "cache" / marketplace / "yesmerge" / "13aaf4b37e46"
    root.mkdir(parents=True)
    if program_version is not None:
        (root / "program-version").write_text(f"{program_version}\n", encoding="utf-8", newline="\n")
    return root


@pytest.mark.usefixtures("fake_claude")
@pytest.mark.parametrize(
    ("source", "plugin", "named"),
    [
        (f"{HOME_REPOSITORY}#release", None, f"the marketplace source {HOME_REPOSITORY}#release"),
        (f"{HOME_REPOSITORY}#v0.1220.1", None, f"the marketplace source {HOME_REPOSITORY}#v0.1220.1"),
        (HOME_REPOSITORY, None, f"the marketplace source {HOME_REPOSITORY}"),
        ("acme/fork#v0.1244.0", None, "the marketplace source acme/fork#v0.1244.0"),
        (PINNED, ("yesmerge", "0.1220.1"), "the release 0.1220.1"),
        (PINNED, ("yesmerge", None), None),
        (PINNED, ("yesmerge", VERSION), None),
        (PINNED, ("synced", "0.1220.1"), None),
        (PINNED, None, None),
        (None, ("yesmerge", "0.1220.1"), None),
    ],
    ids=[
        "release-branch",
        "older-tag",
        "default-branch",
        "other-repository",
        "older-plugin",
        "plugin-without-the-file",
        "matching",
        "plugin-of-another-marketplace",
        "no-plugin-root",
        "no-marketplace",
    ],
)
def test_the_plugin_s_session_start_starts_the_pin_while_the_plugin_differs_from_the_program(  # noqa: PLR0913 -- the fixtures and the case
    fake_claude: FakeClaude,
    started_pins: list[tuple[str, ...]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: str | None,
    plugin: tuple[str, str | None] | None,
    named: str | None,
) -> None:
    fake_claude.source = source
    monkeypatch.delenv(PLUGIN_ROOT_VARIABLE, raising=False)
    if plugin is not None:
        monkeypatch.setenv(PLUGIN_ROOT_VARIABLE, str(plugin_root(tmp_path, *plugin)))
    line = session_start(monkeypatch, capsys, "--plugin")
    if named is None:
        assert (line, started_pins) == ("", [])
        return
    assert started_pins == [PIN_COMMAND]
    assert line.startswith(f"The plugin yesmerge comes from {named}, and the program yesmerge is {VERSION}.")


def test_the_session_start_of_a_program_from_outside_the_package_index_does_nothing(
    fake_claude: FakeClaude, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Such as the maintainer's machine, whose program and plugin come from `main`."""
    write_state(UpgradeState(pin=Pin(version=VERSION, named="x", step="add", installs=())))
    monkeypatch.setattr(claude, "marketplace", unread_marketplace)
    assert session_start(monkeypatch, capsys, "--plugin") == ""
    assert fake_claude.commands == []


@pytest.mark.usefixtures("fake_claude")
@pytest.mark.parametrize("recorded", [True, False], ids=["recorded-pin", "no-record"])
def test_the_user_settings_entry_resumes_only_a_pin_of_the_state_file(  # noqa: PLR0913 -- the fixtures and the case
    started_pins: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    recorded: bool,
) -> None:
    """A pin that removed the marketplace leaves no plugin, so only the entry of the user settings
    file runs at the next session start. The entry reads no marketplace."""
    named = f"the marketplace source {HOME_REPOSITORY}#release"
    if recorded:
        write_state(UpgradeState(pin=Pin(version=VERSION, named=named, step="add", installs=())))
    monkeypatch.setattr(claude, "marketplace", unread_marketplace)
    line = session_start(monkeypatch, capsys)
    assert (bool(line), len(started_pins)) == (recorded, int(recorded))
    assert not recorded or line.startswith(f"The plugin yesmerge comes from {named}")


@pytest.mark.usefixtures("fake_claude", "started_pins")
def test_a_program_version_file_that_holds_more_than_one_version_goes_to_the_hook_log(  # noqa: PLR0913 -- the fixtures and the case
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], hook_log: HookLog
) -> None:
    root = plugin_root(tmp_path, "yesmerge", None)
    (root / "program-version").write_text("0.1244.0\n\n", encoding="utf-8")
    monkeypatch.setenv(PLUGIN_ROOT_VARIABLE, str(root))
    fake = FakeClaude()
    fake.source = PINNED
    monkeypatch.setattr(claude, "marketplace", fake.marketplace)
    assert session_start(monkeypatch, capsys, "--plugin") == ""
    [failure] = hook_log()
    assert "not one line X.Y.Z with its line end" in failure["error"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0.1220.1\n", "0.1220.1"),
        ("0.1220.1", YesMergeError),
        ("0.1220.1\n\n", YesMergeError),
        ("0.1220.1\n0.1209.1\n", YesMergeError),
        ("\n", YesMergeError),
        ("v0.1220.1\n", YesMergeError),
        (None, None),
    ],
    ids=["one-line", "no-line-end", "blank-line", "second-line", "empty-line", "tag", "no-file"],
)
def test_the_program_version_file_holds_one_version_and_its_line_end(
    tmp_path: Path, text: str | None, expected: str | type[YesMergeError] | None
) -> None:
    if text is not None:
        (tmp_path / "program-version").write_bytes(text.encode())
    if expected is YesMergeError:
        with pytest.raises(YesMergeError, match="not one line X.Y.Z with its line end"):
            read_program_version(tmp_path)
    else:
        assert read_program_version(tmp_path) == expected


@pytest.fixture
def projects(tmp_path: Path) -> tuple[Path, Path]:
    """Two project folders that exist."""
    folders = (tmp_path / "widget", tmp_path / "gadget")
    for folder in folders:
        folder.mkdir()
    return folders


@pytest.mark.usefixtures("started_pins")
def test_the_pin_moves_the_marketplace_to_the_tag_and_installs_the_plugin_again_at_each_scope(  # noqa: PLR0913 -- the fixtures and the case
    fake_claude: FakeClaude, projects: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The row of a removed project folder stays out: Claude Code keeps it, and its install would fail
    at each session start."""
    widget, gadget = projects
    fake_claude.rows = [
        plugin_install("project", widget),
        plugin_install("local", gadget),
        plugin_install("project", tmp_path / "removed"),
        plugin_install("user"),
    ]
    assert main(["upgrade", "--pin"]) == 0
    home = str(Path.home())
    assert fake_claude.commands == [
        ("list", home),
        ("remove", home),
        ("add", PINNED, home),
        ("install", "project", str(widget)),
        ("install", "local", str(gadget)),
        ("install", "user", home),
    ]
    assert read_state() == UpgradeState()
    assert f"moved the marketplace yesmerge to {PINNED}" in capsys.readouterr().out


@pytest.mark.usefixtures("started_pins")
def test_the_pin_of_a_plugin_that_matches_the_program_changes_nothing(
    fake_claude: FakeClaude, capsys: pytest.CaptureFixture[str]
) -> None:
    """Such as a second pin that a session start started before the first pin ended."""
    fake_claude.source = PINNED
    assert main(["upgrade", "--pin"]) == 0
    assert fake_claude.commands == []
    assert capsys.readouterr().out == f"the plugin yesmerge@yesmerge matches the program {VERSION}\n"


@pytest.mark.usefixtures("started_pins")
@pytest.mark.parametrize(
    ("step", "source", "steps_run"),
    [
        ("remove", None, ["add"]),
        ("remove", f"{HOME_REPOSITORY}#release", ["remove", "add"]),
        ("add", None, ["add"]),
        ("install", PINNED, []),
    ],
    ids=["killed-after-the-removal", "killed-before-the-removal", "add", "install"],
)
def test_a_recorded_pin_resumes_at_the_step_of_its_record(  # noqa: PLR0913 -- the fixtures and the case
    fake_claude: FakeClaude,
    projects: tuple[Path, Path],
    step: PinStep,
    source: str | None,
    steps_run: list[str],
) -> None:
    """The record holds the installs, which the plugin's rows no longer list after the removal."""
    widget, _ = projects
    fake_claude.source = source
    installs = (PluginInstall(scope="project", folder=widget),)
    write_state(UpgradeState(pin=Pin(version=VERSION, named="x", step=step, installs=installs)))
    assert main(["upgrade", "--pin"]) == 0
    home = str(Path.home())
    commands = {"remove": ("remove", home), "add": ("add", PINNED, home)}
    assert fake_claude.commands == [*(commands[name] for name in steps_run), ("install", "project", str(widget))]
    assert read_state() == UpgradeState()


@pytest.mark.usefixtures("started_pins")
def test_a_recorded_pin_of_another_version_starts_again_with_its_installs_and_the_listed_ones(
    fake_claude: FakeClaude, projects: tuple[Path, Path]
) -> None:
    """An upgrade of the program stopped the pin of the version before."""
    widget, gadget = projects
    fake_claude.source = f"{HOME_REPOSITORY}#v0.1220.1"
    fake_claude.rows = [plugin_install("project", gadget)]
    installs = (PluginInstall(scope="project", folder=widget),)
    write_state(UpgradeState(pin=Pin(version="0.1220.1", named="x", step="install", installs=installs)))
    assert main(["upgrade", "--pin"]) == 0
    installed = [command[2] for command in fake_claude.commands if command[0] == "install"]
    assert installed == [str(widget), str(gadget)]
    assert ("add", PINNED, str(Path.home())) in fake_claude.commands


@pytest.mark.usefixtures("started_pins")
def test_a_failed_install_keeps_its_place_in_the_record_after_the_other_installs(  # noqa: PLR0913 -- the fixtures and the case
    fake_claude: FakeClaude,
    projects: tuple[Path, Path],
    hook_log: HookLog,
    capsys: pytest.CaptureFixture[str],
) -> None:
    widget, gadget = projects
    fake_claude.rows = [plugin_install("project", folder) for folder in projects]
    fake_claude.failing = {widget}
    assert main(["upgrade", "--pin"]) == 1
    assert fake_claude.commands[-1] == ("install", "project", str(gadget))
    pin = read_state().pin
    assert pin is not None
    assert (pin.step, pin.installs) == ("install", (PluginInstall(scope="project", folder=widget),))
    [failure] = hook_log()
    assert (failure["level"], failure["hook"]) == ("ERROR", "upgrade-pin")
    assert f"the install at project scope in {widget} failed" in capsys.readouterr().err


@pytest.mark.usefixtures("started_pins")
def test_a_pin_finds_the_move_lock_held_and_leaves_the_pin_to_that_run(
    fake_claude: FakeClaude, hook_log: HookLog
) -> None:
    with service.MOVE_LOCK.open("a") as handle:
        take_lock(handle, 0)
        assert main(["upgrade", "--pin"]) == 0
    assert fake_claude.commands == []
    [line] = hook_log()
    assert (line["level"], line["hook"]) == ("INFO", "upgrade-pin")


@pytest.mark.usefixtures("started_pins")
def test_an_unreadable_state_file_counts_as_empty_and_logs_a_warning(
    fake_claude: FakeClaude, hook_log: HookLog
) -> None:
    state_file().parent.mkdir(parents=True, exist_ok=True)
    state_file().write_text("{not json", encoding="utf-8")
    fake_claude.source = PINNED
    assert main(["upgrade", "--pin"]) == 0
    [line] = hook_log()
    assert (line["level"], line["path"]) == ("WARNING", str(state_file()))


@pytest.mark.usefixtures("started_pins")
def test_a_recorded_install_whose_folder_is_gone_leaves_the_record(
    fake_claude: FakeClaude, projects: tuple[Path, Path], tmp_path: Path
) -> None:
    """Such as a project that the human removed after an install of the pin failed."""
    widget, _ = projects
    fake_claude.source = PINNED
    installs = (
        PluginInstall(scope="project", folder=tmp_path / "removed"),
        PluginInstall(scope="project", folder=widget),
    )
    write_state(UpgradeState(pin=Pin(version=VERSION, named="x", step="install", installs=installs)))
    assert main(["upgrade", "--pin"]) == 0
    assert fake_claude.commands == [("install", "project", str(widget))]
    assert read_state() == UpgradeState()


@pytest.mark.usefixtures("fake_claude")
@pytest.mark.parametrize("entry_runs", [True, False], ids=["entry-runs", "plugin-alone"])
def test_the_plugin_s_run_leaves_a_recorded_pin_to_the_user_settings_entry(  # noqa: PLR0913 -- the fixtures and the case
    started_pins: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    entry_runs: bool,
) -> None:
    """One session start runs both, and the session shows the pin line once."""
    write_state(UpgradeState(pin=Pin(version=VERSION, named="x", step="add", installs=())))

    def entry_answer(_event: str) -> bool:
        return entry_runs

    monkeypatch.setattr(upgrade_steps, "user_entry_runs", entry_answer)
    line = session_start(monkeypatch, capsys, "--plugin")
    assert (bool(line), len(started_pins)) == (not entry_runs, int(not entry_runs))
