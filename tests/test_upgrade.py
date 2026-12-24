"""The pin of the plugin to the program: the session start that starts `yesmerge upgrade --pin` while
the plugin and the program differ, and the pin's steps, which resume from the upgrade state file."""

import io
import json
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from datetime import date, timedelta
from pathlib import Path

import pytest

from yesmerge.cli import main, service, upgrade
from yesmerge.config import MachineConfig
from yesmerge.entry import install_marker
from yesmerge.hooks import upgrade_steps
from yesmerge.hooks.upgrade_steps import CHECK_COMMAND, PIN_COMMAND, PLUGIN_ROOT_VARIABLE, read_program_version
from yesmerge.models import YesMergeError
from yesmerge.origins import claude, github, uv_tool
from yesmerge.origins.uv_tool import Result
from yesmerge.store.connection import take_lock
from yesmerge.store.upgrade_state import (
    Pin,
    PinStep,
    PluginInstall,
    UpgradeState,
    claimed,
    read_state,
    release_claim,
    state_file,
    write_state,
)

#: The version of the running program in each test.
VERSION = "0.1244.0"
HOME_REPOSITORY = MachineConfig().supervisor.home_repository
#: The marketplace source of the program's release tag.
PINNED = f"{HOME_REPOSITORY}#v{VERSION}"

HookLog = Callable[[], list[dict[str, str]]]
#: The local day of each test, so that a run that passes midnight claims no second day.
TODAY = date(2026, 12, 24)


@pytest.fixture(autouse=True)
def fixed_day(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (upgrade_steps, upgrade):
        monkeypatch.setattr(module, "local_day", lambda: TODAY)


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


class StartedPins(list[tuple[str, ...]]):
    """Each pin that a session start started, and in `checks` each daily check that it started."""

    def __init__(self) -> None:
        super().__init__()
        self.checks: list[tuple[str, ...]] = []


@pytest.fixture
def started_pins(monkeypatch: pytest.MonkeyPatch) -> StartedPins:
    """The program of an installed release, from the package index, and each pin and each check that a
    session start started."""
    monkeypatch.setattr(uv_tool, "from_package_index", lambda: True)
    monkeypatch.setattr(upgrade_steps, "tool_version", lambda: VERSION)
    monkeypatch.setattr(upgrade, "tool_version", lambda: VERSION)
    started = StartedPins()

    def start(command: tuple[str, ...], folder: Path, output: Path, *, purpose: object) -> None:  # noqa: PLR0913 -- the fake takes the options of `start_detached`
        assert folder == Path.home()
        (started.checks if command == CHECK_COMMAND else started).append(command)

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


#: A release newer than the program of each test.
NEWER = "0.1250.0"


@pytest.fixture
def session_of_the_human(monkeypatch: pytest.MonkeyPatch, fake_claude: FakeClaude) -> FakeClaude:
    """A session that the human opens on macOS, with no plugin root and a marketplace at the program's
    tag, so that no pin starts."""
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "claude-desktop")
    monkeypatch.delenv(PLUGIN_ROOT_VARIABLE, raising=False)
    monkeypatch.setattr(upgrade_steps, "current_platform", lambda: "macos")
    fake_claude.source = PINNED
    return fake_claude


def printed_session_start(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    """Run the plugin's SessionStart hook, and return the JSON object that it printed, or an empty one."""
    hook_input = json.dumps({"session_id": "session-1", "hook_event_name": "SessionStart", "source": "startup"})
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(hook_input.encode()), encoding="ascii"))
    assert main(["hook", "session-start", "--plugin"]) == 0
    out = capsys.readouterr().out
    return json.loads(out) if out else {}


@pytest.mark.usefixtures("session_of_the_human")
def test_the_first_plugin_session_start_of_a_day_starts_the_check(
    started_pins: StartedPins, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    printed_session_start(monkeypatch, capsys)
    printed_session_start(monkeypatch, capsys)
    assert started_pins.checks == [CHECK_COMMAND]
    release_claim("check", TODAY)
    printed_session_start(monkeypatch, capsys)
    assert started_pins.checks == [CHECK_COMMAND, CHECK_COMMAND]


@pytest.mark.usefixtures("session_of_the_human")
def test_the_user_settings_entry_starts_no_check(
    started_pins: StartedPins, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session_start(monkeypatch, capsys)
    assert started_pins.checks == []


def offer_line(new: str) -> str:
    return f"YesMerge {new} is available (you have {VERSION}). What's new: {release_notes(new)}"


def release_notes(version: str) -> str:
    return f"https://github.com/{HOME_REPOSITORY}/blob/v{version}/CHANGELOG.md"


@pytest.mark.usefixtures("session_of_the_human", "started_pins")
def test_the_first_session_of_a_day_offers_a_newer_release_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_state(UpgradeState(newest=NEWER))
    printed = printed_session_start(monkeypatch, capsys)
    assert printed["systemMessage"] == offer_line(NEWER)
    agent = printed["hookSpecificOutput"]["additionalContext"]  # type: ignore[index]
    assert release_notes(NEWER) in agent
    assert all(f"`{command}`" in agent for command in ("yesmerge upgrade --later", f"yesmerge upgrade {NEWER}"))
    assert "about a minute" in agent
    assert printed_session_start(monkeypatch, capsys) == {}


@pytest.mark.usefixtures("session_of_the_human", "started_pins")
@pytest.mark.parametrize(
    ("newest", "snoozed_days", "entrypoint", "platform"),
    [
        (VERSION, None, "claude-desktop", "macos"),
        ("0.1243.9", None, "claude-desktop", "macos"),
        (NEWER, 0, "claude-desktop", "macos"),
        (NEWER, None, "sdk-cli", "linux"),
        (NEWER, None, "claude-desktop", "windows"),
    ],
    ids=["same-release", "older-release", "snooze-through-today", "headless-run", "native-windows"],
)
def test_no_offer_without_a_newer_release_during_a_snooze_in_a_headless_run_or_on_native_windows(  # noqa: PLR0913 -- the fixtures and the case
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    newest: str,
    snoozed_days: int | None,
    entrypoint: str,
    platform: str,
) -> None:
    snoozed = None if snoozed_days is None else TODAY + timedelta(days=snoozed_days)
    write_state(UpgradeState(newest=newest, snoozed_through=snoozed))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
    monkeypatch.setattr(upgrade_steps, "current_platform", lambda: platform)
    assert printed_session_start(monkeypatch, capsys) == {}


@pytest.mark.usefixtures("session_of_the_human", "started_pins")
def test_a_snooze_that_ended_yesterday_lets_the_offer_through(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_state(UpgradeState(newest=NEWER, snoozed_through=TODAY - timedelta(days=1)))
    assert printed_session_start(monkeypatch, capsys)["systemMessage"] == offer_line(NEWER)


@pytest.mark.usefixtures("session_of_the_human", "started_pins")
@pytest.mark.parametrize(("needed", "offered"), [(NEWER, True), ("0.1220.1", False)], ids=["newer", "older"])
def test_a_plugin_of_another_marketplace_that_needs_a_newer_release_offers_it_in_each_session(  # noqa: PLR0913 -- the fixtures and the case
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], needed: str, offered: bool
) -> None:
    write_state(UpgradeState(snoozed_through=TODAY + timedelta(days=7)))
    monkeypatch.setenv(PLUGIN_ROOT_VARIABLE, str(plugin_root(tmp_path, "synced", needed)))
    printed = [printed_session_start(monkeypatch, capsys) for _session in range(2)]
    assert [bool(each) for each in printed] == [offered, offered]
    if offered:
        agent = printed[1]["hookSpecificOutput"]["additionalContext"]  # type: ignore[index]
        assert printed[1]["systemMessage"] == offer_line(NEWER)
        assert "--later" not in agent
        assert "can fail until the upgrade" in agent


@pytest.mark.usefixtures("fake_claude")
def test_the_check_writes_the_newest_release_into_the_state_file(monkeypatch: pytest.MonkeyPatch) -> None:
    write_state(UpgradeState(snoozed_through=TODAY))

    def newest_release(repo: str, timeout: float) -> str:
        return f"v{NEWER}"

    monkeypatch.setattr(github, "newest_release", newest_release)
    assert main(["upgrade", "--check"]) == 0
    assert read_state() == UpgradeState(newest=NEWER, snoozed_through=TODAY)


def test_a_failed_check_gives_back_the_day_s_claim_and_logs_a_warning(
    monkeypatch: pytest.MonkeyPatch, hook_log: HookLog
) -> None:
    def no_network(repo: str, timeout: float) -> str:
        raise YesMergeError("`gh release list` exited 1: error connecting to api.github.com")

    monkeypatch.setattr(github, "newest_release", no_network)
    assert claimed("check", TODAY)
    assert main(["upgrade", "--check"]) == 1
    assert claimed("check", TODAY)
    (line,) = hook_log()
    assert (line["level"], line["hook"]) == ("WARNING", "upgrade-check")
    assert read_state() == UpgradeState()


def test_the_claim_of_a_new_day_removes_the_claims_of_the_days_before() -> None:
    today = TODAY
    assert claimed("offer", today - timedelta(days=1))
    assert claimed("offer", today)
    assert not claimed("offer", today)
    assert [path.name for path in state_file().parent.glob("upgrade-offer-*")] == [f"upgrade-offer-{today}"]


@pytest.mark.parametrize(("arguments", "days"), [([], 7), (["30"], 30)], ids=["default", "named-days"])
def test_later_stops_the_offer_for_the_days_named(arguments: list[str], days: int) -> None:
    write_state(UpgradeState(newest=NEWER))
    assert main(["upgrade", "--later", *arguments]) == 0
    assert read_state() == UpgradeState(newest=NEWER, snoozed_through=TODAY + timedelta(days=days))


def test_later_refuses_less_than_one_day(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["upgrade", "--later", "0"])
    assert "a number below one" in capsys.readouterr().err


class UpgradedTool:
    """The installed tool of the release `installed` and uv, for `yesmerge upgrade <version>`. A
    release in `broken` fails the guard's probe. Each command runs in order into `commands`."""

    def __init__(self, installed: str, broken: frozenset[str] = frozenset()) -> None:
        self.installed = installed
        self.broken = broken
        self.commands: list[str] = []

    def __call__(self, command: Sequence[str], stdin: str | None = None) -> Result:
        line = " ".join(command)
        self.commands.append(line)
        if line.startswith("uv tool install"):
            self.installed = line.rsplit("==", 1)[1]
        if line.endswith(" version"):
            return Result(0, f"{self.installed}\n")
        if "hook guard --dry-run" in line:
            return Result(0, json.dumps({"decision": "refuse" if self.installed in self.broken else "allow"}))
        return Result(0, "")


@pytest.fixture
def upgraded(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A program of the package index on macOS whose jobs pause, and each version that the pin got."""
    monkeypatch.setattr(uv_tool, "from_package_index", lambda: True)
    monkeypatch.setattr(upgrade, "tool_version", lambda: VERSION)
    monkeypatch.setattr(upgrade, "current_platform", lambda: "macos")
    monkeypatch.setattr(service, "jobs_paused", nullcontext)
    pinned: list[str] = []
    monkeypatch.setattr(upgrade, "pin_steps", pinned.append)
    return pinned


#: The install of a release from the package index, without the version.
INDEX_INSTALL = "uv tool install --force --no-sources --python 3.14 yesmerge=="


def test_an_upgrade_installs_the_release_from_the_package_index_and_pins_the_plugin_to_it(  # noqa: PLR0913 -- the fixtures
    upgraded: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], hook_log: HookLog
) -> None:
    tool = UpgradedTool(VERSION)
    monkeypatch.setattr(uv_tool, "run_command", tool)
    assert main(["upgrade", NEWER]) == 0
    assert [line for line in tool.commands if line.startswith("uv tool")] == [f"{INDEX_INSTALL}{NEWER}"]
    assert upgraded == [NEWER]
    assert f"upgraded yesmerge from {VERSION} to {NEWER}; what's new: {release_notes(NEWER)}" in capsys.readouterr().out
    (line,) = hook_log()
    assert (line["level"], line["outcome"]) == ("INFO", "installed")
    assert not install_marker().exists()


def test_an_upgrade_whose_probe_fails_rolls_back_and_pins_nothing(
    upgraded: list[str], monkeypatch: pytest.MonkeyPatch, hook_log: HookLog
) -> None:
    tool = UpgradedTool(VERSION, broken=frozenset({NEWER}))
    monkeypatch.setattr(uv_tool, "run_command", tool)
    assert main(["upgrade", NEWER]) == 1
    installs = [line for line in tool.commands if line.startswith("uv tool")]
    assert installs == [f"{INDEX_INSTALL}{NEWER}", f"{INDEX_INSTALL}{VERSION}"]
    assert upgraded == []
    assert [line["level"] for line in hook_log()] == ["ERROR"]


def test_an_upgrade_to_an_installed_release_installs_nothing_and_names_that_release(  # noqa: PLR0913 -- the fixtures
    upgraded: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], hook_log: HookLog
) -> None:
    """Another upgrade installed `NEWER` while this one waited for the lock, so the running program is
    older than the installed tool."""
    tool = UpgradedTool(NEWER)
    monkeypatch.setattr(uv_tool, "run_command", tool)
    assert main(["upgrade", NEWER]) == 0
    assert not any(line.startswith("uv tool") for line in tool.commands)
    assert upgraded == []
    assert f"yesmerge {NEWER} is not older than {NEWER}; installed nothing" in capsys.readouterr().out
    (line,) = hook_log()
    assert (line["before"], line["outcome"]) == (NEWER, "current")


class FailingTool(UpgradedTool):
    """The tool of `UpgradedTool` whose command `failing` fails, such as a uv call without a network."""

    def __init__(self, installed: str, failing: str) -> None:
        super().__init__(installed)
        self.failing = failing

    def __call__(self, command: Sequence[str], stdin: str | None = None) -> Result:
        if " ".join(command) == self.failing:
            self.commands.append(self.failing)
            return Result(2, "", "network unreachable")
        return super().__call__(command, stdin)


@pytest.mark.parametrize(
    ("failing", "probe_fails", "level"),
    [
        (f"{INDEX_INSTALL}{NEWER}", False, "WARNING"),
        (f"{INDEX_INSTALL}{VERSION}", True, "ERROR"),
        (" ".join(uv_tool.STANDARDS_INSTALL), True, "ERROR"),
    ],
    ids=["install-leaves-the-release", "roll-back-install-fails", "roll-back-standards-fail"],
)
def test_an_upgrade_logs_the_failure_that_ends_it(  # noqa: PLR0913 -- the fixtures and the case
    upgraded: list[str],
    monkeypatch: pytest.MonkeyPatch,
    hook_log: HookLog,
    failing: str,
    probe_fails: bool,
    level: str,
) -> None:
    """Only a failed uv call of the install leaves the tool as it was. A probe of `NEWER` that fails
    starts the roll back, whose own failure no later upgrade repairs."""
    tool = FailingTool(VERSION, failing)
    tool.broken = frozenset({NEWER}) if probe_fails else frozenset()
    monkeypatch.setattr(uv_tool, "run_command", tool)
    with pytest.raises(YesMergeError):
        upgrade.install(NEWER)
    (line,) = hook_log()
    assert line["level"] == level
    outcome = str(line["outcome"])
    assert outcome.startswith("failed: `")
    assert outcome.endswith(f" {failing.split(' ', 1)[1]}` exited 2: network unreachable")


class KilledInstall(UpgradedTool):
    """The tool of `UpgradedTool` whose uv call of `NEWER` passes its time limit, after uv rewrote the
    version of the tool, so that the probes of `NEWER` would pass."""

    def __call__(self, command: Sequence[str], stdin: str | None = None) -> Result:
        result = super().__call__(command, stdin)
        if " ".join(command) == f"{INDEX_INSTALL}{NEWER}":
            return Result(uv_tool.TIMED_OUT, "", "the command passed its time limit of 300 s")
        return result


def test_an_upgrade_whose_install_passes_its_time_limit_rolls_back_and_logs_at_error(  # noqa: PLR0913 -- the fixtures
    upgraded: list[str], monkeypatch: pytest.MonkeyPatch, hook_log: HookLog, capsys: pytest.CaptureFixture[str]
) -> None:
    """uv may have rewritten part of the tool, so the install rolls back without the probes."""
    tool = KilledInstall(VERSION)
    monkeypatch.setattr(uv_tool, "run_command", tool)
    assert main(["upgrade", NEWER]) == 1
    after_install = tool.commands[tool.commands.index(f"{INDEX_INSTALL}{NEWER}") + 1 :]
    assert [line for line in after_install if line.startswith("uv tool") or "hook guard" in line] == [
        f"{INDEX_INSTALL}{VERSION}"
    ]
    assert upgraded == []
    assert "exited 124: the command passed its time limit of 300 s" in capsys.readouterr().err
    assert [line["level"] for line in hook_log()] == ["ERROR"]
    assert not install_marker().exists()


def test_an_upgrade_with_an_add_on_that_no_install_can_repeat_logs_at_error(  # noqa: PLR0913 -- the fixtures
    upgraded: list[str], monkeypatch: pytest.MonkeyPatch, hook_log: HookLog, tmp_path: Path
) -> None:
    """Each later upgrade fails on the same receipt, so no later upgrade repairs the failure."""
    monkeypatch.setattr(uv_tool, "TOOL_FOLDER", tmp_path)
    monkeypatch.setattr(uv_tool, "RECEIPT", tmp_path / "uv-receipt.toml")
    (tmp_path / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "yesmerge" }, { name = "yesmerge-alpha", directory = "/src/alpha" }]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(uv_tool, "run_command", UpgradedTool(VERSION))
    with pytest.raises(YesMergeError, match="in a form that an install cannot install again"):
        upgrade.install(NEWER)
    assert [line["level"] for line in hook_log()] == ["ERROR"]


def test_an_upgrade_whose_pin_fails_logs_the_installed_release_at_error(
    upgraded: list[str], monkeypatch: pytest.MonkeyPatch, hook_log: HookLog
) -> None:
    def failing_pin(version: str) -> None:
        raise YesMergeError("`claude plugin install` exited 1")

    monkeypatch.setattr(uv_tool, "run_command", UpgradedTool(VERSION))
    monkeypatch.setattr(upgrade, "pin_steps", failing_pin)
    with pytest.raises(YesMergeError):
        upgrade.install(NEWER)
    (line,) = hook_log()
    assert (line["level"], line["outcome"]) == ("ERROR", "installed, and then failed: `claude plugin install` exited 1")


@pytest.mark.parametrize(
    ("version", "platform", "from_index", "message"),
    [
        ("0.1250", "macos", True, "is no release version"),
        (NEWER, "windows", True, "does not run on native Windows yet"),
        (NEWER, "linux", False, "did not install yesmerge from the package index"),
    ],
    ids=["no-release-version", "native-windows", "program-from-git"],
)
def test_an_upgrade_refuses_before_it_installs(  # noqa: PLR0913 -- the fixtures and the case
    upgraded: list[str],
    monkeypatch: pytest.MonkeyPatch,
    version: str,
    platform: str,
    from_index: bool,
    message: str,
) -> None:
    monkeypatch.setattr(upgrade, "current_platform", lambda: platform)
    monkeypatch.setattr(uv_tool, "from_package_index", lambda: from_index)
    monkeypatch.setattr(uv_tool, "run_command", UpgradedTool(VERSION))
    with pytest.raises(YesMergeError, match=message):
        upgrade.install(version)
    assert upgraded == []
