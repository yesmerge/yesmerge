import json
from collections.abc import Mapping
from pathlib import Path

import pytest
from conftest import FakePlugin, MakeRepository, RegisteredCheckout, git
from platform_marks import only_on_posix

from yesmerge.cli import main, project_instructions, session_hooks_install, standards
from yesmerge.domain.session_hooks import SessionHookEvent, entry_hook
from yesmerge.models import YesMergeError
from yesmerge.names import PLUGIN_ID
from yesmerge.origins import agent_clis
from yesmerge.origins.claude import PluginRow
from yesmerge.platform import Platform
from yesmerge.project import strict_project_config
from yesmerge.project.templates import BUILDING_BLOCKS_PLACEHOLDER, write_template_files


@pytest.fixture
def checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A repository with the files of `yesmerge init`, whose `AGENTS.md` names `docs/blocks.md` as the
    list of building blocks."""
    folder = make_repository(tmp_path / "widget", "https://github.com/acme/widget.git")
    write_template_files(folder)
    agents = folder / "AGENTS.md"
    agents.write_text(agents.read_text().replace(BUILDING_BLOCKS_PLACEHOLDER, "`docs/blocks.md`"))
    (folder / "docs").mkdir()
    (folder / "docs" / "blocks.md").write_text("# Blocks\n")
    return folder


def check(checkout: Path) -> list[str]:
    return project_instructions.warnings(checkout, standards.release_documents())


def test_a_project_as_init_writes_it_gets_no_warning(checkout: Path) -> None:
    assert check(checkout) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("See *Task tiers* of `~/.local/share/yesmerge/cycle-standards.md`.\n", []),
        ("See *Task tiers* of the cycle standard.\n", []),
        ("See *Round policy* of the `independent-review` skill.\n", []),
        ("# Blocks\n\nSee *Blocks*, which names no installed file.\n", []),
        ("See *Missing* of this file.\n", []),
        ("The row *Missing* of the cycle standard's table.\n", []),
        (
            "See *Missing* of `~/.local/share/yesmerge/cycle-standards.md`.\n",
            [
                "warning: {blocks}:1 names *Missing*, which matches no heading of "
                "~/.local/share/yesmerge/cycle-standards.md"
            ],
        ),
        (
            "See *Task tiers* of the writing standard.\n",
            [
                "warning: {blocks}:1 names *Task tiers*, which matches no heading of "
                "~/.local/share/yesmerge/writing-standards.md"
            ],
        ),
        (
            "Read `~/.local/share/yesmerge/gone.md`.\n",
            ["warning: {blocks}:1 names ~/.local/share/yesmerge/gone.md, which this release does not install"],
        ),
        ("Read `~/.local/share/yesmerge/writing-standards.md`.\n", []),
        (
            "See *Missing* of `~/.local/share/yesmerge/skills/independent-review/SKILL.md`.\n",
            [
                "warning: {blocks}:1 names *Missing*, which matches no heading of "
                "~/.local/share/yesmerge/skills/independent-review/SKILL.md"
            ],
        ),
    ],
)
def test_each_reference_into_the_installed_files_resolves(checkout: Path, text: str, expected: list[str]) -> None:
    blocks = checkout / "docs" / "blocks.md"
    blocks.write_text(text)
    assert check(checkout) == [line.format(blocks=blocks) for line in expected]


def test_the_check_follows_an_include_and_a_named_file_at_any_depth(checkout: Path) -> None:
    (checkout / "CLAUDE.md").write_text("@AGENTS.md\n@.agent/context.md\n")
    (checkout / ".agent").mkdir()
    (checkout / ".agent" / "context.md").write_text("Read `.agent/deeper.md` and `../outside.md`.\n@sibling.md\n")
    (checkout / ".agent" / "deeper.md").write_text("See *Gone* of the cycle standard.\n")
    (checkout / ".agent" / "sibling.md").write_text("See *Lost* of the cycle standard.\n")
    (checkout.parent / "outside.md").write_text("See *Gone* of the cycle standard.\n")
    assert check(checkout) == [
        f"warning: {checkout / '.agent' / 'sibling.md'}:1 names *Lost*, which matches no heading of ~/.local/share/yesmerge/cycle-standards.md",
        f"warning: {checkout / '.agent' / 'deeper.md'}:1 names *Gone*, which matches no heading of ~/.local/share/yesmerge/cycle-standards.md",
    ]


def test_the_first_line_of_the_reading_list_that_drifts_from_the_template_is_named(checkout: Path) -> None:
    agents = checkout / "AGENTS.md"
    lines = agents.read_text().splitlines()
    agents.write_text("\n".join([*lines[:2], "Read the project context.", *lines[3:]]) + "\n")
    assert check(checkout) == [
        f"warning: {agents}:3 drifts from the AGENTS.md template of `yesmerge init`, whose line 3 reads: {lines[2]}"
    ]


def test_a_project_names_its_list_of_building_blocks_in_its_own_words(checkout: Path) -> None:
    agents = checkout / "AGENTS.md"
    text = agents.read_text()
    reading_list = text[: text.index("The list of this project's building blocks")]
    agents.write_text(f"{reading_list}In every session, read `docs/blocks.md` too, our own building blocks.\n")
    assert check(checkout) == []


def test_each_line_that_still_holds_the_placeholder_is_named(checkout: Path) -> None:
    agents = checkout / "AGENTS.md"
    agents.write_text(agents.read_text().replace("`docs/blocks.md`", BUILDING_BLOCKS_PLACEHOLDER))
    number = next(
        index
        for index, line in enumerate(agents.read_text().splitlines(), start=1)
        if BUILDING_BLOCKS_PLACEHOLDER in line
    )
    assert check(checkout) == [
        f"warning: {agents}:{number} still holds {BUILDING_BLOCKS_PLACEHOLDER}; "
        "write the path of the project's list of building blocks in its place"
    ]


def test_a_project_may_add_lines_after_the_template(checkout: Path) -> None:
    agents = checkout / "AGENTS.md"
    agents.write_text(agents.read_text() + "\n## The project's own rules\n")
    assert check(checkout) == []


def test_a_project_without_agents_md_is_named(checkout: Path) -> None:
    (checkout / "AGENTS.md").unlink()
    assert check(checkout) == [f"warning: {checkout} has no AGENTS.md; `yesmerge init` writes the template"]


def test_a_key_that_yesmerge_does_not_define_is_named_in_the_file_and_in_a_comment(checkout: Path) -> None:
    config = checkout / "yesmerge.toml"
    config.write_text(
        "# small_change_max_word_share is unset, and auto_daily_cap keeps its default.\n"
        "[tiers]\nauto_daily_cap = 30  # see call_timeout of ~/.config/x_y.toml\nword_share = 1\n"
        '[[setup.steps]]\nname = "a"\nrun = "pytest -k \'x # slow_tests\' # \\"quoted\\" not_a_key"\ntimeout = "1m"\n'
    )
    assert check(checkout) == [
        f"warning: {config} sets tiers.word_share, which this release of YesMerge does not define",
        f"warning: {config}:1 names small_change_max_word_share in a comment, and YesMerge defines no key "
        "small_change_max_word_share",
        f"warning: {config}:3 names call_timeout in a comment, and YesMerge defines no key call_timeout",
    ]


def test_a_project_without_yesmerge_toml_is_refused(checkout: Path) -> None:
    (checkout / "yesmerge.toml").unlink()
    with pytest.raises(YesMergeError, match="has no yesmerge.toml"):
        check(checkout)


def test_yesmerges_own_instruction_files_get_no_warning() -> None:
    assert check(Path(__file__).parents[1]) == []


def test_doctor_project_prints_each_warning(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (checkout / "docs" / "blocks.md").write_text("See *Missing* of the cycle standard.\n")
    assert main(["doctor", "--project", str(checkout)]) == 0
    lines = capsys.readouterr().out.splitlines()
    warning = f"warning: {checkout / 'docs' / 'blocks.md'}:1 names *Missing*, which matches no heading of ~/.local/share/yesmerge/cycle-standards.md"
    assert warning in lines[: lines.index("setup steps of the project, in order:")]


@pytest.fixture
def repository_folder(checkout: Path) -> Path:
    """Make `registered_checkout` register the checkout of this module, whose AGENTS.md names
    `docs/blocks.md`."""
    return checkout


def test_install_prints_the_warnings_of_each_registered_project(
    tmp_path: Path, registered_checkout: RegisteredCheckout, capsys: pytest.CaptureFixture[str]
) -> None:
    blocks = registered_checkout.folder / "docs" / "blocks.md"
    blocks.write_text("See *Missing* of the cycle standard.\n")
    assert main(["standards", "install", "--home", str(tmp_path / "home")]) == 0
    assert capsys.readouterr().out.splitlines()[-2] == (
        f"warning: {blocks}:1 names *Missing*, which matches no heading of ~/.local/share/yesmerge/cycle-standards.md"
    )


def test_install_names_a_registered_project_that_it_cannot_check(
    tmp_path: Path, registered_checkout: RegisteredCheckout, capsys: pytest.CaptureFixture[str]
) -> None:
    (registered_checkout.folder / "yesmerge.toml").unlink()
    assert main(["standards", "install", "--home", str(tmp_path / "home")]) == 0
    assert capsys.readouterr().out.splitlines()[-2] == (
        f"warning: acme/widget was not checked: {registered_checkout.folder} has no yesmerge.toml; "
        "`yesmerge init` writes a template"
    )


def test_install_without_a_database_checks_no_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("YESMERGE_DB", str(tmp_path / "missing.db"))
    assert main(["standards", "install", "--home", str(tmp_path / "home")]) == 0
    assert not [line for line in capsys.readouterr().out.splitlines() if line.startswith("warning:")]


def commit_settings(checkout: Path, text: str) -> None:
    (checkout / ".claude" / "settings.json").write_text(text)
    git(checkout, "add", ".claude/settings.json")
    git(checkout, "commit", "--quiet", "-m", "Commit the settings")


@pytest.mark.parametrize(
    ("row", "problem"),
    [
        (PluginRow(id=PLUGIN_ID, enabled=True, scope="project"), None),
        (None, "the plugin is not in the plugin cache; `yesmerge project add` installs it"),
        (
            PluginRow(id=PLUGIN_ID, enabled=False, scope="project"),
            f"the settings of {{checkout}} do not enable it; `claude plugin install {PLUGIN_ID} --scope project` does",
        ),
    ],
    ids=["loads", "not-in-the-cache", "not-enabled"],
)
def test_committed_settings_that_enable_the_plugin_warn_when_the_checkout_does_not_load_it(  # noqa: PLR0913 -- the fixtures and the case
    checkout: Path, fake_plugin: FakePlugin, row: PluginRow | None, problem: str | None
) -> None:
    commit_settings(checkout, (checkout / ".claude" / "settings.json").read_text())
    fake_plugin.row = row
    expected = (
        [] if problem is None else [f"warning: {checkout}/.claude/settings.json enables {PLUGIN_ID}, and {problem}"]
    )
    assert check(checkout) == [line.format(checkout=checkout) for line in expected]
    assert fake_plugin.reads == [checkout]


def test_settings_that_enable_the_plugin_only_in_the_working_tree_read_no_plugin_list(
    checkout: Path, fake_plugin: FakePlugin
) -> None:
    fake_plugin.row = None
    assert check(checkout) == []
    assert fake_plugin.reads == []


@pytest.mark.parametrize(
    ("settings", "error", "reason"),
    [
        (
            None,
            "`claude plugin list --json` exited 1: not logged in",
            "`claude plugin list --json` exited 1: not logged in",
        ),
        ("[]", None, "HEAD:.claude/settings.json of {checkout} is no settings file"),
    ],
    ids=["list-fails", "no-settings-object"],
)
def test_a_failed_plugin_check_gives_one_warning_with_the_reason(  # noqa: PLR0913 -- the fixtures and the case
    checkout: Path, fake_plugin: FakePlugin, settings: str | None, error: str | None, reason: str
) -> None:
    commit_settings(checkout, settings or (checkout / ".claude" / "settings.json").read_text())
    fake_plugin.error = error
    [line] = check(checkout)
    assert line.startswith(f"warning: the plugin check of {checkout} failed: {reason.format(checkout=checkout)}")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The home folder of the install, on a PATH that finds `codex` and `agy`, on a platform whose
    every session loads the plugin's hooks, such as macOS."""

    def on_the_path(_program: str, _environment: Mapping[str, str]) -> bool:
        return True

    monkeypatch.setattr(agent_clis, "on_the_path", on_the_path)
    monkeypatch.setattr(standards, "platform_reason", lambda: None)
    return tmp_path / "home"


def install(home: Path) -> None:
    assert main(["standards", "install", "--home", str(home)]) == 0


def old_parts(home: Path) -> dict[str, object]:
    """What the install wrote of the old Claude Code parts below `home`, by the kind of part."""
    settings_path = home / ".claude" / "settings.json"
    settings: dict[str, dict[str, object]] = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    hooks = settings.get("hooks", {})
    return {
        "claude links": sorted(path.name for path in (home / ".claude" / "skills").glob("*")),
        "output styles": sorted(path.name for path in (home / ".claude" / "output-styles").glob("*")),
        "hook script": (home / ".local" / "share" / "yesmerge" / "hooks" / "message_display_hook.sh").exists(),
        "events": sorted(hooks),
    }


@pytest.mark.usefixtures("registered_checkout")
def test_install_keeps_the_old_parts_while_a_registered_project_does_not_enable_the_plugin(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    install(home)
    assert f"old Claude Code parts kept: acme/widget does not enable {PLUGIN_ID}" in capsys.readouterr().out
    kept = old_parts(home)
    assert kept["output styles"] == ["plain-writing.md", "yesmerge-reader.md", "yesmerge-standards.md"]
    assert kept["hook script"] is True
    assert kept["events"] == ["MessageDisplay", "PreToolUse", "SessionEnd", "SessionStart", "Stop"]
    assert kept["claude links"] == sorted(path.name for path in (home / ".codex" / "skills").glob("*"))


@pytest.mark.parametrize(
    ("row", "error", "reason"),
    [
        (None, None, f"acme/widget enables {PLUGIN_ID}, and the plugin is not in the plugin cache"),
        (
            PluginRow(id=PLUGIN_ID, enabled=False, scope="project"),
            None,
            f"acme/widget enables {PLUGIN_ID}, and the settings of",
        ),
        (None, "not logged in", "the plugin check of acme/widget failed: not logged in"),
    ],
    ids=["not-in-the-cache", "not-enabled", "list-fails"],
)
def test_install_keeps_the_old_parts_while_a_primary_checkout_does_not_load_the_plugin(  # noqa: PLR0913 -- the fixtures and the case
    home: Path,
    registered_checkout: RegisteredCheckout,
    fake_plugin: FakePlugin,
    capsys: pytest.CaptureFixture[str],
    row: PluginRow | None,
    error: str | None,
    reason: str,
) -> None:
    commit_settings(registered_checkout.folder, (registered_checkout.folder / ".claude" / "settings.json").read_text())
    fake_plugin.row, fake_plugin.error = row, error
    install(home)
    assert f"old Claude Code parts kept: {reason}" in capsys.readouterr().out
    assert old_parts(home)["events"] == ["MessageDisplay", "PreToolUse", "SessionEnd", "SessionStart", "Stop"]


def test_install_removes_the_old_parts_once_every_registered_project_loads_the_plugin(
    home: Path, registered_checkout: RegisteredCheckout, capsys: pytest.CaptureFixture[str]
) -> None:
    install(home)
    settings_path = home / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text())
    stop_hook = {"hooks": [{"type": "command", "command": "stop-sound.sh"}]}
    settings_path.write_text(
        json.dumps(settings | {"model": "sonnet", "hooks": settings["hooks"] | {"Stop": [stop_hook]}})
    )
    own_skill = home / ".claude" / "skills" / "my-skill"
    own_skill.mkdir()
    commit_settings(registered_checkout.folder, (registered_checkout.folder / ".claude" / "settings.json").read_text())
    capsys.readouterr()
    install(home)
    printed = capsys.readouterr().out
    assert "old Claude Code parts kept" not in printed
    assert f"removed the MessageDisplay entry from {settings_path}" in printed
    assert f"removed the guard entry from {settings_path}" in printed
    assert old_parts(home) == {
        "claude links": ["my-skill"],
        "output styles": [],
        "hook script": False,
        "events": ["SessionEnd", "SessionStart", "Stop"],
    }
    assert json.loads(settings_path.read_text())["model"] == "sonnet"
    assert len(list((home / ".codex" / "skills").glob("*"))) == len(list((home / ".gemini" / "skills").glob("*"))) > 0
    install(home)
    assert "removed" not in capsys.readouterr().out


def select_output_style(home: Path, name: object) -> Path:
    """Name the output style `name` in the user settings file below `home`, and return the file."""
    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings: dict[str, object] = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    settings_path.write_text(json.dumps(settings | {"outputStyle": name}))
    return settings_path


def test_install_keeps_the_output_style_that_the_user_settings_name_when_it_removes_the_old_parts(
    home: Path, registered_checkout: RegisteredCheckout, capsys: pytest.CaptureFixture[str]
) -> None:
    install(home)
    settings_path = select_output_style(home, "plain-writing")
    style = home / ".claude" / "output-styles" / "plain-writing.md"
    text = style.read_bytes()
    style.write_text("the text of an earlier release")
    commit_settings(registered_checkout.folder, (registered_checkout.folder / ".claude" / "settings.json").read_text())
    capsys.readouterr()
    install(home)
    printed = capsys.readouterr().out
    assert old_parts(home)["output styles"] == ["plain-writing.md"]
    assert style.read_bytes() == text
    assert f"output style kept: the key outputStyle of {settings_path} names plain-writing\n" in printed
    assert f"removed: {style}" not in printed
    assert json.loads(settings_path.read_text())["outputStyle"] == "plain-writing"
    standards.remove_old_parts(home)
    assert old_parts(home)["output styles"] == []


@pytest.mark.parametrize(
    ("selected", "own_copy", "styles"),
    [
        ("plain-writing", None, ["plain-writing.md"]),
        ("yesmerge-reader", None, ["yesmerge-reader.md"]),
        ("plain-writing", "---\nname: plain-writing\n---\nmy text\n", ["mine.md"]),
        ("plain-writing", '---\nname: "plain-writing"\n---\nmy text\n', ["mine.md"]),
        ("plain-writing", "---\nname: plain-writing-2\n---\nmy text\n", ["mine.md", "plain-writing.md"]),
        ("plain-writing", "---\nname: mine\n---\nname: plain-writing\n", ["mine.md", "plain-writing.md"]),
        ("yesmerge:plain-writing", None, []),
        ("Explanatory", None, []),
        (None, None, []),
    ],
    ids=[
        "missing-file",
        "another-style",
        "own-copy",
        "own-copy-with-a-quoted-name",
        "own-file-of-another-name",
        "own-file-with-the-name-in-its-text",
        "style-of-the-plugin",
        "built-in-style",
        "no-name",
    ],
)
def test_install_without_old_parts_writes_the_selected_output_style_that_no_other_file_holds(  # noqa: PLR0913 -- the fixtures and the case
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    selected: str | None,
    own_copy: str | None,
    styles: list[str],
) -> None:
    monkeypatch.setenv("YESMERGE_DB", str(tmp_path / "missing.db"))
    select_output_style(home, selected)
    if own_copy is not None:
        own_file = home / ".claude" / "output-styles" / "mine.md"
        own_file.parent.mkdir()
        own_file.write_text(own_copy)
    install(home)
    assert old_parts(home)["output styles"] == styles


@only_on_posix
def test_install_keeps_the_selected_output_style_beside_a_link_to_it_a_broken_link_and_a_folder(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YESMERGE_DB", str(tmp_path / "missing.db"))
    select_output_style(home, "plain-writing")
    install(home)
    styles = home / ".claude" / "output-styles"
    (styles / "alias.md").symlink_to(styles / "plain-writing.md")
    (styles / "broken.md").symlink_to(styles / "missing.md")
    (styles / "folder.md").mkdir()
    install(home)
    assert (styles / "plain-writing.md").is_file()


def test_the_doctor_checks_the_selected_output_style_once_the_old_parts_are_gone(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(standards, "HOME", home)
    settings_path = select_output_style(home, "plain-writing")
    style = home / ".claude" / "output-styles" / "plain-writing.md"
    missing = f"warning: the installed file {style} is missing; `yesmerge standards install` writes it"
    assert missing in standards.warnings(keep_old_parts=False)
    settings_path.write_text('{"outputStyle": ')
    unreadable = [line for line in standards.warnings(keep_old_parts=False) if "is not a settings file" in line]
    assert len(unreadable) == 1


def test_install_without_a_registered_project_writes_no_old_part(  # noqa: PLR0913 -- the fixtures
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("YESMERGE_DB", str(tmp_path / "missing.db"))
    install(home)
    assert "old Claude Code parts kept" not in capsys.readouterr().out
    assert old_parts(home) == {
        "claude links": [],
        "output styles": [],
        "hook script": False,
        "events": ["SessionEnd", "SessionStart", "Stop"],
    }


@pytest.mark.parametrize(
    ("platform", "kept"),
    [("macos", False), ("linux", False), ("windows", True), ("wsl", True)],
)
def test_only_native_windows_and_wsl_keep_the_old_parts_while_every_registered_project_loads_the_plugin(  # noqa: PLR0913 -- the fixtures and the case
    registered_checkout: RegisteredCheckout,
    fake_plugin: FakePlugin,
    monkeypatch: pytest.MonkeyPatch,
    platform: Platform,
    kept: bool,
) -> None:
    commit_settings(registered_checkout.folder, (registered_checkout.folder / ".claude" / "settings.json").read_text())
    monkeypatch.setattr(standards, "current_platform", lambda: platform)
    assert standards.old_parts_reasons() == ([standards.platform_reason()] if kept else [])
    assert fake_plugin.reads == ([] if kept else [registered_checkout.folder])


@only_on_posix
def test_install_in_wsl_writes_the_old_parts_while_the_registered_project_loads_the_plugin(  # noqa: PLR0913 -- the fixtures
    tmp_path: Path,
    registered_checkout: RegisteredCheckout,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    commit_settings(registered_checkout.folder, (registered_checkout.folder / ".claude" / "settings.json").read_text())
    monkeypatch.setattr(standards, "current_platform", lambda: "wsl")
    home = tmp_path / "home"
    install(home)
    assert "old Claude Code parts kept: no check has shown that a WSL2 session" in capsys.readouterr().out
    kept = old_parts(home)
    assert kept["events"] == ["MessageDisplay", "PreToolUse", "SessionEnd", "SessionStart", "Stop"]
    assert kept["hook script"] is True
    assert kept["output styles"] == ["plain-writing.md", "yesmerge-reader.md", "yesmerge-standards.md"]


#: The events of the session entries that the install writes, in the order of the install.
SESSION_EVENTS: tuple[SessionHookEvent, ...] = ("SessionStart", "Stop", "SessionEnd")


@only_on_posix
def test_the_session_entries_of_wsl_are_written_once_checked_and_removed(  # noqa: PLR0913 -- the fixtures
    tmp_path: Path,
    registered_checkout: RegisteredCheckout,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    commit_settings(registered_checkout.folder, (registered_checkout.folder / ".claude" / "settings.json").read_text())
    monkeypatch.setattr(standards, "current_platform", lambda: "wsl")
    home = tmp_path / "home"
    settings_path = home / ".claude" / "settings.json"
    install(home)
    assert session_hooks_install.warnings(settings_path) == []
    capsys.readouterr()
    install(home)
    printed = capsys.readouterr().out
    assert all(f"the {event} entry is present in {settings_path}" in printed for event in SESSION_EVENTS)
    assert [len(json.loads(settings_path.read_text())["hooks"][event]) for event in SESSION_EVENTS] == [1, 1, 1]
    assert standards.old_parts(home)[-3:] == [f"the {event} entry of {settings_path}" for event in SESSION_EVENTS]
    standards.remove_old_parts(home)
    printed = capsys.readouterr().out
    assert all(f"removed the {event} entry from {settings_path}" in printed for event in SESSION_EVENTS)
    assert old_parts(home)["events"] == []
    assert session_hooks_install.warnings(settings_path) == [
        f"warning: {settings_path} lacks the {event} entry of YesMerge; `yesmerge standards install` adds it"
        for event in SESSION_EVENTS
    ]
    settings_path.write_text('{"hooks": ')
    [line] = session_hooks_install.warnings(settings_path)
    assert line.startswith(f"warning: {settings_path} is not a settings file")


def test_the_entries_of_every_platform_stay_at_each_install_and_go_at_the_uninstall(  # noqa: PLR0913 -- the fixtures
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The entries give the GitHub App, the check of the turn ends and the end of the lease to a session that
    starts outside the repository, which loads no plugin. So the install writes them also when no project needs
    the old Claude Code parts."""
    monkeypatch.setenv("YESMERGE_DB", str(tmp_path / "missing.db"))
    settings_path = home / ".claude" / "settings.json"
    install(home)
    printed = capsys.readouterr().out
    assert all(f"added the {event} entry to {settings_path}" in printed for event in SESSION_EVENTS)
    written = settings_path.read_text()
    assert json.loads(written) == {"hooks": {event: [{"hooks": [entry_hook(event)]}] for event in SESSION_EVENTS}}
    install(home)
    printed = capsys.readouterr().out
    assert all(f"the {event} entry is present in {settings_path}" in printed for event in SESSION_EVENTS)
    assert "removed" not in printed
    assert settings_path.read_text() == written
    assert standards.old_parts(home) == [f"the {event} entry of {settings_path}" for event in SESSION_EVENTS]
    standards.remove_old_parts(home)
    assert json.loads(settings_path.read_text()) == {}


#: The `[checks]` of a project that sets every command.
CHECKS = '[checks]\nprecommit = "lint"\ntests = "test"\ncoverage = "cover"\n'


def setup_check(checkout: Path, config_text: str = CHECKS) -> list[str]:
    (checkout / "yesmerge.toml").write_text(config_text)
    return project_instructions.setup_warnings(checkout, strict_project_config(checkout))


def test_a_project_as_init_writes_it_with_checks_gets_no_setup_warning(checkout: Path) -> None:
    assert setup_check(checkout) == []


def test_a_project_without_checks_gets_a_setup_warning(checkout: Path) -> None:
    assert setup_check(checkout, "") == [
        f"warning: {checkout / 'yesmerge.toml'} sets no [checks], so `yesmerge evidence run` refuses every PR of the "
        "project; write the commands precommit, tests and coverage in [checks], or none for a project without a "
        "precommit or a coverage command"
    ]


@pytest.mark.parametrize(
    ("precommit", "coverage", "lines"),
    [
        ("none", "cover", [project_instructions.NO_PRECOMMIT_LINE]),
        ("lint", "none", [project_instructions.NO_COVERAGE_LINE]),
        ("none", "none", [project_instructions.NO_PRECOMMIT_LINE, project_instructions.NO_COVERAGE_LINE]),
        ("None", "cover", []),
    ],
    ids=["precommit", "coverage", "both", "only-the-lowercase-word"],
)
def test_a_command_of_none_gets_a_setup_warning(  # noqa: PLR0913 -- pytest gives each fixture and parameter by its name
    checkout: Path, precommit: str, coverage: str, lines: list[str]
) -> None:
    config_text = f'[checks]\nprecommit = "{precommit}"\ntests = "test"\ncoverage = "{coverage}"\n'
    path = checkout / "yesmerge.toml"
    assert setup_check(checkout, config_text) == [line.format(path=path) for line in lines]


@pytest.mark.parametrize(
    ("settings", "named"),
    [
        (None, "no outputStyle"),
        ({"enabledPlugins": {PLUGIN_ID: True}}, "no outputStyle"),
        ({"outputStyle": "plain"}, 'the outputStyle "plain"'),
        ({"outputStyle": "yesmerge:yesmerge-reader"}, 'the outputStyle "yesmerge:yesmerge-reader"'),
    ],
    ids=["no-file", "no-key", "another-style", "the-reader-style"],
)
def test_settings_without_the_standards_style_get_a_setup_warning(
    checkout: Path, settings: dict[str, object] | None, named: str
) -> None:
    path = checkout / ".claude" / "settings.json"
    if settings is None:
        path.unlink()
    else:
        path.write_text(json.dumps(settings))
    assert setup_check(checkout) == [
        f"warning: {path} names {named}, so a session of the project gets the standards only when it follows the "
        'reading list of AGENTS.md; set "outputStyle": "yesmerge:yesmerge-standards" in the file'
    ]


def test_settings_that_are_no_settings_file_get_the_reason(checkout: Path) -> None:
    path = checkout / ".claude" / "settings.json"
    path.write_text("{")
    assert setup_check(checkout)[0].startswith(
        f"warning: the check of the output style failed: {path} is not a settings file: "
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("# Widget\n\n@AGENTS.md\n\nThe project's own rules.\n", []),
        ("@./AGENTS.md\n", []),
        *(
            (
                text,
                ["warning: {path} imports no AGENTS.md, so Claude Code reads no reading list; add the line @AGENTS.md"],
            )
            for text in ("# Widget\n\nThe project's own rules.\n", "    @AGENTS.md\n", "@docs/AGENTS.md\n")
        ),
        (None, ["warning: {checkout} has no CLAUDE.md, so Claude Code reads no AGENTS.md; `yesmerge init` writes it"]),
    ],
    ids=[
        "import-among-own-lines",
        "relative-import",
        "no-import",
        "indented-import",
        "import-of-another-file",
        "no-file",
    ],
)
def test_a_claude_md_without_the_import_gets_a_setup_warning(
    checkout: Path, text: str | None, expected: list[str]
) -> None:
    path = checkout / "CLAUDE.md"
    if text is None:
        path.unlink()
    else:
        path.write_text(text)
    assert setup_check(checkout) == [line.format(path=path, checkout=checkout) for line in expected]


@pytest.mark.parametrize("folder_at_claude_md", [False, True], ids=["claude-md-no-utf-8", "folder-at-claude-md"])
def test_files_that_cannot_be_read_give_the_reason_in_place_of_a_crash(
    checkout: Path, folder_at_claude_md: bool
) -> None:
    """A folder in place of the settings file, and a `CLAUDE.md` that is no UTF-8 or is a folder."""
    settings = checkout / ".claude" / "settings.json"
    settings.unlink()
    settings.mkdir()
    claude_instructions = checkout / "CLAUDE.md"
    if folder_at_claude_md:
        claude_instructions.unlink()
        claude_instructions.mkdir()
    else:
        claude_instructions.write_bytes(b"\xff@AGENTS.md\n")
    found = setup_check(checkout)
    assert [line.split(":", 2)[:2] for line in found] == [
        ["warning", " the check of the output style failed"],
        ["warning", " the check of the import of AGENTS.md failed"],
    ]


@only_on_posix
def test_a_claude_md_that_links_to_agents_md_gets_no_setup_warning(checkout: Path) -> None:
    (checkout / "CLAUDE.md").unlink()
    (checkout / "CLAUDE.md").symlink_to("AGENTS.md")
    assert setup_check(checkout) == []
