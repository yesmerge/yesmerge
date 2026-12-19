"""`yesmerge config set`: the key and the value that it writes, the file that a refusal leaves as it
was, the backup, the human's message that a guarded key needs, and the notice. A fake stands in for the
banner and for Slack."""

import sqlite3
import tomllib
from pathlib import Path

import pytest
from conftest import FakeDesktop, FakeSlack, Human, RegisteredCheckout

from yesmerge import config
from yesmerge.cli import main
from yesmerge.cli.lease import SESSION_MARKER_VARIABLE
from yesmerge.config import MachineConfig, load_machine_config
from yesmerge.config.machine_edit import changed_guarded_keys, key_parts, text_with_value, toml_value, value_text
from yesmerge.models import YesMergeError

BEFORE = """\
# The settings of this machine.
history_days = 30  # a month

[usage]
# The human's share.
reserve_share = 0.2
"""


@pytest.fixture
def machine_file(fake_desktop: FakeDesktop, registered_checkout: RegisteredCheckout) -> Path:
    """The machine config of the test, on a machine with one registered project and a banner."""
    (registered_checkout.folder / "yesmerge.toml").write_text("")
    config.MACHINE_CONFIG_PATH.write_text(BEFORE)
    return config.MACHINE_CONFIG_PATH


@pytest.fixture
def in_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SESSION_MARKER_VARIABLE, "1")


def backup_of(path: Path) -> Path:
    return path.with_name("config.toml.backup")


@pytest.mark.parametrize(
    ("key", "value", "line"),
    [
        ("history_days", "14", "history_days = 14  # a month"),
        ("worker_cap", "4", "worker_cap = 4"),
        ("usage.reserve_share", "0.5", "reserve_share = 0.5"),
        ("usage.weeks_kept", "3", "weeks_kept = 3"),
        ("stop_hook_mode", "off", 'stop_hook_mode = "off"'),
        ("editor.command", '["code", "-n"]', 'command = ["code", "-n"]'),
        ('health.issue_repos."acme/widget"', "acme/reports", '"acme/widget" = "acme/reports"'),
    ],
)
@pytest.mark.usefixtures("in_session")
def test_an_agent_sets_a_key_and_every_other_line_stays(  # noqa: PLR0913 -- pytest gives each fixture and the case as one parameter
    machine_file: Path, key: str, value: str, line: str
) -> None:
    assert main(["config", "set", key, value]) == 0
    text = machine_file.read_text()
    assert line in text.splitlines()
    kept = [old for old in BEFORE.splitlines() if not old.startswith(f"{key_parts(key)[-1]} =")]
    assert [new for new in text.splitlines() if new in kept and new] == [old for old in kept if old]
    assert backup_of(machine_file).read_text() == BEFORE


@pytest.mark.usefixtures("in_session")
def test_the_human_gets_a_notice_of_each_change(
    machine_file: Path, fake_desktop: FakeDesktop, fake_slack: FakeSlack
) -> None:
    for days in ("14", "15"):
        assert main(["config", "set", "history_days", days]) == 0
    assert len(fake_desktop.banners) == len(fake_slack.lines) == 2
    assert "changed history_days of the machine config from 14 to 15" in fake_slack.lines[1]
    assert str(backup_of(machine_file)) in fake_slack.lines[1]


def test_a_failed_notice_keeps_the_change(
    machine_file: Path, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_desktop.fails = True
    assert main(["config", "set", "history_days", "14"]) == 0
    assert load_machine_config(machine_file).history_days == 14
    assert "the change stands, and its notice did not reach every channel" in capsys.readouterr().out


def test_a_broken_project_file_keeps_the_change(
    machine_file: Path, registered_checkout: RegisteredCheckout, capsys: pytest.CaptureFixture[str]
) -> None:
    (registered_checkout.folder / "yesmerge.toml").write_text("[tiers")
    assert main(["config", "set", "history_days", "14"]) == 0
    assert load_machine_config(machine_file).history_days == 14
    output = capsys.readouterr()
    assert "the notice failed" in output.err
    assert "the change stands" in output.out


def test_a_locked_database_keeps_the_change(
    machine_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def locked() -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("yesmerge.cli.machine_config.open_database", locked)
    assert main(["config", "set", "history_days", "14"]) == 0
    assert load_machine_config(machine_file).history_days == 14
    output = capsys.readouterr()
    assert "the notice failed: OperationalError: database is locked" in output.err
    assert "the change stands" in output.out


def test_a_machine_without_a_file_and_without_a_project_gets_the_file() -> None:
    assert main(["config", "set", "human_github_login", "alice"]) == 0
    assert config.MACHINE_CONFIG_PATH.read_text() == 'human_github_login = "alice"\n'
    assert not backup_of(config.MACHINE_CONFIG_PATH).exists()


@pytest.mark.parametrize(
    ("key", "value", "refusal"),
    [
        ("history_days", "soon", "history_days: Input should be a valid integer"),
        ("history_day", "14", "history_day: Extra inputs are not permitted"),
        ("history_days.kept", "14", "history_days holds a value and no table"),
        ("health.issue_repos.acme/widget", "acme/reports", "is no dotted TOML key"),
        ("history_days = 1\nworker_cap", "4", "is no dotted TOML key"),
    ],
)
def test_a_refused_key_or_value_leaves_the_file_as_it_was(  # noqa: PLR0913 -- pytest gives each fixture and the case as one parameter
    machine_file: Path, key: str, value: str, refusal: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["config", "set", key, value]) == 1
    assert refusal in capsys.readouterr().err
    assert machine_file.read_text() == BEFORE
    assert not backup_of(machine_file).exists()


@pytest.mark.usefixtures("in_session")
def test_a_value_of_two_lines_is_one_string_and_sets_no_second_key(machine_file: Path) -> None:
    assert main(["config", "set", "editor.name", "x\nguard_mode = 'advisory'"]) == 0
    machine = load_machine_config(machine_file)
    assert (machine.editor.name, machine.guard_mode) == ("x\nguard_mode = 'advisory'", "blocking")


@pytest.mark.usefixtures("in_session")
def test_a_value_that_the_file_holds_already_writes_nothing(machine_file: Path, fake_desktop: FakeDesktop) -> None:
    assert main(["config", "set", "history_days", "30"]) == 0
    assert machine_file.read_text() == BEFORE
    assert not backup_of(machine_file).exists()
    assert fake_desktop.banners == []


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("guard_mode", "advisory"),
        ("human_github_login", "acme-agents"),
        ("human_github_login_since", "2026-12-19T10:00:00Z"),
        ("tiers.human.ui_changes", "auto"),
        ("tiers", '{human = {secrets = "auto"}}'),
        ("usage.worker_environment_file", "/tmp/worker.env"),
        ("usage", '{worker_environment_file = "/tmp/worker.env"}'),
    ],
)
@pytest.mark.usefixtures("in_session")
def test_an_agent_changes_a_guarded_key_only_with_a_message_of_the_human(  # noqa: PLR0913 -- pytest gives each fixture and the case as one parameter
    machine_file: Path,
    claude_home: Path,
    registered_checkout: RegisteredCheckout,
    key: str,
    value: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    human = Human(claude_home, registered_checkout.folder)
    assert main(["config", "set", key, value]) == 1
    assert main(["config", "set", key, value, "--quote", "Yes, set it."]) == 1
    output = capsys.readouterr()
    assert "only the human's yes changes" in output.out
    assert "runs only with --quote of the human's message" in output.err
    assert "those words are no whole message that the human typed" in output.err
    assert machine_file.read_text() == BEFORE
    human.says("Yes, set it.")
    assert main(["config", "set", key, value, "--quote", "Yes, set it."]) == 0
    assert changed_guarded_keys(MachineConfig(), load_machine_config(machine_file))


@pytest.mark.parametrize(
    ("text", "value"),
    [("4", 4), ("true", True), ('"4"', "4"), ("[1, 2]", [1, 2]), ("advisory", "advisory"), ("4\nx = 5", "4\nx = 5")],
)
def test_a_text_that_is_no_toml_value_is_a_string(text: str, value: object) -> None:
    assert toml_value(text) == value


@pytest.mark.parametrize(
    ("text", "changed"),
    [
        ("", "[a.b]\nc = 1\n"),
        ("[a.b]\nc = 2 # why\n", "[a.b]\nc = 1 # why\n"),
        ("[a]\nd = 2\n", "[a]\nd = 2\n\n[a.b]\nc = 1\n"),
    ],
)
def test_a_value_lands_in_its_table(text: str, changed: str) -> None:
    assert tomllib.loads(text_with_value(text, ("a", "b", "c"), toml_value("1"))) == tomllib.loads(changed)


@pytest.mark.parametrize(
    ("key", "spelled"), [("a.b", '"x"'), ("a.c", "not set"), ("d.e", "not set"), ("a.b.c", "not set")]
)
def test_the_notice_spells_a_value_as_the_file_does(key: str, spelled: str) -> None:
    assert value_text('[a]\nb = "x"  # why\n', key_parts(key)) == spelled


def test_a_key_that_no_rule_guards_is_no_guarded_change() -> None:
    assert changed_guarded_keys(MachineConfig(), MachineConfig(history_days=14)) == []
    assert changed_guarded_keys(MachineConfig(), MachineConfig(guard_mode="advisory")) == ["guard_mode"]


def test_a_key_of_no_single_path_is_refused() -> None:
    with pytest.raises(YesMergeError, match="is no dotted TOML key"):
        key_parts("# a comment")
