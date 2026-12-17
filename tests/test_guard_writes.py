"""The path rules of a write, on the `[guard]` of the made-up project shop-app, and what a call writes for the lease rule, L6."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import KnownGit

from yesmerge.domain.guard import HolderState, held_by_another, judge_call, judge_command, lease_held, written_paths
from yesmerge.domain.guard.verdicts import GuardContext, Verdict, strongest
from yesmerge.models.work import AcquiredBy, BranchLease

PROTECTED = [
    "CLAUDE.md",
    ".agent/shared/coding-standards.md",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".agents/skills/messages-to-the-human/SKILL.md",
    ".codex/config.toml",
    ".codex/mcp/grafana.sh",
    ".gemini/settings.json",
    ".mcp.json",
    ".pre-commit-config.yaml",
    "scripts/plists/x.plist",
    "scripts/daily_log_review/mcp.json",
    "scripts/daily_log_review/prompt.md",
    "scripts/daily_log_review/decisions.md",
    "yesmerge.toml",
]
LIVE_CODE = ["scripts/dev_cycle/policy.py", "scripts/dev_cycle/merge_gate.py", "scripts/production_healthcheck/run.py"]


def write(path: str | Path, context: GuardContext) -> Verdict:
    return judge_call("Write", {"file_path": str(path), "content": "x"}, context)


class TestProtectedPaths:
    @pytest.mark.parametrize("path", PROTECTED)
    def test_warned_on_the_default_branch(self, path: str, master_context: GuardContext) -> None:
        verdict = write(path, master_context)
        assert (verdict.decision, verdict.rule) == ("warn", "protected-path")

    @pytest.mark.parametrize("target", ["CLAUDE.md", ".agent/shared/coding-standards.md", ".claude/settings.json"])
    def test_allowed_on_a_feature_branch(self, target: str, guard_context: GuardContext) -> None:
        for verdict in (judge_command(f"echo x > {target}", guard_context), write(target, guard_context)):
            assert (verdict.decision, verdict.rule) == ("allow", "")

    def test_warned_on_a_detached_head(self, guard_context: GuardContext) -> None:
        detached = replace(guard_context, git=KnownGit(guard_context.cwd, None))
        assert write("CLAUDE.md", detached).rule == "protected-path"

    def test_an_absolute_path_inside_the_checkout(self, master_context: GuardContext) -> None:
        assert write(master_context.cwd / "CLAUDE.md", master_context).decision == "warn"

    def test_a_relative_write_from_a_nested_folder(self, master_context: GuardContext) -> None:
        nested = replace(master_context, cwd=master_context.cwd / "apps" / "shop_web")
        assert judge_command("echo x > ../../.agent/shared/x.md", nested).rule == "protected-path"

    def test_a_branch_edit_of_a_process_document_needs_no_unlock(self, guard_context: GuardContext) -> None:
        verdict = judge_command("sed -i '' 's/agy/claude/' .agent/shared/development-cycle-standards.md", guard_context)
        assert (verdict.decision, verdict.rule) == ("allow", "")

    @pytest.mark.parametrize(
        "command",
        [
            "echo x > CLAUDE.md",
            "sed -i '' 's/a/b/' .agent/shared/development-cycle-standards.md",
            "sed -i.bak -e 's/a/b/' CLAUDE.md",
            "cp plist.xml scripts/plists/com.shopapp.x.plist",
            "ln -s ../../.agents/skills/x .claude/skills/x",
            "rm -rf .claude/settings.local.json",
        ],
    )
    def test_shell_writes_on_the_default_branch(self, command: str, master_context: GuardContext) -> None:
        assert judge_command(command, master_context).rule == "protected-path"

    @pytest.mark.parametrize("path", ["Library/LaunchAgents/com.shopapp.x.plist", ".config/systemd/user/shopapp.timer"])
    def test_the_job_definitions_of_a_scheduler_are_warned_on_any_branch(
        self, guard_context: GuardContext, path: str
    ) -> None:
        verdict = write(Path.home() / path, guard_context)
        assert verdict.decision == "warn"
        assert "is a scheduled job of this machine" in str(verdict)

    @pytest.mark.parametrize(
        "command",
        [
            'cp "$CLAUDE_JOB_DIR/tmp/round1_prompt.txt" ./.git 2>/dev/null',
            "echo x > .git",
            "rm -rf apps/../.git",
            "mv notes.md /elsewhere/checkout/.git",
            "mv .git /tmp/old",
            "rm -rf .git/*",
            "find .git -delete",
        ],
    )
    def test_a_write_over_a_git_entry_is_warned_on_any_branch(self, command: str, guard_context: GuardContext) -> None:
        context = replace(guard_context, environment={"CLAUDE_JOB_DIR": "/jobs/1"})
        verdict = judge_command(command, context)
        assert (verdict.decision, verdict.rule) == ("warn", "protected-path")

    def test_a_file_tool_over_a_git_entry_is_warned_with_the_repair(self, guard_context: GuardContext) -> None:
        verdict = write(".git", guard_context)
        primary, worktree = guard_context.primary_checkout, guard_context.cwd.resolve()
        assert verdict.rule == "protected-path"
        assert f"git -C {primary} worktree repair {worktree}" in verdict.route

    @pytest.mark.parametrize(
        "path",
        [
            ".git/info/exclude",
            ".gitignore",
            ".github/workflows/ci.yml",
            "apps/shop_web/main.py",
            "docs/superpowers/specs/x.md",
            "scripts/dev_db.py",
            "CLAUDE_notes.md",
            ".claude/launch.json",
            "scripts/daily_log_review/runner.py",
            "scripts/dev_cycle/policy.py",
        ],
    )
    def test_ordinary_files(self, path: str, guard_context: GuardContext) -> None:
        assert write(path, guard_context).decision == "allow"


class TestPrimaryCheckout:
    @pytest.mark.parametrize("target", LIVE_CODE)
    def test_live_code_is_refused_from_the_primary_itself(self, target: str, master_context: GuardContext) -> None:
        in_primary = replace(master_context, primary_checkout=master_context.cwd)
        assert write(target, in_primary).rule == "protected-path"

    @pytest.mark.parametrize("target", [*LIVE_CODE, "CLAUDE.md", ".claude/settings.json", ".agent/shared/x.md"])
    def test_protected_files_of_the_primary_are_refused_from_a_worktree(
        self, target: str, guard_context: GuardContext
    ) -> None:
        primary = guard_context.primary_checkout
        assert write(primary / target, guard_context).rule == "protected-path"
        assert judge_command(f"cp {target} {(primary / target).as_posix()}", guard_context).rule == "protected-path"

    def test_ordinary_files_of_the_primary_are_ordinary(self, guard_context: GuardContext) -> None:
        assert write(guard_context.primary_checkout / "apps" / "x.py", guard_context).decision == "allow"

    def test_in_the_primary_itself_the_branch_decides(self, guard_context: GuardContext) -> None:
        here = replace(guard_context, primary_checkout=guard_context.cwd)
        assert write("CLAUDE.md", here).decision == "allow"


class TestWrittenPaths:
    def test_a_file_tool_writes_its_path(self, guard_context: GuardContext) -> None:
        paths = written_paths("Edit", {"file_path": "apps/x.py", "old_string": "a", "new_string": "b"}, guard_context)
        assert paths == [(guard_context.cwd / "apps" / "x.py").resolve()]

    def test_a_command_writes_its_targets_and_where_git_writes(
        self, guard_context: GuardContext, tmp_path: Path
    ) -> None:
        other = tmp_path / "other"
        command = f"echo x > notes.md && cd {other.as_posix()} && git commit -m x && git -C {(tmp_path / 'third').as_posix()} push"
        assert written_paths("Bash", {"command": command}, guard_context) == [
            (guard_context.cwd / "notes.md").resolve(),
            other.resolve(),
            (tmp_path / "third").resolve(),
        ]

    def test_a_copy_to_the_empty_brace_pair_writes_that_word(self, guard_context: GuardContext) -> None:
        paths = written_paths("Bash", {"command": "cp src/a.py {}"}, guard_context)
        assert paths == [(guard_context.cwd / "{}").resolve()]

    def test_a_brace_list_is_one_word(self, guard_context: GuardContext) -> None:
        paths = written_paths("Bash", {"command": "rm x/{a,b}.py"}, guard_context)
        assert paths == [(guard_context.cwd / "x" / "{a,b}.py").resolve()]

    def test_a_shells_command_is_read_inside(self, guard_context: GuardContext) -> None:
        paths = written_paths("Monitor", {"command": 'bash -c "touch a.txt"'}, guard_context)
        assert paths == [(guard_context.cwd / "a.txt").resolve()]

    @pytest.mark.parametrize("assignment", ["S={folder}", "export S={folder}", "T={folder} && S=$T"])
    @pytest.mark.parametrize("separator", [" && ", "; ", "\n"])
    @pytest.mark.parametrize("use", ["$S/c", "${S}/c"])
    def test_a_variable_the_command_assigns_is_read_as_its_value(  # noqa: PLR0913
        self, assignment: str, separator: str, use: str, guard_context: GuardContext, tmp_path: Path
    ) -> None:
        command = f"{assignment.format(folder=tmp_path.as_posix())}{separator}mkdir -p {use}"
        assert written_paths("Bash", {"command": command}, guard_context) == [(tmp_path / "c").resolve()]

    @pytest.mark.parametrize(
        ("command", "written"),
        [
            ("mkdir -p $SCRATCH/c", ["{scratch}/c"]),
            ("mkdir -p ${SCRATCH}/c", ["{scratch}/c"]),
            ("mkdir -p $UNSET/c", []),
            ("S=x touch $S/e", []),
            ("mkdir -p ${UNSET:-{scratch}}/c", []),
            ("touch `pwd`/c", []),
        ],
        ids=["inherited", "inherited-braced", "unknown", "inline-assignment", "parameter-expansion", "backtick"],
    )
    def test_a_known_variable_is_spelled_out_and_any_other_dollar_form_names_no_path(  # noqa: PLR0913
        self, command: str, written: list[str], guard_context: GuardContext, tmp_path: Path
    ) -> None:
        context = replace(guard_context, environment={"SCRATCH": str(tmp_path)})
        command = command.replace("{scratch}", str(tmp_path))
        expected = [Path(path.format(scratch=tmp_path)).resolve() for path in written]
        assert written_paths("Bash", {"command": command}, context) == expected

    def test_a_cd_into_an_assigned_variable_moves_the_folder(self, guard_context: GuardContext, tmp_path: Path) -> None:
        command = f"S={tmp_path.as_posix()} && cd $S && touch a.txt"
        assert written_paths("Bash", {"command": command}, guard_context) == [(tmp_path / "a.txt").resolve()]

    def test_pwd_follows_each_cd(self, guard_context: GuardContext, tmp_path: Path) -> None:
        context = replace(guard_context, environment={"PWD": "/hook/folder"})
        command = f"touch $PWD/a && cd {tmp_path.as_posix()} && touch $PWD/b"
        assert written_paths("Bash", {"command": command}, context) == [
            (guard_context.cwd / "a").resolve(),
            (tmp_path / "b").resolve(),
        ]

    def test_an_assigned_variable_reaches_the_path_rules(self, master_context: GuardContext) -> None:
        assert judge_command("F=CLAUDE.md && echo x > $F", master_context).decision == "warn"

    @pytest.mark.parametrize(
        ("tool", "tool_input"),
        [
            ("Bash", {"command": "git status && git log -1 | head"}),
            ("Bash", {"command": "git diff main 2>&1 | head; echo oops >&2; ls 2>/dev/null; ls >&-"}),
            ("mcp__github__get_me", {}),
            ("Read", {"file_path": "x"}),
        ],
    )
    def test_reads_write_nothing(self, tool: str, tool_input: dict[str, object], guard_context: GuardContext) -> None:
        assert written_paths(tool, tool_input, guard_context) == []


def lease(session_id: str | None, acquired_by: AcquiredBy = "runner") -> BranchLease:
    at = datetime(2026, 9, 26, 9, 0, tzinfo=UTC)
    return BranchLease(
        id=1,
        work_item_id=1,
        session_id=session_id,
        acquired_by=acquired_by,
        started_at=at,
        ended_at=None,
        end_reason=None,
        project_id=1,
        branch="feature-x",
    )


class TestLeaseHeld:
    @pytest.mark.parametrize(
        ("state", "fact"),
        [
            ("in a turn", "is in the middle of a turn or runs a job"),
            ("unknown", "may be in the middle of a turn, because the session list could not be read"),
        ],
    )
    def test_a_holder_in_a_turn_or_unknown_is_warned_on(self, state: HolderState, fact: str) -> None:
        verdict = lease_held(lease("holder"), state)
        assert verdict is not None and verdict.decision == "warn" and verdict.rule == "lease-held"
        assert verdict.reason == f"feature-x is held by session holder, which {fact}"
        assert verdict.route == "Wait until that turn ends, or work in another branch."

    @pytest.mark.parametrize("state", ["at rest", "gone"])
    def test_a_holder_at_rest_or_gone_lets_the_write_run(self, state: HolderState) -> None:
        assert lease_held(lease("holder"), state) is None

    @pytest.mark.parametrize("held", [None, lease(None), lease("writer", "human")])
    def test_no_lease_an_unbound_claim_and_the_writers_own_lease_are_held_by_no_other(
        self, held: BranchLease | None
    ) -> None:
        assert held_by_another(held, "writer") is None

    def test_another_sessions_lease_is_held_by_another(self) -> None:
        held = lease("holder")
        assert held_by_another(held, "writer") == held


def warn(rule: str) -> Verdict:
    return Verdict(decision="warn", rule=rule, reason="x")


def refuse(rule: str) -> Verdict:
    return Verdict(decision="refuse", rule=rule, reason="x")


class TestStrongest:
    def test_the_first_warning_wins_and_names_every_rule_that_warned_each_once(self) -> None:
        warnings = [warn("merge-route"), None, warn("owner-role"), warn("merge-route"), warn("tool-install")]
        assert strongest(warnings) == warn("merge-route").model_copy(
            update={"also_warned": ("owner-role", "tool-install")}
        )
        assert strongest([warn("merge-route")]) == warn("merge-route")

    def test_a_refusal_beats_the_warnings_and_names_no_warned_rule(self) -> None:
        assert strongest([warn("merge-route"), refuse("guard-state")]) == refuse("guard-state")
