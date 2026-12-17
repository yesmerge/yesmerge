import json
from collections.abc import Callable
from pathlib import Path
from typing import get_args

import pytest
from conftest import FakeGithub, FakePlugin, MakeRepository, git

from yesmerge.cli import main
from yesmerge.cli.project import PROJECT_LABELS
from yesmerge.config import MachineConfig
from yesmerge.models.github import TIER_LABEL_PREFIX, Label
from yesmerge.models.tier_changes import Tier
from yesmerge.names import PLUGIN_ID

#: The maker of a repository whose primary checkout holds a valid `yesmerge.toml`.
MakeProject = Callable[[Path, str | None], Path]
VALID_CONFIG = '[project]\ndefault_branch = "main"\n'


#: No test of this module reaches GitHub.
pytestmark = pytest.mark.usefixtures("fake_github")


@pytest.fixture
def make_project(make_repository: MakeRepository) -> MakeProject:
    """A repository whose primary checkout holds a valid `yesmerge.toml`."""

    def make(folder: Path, origin_url: str | None) -> Path:
        checkout = make_repository(folder, origin_url)
        (checkout / "yesmerge.toml").write_text(VALID_CONFIG)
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
        f"acme/widget  {widget}",
    ]
    assert fake_github.repository_labels["acme/widget"] == {label.name: label for label in PROJECT_LABELS}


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


def test_the_add_installs_the_plugin_from_the_home_repository_in_the_primary_checkout(
    widget: Path, fake_plugin: FakePlugin
) -> None:
    assert main(["project", "add", str(widget)]) == 0
    assert fake_plugin.installs == [(MachineConfig().supervisor.home_repository, widget)]


def test_a_checkout_whose_committed_settings_enable_the_plugin_gets_no_commit_line(
    widget: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (widget / ".claude").mkdir()
    (widget / ".claude" / "settings.json").write_text(json.dumps({"enabledPlugins": {PLUGIN_ID: True}}))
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
