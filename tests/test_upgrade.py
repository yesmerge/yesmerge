"""The pin of the plugin to the program: the session start that starts `yesmerge upgrade --pin` while
the plugin and the program differ, and the pin's steps, which resume from the upgrade state file."""

import io
import json
import os
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager, nullcontext
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from yesmerge.cli import main, parser, service, upgrade, windows_upgrade
from yesmerge.config import MachineConfig
from yesmerge.entry import install_marker, installing
from yesmerge.hooks import upgrade_steps
from yesmerge.hooks.upgrade_steps import CHECK_COMMAND, PIN_COMMAND, PLUGIN_ROOT_VARIABLE, read_program_version
from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import WaitPassedError
from yesmerge.origins import claude, github, task_scheduler, uv_tool
from yesmerge.origins.uv_tool import Result
from yesmerge.store import upgrade_state
from yesmerge.store.connection import DatabaseOperationalError, take_lock
from yesmerge.store.upgrade_state import (
    STATE_LOCK_NAME,
    Pin,
    PinStep,
    PluginInstall,
    SignInOutcome,
    UpgradeState,
    WaitingYes,
    claimed,
    read_state,
    release_claim,
    state_file,
    update_state,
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
    for module in (upgrade_steps, upgrade, windows_upgrade):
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
        (NEWER, None, "sdk-cli", "windows"),
    ],
    ids=["same-release", "older-release", "snooze-through-today", "headless-run", "headless-run-on-windows"],
)
def test_no_offer_without_a_newer_release_during_a_snooze_or_in_a_headless_run(  # noqa: PLR0913 -- the fixtures and the case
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
    monkeypatch.setattr(parser, "current_platform", lambda: "macos")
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
    "failing",
    [f"{INDEX_INSTALL}{VERSION}", " ".join(uv_tool.STANDARDS_INSTALL)],
    ids=["roll-back-install-fails", "roll-back-standards-fail"],
)
def test_an_upgrade_logs_the_failure_of_its_roll_back_at_error(  # noqa: PLR0913 -- the fixtures and the case
    upgraded: list[str], monkeypatch: pytest.MonkeyPatch, hook_log: HookLog, failing: str
) -> None:
    """A probe of `NEWER` that fails starts the roll back, whose own failure no later upgrade repairs."""
    tool = FailingTool(VERSION, failing)
    tool.broken = frozenset({NEWER})
    monkeypatch.setattr(uv_tool, "run_command", tool)
    with pytest.raises(YesMergeError):
        upgrade.install(NEWER)
    (line,) = hook_log()
    assert line["level"] == "ERROR"
    outcome = str(line["outcome"])
    assert outcome.startswith("failed: ")
    assert "the guard's dry run of `true` exited 0 with decision refuse" in outcome
    assert outcome.endswith(f" {failing.split(' ', 1)[1]}` exited 2: network unreachable")


class KilledInstall(UpgradedTool):
    """The tool of `UpgradedTool` whose uv call of `NEWER` passes its time limit, after uv rewrote the
    version of the tool, so that the probes of `NEWER` would pass."""

    def __call__(self, command: Sequence[str], stdin: str | None = None) -> Result:
        result = super().__call__(command, stdin)
        if " ".join(command) == f"{INDEX_INSTALL}{NEWER}":
            return Result(uv_tool.TIMED_OUT, "", "the command passed its time limit of 300 s")
        return result


@pytest.mark.parametrize(
    ("make_tool", "outcome", "level", "detail"),
    [
        (
            lambda: FailingTool(VERSION, f"{INDEX_INSTALL}{NEWER}"),
            "unchanged",
            "WARNING",
            f"{INDEX_INSTALL}{NEWER}` exited 2: network unreachable; the tool still answers with v{VERSION}",
        ),
        (
            lambda: UpgradedTool(VERSION, broken=frozenset({NEWER})),
            "rolled back",
            "ERROR",
            f"exited 0 with decision refuse and wrote to stderr: nothing; rolled back to v{VERSION}",
        ),
        (
            lambda: KilledInstall(VERSION),
            "rolled back",
            "ERROR",
            f"exited 124: the command passed its time limit of 300 s; rolled back to v{VERSION}",
        ),
        (
            lambda: UpgradedTool("", broken=frozenset({NEWER})),
            "kept",
            "ERROR",
            "; rolled back nothing: no release answered before the install",
        ),
    ],
    ids=["uv-call-fails", "probe-fails", "uv-call-passes-its-time-limit", "no-release-before"],
)
def test_an_upgrade_logs_the_outcome_of_a_failed_install_and_pins_nothing(  # noqa: PLR0913 -- the fixtures and the case
    upgraded: list[str],
    monkeypatch: pytest.MonkeyPatch,
    hook_log: HookLog,
    make_tool: Callable[[], UpgradedTool],
    outcome: str,
    level: str,
    detail: str,
) -> None:
    """A failed uv call leaves the tool as it was, so a later upgrade can pass. A failed check of the
    new release, and a uv call that passed its time limit, end in a roll back, or keep the new release
    when no release answered before."""
    monkeypatch.setattr(uv_tool, "run_command", make_tool())
    assert main(["upgrade", NEWER]) == 1
    assert upgraded == []
    (line,) = hook_log()
    assert (line["level"], line["outcome"]) == (level, outcome)
    assert str(line["detail"]).endswith(detail)
    assert not install_marker().exists()


def test_an_upgrade_whose_install_passes_its_time_limit_rolls_back_without_the_probes(
    upgraded: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """uv may have rewritten part of the tool, so the install rolls back without the probes."""
    tool = KilledInstall(VERSION)
    monkeypatch.setattr(uv_tool, "run_command", tool)
    assert main(["upgrade", NEWER]) == 1
    after_install = tool.commands[tool.commands.index(f"{INDEX_INSTALL}{NEWER}") + 1 :]
    assert after_install[0] == f"{INDEX_INSTALL}{VERSION}"


def test_an_upgrade_whose_pause_of_the_jobs_passes_its_wait_installs_nothing_and_logs_a_warning(  # noqa: PLR0913 -- the fixtures
    upgraded: list[str], monkeypatch: pytest.MonkeyPatch, hook_log: HookLog, capsys: pytest.CaptureFixture[str]
) -> None:
    @contextmanager
    def busy_jobs() -> Generator[None]:
        raise WaitPassedError("the end of the process of the runner did not come within 300 seconds")
        yield

    tool = UpgradedTool(VERSION)
    monkeypatch.setattr(uv_tool, "run_command", tool)
    monkeypatch.setattr(service, "jobs_paused", busy_jobs)
    assert main(["upgrade", NEWER]) == 1
    assert not any(command.startswith("uv tool install") for command in tool.commands)
    assert "installed nothing: the end of the process of the runner did not come" in capsys.readouterr().err
    (line,) = hook_log()
    assert (line["level"], line["outcome"]) == ("WARNING", "waited")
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
        (NEWER, "windows", False, "did not install yesmerge from the package index"),
        (NEWER, "linux", False, "did not install yesmerge from the package index"),
    ],
    ids=["no-release-version", "windows-program-from-git", "program-from-git"],
)
def test_an_upgrade_refuses_before_it_installs(  # noqa: PLR0913 -- the fixtures and the case
    upgraded: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    version: str,
    platform: str,
    from_index: bool,
    message: str,
) -> None:
    monkeypatch.setattr(parser, "current_platform", lambda: platform)
    monkeypatch.setattr(uv_tool, "from_package_index", lambda: from_index)
    monkeypatch.setattr(uv_tool, "run_command", UpgradedTool(VERSION))
    assert main(["upgrade", version]) == 1
    assert message in capsys.readouterr().err
    assert upgraded == []


@pytest.mark.usefixtures("session_of_the_human", "started_pins")
def test_the_offer_on_native_windows_says_that_the_upgrade_waits_for_the_next_sign_in(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(upgrade_steps, "current_platform", lambda: "windows")
    write_state(UpgradeState(newest=NEWER))
    printed = printed_session_start(monkeypatch, capsys)
    assert printed["systemMessage"] == offer_line(NEWER)
    agent = printed["hookSpecificOutput"]["additionalContext"]  # type: ignore[index]
    assert "next Windows sign-in" in agent
    assert all(f"`{command}`" in agent for command in (f"yesmerge upgrade {NEWER}", f"yesmerge upgrade {NEWER} --now"))


@pytest.mark.usefixtures("session_of_the_human", "started_pins")
@pytest.mark.parametrize(("days_ago", "reminded"), [(1, True), (0, False)], ids=["yes-of-yesterday", "yes-of-today"])
def test_a_waiting_windows_yes_stops_the_offer_and_gets_a_reminder_once_a_day_from_the_next_day(  # noqa: PLR0913 -- the fixtures and the case
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], days_ago: int, reminded: bool
) -> None:
    write_state(UpgradeState(newest=NEWER, waiting=WaitingYes(version=NEWER, day=TODAY - timedelta(days=days_ago))))
    printed = printed_session_start(monkeypatch, capsys)
    if reminded:
        assert printed["systemMessage"] == upgrade_steps.REMINDER_LINE.format(new=NEWER)
        agent = printed["hookSpecificOutput"]["additionalContext"]  # type: ignore[index]
        assert f"`yesmerge upgrade {NEWER} --now`" in agent
    else:
        assert printed == {}
    assert printed_session_start(monkeypatch, capsys) == {}


@pytest.mark.usefixtures("session_of_the_human", "started_pins")
def test_a_waiting_windows_yes_stops_the_offer_of_a_plugin_of_another_marketplace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_state(UpgradeState(waiting=WaitingYes(version=NEWER, day=TODAY)))
    monkeypatch.setenv(PLUGIN_ROOT_VARIABLE, str(plugin_root(tmp_path, "synced", NEWER)))
    assert printed_session_start(monkeypatch, capsys) == {}


@pytest.mark.usefixtures("session_of_the_human", "started_pins")
@pytest.mark.parametrize(("entrypoint", "shown"), [("claude-desktop", True), ("sdk-cli", False)])
def test_the_outcome_of_a_windows_upgrade_shows_once_in_a_session_of_the_human(  # noqa: PLR0913 -- the fixtures and the case
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], entrypoint: str, shown: bool
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
    outcome = SignInOutcome(id="1f2e", line=f"YesMerge upgraded from {VERSION} to {NEWER} at the Windows sign-in.")
    write_state(UpgradeState(outcome=outcome))
    printed = printed_session_start(monkeypatch, capsys)
    assert printed.get("systemMessage") == (outcome.line if shown else None)
    assert printed_session_start(monkeypatch, capsys) == {}


#: The uv of the tests on Windows.
UV = "C:\\uv\\uv.exe"


def cached_run(*links: str) -> tuple[str, ...]:
    """The run of the release `NEWER` from uv's cache, with the options `links`."""
    return (UV, "tool", "run", "--python", "3.14", *links, "--from", f"yesmerge=={NEWER}", "yesmerge")


class FakeUpgradeTask:
    """The upgrade task of the Task Scheduler: its state, or None when it does not exist, its command,
    each uv run of a check, and whether the check fails."""

    def __init__(self) -> None:
        self.state: str | None = None
        self.command: tuple[str, ...] = ()
        self.checks: list[tuple[str, ...]] = []
        self.check_fails = False
        #: The process runs as an elevated administrator.
        self.as_administrator = False

    def run(self, command: tuple[str, ...], _timeout: float) -> str:
        self.checks.append(command)
        if self.check_fails:
            raise YesMergeError(f"`uv tool run` exited 1: no version {NEWER} of yesmerge")
        return NEWER

    def install(self, command: tuple[str, ...], _timeout: float) -> None:
        self.command, self.state = command, "Ready"

    def start(self, _timeout: float) -> None:
        self.state = "Running"

    def delete(self, _timeout: float) -> None:
        self.state = None

    def read_state(self, _timeout: float) -> str | None:
        return self.state

    def elevated(self) -> bool:
        return self.as_administrator


def which_uv(program: str) -> str | None:
    """The path of uv, the one program on the PATH of the tests on Windows."""
    return UV if program == "uv" else None


@pytest.fixture
def windows_task(monkeypatch: pytest.MonkeyPatch) -> FakeUpgradeTask:
    """A program of the package index on native Windows, and its upgrade task."""
    fake = FakeUpgradeTask()
    monkeypatch.setattr(uv_tool, "from_package_index", lambda: True)
    monkeypatch.setattr(parser, "current_platform", lambda: "windows")
    monkeypatch.setattr(windows_upgrade, "program_on_path", which_uv)
    monkeypatch.setattr(windows_upgrade, "run", fake.run)
    monkeypatch.setattr(task_scheduler, "upgrade_task_state", fake.read_state)
    monkeypatch.setattr(task_scheduler, "install_upgrade_task", fake.install)
    monkeypatch.setattr(task_scheduler, "start_upgrade_task", fake.start)
    monkeypatch.setattr(task_scheduler, "delete_upgrade_task", fake.delete)
    monkeypatch.setattr(task_scheduler, "elevated", fake.elevated)
    # `from_cache` writes `UV_FIND_LINKS` into `os.environ`. A `delenv` of an absent variable records
    # no undo, so the `setenv` records the variable's state for the undo at the end of the test.
    monkeypatch.setenv("UV_FIND_LINKS", "")
    monkeypatch.delenv("UV_FIND_LINKS")
    return fake


@pytest.mark.parametrize("links", [(), ("--find-links", "C:\\wheels")], ids=["package-index", "find-links"])
def test_an_upgrade_on_windows_checks_the_release_registers_the_sign_in_task_and_records_the_yes(
    windows_task: FakeUpgradeTask, monkeypatch: pytest.MonkeyPatch, links: tuple[str, ...]
) -> None:
    if links:
        monkeypatch.setenv("UV_FIND_LINKS", links[1])
    assert main(["upgrade", NEWER]) == 0
    assert windows_task.checks == [(*cached_run(*links), "version")]
    assert windows_task.command == (*cached_run(*links), "upgrade", NEWER, "--from-cache", *links[1:])
    assert read_state().waiting == WaitingYes(version=NEWER, day=TODAY)
    write_state(UpgradeState())
    assert main(["upgrade", NEWER]) == 0
    assert (len(windows_task.checks), read_state().waiting) == (1, None)


def test_an_upgrade_on_windows_whose_check_fails_registers_nothing(
    windows_task: FakeUpgradeTask, capsys: pytest.CaptureFixture[str]
) -> None:
    windows_task.check_fails = True
    assert main(["upgrade", NEWER]) == 1
    assert (windows_task.state, read_state().waiting) == (None, None)
    assert f"no version {NEWER} of yesmerge" in capsys.readouterr().err


def test_an_upgrade_on_windows_from_an_elevated_process_registers_nothing(
    windows_task: FakeUpgradeTask, capsys: pytest.CaptureFixture[str]
) -> None:
    """The task's own run, with the limited token of the sign-in, could not delete a task of an
    administrator, and would run again at each sign-in."""
    windows_task.as_administrator = True
    assert main(["upgrade", NEWER, "--now"]) == 1
    assert (windows_task.checks, windows_task.state, read_state().waiting) == ([], None, None)
    assert "in a terminal that is not elevated" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("state", "printed"),
    [(None, "runs now"), ("Ready", "runs now"), ("Running", "runs already")],
    ids=["no-task", "waiting-task", "running-task"],
)
def test_upgrade_now_runs_the_sign_in_task_at_once(  # noqa: PLR0913 -- the fixtures and the case
    windows_task: FakeUpgradeTask, capsys: pytest.CaptureFixture[str], state: str | None, printed: str
) -> None:
    windows_task.state = state
    assert main(["upgrade", NEWER, "--now"]) == 0
    assert windows_task.state == "Running"
    assert printed in capsys.readouterr().out


@pytest.mark.parametrize("flag", ["--now", "--from-cache"])
def test_the_flags_of_a_windows_upgrade_go_only_with_a_version(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["upgrade", "--pin", flag]) == 1
    assert "go only with a version" in capsys.readouterr().err


def test_now_and_from_cache_exclude_each_other(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["upgrade", NEWER, "--now", "--from-cache"])
    assert "not allowed with argument" in capsys.readouterr().err


@pytest.fixture
def sign_in(windows_task: FakeUpgradeTask, upgraded: list[str], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The upgrade task of `NEWER` at a sign-in, whose yes waits, and each wait for a quiet tool."""
    monkeypatch.setattr(parser, "current_platform", lambda: "windows")
    windows_task.state = "Running"
    write_state(UpgradeState(waiting=WaitingYes(version=NEWER, day=TODAY - timedelta(days=1))))
    waits: list[str] = []

    def wait(seconds: float) -> None:
        waits.append(f"wait {seconds:g}")

    monkeypatch.setattr(uv_tool, "wait_for_quiet_tool", wait)
    return waits


@pytest.mark.parametrize(
    ("installed", "broken", "exit_code", "line"),
    [
        (VERSION, frozenset[str](), 0, f"YesMerge upgraded from {VERSION} to {NEWER} at the Windows sign-in."),
        (
            NEWER,
            frozenset[str](),
            0,
            f"YesMerge {NEWER} is not older than {NEWER}, so the Windows sign-in installed nothing",
        ),
        (VERSION, frozenset({NEWER}), 1, f"wrote to stderr: nothing; rolled back to v{VERSION}. Install the release"),
    ],
    ids=["installed", "current", "probe-fails"],
)
def test_the_sign_in_install_records_its_outcome_clears_the_yes_and_deletes_the_task(  # noqa: PLR0913 -- the fixtures and the case
    sign_in: list[str],
    windows_task: FakeUpgradeTask,
    monkeypatch: pytest.MonkeyPatch,
    installed: str,
    broken: frozenset[str],
    exit_code: int,
    line: str,
) -> None:
    tool = UpgradedTool(installed, broken)
    monkeypatch.setattr(uv_tool, "run_command", tool)
    assert main(["upgrade", NEWER, "--from-cache", "C:\\wheels"]) == exit_code
    state = read_state()
    assert state.outcome is not None
    assert line in state.outcome.line
    assert (state.waiting, windows_task.state) == (None, None)
    assert sign_in == ([] if installed == NEWER else ["wait 300"])
    assert os.environ["UV_FIND_LINKS"] == "C:\\wheels"


def test_a_sign_in_install_whose_wait_passes_keeps_the_yes_and_the_task(  # noqa: PLR0913 -- the fixtures
    sign_in: list[str], windows_task: FakeUpgradeTask, monkeypatch: pytest.MonkeyPatch, hook_log: HookLog
) -> None:
    def busy_tool(seconds: float) -> None:
        raise WaitPassedError(f"5 seconds in a row without a process did not come within {seconds:g} seconds")

    tool = UpgradedTool(VERSION)
    monkeypatch.setattr(uv_tool, "run_command", tool)
    monkeypatch.setattr(uv_tool, "wait_for_quiet_tool", busy_tool)
    assert windows_upgrade.from_cache(NEWER, "") == 1
    state = read_state()
    assert state.outcome is not None
    assert state.outcome.line.startswith(
        f"The upgrade of YesMerge to {NEWER} at the Windows sign-in installed nothing: 5 seconds in a row"
    )
    assert state.outcome.line.endswith("It runs again at the next sign-in.")
    assert (state.waiting is not None, windows_task.state) == (True, "Running")
    assert not any(command.startswith("uv tool install") for command in tool.commands)
    assert [line["level"] for line in hook_log()] == ["WARNING"]


def test_a_sign_in_install_that_finds_the_move_lock_held_records_that_outcome(  # noqa: PLR0913 -- the fixtures
    sign_in: list[str], windows_task: FakeUpgradeTask, monkeypatch: pytest.MonkeyPatch, hook_log: HookLog
) -> None:
    tool = UpgradedTool(VERSION)
    monkeypatch.setattr(uv_tool, "run_command", tool)
    monkeypatch.setattr(service, "PAUSE_WAIT_SECONDS", 0.2)
    with service.MOVE_LOCK.open("a") as handle:
        take_lock(handle, 0)
        assert main(["upgrade", NEWER, "--from-cache"]) == 1
    state = read_state()
    assert state.outcome is not None
    assert state.outcome.line == (
        f"The upgrade of YesMerge to {NEWER} at the Windows sign-in installed nothing: another run held "
        f"{service.MOVE_LOCK} for 0.2 seconds. It runs again at the next sign-in."
    )
    assert (state.waiting is not None, windows_task.state) == (True, "Running")
    assert (tool.commands, sign_in) == ([], [])
    assert [line["level"] for line in hook_log()] == ["WARNING"]


def test_a_change_of_the_state_file_holds_its_lock_from_the_read_to_the_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """The holder of the move lock can record its pin while a sign-in install records its outcome."""
    pin = Pin(version=VERSION, named="x", step="add", installs=())
    locked_steps: list[str] = []

    def assert_locked(step: str) -> None:
        with state_file().with_name(STATE_LOCK_NAME).open("a") as other, pytest.raises(DatabaseOperationalError):
            take_lock(other, 0)
        locked_steps.append(step)

    def locked_read() -> UpgradeState:
        assert_locked("read")
        return read_state()

    def locked_write(state: UpgradeState) -> None:
        assert_locked("write")
        write_state(state)

    monkeypatch.setattr(upgrade_state, "read_state", locked_read)
    monkeypatch.setattr(upgrade_state, "write_state", locked_write)
    update_state(pin=pin)
    assert (locked_steps, read_state()) == (["read", "write"], UpgradeState(pin=pin))


class PartialTool(UpgradedTool):
    """The tool whose install of `NEWER` fails after uv removed part of the tool, as on native Windows
    while a process of the tool runs."""

    def __call__(self, command: Sequence[str], stdin: str | None = None) -> Result:
        line = " ".join(command)
        if line == f"{INDEX_INSTALL}{NEWER}":
            self.commands.append(line)
            self.installed = ""
            return Result(2, "", "Access is denied. (os error 5)")
        return super().__call__(command, stdin)


def test_a_sign_in_install_that_leaves_a_partial_tool_installs_the_release_before_again(  # noqa: PLR0913 -- the fixtures
    sign_in: list[str], windows_task: FakeUpgradeTask, monkeypatch: pytest.MonkeyPatch, hook_log: HookLog
) -> None:
    tool = PartialTool(VERSION)
    monkeypatch.setattr(uv_tool, "run_command", tool)
    assert windows_upgrade.from_cache(NEWER, "") == 1
    uv_calls = [line for line in tool.commands if line.startswith("uv tool")]
    assert uv_calls == [f"{INDEX_INSTALL}{NEWER}", "uv tool uninstall yesmerge", f"{INDEX_INSTALL}{VERSION}"]
    assert (tool.installed, sign_in) == (VERSION, ["wait 300", "wait 300"])
    state = read_state()
    assert state.outcome is not None
    assert f"so the install removed it and installed v{VERSION} again. Install the release" in state.outcome.line
    assert "docs/manual.md#install-a-release" in state.outcome.line
    assert (state.waiting, windows_task.state) == (None, None)
    (line,) = hook_log()
    assert (line["level"], line["outcome"]) == ("WARNING", "repaired")
    assert str(line["detail"]).endswith(f"installed v{VERSION} again")


def aged_marker(seconds: float) -> None:
    """Move the write of the install marker `seconds` back, as a call that ran so long since the write."""
    written = install_marker().stat().st_mtime
    os.utime(install_marker(), (written - seconds, written - seconds))


class SlowPartialTool(PartialTool):
    """The partial tool whose failed uv call, version check of the partial tool, waits and uninstall
    each run to their time limit. `marker_stood` records at the end of each such step but the failed
    call whether the install marker still stands."""

    def __init__(self, installed: str) -> None:
        super().__init__(installed)
        self.marker_stood: list[bool] = []

    def __call__(self, command: Sequence[str], stdin: str | None = None) -> Result:
        line = " ".join(command)
        result = super().__call__(command, stdin)
        if line == f"{INDEX_INSTALL}{NEWER}":
            aged_marker(uv_tool.COMMAND_TIMEOUT_SECONDS)
        elif line == "uv tool uninstall yesmerge" or (line.endswith(" version") and not self.installed):
            self.slow_step(uv_tool.COMMAND_TIMEOUT_SECONDS)
        return result

    def slow_step(self, seconds: float) -> None:
        """Age the marker by the `seconds` of a step, and record whether it still stands."""
        aged_marker(seconds)
        self.marker_stood.append(installing(datetime.now(UTC)))


@pytest.mark.usefixtures("sign_in")
def test_the_install_marker_stands_through_the_slow_repair_of_a_partial_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hook that starts during the repair runs the partial tool unless the marker stands. Each step
    here takes its whole limit, and any two in a row pass the marker's life. The steps are the wait
    before the install, the version check, the second wait and the uninstall."""
    tool = SlowPartialTool(VERSION)
    monkeypatch.setattr(uv_tool, "run_command", tool)
    monkeypatch.setattr(uv_tool, "wait_for_quiet_tool", tool.slow_step)
    assert windows_upgrade.from_cache(NEWER, "") == 1
    assert tool.marker_stood == [True, True, True, True]


def test_a_partial_tool_whose_repair_waits_in_vain_ends_the_task_with_the_manual_s_repair(  # noqa: PLR0913 -- the fixtures
    sign_in: list[str], windows_task: FakeUpgradeTask, monkeypatch: pytest.MonkeyPatch, hook_log: HookLog
) -> None:
    """A process of the tool that runs on after the failed uv call keeps the partial tool, so the outcome
    names the repair of the manual, and no later sign-in runs the task again."""
    waits = iter([None])

    def second_wait_passes(seconds: float) -> None:
        if next(waits, "passed") == "passed":
            raise WaitPassedError(f"the quiet tool did not come within {seconds:g} seconds")

    tool = PartialTool(VERSION)
    monkeypatch.setattr(uv_tool, "run_command", tool)
    monkeypatch.setattr(uv_tool, "wait_for_quiet_tool", second_wait_passes)
    with pytest.raises(
        YesMergeError,
        match=r"Access is denied\. \(os error 5\); the failed call left part of the tool, and the wait before its repair passed",
    ):
        windows_upgrade.from_cache(NEWER, "")
    assert "uv tool uninstall yesmerge" not in tool.commands
    state = read_state()
    assert state.outcome is not None
    assert "docs/manual.md#install-a-release" in state.outcome.line
    assert (state.waiting, windows_task.state) == (None, None)
    assert [line["level"] for line in hook_log()] == ["ERROR"]


def test_a_sign_in_install_whose_pin_fails_names_the_failure_in_the_outcome(
    sign_in: list[str], windows_task: FakeUpgradeTask, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_pin(version: str) -> None:
        raise YesMergeError("`claude plugin install` exited 1")

    monkeypatch.setattr(uv_tool, "run_command", UpgradedTool(VERSION))
    monkeypatch.setattr(upgrade, "pin_steps", failing_pin)
    with pytest.raises(YesMergeError):
        windows_upgrade.from_cache(NEWER, "")
    state = read_state()
    assert state.outcome is not None
    assert state.outcome.line.startswith(f"YesMerge upgraded from {VERSION} to {NEWER} at the Windows sign-in.")
    assert state.outcome.line.endswith(
        f"The move of the plugin to {NEWER} failed, and the next session start tries again: `claude plugin install` exited 1"
    )
    assert (state.waiting, windows_task.state) == (None, None)
