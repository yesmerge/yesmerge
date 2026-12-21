"""`yesmerge project worktrees-entry`: the human adds the worktrees folder of a project to the user
settings of Claude Code without an edit of the file by hand."""

import json
from pathlib import Path

import pytest
from conftest import MakeRepository

from yesmerge.cli import main
from yesmerge.cli.lease import SESSION_MARKER_VARIABLE


@pytest.fixture
def checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    folder = make_repository(tmp_path / "widget", "git@github.com:acme/widget.git")
    (folder / "yesmerge.toml").write_text("")
    return folder


def done_line(checkout: Path, capsys: pytest.CaptureFixture[str]) -> str:
    """The line of the setup step of the worktrees folder that `yesmerge doctor --project` prints."""
    assert main(["doctor", "--project", str(checkout)]) == 0
    return next(line for line in capsys.readouterr().out.splitlines() if "the worktrees folder in" in line)


def test_worktrees_entry_adds_the_folder_and_keeps_every_other_key(
    checkout: Path, user_settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_settings.parent.mkdir(parents=True)
    hooks = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "yesmerge hook guard"}]}]}
    user_settings.write_text(
        json.dumps({"hooks": hooks, "permissions": {"allow": ["Bash(ls)"], "additionalDirectories": ["~/other"]}})
    )
    assert done_line(checkout, capsys).startswith("5. missing:")
    worktrees = str(checkout.parent.resolve() / "widget-worktrees")
    assert main(["project", "worktrees-entry", str(checkout)]) == 0
    assert capsys.readouterr().out.startswith(f"added {json.dumps(worktrees)} to permissions.additionalDirectories")
    assert json.loads(user_settings.read_text()) == {
        "hooks": hooks,
        "permissions": {"allow": ["Bash(ls)"], "additionalDirectories": ["~/other", worktrees]},
    }
    assert done_line(checkout, capsys).startswith("5. done:")


def test_worktrees_entry_writes_a_missing_settings_file(checkout: Path, user_settings: Path) -> None:
    assert main(["project", "worktrees-entry", str(checkout)]) == 0
    worktrees = str(checkout.parent.resolve() / "widget-worktrees")
    assert json.loads(user_settings.read_text()) == {"permissions": {"additionalDirectories": [worktrees]}}


def test_worktrees_entry_leaves_settings_that_already_hold_the_folder(
    checkout: Path, user_settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_settings.parent.mkdir(parents=True)
    text = json.dumps({"permissions": {"additionalDirectories": [str(checkout.parent)]}})
    user_settings.write_text(text)
    assert main(["project", "worktrees-entry", str(checkout)]) == 0
    assert "stays as it was" in capsys.readouterr().out
    assert user_settings.read_text() == text


def test_worktrees_entry_refuses_inside_a_claude_session(  # noqa: PLR0913 -- pytest hands each fixture as its own argument
    checkout: Path, user_settings: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(SESSION_MARKER_VARIABLE, "1")
    assert main(["project", "worktrees-entry", str(checkout)]) != 0
    assert "in a terminal of your own" in capsys.readouterr().err
    assert not user_settings.exists()


def test_worktrees_entry_refuses_permissions_of_another_shape(
    checkout: Path, user_settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_settings.parent.mkdir(parents=True)
    text = json.dumps({"permissions": {"additionalDirectories": "~/other"}})
    user_settings.write_text(text)
    assert main(["project", "worktrees-entry", str(checkout)]) != 0
    assert "is not a settings file" in capsys.readouterr().err
    assert user_settings.read_text() == text
