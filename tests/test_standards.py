"""`yesmerge standards install` and the doctor's warnings about the installed files."""

import hashlib
import json
import re
import tomllib
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import path_without
from platform_marks import only_on_posix

from yesmerge.cli import main, session_hooks_install, standards
from yesmerge.names import PLUGIN_ID, TOOL_NAME
from yesmerge.origins import agent_clis

PACKAGE = Path(standards.__file__).parent.parent
REPOSITORY_FOLDER = Path(__file__).parents[1]
INIT_SETTINGS_TEMPLATE = PACKAGE / "project" / "templates" / "claude_settings.json"
STANDARD_NAMES = ("coding-standards.md", "cycle-standards.md", "writing-standards.md")
#: Each output style, and the standards its text holds in reading order.
OUTPUT_STYLE_STANDARDS = {
    "plain-writing": ("writing-standards.md",),
    "yesmerge-standards": ("cycle-standards.md", "writing-standards.md", "coding-standards.md"),
    "yesmerge-reader": ("writing-standards.md", "coding-standards.md"),
}
#: The home folder of each tool whose skills folder the install links each skill into.
SKILL_TOOLS = (".claude", ".codex", ".gemini")
#: The start that `readlink` gives the target of a link on Windows, before the drive.
WINDOWS_LONG_PATH_PREFIX = "\\\\?\\"
SKILL_NAMES = (
    "clean-code-review",
    "direction-check",
    "end-to-end-verification",
    "escape-line",
    "independent-review",
    "messages-to-the-human",
    "needs-me",
    "production-check-issue",
    "writing-design-specs",
    "writing-instructions",
)
#: The rule *Few parameters* of the coding standard, and the number of parameters that the rule allows.
FEW_PARAMETERS_RULE = re.compile(r"\*\*Few parameters\*\*: Give each function at most (\d+) parameters\.")
#: The terms that name a path, a service or an old command of a project, which no skill and no
#: standard of YesMerge names.
PROJECT_TERMS = (
    ".agent/",
    ".agents/",
    "docs/superpowers",
    "docs/dev_metrics",
    "Loki",
    "scripts.dev_db",
    "origin/master",
    "merge_gate",
    "next --run",
)
#: The SHA-256 digest of the lowercase name of each of the human's two private projects and of one
#: app of the first, with the name's length. No skill and no standard names either project or the app.
#: The digests keep the names out of the tests.
PRIVATE_PROJECT_DIGESTS = {
    "7735d15bbefb7d4beded6f19fe51200d85b028b39753ca5f3413ec70669fc36f": 8,
    "1581ed51d4dbedb5d9a9bc9af96810b4e25f73e6a526ec23eafa3a3d197288cb": 6,
    "d861b793bd778173a81096046c5d62b1b174bc2de90bd27d611d7db8f0b0d238": 12,
}


#: The reason that keeps the old Claude Code parts in the tests of this module.
KEEPING_REASON = f"acme/widget does not enable {PLUGIN_ID}"


@pytest.fixture(autouse=True)
def keeping_old_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A registered project that does not enable the plugin, so that the install writes the old Claude
    Code parts. The tests of their removal stand in `test_project_instructions.py`."""
    monkeypatch.setattr(standards, "old_parts_reasons", lambda: [KEEPING_REASON])


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """The home folder that the autouse fixture `temporary_state` gives the install."""
    return tmp_path / "home"


@pytest.fixture
def installed(home: Path) -> Path:
    return home / ".local" / "share" / "yesmerge"


@pytest.fixture
def package_skills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A package that holds two skills. The second skill holds a file in a folder of its own."""
    skills = tmp_path / "package-skills"
    for path, text in {
        "debugging/SKILL.md": "how to debug\n",
        "independent-review/SKILL.md": "how to review\n",
        "independent-review/data/RUBRIC.md": "the scores\n",
    }.items():
        (skills / path).parent.mkdir(parents=True, exist_ok=True)
        (skills / path).write_text(text, encoding="utf-8")
    monkeypatch.setattr(standards, "PACKAGE_SKILLS", skills)
    return skills


def link_target(link: Path) -> Path:
    """The target of `link`, without the long path prefix that `readlink` gives it on Windows."""
    return Path(str(link.readlink()).removeprefix(WINDOWS_LONG_PATH_PREFIX))


def files_under(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def test_install_writes_the_standards_the_skills_the_hook_and_the_output_styles(home: Path, installed: Path) -> None:
    assert main(["standards", "install"]) == 0
    assert files_under(installed) == {
        **{name: (PACKAGE / "standards" / name).read_text(encoding="utf-8") for name in STANDARD_NAMES},
        **{
            path.relative_to(installed).as_posix(): content.decode()
            for path, content in standards.skill_files(home).items()
        },
        "hooks/message_display_hook.sh": (PACKAGE / "hooks" / "message_display_hook.sh").read_text(encoding="utf-8"),
    }
    assert sorted(path.name for path in (home / ".claude" / "skills").iterdir()) == list(SKILL_NAMES)
    for name, standard_names in OUTPUT_STYLE_STANDARDS.items():
        output_style = (home / ".claude" / "output-styles" / f"{name}.md").read_text(encoding="utf-8")
        front_matter, text = output_style.split("---\n\n", 1)
        assert front_matter.splitlines()[:2] == ["---", f"name: {name}"]
        assert re.fullmatch(r"description: [^\n]+", front_matter.splitlines()[2])
        assert front_matter.splitlines()[3:] == ["keep-coding-instructions: true"]
        assert text == "\n".join(
            (PACKAGE / "standards" / standard).read_text(encoding="utf-8") for standard in standard_names
        )


def test_install_of_a_package_without_skills_creates_no_link(  # noqa: PLR0913
    tmp_path: Path, home: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(standards, "PACKAGE_SKILLS", tmp_path / "package-without-skills")
    assert main(["standards", "install"]) == 0
    assert not (installed / "skills").exists()
    for tool in SKILL_TOOLS:
        assert not (home / tool / "skills").exists()


def test_install_writes_into_the_folder_that_the_home_option_names(tmp_path: Path, home: Path) -> None:
    other_home = tmp_path / "other-home"
    assert main(["standards", "install", "--home", str(other_home)]) == 0
    assert sorted(path.name for path in (other_home / ".local" / "share" / "yesmerge").glob("*.md")) == list(
        STANDARD_NAMES
    )
    assert not home.exists()


@pytest.mark.usefixtures("package_skills")
def test_install_writes_each_skill_folder_and_links_it_for_each_tool(
    home: Path, installed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["standards", "install"]) == 0
    assert files_under(installed / "skills") == {
        "debugging/SKILL.md": "how to debug\n",
        "independent-review/SKILL.md": "how to review\n",
        "independent-review/data/RUBRIC.md": "the scores\n",
    }
    for tool in SKILL_TOOLS:
        for skill in ("debugging", "independent-review"):
            link = home / tool / "skills" / skill
            assert link.is_symlink() or link.is_junction()
            assert link_target(link) == installed / "skills" / skill
            assert (link / "SKILL.md").is_file()
    printed = capsys.readouterr().out.splitlines()
    assert f"wrote: {installed / 'skills.new' / 'debugging' / 'SKILL.md'}" in printed
    assert f"moved: {installed / 'skills.new'} to {installed / 'skills'}" in printed
    for tool in SKILL_TOOLS:
        assert f"linked: {home / tool / 'skills' / 'debugging'}" in printed


@pytest.mark.usefixtures("package_skills")
def test_a_failed_write_of_the_skills_leaves_the_installed_skills_as_they_were(
    home: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["standards", "install"]) == 0
    before = files_under(installed / "skills")
    write_bytes = Path.write_bytes

    def write_failing_on_the_skills(path: Path, data: bytes) -> int:
        if {"skills", "skills.new"} & set(path.parts):
            raise OSError("the disk is full")
        return write_bytes(path, data)

    monkeypatch.setattr(Path, "write_bytes", write_failing_on_the_skills)
    with pytest.raises(OSError, match="the disk is full"):
        main(["standards", "install"])
    assert files_under(installed / "skills") == before
    assert (home / ".claude" / "skills" / "debugging" / "SKILL.md").read_text(encoding="utf-8") == "how to debug\n"


@only_on_posix  # Windows renames no link over a junction, so the install removes the old link there first.
@pytest.mark.usefixtures("package_skills")
def test_a_second_install_replaces_each_skill_link_without_removing_it(
    home: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["standards", "install"]) == 0
    links = {home / tool / "skills" / skill for tool in SKILL_TOOLS for skill in ("debugging", "independent-review")}
    unlink = Path.unlink

    def unlink_refusing_a_skill_link(path: Path, missing_ok: bool = False) -> None:
        if path in links:
            raise AssertionError(f"the install removed the link {path}")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink_refusing_a_skill_link)
    assert main(["standards", "install"]) == 0
    for link in links:
        assert link_target(link) == installed / "skills" / link.name


@pytest.mark.usefixtures("package_skills")
def test_an_install_on_windows_links_each_skill_by_a_junction_and_removes_the_old_link_before_the_rename(
    home: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """macOS has no junction, so the fake `mklink` makes a symbolic link in its place. Windows renames
    no new link over a junction, so the install removes the old link first."""
    made: list[list[str]] = []

    def mklink(command: list[str], _timeout: float) -> str:
        made.append(command[:4])
        Path(command[4]).symlink_to(command[5], target_is_directory=True)
        return ""

    monkeypatch.setattr(standards, "current_platform", lambda: "windows")
    monkeypatch.setattr(standards, "run", mklink)
    assert main(["standards", "install"]) == 0
    assert main(["standards", "install"]) == 0
    assert made == [["cmd", "/c", "mklink", "/J"]] * 2 * len(SKILL_TOOLS) * 2
    for tool in SKILL_TOOLS:
        assert link_target(home / tool / "skills" / "debugging") == installed / "skills" / "debugging"


@pytest.mark.usefixtures("package_skills")
def test_a_link_whose_target_holds_the_long_path_prefix_of_windows_points_into_the_installed_folder(
    home: Path, installed: Path
) -> None:
    link = home / ".claude" / "skills" / "debugging"
    link.parent.mkdir(parents=True)
    link.symlink_to(f"\\\\?\\{installed / 'skills' / 'debugging'}")
    assert main(["standards", "install"]) == 0
    assert link_target(link) == installed / "skills" / "debugging"


def test_the_init_template_turns_the_powershell_tool_off() -> None:
    """The guard reads only bash, so a new project keeps the PowerShell tool of Windows off."""
    assert json.loads(INIT_SETTINGS_TEMPLATE.read_text(encoding="utf-8"))["env"] == {
        "CLAUDE_CODE_USE_POWERSHELL_TOOL": "0"
    }


@pytest.mark.usefixtures("package_skills")
def test_install_removes_the_leftovers_of_an_interrupted_install(home: Path, installed: Path) -> None:
    for leftover in ("skills.new", "skills.old"):
        (installed / leftover / "debugging").mkdir(parents=True)
        (installed / leftover / "debugging" / "stale.md").write_text(
            "a file of an interrupted install\n", encoding="utf-8"
        )
    leftover_link = home / ".claude" / "skills" / ".debugging.new"
    leftover_link.parent.mkdir(parents=True)
    leftover_link.symlink_to(installed / "skills" / "debugging")
    assert main(["standards", "install"]) == 0
    assert sorted(path.name for path in installed.iterdir() if path.name.startswith("skills")) == ["skills"]
    assert "debugging/stale.md" not in files_under(installed / "skills")
    assert sorted(path.name for path in leftover_link.parent.iterdir()) == ["debugging", "independent-review"]


@pytest.mark.usefixtures("package_skills")
def test_install_below_a_relative_home_links_each_skill_and_runs_a_second_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["standards", "install", "--home", "relative-home"]) == 0
    for tool in SKILL_TOOLS:
        assert (tmp_path / "relative-home" / tool / "skills" / "debugging" / "SKILL.md").read_text(
            encoding="utf-8"
        ) == "how to debug\n"
    assert main(["standards", "install", "--home", "relative-home"]) == 0


@pytest.mark.usefixtures("package_skills")
def test_a_second_install_replaces_each_file_and_each_link(home: Path, installed: Path) -> None:
    assert main(["standards", "install"]) == 0
    first = files_under(home)
    (installed / "cycle-standards.md").write_text("changed by hand\n", encoding="utf-8")
    (installed / "skills" / "debugging" / "stale.md").write_text("a file of an older release\n", encoding="utf-8")
    (home / ".claude" / "output-styles" / "plain-writing.md").write_text("changed by hand\n", encoding="utf-8")
    link = home / ".claude" / "skills" / "debugging"
    link.unlink()
    link.symlink_to(installed / "skills" / "independent-review")
    assert main(["standards", "install"]) == 0
    assert files_under(home) == first
    assert link_target(link) == installed / "skills" / "debugging"


@pytest.mark.usefixtures("package_skills")
def test_install_replaces_a_link_at_the_path_of_a_skill_that_points_into_the_installed_folder(
    home: Path, installed: Path
) -> None:
    link = home / ".claude" / "skills" / "debugging"
    link.parent.mkdir(parents=True)
    link.symlink_to(installed / "hooks")
    assert main(["standards", "install"]) == 0
    assert link_target(link) == installed / "skills" / "debugging"


@pytest.mark.usefixtures("package_skills")
def test_install_removes_the_folder_and_the_links_of_a_skill_that_the_package_lacks(  # noqa: PLR0913
    tmp_path: Path, home: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["standards", "install"]) == 0
    own_skill = home / ".claude" / "skills" / "the-humans-own-skill"
    own_skill.mkdir()
    link_out = home / ".codex" / "skills" / "linked-by-the-human"
    link_out.symlink_to(tmp_path)
    link_to_the_hooks = home / ".codex" / "skills" / "linked-to-the-hooks"
    link_to_the_hooks.symlink_to(installed / "hooks")
    one_skill = tmp_path / "package-of-one-skill"
    (one_skill / "debugging").mkdir(parents=True)
    (one_skill / "debugging" / "SKILL.md").write_text("how to debug\n", encoding="utf-8")
    monkeypatch.setattr(standards, "PACKAGE_SKILLS", one_skill)
    assert main(["standards", "install"]) == 0
    assert files_under(installed / "skills") == {"debugging/SKILL.md": "how to debug\n"}
    assert sorted(path.name for path in (home / ".claude" / "skills").iterdir()) == [
        "debugging",
        "the-humans-own-skill",
    ]
    assert sorted(path.name for path in (home / ".codex" / "skills").iterdir()) == [
        "debugging",
        "linked-by-the-human",
        "linked-to-the-hooks",
    ]
    assert link_target(link_out) == tmp_path
    monkeypatch.setattr(standards, "PACKAGE_SKILLS", tmp_path / "package-without-skills")
    assert main(["standards", "install"]) == 0
    assert not (installed / "skills").exists()
    assert [path.name for path in (home / ".claude" / "skills").iterdir()] == ["the-humans-own-skill"]
    assert sorted(path.name for path in (home / ".codex" / "skills").iterdir()) == [
        "linked-by-the-human",
        "linked-to-the-hooks",
    ]
    assert link_target(link_to_the_hooks) == installed / "hooks"


def _a_folder(path: Path, outside: Path) -> None:
    path.mkdir(parents=True)


def _a_file(path: Path, outside: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_text("the human's own skill\n", encoding="utf-8")


def _a_link_out_of_the_installed_folder(path: Path, outside: Path) -> None:
    path.parent.mkdir(parents=True)
    path.symlink_to(outside)


def _a_link_that_leaves_the_installed_folder(path: Path, outside: Path) -> None:
    path.parent.mkdir(parents=True)
    path.symlink_to(path.parent.parent.parent / ".local" / "share" / "yesmerge" / ".." / "elsewhere")


@pytest.mark.usefixtures("package_skills")
@pytest.mark.parametrize(
    "make_foreign_path",
    [_a_folder, _a_file, _a_link_out_of_the_installed_folder, _a_link_that_leaves_the_installed_folder],
)
@pytest.mark.parametrize("tool", SKILL_TOOLS)
def test_install_refuses_a_skill_path_that_is_not_its_own_link_and_writes_nothing(  # noqa: PLR0913
    tmp_path: Path,
    home: Path,
    tool: str,
    make_foreign_path: Callable[[Path, Path], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    foreign = home / tool / "skills" / "debugging"
    make_foreign_path(foreign, tmp_path)
    before = files_under(home)
    assert main(["standards", "install"]) == 1
    assert str(foreign) in capsys.readouterr().err
    assert files_under(home) == before
    assert not (home / ".local").exists()


@pytest.mark.usefixtures("package_skills")
def test_install_names_every_refused_path(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    refused = [home / ".claude" / "skills" / "debugging", home / ".codex" / "skills" / "independent-review"]
    for path in refused:
        path.mkdir(parents=True)
    assert main(["standards", "install"]) == 1
    error = capsys.readouterr().err
    assert all(str(path) in error for path in refused)


def message_display_commands(settings_path: Path) -> list[str]:
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    return [hook["command"] for group in settings["hooks"]["MessageDisplay"] for hook in group["hooks"]]


def test_install_adds_the_message_display_entry_and_keeps_every_other_key(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Under WSL2 the install also adds a Stop entry of its own, so the test runs on a platform whose
    # sessions load the plugin's hooks.
    monkeypatch.setattr(session_hooks_install, "current_platform", lambda: "macos")
    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    other_hook = {"hooks": [{"type": "command", "command": "stop-sound.sh"}]}
    settings_path.write_text(json.dumps({"model": "sonnet", "hooks": {"Stop": [other_hook]}}), encoding="utf-8")
    assert main(["standards", "install"]) == 0
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings["model"] == "sonnet"
    assert settings["hooks"]["Stop"] == [other_hook]
    assert settings["hooks"]["MessageDisplay"] == [
        {"hooks": [{"type": "command", "command": standards.MESSAGE_DISPLAY_COMMAND, "timeout": 10}]}
    ]
    assert main(["standards", "install"]) == 0
    assert message_display_commands(settings_path) == [standards.MESSAGE_DISPLAY_COMMAND]


def test_install_keeps_a_message_display_entry_that_runs_the_command_already(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_text = json.dumps(
        {"hooks": {"MessageDisplay": [{"hooks": [{"type": "command", "command": standards.MESSAGE_DISPLAY_COMMAND}]}]}}
    )
    settings_path.write_text(settings_text, encoding="utf-8")
    assert main(["standards", "install"]) == 0
    assert (
        json.loads(settings_path.read_text(encoding="utf-8"))["hooks"]["MessageDisplay"]
        == json.loads(settings_text)["hooks"]["MessageDisplay"]
    )
    assert f"the MessageDisplay entry is present in {settings_path}" in capsys.readouterr().out


@pytest.mark.parametrize(
    "other_hook",
    [
        {"command": standards.MESSAGE_DISPLAY_COMMAND},
        {"type": "command", "command": "stop-sound.sh"},
    ],
    ids=["without-a-type", "another-script"],
)
def test_install_adds_the_entry_beside_a_hook_that_runs_no_message_display_script(
    home: Path, other_hook: dict[str, str]
) -> None:
    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(json.dumps({"hooks": {"MessageDisplay": [{"hooks": [other_hook]}]}}), encoding="utf-8")
    assert main(["standards", "install"]) == 0
    assert message_display_commands(settings_path) == [other_hook["command"], standards.MESSAGE_DISPLAY_COMMAND]


def test_install_rewrites_the_first_message_display_hook_and_removes_the_others(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Claude Code runs two different commands of the hook twice. The install finds a hook by the file
    name of its script in any folder, so it also moves the hook of an older folder."""
    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    first_hook = {
        "type": "command",
        "command": "/bin/sh ~/.local/share/an-older-folder/hooks/message_display_hook.sh",
        "timeout": 7,
    }
    other_hook = {"type": "command", "command": "stop-sound.sh"}
    entries = [
        {"hooks": [first_hook]},
        {"hooks": [{"type": "command", "command": "sh $HOME/.local/share/yesmerge/hooks/message_display_hook.sh"}]},
        {"hooks": [other_hook, {"type": "command", "command": standards.MESSAGE_DISPLAY_COMMAND}]},
    ]
    settings_path.write_text(json.dumps({"hooks": {"MessageDisplay": entries}}), encoding="utf-8")
    assert main(["standards", "install"]) == 0
    assert json.loads(settings_path.read_text(encoding="utf-8"))["hooks"]["MessageDisplay"] == [
        {"hooks": [first_hook | {"command": standards.MESSAGE_DISPLAY_COMMAND}]},
        {"hooks": [other_hook]},
    ]
    assert f"rewrote the MessageDisplay entry in {settings_path}" in capsys.readouterr().out


def test_install_writes_the_file_that_a_linked_settings_file_points_at(tmp_path: Path, home: Path) -> None:
    target = tmp_path / "dotfiles" / "settings.json"
    target.parent.mkdir()
    target.write_text('{"model": "sonnet"}', encoding="utf-8")
    link = home / ".claude" / "settings.json"
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    assert main(["standards", "install"]) == 0
    assert link_target(link) == target
    assert message_display_commands(target) == [standards.MESSAGE_DISPLAY_COMMAND]


@pytest.mark.parametrize("settings_bytes", [b'{"hooks": ', b'{"model": "\xff"}'])
def test_install_refuses_a_user_settings_file_that_is_not_settings_and_writes_nothing(
    home: Path, settings_bytes: bytes, capsys: pytest.CaptureFixture[str]
) -> None:
    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_bytes(settings_bytes)
    assert main(["standards", "install"]) == 1
    assert f"{settings_path} is not a settings file" in capsys.readouterr().err
    assert not (home / ".local").exists()


#: The keys of the init template that enable the plugin and name its output style.
PLUGIN_KEYS = {"enabledPlugins": {PLUGIN_ID: True}, "outputStyle": f"{TOOL_NAME}:yesmerge-standards"}


def test_the_settings_file_of_init_enables_the_plugin_names_its_output_style_and_holds_no_hook() -> None:
    template = json.loads(INIT_SETTINGS_TEMPLATE.read_text(encoding="utf-8"))
    assert template.items() >= PLUGIN_KEYS.items()
    assert "hooks" not in template


def test_the_settings_file_of_yesmerge_itself_enables_the_plugin_and_holds_no_hook() -> None:
    repository_settings = json.loads((REPOSITORY_FOLDER / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert repository_settings.items() >= PLUGIN_KEYS.items()
    assert "hooks" not in repository_settings


def test_a_split_backlog_issue_becomes_the_parent_and_leaves_the_label_to_the_filing() -> None:
    standard = (PACKAGE / "standards" / "cycle-standards.md").read_text(encoding="utf-8")
    section = standard.split("## Working a backlog issue")[1].split("\n## A. Setup")[0]
    assert "split issue n as *Splitting a goal* says." in " ".join(section.split())
    assert "`yesmerge backlog split <the file> --parent <the goal's issue>" in section
    assert "--remove-label backlog" not in section


def test_the_temporary_file_rule_and_the_read_again_rule_reach_every_session_outside_the_backlog_section() -> None:
    standard = (PACKAGE / "standards" / "cycle-standards.md").read_text(encoding="utf-8")
    before_tiers = standard.split("## Task tiers")[0]
    stage_f = standard.split("## F. Human review")[1].split("\n## ")[0]
    before_tiers_one_line = " ".join(before_tiers.split())
    assert (
        "Write a temporary file into the temporary folder that your system prompt names. When your system prompt"
        " names no such folder, write the file into a new folder that `mktemp -d` prints." in before_tiers_one_line
    )
    assert "Read again every comment of the task's issue and of the PR." in stage_f


def standard_and_skill_texts(home: Path) -> dict[Path, str]:
    """The text of each standard and of each installed skill file, by its path."""
    texts = {
        **{path: path.read_text(encoding="utf-8") for path in sorted((PACKAGE / "standards").glob("*.md"))},
        **{path: content.decode() for path, content in standards.skill_files(home).items()},
    }
    assert len(texts) >= len(STANDARD_NAMES)
    return texts


@pytest.mark.parametrize("term", PROJECT_TERMS)
def test_no_standard_and_no_skill_names_a_project(home: Path, term: str) -> None:
    texts = standard_and_skill_texts(home)
    assert [path.name for path, text in texts.items() if term.lower() in text.lower()] == []


def test_no_standard_and_no_skill_names_a_private_project_of_the_human(home: Path) -> None:
    def digests(text: str) -> set[str]:
        """The digest of each lowercase piece of `text` as long as a private name."""
        lowered = text.lower()
        lengths = set(PRIVATE_PROJECT_DIGESTS.values())
        pieces = {lowered[start : start + length] for length in lengths for start in range(len(lowered))}
        return {hashlib.sha256(piece.encode()).hexdigest() for piece in pieces}

    texts = standard_and_skill_texts(home)
    assert [path.name for path, text in texts.items() if digests(text) & PRIVATE_PROJECT_DIGESTS.keys()] == []


def test_the_linter_allows_as_many_parameters_as_the_coding_standard() -> None:
    standard = (PACKAGE / "standards" / "coding-standards.md").read_text(encoding="utf-8")
    rule = FEW_PARAMETERS_RULE.search(standard)
    assert rule is not None
    settings = tomllib.loads((REPOSITORY_FOLDER / "pyproject.toml").read_text(encoding="utf-8"))
    linter = settings["tool"]["ruff"]["lint"]
    assert "PLR0913" in linter["select"]
    assert linter["pylint"]["max-args"] == int(rule.group(1))


@pytest.mark.usefixtures("package_skills")
def test_install_links_no_skill_for_a_cli_that_the_path_does_not_find(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Claude Code gets its links on every machine, and Codex and `agy` only when the PATH finds them."""
    monkeypatch.setattr(agent_clis, "on_the_path", path_without("codex", "agy"))
    assert main(["standards", "install"]) == 0
    assert sorted(path.name for path in (home / ".claude" / "skills").iterdir()) == ["debugging", "independent-review"]
    assert not (home / ".codex").exists()
    assert not (home / ".gemini").exists()
    output = capsys.readouterr().out.splitlines()
    assert [line for line in output if line.startswith("skipped: ")] == [
        f"skipped: the links in {home / '.codex' / 'skills'}, because the PATH does not find `codex`; "
        "after you install `codex`, run `yesmerge standards install` again",
        f"skipped: the links in {home / '.gemini' / 'skills'}, because the PATH does not find `agy`; "
        "after you install `agy`, run `yesmerge standards install` again",
    ]
    assert output[-1] == "next: run `yesmerge doctor`, which checks the programs and the sign-ins that YesMerge needs"


@pytest.mark.usefixtures("package_skills")
def test_install_keeps_the_links_of_a_cli_that_the_path_does_not_find(  # noqa: PLR0913 -- pytest passes each fixture and each parametrized value as a parameter of its own
    tmp_path: Path, home: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The PATH of the install can lack a CLI that the PATH of a reviewer run finds. A link of a skill
    that the package lacks still goes."""
    assert main(["standards", "install"]) == 0
    monkeypatch.setattr(agent_clis, "on_the_path", path_without("codex"))
    one_skill = tmp_path / "package-of-one-skill"
    (one_skill / "debugging").mkdir(parents=True)
    (one_skill / "debugging" / "SKILL.md").write_text("how to debug\n", encoding="utf-8")
    monkeypatch.setattr(standards, "PACKAGE_SKILLS", one_skill)
    assert main(["standards", "install"]) == 0
    [kept] = (home / ".codex" / "skills").iterdir()
    assert link_target(kept) == installed / "skills" / "debugging"
