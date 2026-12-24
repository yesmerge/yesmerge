import json
from collections.abc import Callable
from pathlib import Path
from typing import get_args

import pytest
from conftest import FakeGithub, FakePlugin, MakeRepository, git

from yesmerge.cli import main, plugin_check, service
from yesmerge.cli.project import PROJECT_LABELS
from yesmerge.cli.project_instructions import NO_CHECKS_LINE
from yesmerge.config import MachineConfig
from yesmerge.models import ProjectSettings
from yesmerge.models.github import TIER_LABEL_PREFIX, Label
from yesmerge.models.tier_changes import Tier
from yesmerge.names import PLUGIN_ID
from yesmerge.store.connection import open_database, take_lock
from yesmerge.store.projects import project_settings

#: The maker of a repository whose primary checkout holds a valid `yesmerge.toml`.
MakeProject = Callable[[Path, str | None], Path]
VALID_CONFIG = '[project]\ndefault_branch = "main"\n[checks]\nprecommit = "lint"\ntests = "test"\ncoverage = "cover"\n'


#: No test of this module reaches GitHub.
pytestmark = pytest.mark.usefixtures("fake_github")


@pytest.fixture
def make_project(make_repository: MakeRepository) -> MakeProject:
    """A repository whose primary checkout holds a valid `yesmerge.toml` with `[checks]`, the output style
    in its settings file and the import of `AGENTS.md` in its `CLAUDE.md`, so that it gets no setup
    warning."""

    def make(folder: Path, origin_url: str | None) -> Path:
        checkout = make_repository(folder, origin_url)
        (checkout / "yesmerge.toml").write_text(VALID_CONFIG)
        (checkout / "CLAUDE.md").write_text("@AGENTS.md\n")
        (checkout / ".claude").mkdir()
        (checkout / ".claude" / "settings.json").write_text(json.dumps({"outputStyle": "yesmerge:yesmerge-standards"}))
        return checkout

    return make


def install_lines(checkout: Path) -> list[str]:
    """The lines of the plugin install in a checkout whose committed settings do not enable the plugin."""
    return [
        f"installed the plugin {PLUGIN_ID} in {checkout}",
        "commit .claude/settings.json, so that each worktree of the project enables the plugin",
    ]


@pytest.fixture
def widget(tmp_path: Path, make_project: MakeProject) -> Path:
    """The primary checkout of `acme/widget`, with a valid `yesmerge.toml`."""
    return make_project(tmp_path / "widget", "git@github.com:acme/widget.git")


def test_a_new_project_starts_with_the_starting_values_whatever_its_file_says(
    widget: Path, fake_github: FakeGithub
) -> None:
    """A teammate registers a project whose `yesmerge.toml` still turns the runner on, and starts no runner."""
    config = widget / "yesmerge.toml"
    config.write_text(
        f"{config.read_text()}\n[runner]\nenabled = true\nbacklog_auto_start = true\n[tiers]\nauto_daily_cap = 100\n"
    )
    assert main(["project", "add", str(widget)]) == 0
    with open_database() as connection:
        assert project_settings(connection, 1) == ProjectSettings(
            runner_enabled=False, backlog_auto_start=False, daily_cap=30
        )


def test_the_set_command_changes_only_the_named_values_and_prints_every_value(
    widget: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["project", "add", str(widget)]) == 0
    capsys.readouterr()
    assert main(["project", "set", "acme/widget", "--runner", "on", "--backlog", "on"]) == 0
    assert main(["project", "set", "acme/widget", "--backlog", "off", "--cap", "0"]) == 0
    assert main(["project", "list"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "acme/widget  runner: on, backlog auto-start: on, daily cap: 30",
        "acme/widget  runner: on, backlog auto-start: off, daily cap: 0",
        f"acme/widget  {widget}  runner: on, backlog auto-start: off, daily cap: 0",
    ]


def test_the_set_command_carries_the_values_of_the_file_into_a_row_from_before_the_settings(
    widget: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The row of acme/widget comes from before the migration of the settings, and its file turns the
    runner and the backlog on. A change of the cap keeps both switches as the file set them."""
    assert main(["project", "add", str(widget)]) == 0
    with open_database() as connection:
        connection.execute("UPDATE projects SET runner_enabled = NULL, backlog_auto_start = NULL, daily_cap = NULL")
    config = widget / "yesmerge.toml"
    config.write_text(f"{config.read_text()}\n[runner]\nenabled = true\nbacklog_auto_start = true\n")
    capsys.readouterr()
    assert main(["project", "set", "acme/widget", "--cap", "7"]) == 0
    assert capsys.readouterr().out == "acme/widget  runner: on, backlog auto-start: on, daily cap: 7\n"


def _move_away(checkout: Path) -> None:
    checkout.rename(checkout.with_name("gadget-moved"))


def _write_bytes_that_are_not_utf8(checkout: Path) -> None:
    (checkout / "yesmerge.toml").write_bytes(b'[project]\ndefault_branch = "\xff"\n')


@pytest.mark.parametrize(
    "spoil", [_move_away, _write_bytes_that_are_not_utf8], ids=["a-checkout-that-is-gone", "a-file-that-is-not-utf8"]
)
def test_the_list_prints_every_project_and_names_one_whose_values_cannot_be_read(  # noqa: PLR0913 -- three fixtures and one parameter, which one model would only rename
    widget: Path, make_project: MakeProject, capsys: pytest.CaptureFixture[str], spoil: Callable[[Path], None]
) -> None:
    """The row of acme/gadget comes from before the migration of the settings, and the carry cannot read
    its file. The list still prints acme/widget, and exits 1."""
    gadget = make_project(widget.parent / "gadget", "git@github.com:acme/gadget.git")
    assert main(["project", "add", str(widget)]) == 0
    assert main(["project", "add", str(gadget)]) == 0
    with open_database() as connection:
        connection.execute("UPDATE projects SET runner_enabled = NULL, backlog_auto_start = NULL WHERE id = 2")
    spoil(gadget)
    capsys.readouterr()
    assert main(["project", "list"]) == 1
    gadget_line, widget_line = sorted(capsys.readouterr().out.splitlines())
    assert gadget_line.startswith(f"acme/gadget  {gadget}  values unreadable: ")
    assert widget_line == f"acme/widget  {widget}  runner: off, backlog auto-start: off, daily cap: 30"


@pytest.mark.parametrize(
    ("arguments", "refusal"),
    [
        (["acme/widget"], "name at least one of --runner, --backlog and --cap"),
        (["acme/unknown", "--runner", "on"], "no project is registered for acme/unknown"),
    ],
    ids=["no-value", "an-unregistered-project"],
)
def test_the_set_command_refuses_a_change_and_keeps_every_value(  # noqa: PLR0913 -- two fixtures and two parameters, which one model would only rename
    widget: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], refusal: str
) -> None:
    assert main(["project", "add", str(widget)]) == 0
    assert main(["project", "set", *arguments]) == 1
    assert refusal in capsys.readouterr().err
    with open_database() as connection:
        assert project_settings(connection, 1) == ProjectSettings()


@pytest.mark.parametrize(
    "value",
    ["--runner=maybe", "--cap=-1", "--cap=10000"],
    ids=["no-on-or-off", "a-negative-cap", "a-cap-over-the-most"],
)
def test_the_set_command_refuses_a_flag_without_a_value_it_takes(widget: Path, value: str) -> None:
    with pytest.raises(SystemExit, match="2"):
        main(["project", "set", "acme/widget", value])


def test_the_first_add_creates_the_labels_and_a_second_add_changes_nothing(
    widget: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["project", "add", str(widget)]) == 0
    assert main(["project", "add", str(widget)]) == 0
    assert main(["project", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        *(f"created the label {TIER_LABEL_PREFIX}{tier} on acme/widget" for tier in get_args(Tier)),
        "created the label backlog on acme/widget",
        "created the label direction on acme/widget",
        "created the label escape on acme/widget",
        *install_lines(widget),
        f"registered: acme/widget at {widget}",
        *install_lines(widget),
        f"already registered: acme/widget at {widget}",
        f"acme/widget  {widget}  runner: off, backlog auto-start: off, daily cap: 30",
    ]
    assert fake_github.repository_labels["acme/widget"] == {label.name: label for label in PROJECT_LABELS}


def test_the_add_warns_of_each_missing_setup_part_and_registers_the_project_all_the_same(
    widget: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A project without `[checks]`, without the output style and without the import of `AGENTS.md`."""
    (widget / "yesmerge.toml").write_text('[project]\ndefault_branch = "main"\n')
    (widget / ".claude" / "settings.json").write_text(json.dumps({"outputStyle": "plain"}))
    (widget / "CLAUDE.md").write_text("The project's own instructions.\n")
    assert main(["project", "add", str(widget)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:3] == [
        NO_CHECKS_LINE.format(path=widget / "yesmerge.toml"),
        f'warning: {widget / ".claude" / "settings.json"} names the outputStyle "plain", so a session of the project '
        'gets the standards only when it follows the reading list of AGENTS.md; set "outputStyle": '
        '"yesmerge:yesmerge-standards" in the file',
        f"warning: {widget / 'CLAUDE.md'} imports no AGENTS.md, so Claude Code reads no reading list; add the line "
        "@AGENTS.md",
    ]
    assert lines[-1] == f"registered: acme/widget at {widget}"


def test_an_existing_label_gets_its_color_and_description_and_a_missing_one_is_created(
    widget: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    bug = Label(name="bug", color="D73A4A", description="Something isn't working")
    auto = Label(name="tier:auto", color="EDEDED", description="")
    fake_github.repository_labels["acme/widget"] = {"tier:auto": auto, "bug": bug}
    assert main(["project", "add", str(widget)]) == 0
    assert capsys.readouterr().out.splitlines()[: -1 - len(install_lines(widget))] == [
        "set the color and the description of tier:auto on acme/widget",
        "created the label tier:human on acme/widget",
        "created the label backlog on acme/widget",
        "created the label direction on acme/widget",
        "created the label escape on acme/widget",
    ]
    assert fake_github.repository_labels["acme/widget"] == {label.name: label for label in (*PROJECT_LABELS, bug)}


def test_the_row_and_the_labels_take_the_name_as_github_spells_it(
    widget: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.spellings["acme/widget"] = "Acme/Widget"
    assert main(["project", "add", str(widget)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"registered: Acme/Widget at {widget}"
    assert set(fake_github.repository_labels) == {"Acme/Widget"}


@pytest.mark.parametrize(
    ("config", "refusal"),
    [
        (None, "has no yesmerge.toml; `yesmerge init` writes a template"),
        ('[project]\ndefault_brnach = "main"\n', "yesmerge.toml is refused: project.default_brnach: Extra inputs"),
        ("[setup\n", "yesmerge.toml is not valid TOML"),
    ],
    ids=["missing", "unknown-key", "not-toml"],
)
def test_a_missing_or_invalid_config_is_refused_before_github_is_asked(  # noqa: PLR0913
    widget: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], config: str | None, refusal: str
) -> None:
    if config is None:
        (widget / "yesmerge.toml").unlink()
    else:
        (widget / "yesmerge.toml").write_text(config)
    assert main(["project", "add", str(widget)]) == 1
    assert refusal in capsys.readouterr().err
    assert fake_github.calls == []
    assert main(["project", "list"]) == 0
    assert capsys.readouterr().out == ""


def test_a_repository_gh_cannot_read_is_refused_and_nothing_is_written(
    widget: Path, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.unreadable_repositories.add("acme/widget")
    assert main(["project", "add", str(widget)]) == 1
    assert capsys.readouterr().err.startswith("yesmerge: `gh repo view acme/widget` exited 1")
    assert fake_github.repository_labels == {}
    assert main(["project", "list"]) == 0
    assert capsys.readouterr().out == ""


def test_a_linked_worktree_registers_its_primary_checkout(
    tmp_path: Path, make_project: MakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = make_project(tmp_path / "widget", "https://github.com/acme/widget")
    worktree = tmp_path / "worktrees" / "feature"
    git(checkout, "worktree", "add", "--quiet", "-b", "feature", str(worktree))
    assert main(["project", "add", str(worktree)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"registered: acme/widget at {checkout}"


def test_a_folder_without_an_origin_remote_is_refused_by_name(
    tmp_path: Path, make_project: MakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = make_project(tmp_path / "local-only", None)
    assert main(["project", "add", str(checkout)]) == 1
    assert capsys.readouterr().err.strip() == f"yesmerge: {checkout} has no origin remote"


def test_a_repository_registered_at_another_checkout_is_refused(
    tmp_path: Path, make_project: MakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    first = make_project(tmp_path / "widget", "git@github.com:acme/widget.git")
    second = make_project(tmp_path / "widget-copy", "git@github.com:acme/widget.git")
    assert main(["project", "add", str(first)]) == 0
    assert main(["project", "add", str(second)]) == 1
    assert capsys.readouterr().err.strip() == (
        f"yesmerge: acme/widget at {second} conflicts with the registered acme/widget at {first}"
    )


def test_a_refusal_names_every_conflicting_project(
    tmp_path: Path, make_project: MakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    widget = make_project(tmp_path / "widget", "git@github.com:acme/widget.git")
    gadget = make_project(tmp_path / "gadget", "git@github.com:acme/gadget.git")
    assert main(["project", "add", str(widget)]) == 0
    assert main(["project", "add", str(gadget)]) == 0
    git(gadget, "remote", "set-url", "origin", "git@github.com:acme/widget.git")
    assert main(["project", "add", str(gadget)]) == 1
    assert capsys.readouterr().err.strip() == (
        f"yesmerge: acme/widget at {gadget} conflicts with the registered "
        f"acme/gadget at {gadget}; acme/widget at {widget}"
    )


def test_a_checkout_registered_for_another_repository_is_refused(
    widget: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["project", "add", str(widget)]) == 0
    git(widget, "remote", "set-url", "origin", "git@github.com:acme/gadget.git")
    assert main(["project", "add", str(widget)]) == 1
    assert "conflicts" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("version", "ref"),
    [("0.1220.1", "#v0.1220.1"), ("0.1244.1.dev3+g1a2b3c4", "")],
    ids=["release", "checkout-build"],
)
def test_the_add_installs_the_plugin_of_the_program_s_release_tag_in_the_primary_checkout(  # noqa: PLR0913 -- the fixtures and the case
    widget: Path, fake_plugin: FakePlugin, monkeypatch: pytest.MonkeyPatch, version: str, ref: str
) -> None:
    """A program built from a checkout has no tag, so it gets the default branch of the home
    repository."""
    monkeypatch.setattr(plugin_check, "tool_version", lambda: version)
    assert main(["project", "add", str(widget)]) == 0
    assert fake_plugin.installs == [(f"{MachineConfig().supervisor.home_repository}{ref}", widget)]


def test_the_add_waits_for_a_pin_that_holds_the_move_lock(  # noqa: PLR0913 -- the fixtures and the case
    widget: Path, fake_plugin: FakePlugin, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pin removes the marketplace while it holds the lock, so an install meanwhile would find no
    marketplace, add it again at the tag, and leave the pin's next step to fail."""
    monkeypatch.setattr(plugin_check, "PIN_WAIT_SECONDS", 0.2)
    with service.MOVE_LOCK.open("a") as handle:
        take_lock(handle, 0)
        assert main(["project", "add", str(widget)]) == 1
    assert f"another run holds {service.MOVE_LOCK} after 0.2 s" in capsys.readouterr().err
    assert fake_plugin.installs == []


def test_a_checkout_whose_committed_settings_enable_the_plugin_gets_no_commit_line(
    widget: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (widget / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {PLUGIN_ID: True}, "outputStyle": "yesmerge:yesmerge-standards"})
    )
    git(widget, "add", ".claude/settings.json")
    git(widget, "commit", "--quiet", "-m", "Enable the plugin")
    assert main(["project", "add", str(widget)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert f"installed the plugin {PLUGIN_ID} in {widget}" in out
    assert "commit .claude/settings.json, so that each worktree of the project enables the plugin" not in out


def test_a_failed_plugin_install_registers_no_project(
    widget: Path, fake_plugin: FakePlugin, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_plugin.error = "`claude plugin marketplace add yesmerge/yesmerge` exited 1: Repository not found"
    assert main(["project", "add", str(widget)]) == 1
    assert capsys.readouterr().err.strip() == f"yesmerge: {fake_plugin.error}"
    assert main(["project", "list"]) == 0
    assert capsys.readouterr().out == ""
