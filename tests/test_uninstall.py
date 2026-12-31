"""`yesmerge uninstall`: the list of what YesMerge wrote on the machine, and its removal with `--yes`."""

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
from conftest import registered
from test_service import GUI_DOMAIN, FakeLaunchctl
from test_task_scheduler import DISTRIBUTION, KEEPER_END, FakeTaskScheduler

from yesmerge.cli import main, plugin_check, service, standards, uninstall
from yesmerge.cli.runner import WORKER_SETTINGS_NAME
from yesmerge.cli.runner_lock import runner_lock
from yesmerge.config import paths
from yesmerge.models import YesMergeError
from yesmerge.names import PLUGIN_ID
from yesmerge.origins import agent_clis, claude, launchd, task_scheduler, wsl
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project

#: The skills folder of Claude Code, of Codex and of the Antigravity CLI, below the home folder.
SKILL_FOLDERS = (".claude/skills", ".codex/skills", ".gemini/skills")


class FakeClaude:
    """The marketplace of Claude Code, with the rows of the plugin that `claude plugin list --json`
    prints, and the removal of the marketplace."""

    def __init__(self, rows: list[claude.PluginRow]) -> None:
        self.marketplace = True
        self.rows = rows
        self.removals = 0

    def has_marketplace(self, timeout: float) -> bool:
        return self.marketplace

    def plugin_rows(self, folder: Path, environment: object, timeout: float) -> list[claude.PluginRow]:
        return self.rows if self.marketplace else []

    def remove_marketplace(self) -> None:
        self.removals += 1
        self.marketplace = False


def _found(program: str, environment: Mapping[str, str]) -> bool:
    return True


def _not_found(program: str, environment: Mapping[str, str]) -> bool:
    return False


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """The home folder of the install, with each part that YesMerge writes there."""
    home = tmp_path / "home"
    installed_skill = home / ".local/share/yesmerge/skills/escape-line"
    installed_skill.mkdir(parents=True)
    for folder in SKILL_FOLDERS:
        (home / folder).mkdir(parents=True)
        (home / folder / "escape-line").symlink_to(installed_skill, target_is_directory=True)
    (home / ".claude/skills/own-skill").mkdir()
    styles = home / ".claude/output-styles"
    styles.mkdir()
    (styles / "yesmerge-standards.md").write_text("the standards\n")
    (home / ".claude/settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "Bash", "hooks": [{"type": "command", "command": "yesmerge hook guard"}]}
                    ]
                }
            }
        )
    )
    for plugin_folder in ("plugins/cache/yesmerge/yesmerge/abc", "plugins/data/yesmerge-yesmerge"):
        (home / ".claude" / plugin_folder).mkdir(parents=True)
    return home


@pytest.fixture
def machine(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeClaude:
    """A machine with the scheduled jobs, the plugin installed in one project, the old parts, the
    links, the installed folder, the machine config folder and the state folder."""
    jobs = paths.LAUNCH_AGENTS
    jobs.mkdir()
    for job in service.JOBS:
        (jobs / f"com.yesmerge.{job.name}.plist").touch()
    launchctl = FakeLaunchctl()
    launchctl.loaded = {f"com.yesmerge.{job.name}" for job in service.JOBS}
    monkeypatch.setattr(launchd, "run", launchctl.run)
    monkeypatch.setattr(launchd, "gui_domain", lambda: GUI_DOMAIN)
    config_folder = tmp_path / "config-folder"
    config_folder.mkdir()
    monkeypatch.setattr(uninstall, "MACHINE_CONFIG_FOLDER", config_folder)
    monkeypatch.setattr(uninstall, "STATE_FOLDER", tmp_path / "state")
    monkeypatch.setattr(paths, "SYSTEMD_USER_TIMER_STAMPS", tmp_path / "timer-stamps")
    monkeypatch.setattr(agent_clis, "on_the_path", _found)
    row = claude.PluginRow.model_validate(
        {"id": PLUGIN_ID, "enabled": True, "scope": "project", "projectPath": str(tmp_path / "widget")}
    )
    fake = FakeClaude([row])
    monkeypatch.setattr(claude, "has_marketplace", fake.has_marketplace)
    monkeypatch.setattr(claude, "plugin_rows", fake.plugin_rows)
    monkeypatch.setattr(claude, "remove_marketplace", fake.remove_marketplace)
    return fake


def _expected_list(home: Path, tmp_path: Path) -> list[str]:
    claude_folder = home / ".claude"
    return [
        *(str(paths.LAUNCH_AGENTS / f"com.yesmerge.{job.name}.plist") for job in service.JOBS),
        f"the marketplace yesmerge of Claude Code, with the plugin {PLUGIN_ID}",
        f"the key {PLUGIN_ID} of enabledPlugins in {tmp_path / 'widget/.claude/settings.json'}",
        str(claude_folder / "plugins/cache/yesmerge"),
        str(claude_folder / "plugins/data/yesmerge-yesmerge"),
        str(claude_folder / "skills/escape-line"),
        str(claude_folder / "output-styles/yesmerge-standards.md"),
        f"the guard entry of {claude_folder / 'settings.json'}",
        str(home / ".codex/skills/escape-line"),
        str(home / ".gemini/skills/escape-line"),
        str(home / ".local/share/yesmerge"),
    ]


def _files_below(folder: Path) -> set[Path]:
    return set(folder.rglob("*"))


def test_without_yes_the_command_lists_each_removal_and_changes_nothing(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    machine: FakeClaude, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _files_below(tmp_path)
    assert main(["uninstall"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:-1] == [f"would remove: {line}" for line in _expected_list(home, tmp_path)]
    assert lines[-1] == "run `yesmerge uninstall --yes` to remove them, and add `--purge` to remove the records too"
    assert _files_below(tmp_path) == before
    assert machine.removals == 0


@pytest.mark.usefixtures("machine")
def test_a_stamp_of_a_timer_without_its_unit_is_listed_and_removed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stamps = tmp_path / "timer-stamps"
    stamps.mkdir()
    (stamps / "stamp-yesmerge-backup.timer").touch()
    (stamps / "stamp-own.timer").touch()
    assert main(["uninstall", "--purge"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"would remove: {stamps / 'stamp-yesmerge-backup.timer'}" in lines
    assert not any("stamp-own" in line for line in lines)
    assert lines[-1] == "run `yesmerge uninstall --yes --purge` to remove them"
    assert main(["uninstall", "--yes"]) == 0
    assert f"removed: {stamps / 'stamp-yesmerge-backup.timer'}" in capsys.readouterr().out
    assert list(stamps.iterdir()) == [stamps / "stamp-own.timer"]


@pytest.mark.usefixtures("machine")
def test_in_wsl_the_command_removes_a_keeper_task_without_its_jobs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(service, "current_platform", lambda: "wsl")
    monkeypatch.setenv("WSL_DISTRO_NAME", DISTRIBUTION)
    scheduler = FakeTaskScheduler()
    keeper = f"wsl-{DISTRIBUTION}"
    scheduler.states, scheduler.results = {keeper: "Running"}, {keeper: 0}
    monkeypatch.setattr(task_scheduler, "run", scheduler.run)
    monkeypatch.setattr(wsl, "run", scheduler.run)
    task_file = task_scheduler.definition_folder() / f"{keeper}.xml"
    task_file.parent.mkdir()
    task_file.touch()
    assert main(["uninstall"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"would remove: {task_file}"
    assert main(["uninstall", "--yes"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"removed {task_file}"
    assert scheduler.commands == ["read", f"end \\YesMerge\\{keeper}", f"delete \\YesMerge\\{keeper}", KEEPER_END]
    assert not task_file.exists()


def test_an_abbreviation_of_yes_is_no_option(capsys: pytest.CaptureFixture[str]) -> None:
    """The guard refuses only the whole word `--yes`, so `--y` must not run the removals."""
    with pytest.raises(SystemExit):
        main(["uninstall", "--y"])
    assert "unrecognized arguments: --y" in capsys.readouterr().err


def test_with_yes_the_command_removes_each_part_and_names_the_project_files(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    machine: FakeClaude, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "widget"
    (checkout / ".claude").mkdir(parents=True)
    project_settings = checkout / ".claude/settings.json"
    project_settings.write_text(json.dumps({"enabledPlugins": {PLUGIN_ID: True, "other@market": True}}))
    (checkout / ".git").mkdir()
    (checkout / "AGENTS.md").write_text("Read the standards of YesMerge.\n")
    (checkout / "CLAUDE.md").write_text("@AGENTS.md\n")
    (checkout / "yesmerge.toml").write_text("")
    with registered(checkout, monkeypatch):
        pass
    assert main(["uninstall", "--yes"]) == 0
    lines = capsys.readouterr().out.splitlines()
    claude_folder = home / ".claude"
    assert lines == [
        *(f"removed {paths.LAUNCH_AGENTS / f'com.yesmerge.{job.name}.plist'}" for job in service.JOBS),
        *(f"removed: {line}" for line in _expected_list(home, tmp_path)[3:9]),
        f"removed the guard entry from {claude_folder / 'settings.json'}",
        *(f"removed: {line}" for line in _expected_list(home, tmp_path)[10:]),
        f"names yesmerge: {checkout / 'yesmerge.toml'}; remove its parts of YesMerge by a commit of the project, and the file when YesMerge wrote all of it",
        f"names yesmerge: {checkout / 'AGENTS.md'}; remove its parts of YesMerge by a commit of the project, and the file when YesMerge wrote all of it",
        "run: uv tool uninstall yesmerge",
    ]
    assert machine.removals == 1
    assert json.loads(project_settings.read_text()) == {"enabledPlugins": {"other@market": True}}
    assert {path.relative_to(home).as_posix() for path in _files_below(home)} == {
        ".claude",
        ".claude/plugins",
        ".claude/plugins/cache",
        ".claude/plugins/data",
        ".claude/settings.json",
        ".claude/skills",
        ".claude/skills/own-skill",
        ".claude/output-styles",
        ".codex",
        ".codex/skills",
        ".gemini",
        ".gemini/skills",
        ".local",
        ".local/share",
    }
    assert main(["uninstall"]) == 0
    assert capsys.readouterr().out.splitlines()[:-1] == []


@pytest.mark.usefixtures("machine")
def test_the_worker_settings_file_of_a_worktree_that_stayed_is_listed_and_removed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file holds the Claude token. On Windows, the worktree of a merged branch stayed while its
    idle session still worked in it, and git keeps the file until it removes the worktree."""
    checkout = tmp_path / "widget"
    git_folders = [checkout / ".git/worktrees" / name for name in ("1", "3")]
    for git_folder in git_folders:
        git_folder.mkdir(parents=True)
        (git_folder / "HEAD").write_text("ref: refs/heads/backlog/1\n")
        (git_folder / WORKER_SETTINGS_NAME).write_text('{"env": {"CLAUDE_CODE_OAUTH_TOKEN": "a token"}}')
    with registered(checkout, monkeypatch):
        pass
    settings_files = [str(git_folder / WORKER_SETTINGS_NAME) for git_folder in git_folders]
    assert main(["uninstall"]) == 0
    assert capsys.readouterr().out.splitlines()[-3:-1] == [f"would remove: {path}" for path in settings_files]
    assert main(["uninstall", "--yes"]) == 0
    removed = [line for line in capsys.readouterr().out.splitlines() if line.startswith("removed: ")]
    assert removed[-2:] == [f"removed: {path}" for path in settings_files]
    assert {path.relative_to(checkout).as_posix() for path in _files_below(checkout / ".git")} == {
        ".git/worktrees",
        ".git/worktrees/1",
        ".git/worktrees/1/HEAD",
        ".git/worktrees/3",
        ".git/worktrees/3/HEAD",
    }


@pytest.mark.usefixtures("machine")
def test_purge_removes_the_machine_config_folder_the_move_lock_and_last_the_state_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The state folder goes after the command released the runner's lock, whose open file in that
    folder would block the removal on Windows."""
    (tmp_path / "state/logs").mkdir(parents=True)
    remove_path = uninstall._remove_path  # pyright: ignore[reportPrivateUsage] - the test wraps the removal of one path

    def remove_without_the_lock(path: Path) -> None:
        if path == tmp_path / "state":
            with runner_lock(wait=False):
                pass
        remove_path(path)

    monkeypatch.setattr(uninstall, "_remove_path", remove_without_the_lock)
    assert main(["uninstall", "--yes", "--purge"]) == 0
    removed = [line for line in capsys.readouterr().out.splitlines() if line.startswith("removed: ")]
    assert removed[-3:] == [
        f"removed: {tmp_path / 'config-folder'}",
        f"removed: {service.MOVE_LOCK}",
        f"removed: {tmp_path / 'state'}",
    ]
    assert not any(path.exists() for path in (tmp_path / "config-folder", service.MOVE_LOCK, tmp_path / "state"))


def test_a_failed_removal_stops_the_command_and_names_each_removal_that_did_not_run(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    machine: FakeClaude, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> None:
        raise YesMergeError("claude plugin marketplace remove yesmerge exited 1")

    monkeypatch.setattr(claude, "remove_marketplace", fail)
    with pytest.raises(YesMergeError) as raised:
        uninstall.uninstall(confirmed=True, purge=False)
    not_run = "; ".join(_expected_list(home, tmp_path)[3:])
    assert (
        str(raised.value)
        == f"claude plugin marketplace remove yesmerge exited 1; these removals did not run: {not_run}"
    )
    assert (home / ".local/share/yesmerge").exists()
    assert machine.removals == 0


def test_a_folder_that_the_removal_of_the_marketplace_deleted_is_no_failure(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    machine: FakeClaude, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code 2.1.352 deletes the plugin's data folder with the marketplace, after the command
    listed the folder for its own removal."""
    data_folder = home / ".claude/plugins/data/yesmerge-yesmerge"

    def remove_marketplace_and_data_folder() -> None:
        machine.remove_marketplace()
        data_folder.rmdir()

    monkeypatch.setattr(claude, "remove_marketplace", remove_marketplace_and_data_folder)
    assert main(["uninstall", "--yes", "--purge"]) == 0
    assert f"removed: {data_folder}" in capsys.readouterr().out.splitlines()
    assert not any(path.exists() for path in (home / ".local/share/yesmerge", tmp_path / "state"))


def test_a_machine_without_claude_has_no_marketplace_to_remove(
    machine: FakeClaude, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(agent_clis, "on_the_path", _not_found)
    assert main(["uninstall"]) == 0
    assert "marketplace" not in capsys.readouterr().out
    assert machine.removals == 0


def test_an_unreadable_database_lists_no_project_file(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    machine: FakeClaude, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with open_database() as connection:
        add_project(connection, "acme/widget", tmp_path / "widget")
    (tmp_path / "state" / "yesmerge.db").write_bytes(b"no database")
    assert main(["uninstall", "--yes"]) == 0
    printed = capsys.readouterr().out
    assert "warning: the registered projects were not read, so their files are not listed: " in printed
    assert "names yesmerge:" not in printed
    assert printed.splitlines()[-1] == "run: uv tool uninstall yesmerge"


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"scope": "project", "projectPath": "/work/widget"}, "/work/widget/.claude/settings.json"),
        ({"scope": "local", "projectPath": "/work/widget"}, "/work/widget/.claude/settings.local.json"),
        ({"scope": "user"}, "home/.claude/settings.json"),
    ],
    ids=["project", "local", "user"],
)
def test_the_settings_file_of_an_install_follows_its_scope(row: dict[str, str], expected: str) -> None:
    plugin_row = claude.PluginRow.model_validate({"id": PLUGIN_ID, "enabled": True, **row})
    assert uninstall.plugin_settings_file(plugin_row, Path("home")) == Path(expected)


def test_the_settings_file_of_a_user_install_is_the_one_of_claude_config_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/work/claude-config")
    plugin_row = claude.PluginRow.model_validate({"id": PLUGIN_ID, "enabled": True, "scope": "user"})
    assert uninstall.plugin_settings_file(plugin_row, Path("home")) == Path("/work/claude-config/settings.json")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, None),
        ('{"enabledPlugins": {"other@market": true}}', '{"enabledPlugins": {"other@market": true}}'),
        (
            json.dumps({"enabledPlugins": {PLUGIN_ID: True}, "outputStyle": "plain"}),
            json.dumps({"enabledPlugins": {}, "outputStyle": "plain"}, indent=2) + "\n",
        ),
    ],
    ids=["missing file", "without the key", "with the key"],
)
def test_drop_key_removes_only_the_plugins_key(tmp_path: Path, text: str | None, expected: str | None) -> None:
    """The file's text, not only its JSON, stays as it was when the file lacks the key."""
    settings_path = tmp_path / "settings.json"
    if text is not None:
        settings_path.write_text(text)
    plugin_check.drop_key(settings_path)
    assert (settings_path.read_text() if settings_path.exists() else None) == expected


def test_old_parts_names_the_message_display_entry(home: Path) -> None:
    settings = {
        "hooks": {"MessageDisplay": [{"hooks": [{"type": "command", "command": standards.MESSAGE_DISPLAY_COMMAND}]}]}
    }
    (home / ".claude/settings.json").write_text(json.dumps(settings))
    assert standards.old_parts(home)[-1] == f"the MessageDisplay entry of {home / '.claude/settings.json'}"
