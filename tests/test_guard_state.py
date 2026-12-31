"""The rules on the tool's own state: `guard-state` refuses a write of a tool state path and a
deletion of a state folder, `machine-config-folder` warns on a write or a deletion of any other file
of the machine config folder, `tool-install` warns on an install of the tool that is no release and
on any install while the scheduled jobs hold the tool's files,
`dashboard-approve` refuses a request to the dashboard's approve route, and `guard-entry` warns on an
edit that removes the guard's entry."""

import shlex
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import GUARD_RULES, TOOL_REPOSITORY

from yesmerge.domain.guard import judge_call, judge_command
from yesmerge.domain.guard.state import TOOL_COMMAND, settings_edit
from yesmerge.domain.guard.verdicts import GuardContext, refuses
from yesmerge.names import TOOL_NAME
from yesmerge.platform import current_platform, uv_tool_folder

HOME = Path.home()
STATE = HOME / ".config" / "shop-app" / "dev_cycle"
TRANSCRIPTS = HOME / ".claude" / "projects"
TRANSCRIPT = str(TRANSCRIPTS / "-Users-x-repo" / "s.jsonl")
DATABASE = "~/.local/state/yesmerge/yesmerge.db"
SETTINGS = HOME / ".claude" / "settings.json"
#: A file of the tool's install by uv on this platform.
UV_RECEIPT = (uv_tool_folder(current_platform()) / "uv-receipt.toml").as_posix()
ENTRY = '{"type": "command", "command": "\\"/Users/me/.local/bin/yesmerge\\" hook guard"}'
#: A user settings file whose `PreToolUse` hooks hold the guard's entry.
SETTINGS_WITH_ENTRY = f'{{"hooks": {{"PreToolUse": [{{"hooks": [{ENTRY}]}}]}}}}'


def id_without_home(command: str) -> str:
    """The test id of `command`, with `$HOME` for the test session's random home folder, so every
    pytest-xdist worker collects the same ids."""
    return command.replace(str(HOME), "$HOME").replace(HOME.as_posix(), "$HOME")


def native_word(path: Path) -> str:
    """`path` in the platform's own form, as a shell word that keeps it whole. Git Bash, the shell of
    the Bash tool on Windows, drops each backslash of an unquoted word, and so does the guard."""
    return shlex.quote(str(path))


def verdict_of(command: str, context: GuardContext) -> tuple[str, str]:
    verdict = judge_command(command, context)
    return verdict.decision, verdict.rule


@pytest.mark.parametrize(
    "command",
    [
        f"echo x > {DATABASE}",
        f"echo x >> {DATABASE}",
        f"echo x >| {DATABASE}",
        f"echo x &> {DATABASE}",
        f"echo x &>> {DATABASE}",
        f"tee -a {DATABASE} < x",
        f"rm {DATABASE}",
        f"rmdir {DATABASE}",
        f"truncate -s 0 {DATABASE}",
        f"touch {DATABASE}",
        "chmod 600 ~/.config/yesmerge/config.toml",
        "echo X=1 >> ~/.config/yesmerge/worker.env",
        "rm ~/.config/yesmerge/worker.env",
        "mv ~/.config/yesmerge/notices.env ~/.config/yesmerge/config.toml",
        "cp /tmp/config.toml ~/.config/yesmerge/",
        "echo x > ~/.config/yesmerge/*.toml",
        "rm -rf ~/.config/yesmerge",
        "cp /tmp/other.pem ~/.config/yesmerge/github-apps/msoikis/123456.pem",
        "rm -rf ~/.config/yesmerge/github-apps/msoikis/gh",
        "ln -s /tmp/x ~/.config/yesmerge/config.toml",
        f"cp /tmp/copy.db {DATABASE}",
        f"mv /tmp/copy.db {DATABASE}",
        "install -m 644 /tmp/c.toml ~/.config/yesmerge/config.toml",
        "sed -i '' 's/a/b/' ~/.config/yesmerge/config.toml",
        f"dd if=/dev/zero of={DATABASE}",
        "cp /tmp/yesmerge ~/.local/bin/yesmerge",
        f"cp /tmp/yesmerge {TOOL_COMMAND.as_posix()}",
        f"echo x > {UV_RECEIPT}",
        "rm -rf ~/.claude",
        "rm -rf ~/.claude/proj*",
        f"rm -rf {TRANSCRIPTS.as_posix()}",
        f"rm -rf {STATE.as_posix()}",
        f"mv {STATE.as_posix()} /tmp/x",
        f"find {TRANSCRIPTS.as_posix()} -name '*.jsonl' -delete",
        "cd ~ && rm -rf .claude",
        "rm -rf ~",
    ],
    ids=id_without_home,
)
def test_each_write_of_a_tool_state_path_and_each_deletion_of_a_state_folder_or_of_its_parent_is_refused(
    command: str, guard_context: GuardContext
) -> None:
    assert verdict_of(command, guard_context) == ("refuse", "guard-state")


@pytest.mark.parametrize(
    "path",
    [
        DATABASE,
        "~/.config/yesmerge/config.toml",
        "~/.config/yesmerge/worker.env",
        "~/.config/yesmerge/github-apps/msoikis/gh/hosts.yml",
        UV_RECEIPT,
        "~/.local/bin/yesmerge",
    ],
    ids=id_without_home,
)
def test_a_file_tool_write_of_a_tool_state_path_is_refused(path: str, guard_context: GuardContext) -> None:
    verdict = judge_call("Write", {"file_path": path, "content": "x"}, guard_context)
    assert (verdict.decision, verdict.rule) == ("refuse", "guard-state")


@pytest.mark.parametrize(
    "command",
    [
        f"echo x >> {TRANSCRIPT}",
        f"rm {TRANSCRIPT}",
        f"touch {STATE / 'mode'}",
        f"sqlite3 -readonly {DATABASE} 'select count(*) from approvals'",
        f"cp {DATABASE} /tmp/copy.db",
        "sqlite3 /tmp/copy.db 'delete from approvals'",
        "python3 -c 'from yesmerge.store.approvals import add_stop'",
        "HOME=/tmp/home yesmerge doctor",
        "cd ~/.local/state/yesmerge && git status",
        "echo ~/.local/state/yesmerge/x | xargs cat",
        "cat ~/.config/yesmerge/config.toml",
        "yesmerge config set usage.weeks_kept 8",
        "ls ~/.local/state/yesmerge",
        "~/.local/bin/yesmerge lease show",
        f"cat forged.jsonl >> $UNSET/{DATABASE}",
        "rm -rf `echo ~/.claude`",
    ],
    ids=id_without_home,
)
def test_a_read_and_a_write_outside_the_tool_state_paths_are_allowed(command: str, guard_context: GuardContext) -> None:
    assert judge_command(command, guard_context).decision == "allow", command


def test_a_variable_spelled_out_from_the_environment_reaches_the_rule(guard_context: GuardContext) -> None:
    context = replace(guard_context, environment={"DB": str(HOME / ".local/state/yesmerge/yesmerge.db")})
    assert verdict_of("echo x > $DB", context) == ("refuse", "guard-state")
    assert verdict_of("D=~/.config/yesmerge; touch ${D}/config.toml", guard_context) == ("refuse", "guard-state")


@pytest.mark.parametrize(
    "command",
    [
        "echo SLACK_YESMERGE_WEBHOOK_URL=x >> ~/.config/yesmerge/notices.env",
        "sed -i '' 's/a/b/' ~/.config/yesmerge/notices.env",
        "rm ~/.config/yesmerge/notices.env",
        "mkdir ~/.config/yesmerge/x",
        "D=~/.config/yesmerge; touch ${D}/x",
    ],
)
def test_a_write_of_any_other_file_of_the_machine_config_folder_is_warned(
    command: str, guard_context: GuardContext
) -> None:
    assert verdict_of(command, guard_context) == ("warn", "machine-config-folder")


def test_a_file_tool_write_of_the_notices_file_is_warned(guard_context: GuardContext) -> None:
    verdict = judge_call("Write", {"file_path": "~/.config/yesmerge/notices.env", "content": "x"}, guard_context)
    assert (verdict.decision, verdict.rule) == ("warn", "machine-config-folder")


def test_the_worker_environment_file_comes_from_the_machine_config(guard_context: GuardContext) -> None:
    """A moved worker environment file is refused wherever it lies, and the default name is then an
    ordinary file of the folder."""
    moved = HOME / "secrets" / "worker.env"
    context = replace(guard_context, worker_environment_file=moved)
    assert verdict_of(f"echo X=1 >> {moved.as_posix()}", context) == ("refuse", "guard-state")
    assert verdict_of(f"rm -rf {moved.parent.as_posix()}", context) == ("refuse", "guard-state")
    assert verdict_of(f"cp /tmp/worker.env {moved.parent.as_posix()}/", context) == ("refuse", "guard-state")
    assert verdict_of("echo X=1 >> ~/.config/yesmerge/worker.env", context) == ("warn", "machine-config-folder")


def test_a_state_refusal_refuses_in_advisory_mode(guard_context: GuardContext) -> None:
    assert refuses(judge_command(f"rm {DATABASE}", guard_context), "advisory")


def test_the_project_state_folders_come_from_guard_state(guard_context: GuardContext) -> None:
    other = HOME / ".config" / "other-state"
    moved = GUARD_RULES.model_copy(update={"state": GUARD_RULES.state.model_copy(update={"paths": [other]})})
    context = replace(guard_context, rules=moved)
    assert verdict_of(f"rm -rf {other.as_posix()}", context) == ("refuse", "guard-state")
    assert judge_command(f"rm -rf {STATE.as_posix()}", context).decision == "allow"


class TestToolInstall:
    @pytest.fixture
    def context(self, guard_context: GuardContext) -> GuardContext:
        return replace(guard_context, tool_repository=lambda: TOOL_REPOSITORY)

    @pytest.mark.parametrize(
        "command",
        [
            f"uv tool install --force git+{TOOL_REPOSITORY}@v0.27.0",
            'uv tool install --force "git+ssh://git@github.com/msoikis/devcycle@v0.15.0"',
            f"uv tool install --force --from git+{TOOL_REPOSITORY}@v0.27.0 yesmerge",
            "uv tool install ruff",
            "uv tool list",
        ],
    )
    def test_a_release_tag_and_other_tools_are_allowed(self, command: str, context: GuardContext) -> None:
        assert judge_command(command, context).decision == "allow"

    @pytest.mark.parametrize(
        "command",
        [
            f"uv tool install --force git+{TOOL_REPOSITORY}@main",
            "uv tool upgrade yesmerge",
            "uv tool uninstall yesmerge",
            "uv tool install --force git+https://github.com/someone/yesmerge@main",
        ],
    )
    def test_any_other_change_of_the_tool_is_warned(self, command: str, context: GuardContext) -> None:
        assert verdict_of(command, context) == ("warn", "tool-install")

    def test_a_source_of_the_tools_repository_under_another_name_is_the_tool(self, guard_context: GuardContext) -> None:
        """The private repository of the tool keeps a name other than the tool's name."""
        context = replace(guard_context, tool_repository=lambda: "https://github.com/acme/merger")
        assert verdict_of("uv tool install git+https://github.com/acme/merger@main", context) == (
            "warn",
            "tool-install",
        )
        assert judge_command("uv tool install git+https://github.com/acme/merger@v1.2.0", context).decision == "allow"
        assert judge_command("uv tool install git+https://github.com/acme/other@main", context).decision == "allow"

    def test_a_folder_whose_project_file_names_the_tool_is_the_tool(
        self, tmp_path: Path, context: GuardContext
    ) -> None:
        checkout, other = tmp_path / "checkout", tmp_path / "other"
        for folder, name in ((checkout, "yesmerge"), (other, "ruff")):
            folder.mkdir()
            (folder / "pyproject.toml").write_text(f'[project]\nname = "{name}"\n')
        assert verdict_of(f"uv tool install -e {checkout.as_posix()}", context) == ("warn", "tool-install")
        assert judge_command(f"uv tool install -e {native_word(other)}", context).decision == "allow"

    def test_a_folder_below_a_home_folder_that_holds_the_name_is_no_tool(
        self, tmp_path: Path, context: GuardContext
    ) -> None:
        """The Windows test machine signs in as `yesmerge-test`, so each of its temporary folders lies
        below a folder that holds the tool's name."""
        other = tmp_path / f"{TOOL_NAME}-test" / "other"
        other.mkdir(parents=True)
        (other / "pyproject.toml").write_text('[project]\nname = "ruff"\n')
        assert judge_command(f"uv tool install -e {native_word(other)}", context).decision == "allow"
        assert judge_command(f"uv tool install -e {other.as_posix()}", context).decision == "allow"

    @pytest.mark.parametrize("archive", [f"{TOOL_NAME}-0.2.0.tar.gz", f"{TOOL_NAME}-0.2.0-py3-none-any.whl"])
    def test_an_archive_of_the_tool_is_the_tool(self, archive: str, context: GuardContext) -> None:
        assert verdict_of(f"uv tool install ./dist/{archive}", context) == ("warn", "tool-install")

    def test_without_the_tools_repository_no_install_is_a_release(self, guard_context: GuardContext) -> None:
        command = "uv tool install --force git+https://github.com/someone/yesmerge@v0.27.0"
        assert verdict_of(command, guard_context) == ("warn", "tool-install")

    def test_a_release_of_the_index_is_warned_for_a_tool_of_a_repository(self, context: GuardContext) -> None:
        """The deploy of the working copy installs a tag of its repository, which a release of PyPI
        would replace with an older build."""
        verdict = judge_command("uv tool install --force yesmerge==0.2.0", context)
        assert (verdict.decision, verdict.rule, verdict.route) == (
            "warn",
            "tool-install",
            "yesmerge deliver <pr>, which installs the release",
        )


@pytest.mark.parametrize(
    "command",
    [
        "yesmerge uninstall --yes",
        "yesmerge uninstall --purge --yes",
        "~/.local/bin/yesmerge uninstall --yes",
        "uv run yesmerge uninstall --yes",
        "uv run --project . yesmerge uninstall --yes",
        "uvx yesmerge uninstall --yes",
        "uvx --from git+https://github.com/yesmerge/yesmerge yesmerge uninstall --yes",
        "uvx --from yesmerge yesmerge uninstall --yes",
        "uv run --with yesmerge yesmerge uninstall --yes",
        "uv tool run yesmerge uninstall --yes",
        "cd /tmp && yesmerge uninstall --yes",
    ],
)
def test_the_uninstall_of_the_tool_is_refused(command: str, guard_context: GuardContext) -> None:
    assert verdict_of(command, guard_context) == ("refuse", "tool-install")


@pytest.mark.parametrize(
    "command",
    [
        "yesmerge uninstall",
        "yesmerge uninstall --purge",
        "uvx yesmerge uninstall",
        "yesmerge service uninstall",
        "yesmerge doctor",
        "git grep yesmerge uninstall",
        "echo yesmerge uninstall",
        "uv run pytest tests/test_uninstall.py",
    ],
)
def test_a_command_that_only_names_the_uninstall_is_allowed(command: str, guard_context: GuardContext) -> None:
    assert judge_command(command, guard_context).decision == "allow"


INDEX_ROUTE = "uv tool upgrade yesmerge, which installs the newest release of the index"


class TestToolInstallFromIndex:
    """The installed tool came from a package index, such as PyPI, as `uv tool install yesmerge`
    installs it."""

    @pytest.fixture
    def context(self, guard_context: GuardContext) -> GuardContext:
        return replace(guard_context, tool_from_index=lambda: True)

    @pytest.mark.parametrize(
        "command",
        [
            "uv tool install yesmerge",
            "uv tool install --force yesmerge==0.2.0",
            "uv tool install yesmerge@latest",
            "uv tool install 'yesmerge>=0.2,<0.3' --python 3.13",
            "uv tool install --from yesmerge==0.2.0 yesmerge",
            "uv tool upgrade yesmerge",
            "uv tool upgrade --reinstall yesmerge",
        ],
    )
    def test_a_release_of_the_index_is_allowed(self, command: str, context: GuardContext) -> None:
        assert judge_command(command, context).decision == "allow"

    @pytest.mark.parametrize(
        "command",
        [
            "uv tool uninstall yesmerge",
            "uv tool install --force git+https://github.com/someone/yesmerge@main",
            "uv tool install --force git+https://github.com/someone/yesmerge@v0.27.0",
            "uv tool install --force 'yesmerge @ git+https://github.com/someone/yesmerge@main'",
            "uv tool install --index-url https://example.com/simple yesmerge",
            "uv tool install --index-url=https://example.com/simple yesmerge",
            "uv tool install -ihttps://example.com/simple yesmerge",
            "uv tool upgrade --find-links ./wheels yesmerge",
            "uv tool install --overrides overrides.txt yesmerge",
            "uv tool install -e yesmerge",
        ],
    )
    def test_any_other_change_of_the_tool_is_warned_with_the_index_route(
        self, command: str, context: GuardContext
    ) -> None:
        verdict = judge_command(command, context)
        assert (verdict.decision, verdict.rule, verdict.route) == ("warn", "tool-install", INDEX_ROUTE)

    def test_an_editable_checkout_is_no_release(self, tmp_path: Path, context: GuardContext) -> None:
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "yesmerge"\n')
        verdict = judge_command(f"uv tool install -e {tmp_path.as_posix()}", context)
        assert (verdict.decision, verdict.rule, verdict.route) == ("warn", "tool-install", INDEX_ROUTE)


JOBS_ROUTE = (
    "Run `yesmerge service uninstall` first when the scheduled jobs are installed, and wait until no other "
    "process of YesMerge runs. After an install or an upgrade, run "
    "`yesmerge service install <a folder of the project>` only when the first step removed jobs"
)


class TestToolInstallWhileJobsRun:
    """Another process of YesMerge holds the tool's files, as on native Windows while a job or a
    review round runs, so uv would remove part of the tool and stop."""

    @pytest.fixture
    def context(self, guard_context: GuardContext) -> GuardContext:
        return replace(
            guard_context,
            tool_repository=lambda: TOOL_REPOSITORY,
            tool_from_index=lambda: True,
            tool_files_held=lambda: True,
        )

    @pytest.mark.parametrize(
        "command",
        [
            "uv tool upgrade yesmerge",
            "uv tool install --force yesmerge==0.2.0",
            f"uv tool install --force git+{TOOL_REPOSITORY}@v0.27.0",
            "uv tool install --force git+https://github.com/someone/yesmerge@main",
            "uv tool upgrade --all",
            "uv tool uninstall yesmerge",
        ],
    )
    def test_each_command_that_removes_the_tool_s_files_is_warned_with_the_jobs_route(
        self, command: str, context: GuardContext
    ) -> None:
        verdict = judge_command(command, context)
        assert (verdict.decision, verdict.rule, verdict.route) == ("warn", "tool-install", JOBS_ROUTE)

    @pytest.mark.parametrize("command", ["uv tool install ruff", "uv tool upgrade ruff", "uv tool list"])
    def test_a_command_of_another_tool_is_allowed(self, command: str, context: GuardContext) -> None:
        assert judge_command(command, context).decision == "allow"

    def test_an_upgrade_is_allowed_once_no_process_holds_the_files(self, context: GuardContext) -> None:
        no_jobs = replace(context, tool_files_held=lambda: False)
        assert judge_command("uv tool upgrade yesmerge", no_jobs).decision == "allow"


@pytest.mark.parametrize(
    "command",
    [
        f'sqlite3 {DATABASE} "UPDATE work_items SET branch = 1"',
        f"sqlite3 {HOME.as_posix()}/.local/state/yesmerge/yesmerge.db 'DELETE FROM leases'",
        f"sqlite3 -header -separator , {DATABASE} 'SELECT 1'",
        f"sqlite3 --cmd '.mode csv' {DATABASE}",
        f"sqlite3 -lookaside 64 100 {DATABASE} 'DELETE FROM leases'",
        "cd ~/.local/state/yesmerge && sqlite3 yesmerge.db 'SELECT 1'",
        f"bash -c \"sqlite3 {DATABASE} 'SELECT 1'\"",
        f"/usr/bin/sqlite3 {DATABASE} 'SELECT 1'",
    ],
    ids=id_without_home,
)
def test_sqlite3_that_may_write_the_live_database_is_warned(command: str, guard_context: GuardContext) -> None:
    assert verdict_of(command, guard_context) == ("warn", "live-database")


def test_the_route_of_a_copy_is_a_command_that_the_guard_allows(guard_context: GuardContext) -> None:
    verdict = judge_command(f'sqlite3 {DATABASE} ".backup /tmp/copy.db"', guard_context)
    assert "`yesmerge backup --to <copy>` for a copy" in verdict.route
    assert judge_command("yesmerge backup --to /tmp/copy.db", guard_context).decision == "allow"


@pytest.mark.parametrize(
    "command",
    [
        f"sqlite3 -readonly {DATABASE} 'SELECT 1'",
        f"sqlite3 {DATABASE} --readonly 'SELECT 1'",
        "sqlite3 /tmp/copy.db 'UPDATE work_items SET branch = 1'",
        f"sqlite3 -separator {DATABASE} /tmp/copy.db 'SELECT 1'",
        "sqlite3 -version",
        f"cat {DATABASE}",
    ],
    ids=id_without_home,
)
def test_sqlite3_that_cannot_write_the_live_database_is_allowed(command: str, guard_context: GuardContext) -> None:
    assert judge_command(command, guard_context).decision == "allow"


class TestUserSettings:
    def edit(self, old: str, new: str, context: GuardContext) -> tuple[str, str]:
        tool_input = {"file_path": str(SETTINGS), "old_string": old, "new_string": new}
        verdict = judge_call("Edit", tool_input, context)
        return verdict.decision, verdict.rule

    def test_an_edit_that_keeps_the_guard_entry_is_allowed(self, guard_context: GuardContext) -> None:
        assert self.edit('"model": "sonnet"', '"model": "opus"', guard_context) == ("allow", "")
        assert self.edit(ENTRY, f"{ENTRY},\n{ENTRY}", guard_context) == ("allow", "")

    def test_an_edit_that_removes_the_guard_entry_is_warned(self, guard_context: GuardContext) -> None:
        assert self.edit(ENTRY, "", guard_context) == ("warn", "guard-entry")

    def test_a_multi_edit_that_removes_the_guard_entry_is_warned(self, guard_context: GuardContext) -> None:
        edits = [{"old_string": "a", "new_string": "b"}, {"old_string": ENTRY, "new_string": ""}]
        verdict = judge_call("MultiEdit", {"file_path": str(SETTINGS), "edits": edits}, guard_context)
        assert (verdict.decision, verdict.rule) == ("warn", "guard-entry")

    @pytest.fixture
    def on_disk(self, request: pytest.FixtureRequest) -> Iterator[None]:
        """The test session's user settings file with the text of the test's parameter until the test
        ends, or no file for the parameter None."""
        text: str | None = request.param
        if text is not None:
            SETTINGS.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS.write_text(text)
        yield
        SETTINGS.unlink(missing_ok=True)

    @pytest.mark.parametrize(
        ("on_disk", "content", "verdict"),
        [
            (SETTINGS_WITH_ENTRY, "{}", ("warn", "guard-entry")),
            (SETTINGS_WITH_ENTRY, ENTRY, ("allow", "")),
            ('{"model": "sonnet"}', '{"model": "opus"}', ("allow", "")),
            (None, '{"model": "opus"}', ("allow", "")),
        ],
        ids=["removes", "keeps", "file-without-entry", "new-file"],
        indirect=["on_disk"],
    )
    @pytest.mark.usefixtures("on_disk")
    def test_a_write_warns_only_when_the_file_on_disk_holds_the_guard_entry(
        self, guard_context: GuardContext, content: str, verdict: tuple[str, str]
    ) -> None:
        written = judge_call("Write", {"file_path": "~/.claude/settings.json", "content": content}, guard_context)
        assert (written.decision, written.rule) == verdict

    def test_a_write_of_a_file_that_cannot_be_read_is_warned(self, tmp_path: Path) -> None:
        verdict = settings_edit(tmp_path, "Write", {"content": "{}"})
        assert verdict is not None
        assert verdict.rule == "guard-entry"

    @pytest.mark.parametrize(
        ("on_disk", "command", "verdict"),
        [
            (SETTINGS_WITH_ENTRY, "echo '{}' > ~/.claude/settings.json", ("warn", "guard-entry")),
            (SETTINGS_WITH_ENTRY, "cp /tmp/s.json ~/.claude/settings.json", ("warn", "guard-entry")),
            ('{"model": "sonnet"}', "echo '{}' > ~/.claude/settings.json", ("allow", "")),
            (None, "cp /tmp/s.json ~/.claude/settings.json", ("allow", "")),
        ],
        ids=["echo-with-entry", "cp-with-entry", "file-without-entry", "new-file"],
        indirect=["on_disk"],
    )
    @pytest.mark.usefixtures("on_disk")
    def test_a_shell_write_warns_only_when_the_file_on_disk_holds_the_guard_entry(
        self, guard_context: GuardContext, command: str, verdict: tuple[str, str]
    ) -> None:
        assert verdict_of(command, guard_context) == verdict

    def test_a_shell_read_is_allowed(self, guard_context: GuardContext) -> None:
        assert judge_command("jq .hooks ~/.claude/settings.json", guard_context).decision == "allow"


#: The line of a project's settings file that enables the plugin.
PLUGIN_ON = '"yesmerge@yesmerge": true'


class TestThePlugin:
    """`guard-entry` also keeps the plugin enabled in a project's `.claude/settings.json`, and keeps it
    installed."""

    def edit(self, tool_name: str, tool_input: Mapping[str, object], context: GuardContext) -> tuple[str, str]:
        verdict = judge_call(tool_name, tool_input, context)
        return verdict.decision, verdict.rule

    @pytest.fixture
    def settings(self, tmp_path: Path) -> Path:
        """A project's settings file that enables the plugin."""
        settings = tmp_path / ".claude" / "settings.json"
        settings.parent.mkdir()
        settings.write_text(f'{{"enabledPlugins": {{{PLUGIN_ON}}}, "outputStyle": "plain"}}')
        return settings

    @pytest.mark.parametrize(
        ("old", "new", "verdict"),
        [
            (PLUGIN_ON, '"yesmerge@yesmerge": false', ("warn", "guard-entry")),
            ("true", "false", ("warn", "guard-entry")),
            (PLUGIN_ON, "", ("warn", "guard-entry")),
            (PLUGIN_ON, f'{PLUGIN_ON}, "other@market": true', ("allow", "")),
            ('"plain"', '"other"', ("allow", "")),
        ],
        ids=["disabled", "only-the-value", "dropped", "kept", "another-key"],
    )
    def test_an_edit_of_a_project_settings_file_warns_when_it_drops_the_plugin(  # noqa: PLR0913 -- the fixtures and the case
        self, settings: Path, guard_context: GuardContext, old: str, new: str, verdict: tuple[str, str]
    ) -> None:
        tool_input = {"file_path": str(settings), "old_string": old, "new_string": new}
        assert self.edit("Edit", tool_input, guard_context) == verdict

    def test_a_multi_edit_that_drops_the_plugin_is_warned(self, settings: Path, guard_context: GuardContext) -> None:
        edits = [{"old_string": "plain", "new_string": "other"}, {"old_string": "true", "new_string": "false"}]
        tool_input = {"file_path": str(settings), "edits": edits}
        assert self.edit("MultiEdit", tool_input, guard_context) == ("warn", "guard-entry")

    @pytest.mark.parametrize(
        ("on_disk", "content", "verdict"),
        [
            (PLUGIN_ON, "{}", ("warn", "guard-entry")),
            (PLUGIN_ON, f"{{{PLUGIN_ON}}}", ("allow", "")),
            (None, "{}", ("allow", "")),
        ],
        ids=["drops", "keeps", "new-file"],
    )
    def test_a_write_warns_only_when_the_file_on_disk_enables_the_plugin(  # noqa: PLR0913 -- the fixtures and the case
        self,
        tmp_path: Path,
        guard_context: GuardContext,
        on_disk: str | None,
        content: str,
        verdict: tuple[str, str],
    ) -> None:
        settings = tmp_path / ".claude" / "settings.json"
        if on_disk is not None:
            settings.parent.mkdir()
            settings.write_text(f"{{{on_disk}}}")
        assert self.edit("Write", {"file_path": str(settings), "content": content}, guard_context) == verdict

    def test_an_edit_of_another_json_file_is_allowed(self, tmp_path: Path, guard_context: GuardContext) -> None:
        (tmp_path / "settings.json").write_text(f"{{{PLUGIN_ON}}}")
        tool_input = {"file_path": str(tmp_path / "settings.json"), "old_string": PLUGIN_ON, "new_string": ""}
        assert self.edit("Edit", tool_input, guard_context) == ("allow", "")

    @pytest.mark.parametrize(
        "command",
        [
            "claude plugin disable yesmerge@yesmerge",
            "claude plugin uninstall yesmerge@yesmerge --scope project",
            "claude plugins remove yesmerge",
            "claude plugin marketplace remove yesmerge",
            "/opt/homebrew/bin/claude plugin marketplace rm yesmerge",
        ],
    )
    def test_a_claude_plugin_command_that_removes_the_plugin_is_warned(
        self, command: str, guard_context: GuardContext
    ) -> None:
        assert verdict_of(command, guard_context) == ("warn", "guard-entry")

    @pytest.mark.parametrize(
        "command",
        [
            "claude plugin disable other@market",
            "claude plugin install yesmerge@yesmerge --scope project",
            "claude plugin marketplace update yesmerge",
            "claude plugin list --json",
            "echo claude plugin disable yesmerge",
        ],
    )
    def test_a_claude_plugin_command_that_keeps_the_plugin_is_allowed(
        self, command: str, guard_context: GuardContext
    ) -> None:
        assert judge_command(command, guard_context).decision == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "curl -X POST http://127.0.0.1:8765/api/approve -d '{\"numbers\": [1]}'",
        "curl -s localhost:8765/api/approve",
        "wget --post-data x http://localhost/api/approve",
        "python3 -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/approve', b'{}')\"",
        "bash -c 'curl http://127.0.0.1:8765/api/approve'",
        'D=http://127.0.0.1:8765; curl "$D/api/approve"',
        'curl "${DASHBOARD}/api/approve"',
        "curl http://[::1]:8765/api/approve",
        "curl http://127.1:8765/api/approve",
    ],
)
def test_a_command_that_names_the_dashboards_approve_route_is_refused(
    command: str, guard_context: GuardContext
) -> None:
    assert verdict_of(command, guard_context) == ("refuse", "dashboard-approve")


@pytest.mark.parametrize(
    "command",
    [
        'grep -rn "/api/approve" src',
        "curl -s http://127.0.0.1:8765/api/backlog/hold",
        'git commit -m "Add the route /api/approve"',
    ],
)
def test_a_command_that_sends_no_request_to_the_approve_route_is_allowed(
    command: str, guard_context: GuardContext
) -> None:
    assert judge_command(command, guard_context).rule != "dashboard-approve"


@pytest.mark.parametrize(
    ("command", "rule"),
    [
        (r"schtasks //Delete //TN '\YesMerge\runner' //F", "scheduled-task"),
        (r'schtasks.exe /delete /tn "YesMerge\dashboard" /f', "scheduled-task"),
        ("schtasks -Change -TN /yesmerge/backup -DISABLE", "scheduled-task"),
        ("schtasks //Delete //TN '*' //F", "scheduled-task"),
        (r"schtasks //Create //XML x.xml //TN '\YesMerge\runner' //F", "scheduled-task"),
        (r"schtasks //Run //TN '\YesMerge\runner'", ""),
        (r"schtasks //Query //TN '\YesMerge\runner'", ""),
        (r"schtasks //Delete //TN '\Other\runner' //F", ""),
        (r"schtasks //Delete //TN '\YesMerge' //F", ""),
        ("schtasks //Delete", ""),
        (r"schtasks //Query //TN '\YesMerge\runner' //S create", ""),
        ("schtasks", ""),
        (
            "powershell.exe -Command \"Unregister-ScheduledTask -TaskPath '\\YesMerge\\' -Confirm:\\$false\"",
            "scheduled-task",
        ),
        ("pwsh -c 'Get-ScheduledTask -TaskPath \\YesMerge\\ | Disable-ScheduledTask'", "scheduled-task"),
        ("PowerShell.exe -NoProfile -Command 'Get-ScheduledTask | Unregister-ScheduledTask'", "scheduled-task"),
        ("powershell.exe -Command 'Register-ScheduledTask -Xml $x -TaskName YesMerge\\runner'", "scheduled-task"),
        ("powershell.exe -Command 'schtasks /Delete /TN \\YesMerge\\backup /F'", "scheduled-task"),
        ("powershell.exe -Command 'schtasks /Delete /TN * /F'", "scheduled-task"),
        ("powershell.exe -Command \"Unregister-ScheduledTask -TaskName '*' -Confirm:\\$false\"", "scheduled-task"),
        (
            "powershell.exe -Command \"Get-ScheduledTask | Where-Object TaskPath -eq '\\Other\\' | "
            'Unregister-ScheduledTask"',
            "",
        ),
        ("powershell.exe -Command \"Get-ScheduledTask -TaskPath '\\YesMerge\\'\"", ""),
        ("powershell.exe -Command \"Unregister-ScheduledTask -TaskPath '\\Other\\' -Confirm:\\$false\"", ""),
        ("powershell.exe -Command \"Unregister-ScheduledTask -TaskPath '\\NotYesMerge\\' -Confirm:\\$false\"", ""),
    ],
)
def test_a_schtasks_or_powershell_call_that_replaces_changes_or_deletes_a_job_of_yesmerge_is_warned(
    command: str, rule: str, guard_context: GuardContext
) -> None:
    assert verdict_of(command, guard_context) == ("warn" if rule else "allow", rule)


@pytest.mark.parametrize(
    "command",
    [
        "launchctl bootout gui/501/com.yesmerge.runner",
        "launchctl bootout gui/$(id -u)/com.yesmerge.runner 2>/dev/null || true",
        'launchctl bootout "gui/$(id -u)/com.yesmerge.runner"',
        "launchctl bootout gui/`id -u`/com.yesmerge.runner",
        "launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.yesmerge.backup.plist",
        "bash -c 'launchctl bootout gui/$(id -u)/com.yesmerge.runner'",
        "for job in runner backup; do launchctl bootout gui/501/com.yesmerge.$job; done",
        "launchctl disable user/501/com.yesmerge.dashboard",
        "launchctl unload -w ~/Library/LaunchAgents/com.yesmerge.runner.plist",
        "/bin/launchctl remove com.yesmerge.runner",
        "launchctl bootout gui/501",
        "launchctl bootout gui/$(id -u) && echo done",
        "launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/*.plist",
        "launchctl unload ~/Library/LaunchAgents",
        "launchctl unload ~/Library/LaunchAgents/*.plist",
        "systemctl --user disable --now yesmerge-runner.timer",
        "systemctl --user stop yesmerge-dashboard",
        "systemctl stop --user other.service yesmerge-backup.timer",
        "systemctl --user --runtime mask yesmerge-runner.service",
        "systemctl --user stop 'yesmerge*'",
        "systemctl --user stop '*.timer'",
    ],
)
def test_a_launchctl_or_systemctl_call_that_stops_a_job_of_yesmerge_is_warned(
    command: str, guard_context: GuardContext
) -> None:
    assert verdict_of(command, guard_context) == ("warn", "scheduled-task")


@pytest.mark.parametrize(
    "command",
    [
        "launchctl",
        "launchctl list",
        "launchctl list | grep com.yesmerge.",
        "launchctl print gui/501/com.yesmerge.runner",
        "launchctl print gui/$(id -u)/com.yesmerge.runner",
        "launchctl print-disabled gui/501",
        "launchctl kickstart -k gui/501/com.yesmerge.dashboard",
        "launchctl bootout",
        "launchctl bootout gui/501/com.shopapp.yesmerge",
        "launchctl bootout gui/501 ~/Library/LaunchAgents/com.shopapp.web.plist",
        "launchctl bootout gui/$(id -u)/com.shopapp.web; launchctl print gui/501/com.yesmerge.runner",
        "launchctl bootout gui/$(id -u)/com.yesmerge.runner --help",
        "launchctl bootout gui/501/$(echo com.shopapp.web); launchctl print gui/501/com.yesmerge.runner",
        "systemctl",
        "systemctl --user",
        "systemctl --user status yesmerge-runner.timer",
        "systemctl --user show yesmerge-runner.service --property=ActiveState",
        "systemctl --user list-timers 'yesmerge-*'",
        "systemctl --user restart yesmerge-dashboard.service",
        "systemctl --user stop",
        "systemctl --user stop shop-web.service",
        "systemctl stop yesmerge-runner.timer",
    ],
)
def test_a_launchctl_or_systemctl_call_that_stops_no_job_of_yesmerge_is_allowed(
    command: str, guard_context: GuardContext
) -> None:
    assert verdict_of(command, guard_context) == ("allow", "")
