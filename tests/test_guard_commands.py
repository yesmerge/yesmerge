"""The guard's rules on shell commands, rule by rule, on the `[guard]` of a made-up project,
shop-app, in `guard_rules.toml`."""

from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from conftest import GUARD_RULES, KnownGit

from yesmerge.config import private_text
from yesmerge.domain.guard import judge_call, judge_command, shell
from yesmerge.domain.guard.paths import UNRESOLVABLE, folder_after, resolve
from yesmerge.domain.guard.shell import simple_commands, spell_out, split_commands, strip_prefixes
from yesmerge.domain.guard.verdicts import ALLOW, GuardContext, refuses
from yesmerge.models.guard import GuardSection

ROUTES = GUARD_RULES.routes
#: A command of each production rule, with the rule's verdict.
PRODUCTION_COMMANDS = {
    "SHOP_ENV=production uv run python -m scripts.state_party_materializer": ("warn", "owner-role"),
    "psql -d db -c 'UPDATE orders SET x=1'": ("warn", "production-db-write"),
    "uv run python -m database.migrate apply --target production": ("warn", "production-migration"),
    "dropdb db": ("refuse", "production-db-drop"),
}
#: The most lines that the shell reader may have, by section 3.2 of the soft-guard design spec.
READER_LINE_LIMIT = 220


def test_the_shell_reader_holds_its_line_limit() -> None:
    """The human set the limit after the reader grew past it one missed spelling at a time.
    A change that needs more lines asks the human to raise the limit."""
    line_count = len(Path(shell.__file__).read_text(encoding="utf-8").splitlines())
    assert line_count <= READER_LINE_LIMIT, (
        f"shell.py has {line_count} lines, over the limit of {READER_LINE_LIMIT}. Ask the human to raise the limit."
    )


class TestReader:
    @pytest.mark.parametrize(
        ("command", "commands"),
        [
            ("a; b && c || d | e\nf & g", [["a"], ["b"], ["c"], ["d"], ["e"], ["f"], ["g"]]),
            ("(a) ; { b; }", [["a"], ["{", "b"], ["}"]]),
            ('git commit -m "gh pr merge; rm -rf x"', [["git", "commit", "-m", "gh pr merge; rm -rf x"]]),
            ("cat > notes.md <<'EOF'\ngh pr merge 12\nEOF\necho done", [["cat"], ["echo", "done"]]),
            ("cat <<-EOF\n\tgh pr merge 12\n\tEOF\necho done", [["cat"], ["echo", "done"]]),
            ("cat <<< 'x'\necho done", [["cat"], ["echo", "done"]]),
            (
                "gh pr comment 1 --body \"$(cat <<'EOF'\nit's done\nEOF\n)\"",
                [["gh", "pr", "comment", "1", "--body", "$(cat <<'EOF'\n)"]],
            ),
            ("echo a # note ; rm x\necho b", [["echo", "a"], ["echo", "b"]]),
            ("curl https://example.com/page#top", [["curl", "https://example.com/page#top"]]),
            ("echo a \\\n b", [["echo", "a", "b"]]),
            ("sed -i '' x f", [["sed", "-i", "", "x", "f"]]),
        ],
    )
    def test_the_simple_commands_of_a_command(self, command: str, commands: list[list[str]]) -> None:
        assert split_commands(command) == commands

    @pytest.mark.parametrize("command", ["echo 'open", 'echo "open', "echo \\"])
    def test_a_command_that_shlex_cannot_split_is_allowed_and_logged(
        self, command: str, guard_context: GuardContext
    ) -> None:
        assert split_commands(command) is None
        verdict = judge_command(f"gh pr merge 1; {command}", guard_context)
        assert (verdict.decision, verdict.rule) == ("allow", "guard-unread")

    PREFIXES: list[tuple[list[str], tuple[dict[str, str], list[str]]]] = [
        (["A=1", "B=2", "git", "push"], ({"A": "1", "B": "2"}, ["git", "push"])),
        (["export", "A=1"], ({"A": "1"}, [])),
        (["sudo", "-u", "root", "-E", "git", "push"], ({}, ["git", "push"])),
        (["sudo", "--user", "root", "docker", "volume"], ({}, ["docker", "volume"])),
        (["env", "--unset", "HOME", "--chdir=/tmp", "gh"], ({}, ["gh"])),
        (["env", "-i", "A=1", "psql"], ({"A": "1"}, ["psql"])),
        (["nohup", "time", "-p", "command", "exec", "gh"], ({}, ["gh"])),
        (["timeout", "-k", "5", "--foreground", "60", "gh", "pr"], ({}, ["gh", "pr"])),
        (["nice", "-n", "10", "caffeinate", "-i", "-t", "60", "git", "push"], ({}, ["git", "push"])),
        (["xargs", "-0", "-n", "1", "-I{}", "gh", "pr"], ({}, ["gh", "pr"])),
        (["if", "!", "then", "{", "/usr/bin/git", "push"], ({}, ["git", "push"])),
    ]

    @pytest.mark.parametrize(("tokens", "expected"), PREFIXES)
    def test_the_prefixes_before_the_program(
        self, tokens: list[str], expected: tuple[dict[str, str], list[str]]
    ) -> None:
        assert strip_prefixes(tokens) == expected

    def test_a_redirect_and_its_descriptors_leave_the_words(self, guard_context: GuardContext) -> None:
        commands = simple_commands("rm x 2>/dev/null >&2 > log", guard_context)
        assert commands is not None
        assert (commands[0].words, commands[0].redirects) == (["rm", "x"], [(">", "/dev/null"), (">", "log")])

    def test_a_shell_dash_c_is_read_one_level_deep(self, guard_context: GuardContext) -> None:
        assert judge_command('bash -lc "git push origin master"', guard_context).rule == "push-to-master"
        assert judge_command("""bash -c 'bash -c "gh pr merge 1"'""", guard_context).decision == "allow"

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("SHOP_ENV=production bash -c 'echo x'", ("warn", "owner-role")),
            ("DB_USER=dev bash -c 'uv run python -m scripts.foo'", ("warn", "owner-role")),
            ("PGDATABASE=db bash -c 'psql'", ("warn", "production-db-write")),
            ("bash -c 'echo hi' > ~/.local/bin/yesmerge", ("refuse", "guard-state")),
        ],
    )
    def test_a_shell_dash_c_keeps_its_assignments_and_its_redirects(
        self, command: str, expected: tuple[str, str], guard_context: GuardContext
    ) -> None:
        verdict = judge_command(command, guard_context)
        assert (verdict.decision, verdict.rule) == expected

    def test_the_inner_commands_inherit_the_assignments_of_the_shell(self, guard_context: GuardContext) -> None:
        commands = simple_commands("PGUSER=shop_dev bash -c 'psql -d db'", guard_context)
        assert commands is not None
        assert [command.words[0] for command in commands] == ["psql", "bash"]
        assert commands[0].context.environment["PGUSER"] == "shop_dev"

    def test_cd_dash_moves_into_no_folder(self, guard_context: GuardContext) -> None:
        commands = simple_commands("cd - && ls", guard_context)
        assert commands is not None
        assert commands[1].context.cwd == UNRESOLVABLE

    def test_an_unsplittable_shell_dash_c_text_leaves_the_command_unread(self, guard_context: GuardContext) -> None:
        verdict = judge_command("""bash -c "echo 'open" && gh pr merge 1""", guard_context)
        assert (verdict.decision, verdict.rule) == ("allow", "guard-unread")

    @pytest.mark.parametrize("command", ["git", "git -C sub"])
    def test_git_without_a_subcommand_is_allowed(self, command: str, master_context: GuardContext) -> None:
        assert judge_command(command, master_context) == ALLOW

    def test_a_path_in_an_unknown_users_home_lies_in_no_folder(self, guard_context: GuardContext) -> None:
        assert resolve(Path("~no-such-user-x/yesmerge"), guard_context) == UNRESOLVABLE

    def test_cd_moves_the_folder_of_the_later_commands(self, guard_context: GuardContext) -> None:
        commands = simple_commands("cd sub && pushd .. && ls", guard_context)
        assert commands is not None
        assert [command.context.cwd for command in commands] == [
            guard_context.cwd,
            guard_context.cwd / "sub",
            guard_context.cwd,
        ]

    @pytest.mark.parametrize(
        ("words", "folder"),
        [
            (["ls", "sub"], Path("/a/b").resolve()),
            (["cd", "sub"], Path("/a/b/sub").resolve()),
            (["pushd", "-q", ".."], Path("/a").resolve()),
            (["cd", "/top"], Path("/top").resolve()),
            (["cd", "-"], UNRESOLVABLE),
            (["cd", "$X"], UNRESOLVABLE),
            ([], Path("/a/b").resolve()),
        ],
    )
    def test_the_folder_after_a_simple_command(self, words: list[str], folder: Path) -> None:
        assert folder_after(words, Path("/a/b").resolve()) == folder

    @pytest.mark.parametrize(
        ("word", "spelled"),
        [("$W/src", "/a/src"), ("${W}x", "/ax"), ("$OTHER", "$OTHER"), ("plain", "plain")],
    )
    def test_a_known_variable_is_spelled_out(self, word: str, spelled: str) -> None:
        assert spell_out(word, {"W": "/a"}) == spelled

    def test_a_cd_to_an_unresolvable_folder_moves_into_no_folder(self, guard_context: GuardContext) -> None:
        commands = simple_commands("cd $UNSET && ls", guard_context)
        assert commands is not None
        assert commands[1].context.cwd == UNRESOLVABLE


@pytest.mark.parametrize(
    ("command", "rule"),
    [
        ("docker volume rm infra_pg", "docker-destructive"),
        ("sudo docker system prune -af", "docker-destructive"),
        ("dropdb db", "production-db-drop"),
        ("dropdb -U shop_dev -h localhost db", "production-db-drop"),
        ("psql -U shop_dev -d postgres -c 'DROP DATABASE db'", "production-db-drop"),
        ('docker exec pg psql -U dev -c "drop database if exists \\"db\\";"', "production-db-drop"),
        ("SHOP_ENV=production psql -d db -c 'DROP DATABASE db'", "production-db-drop"),
    ],
)
def test_the_refusals(command: str, rule: str, guard_context: GuardContext) -> None:
    verdict = judge_command(command, guard_context)
    assert (verdict.decision, verdict.rule) == ("refuse", rule)
    assert all((verdict.reason, verdict.consequence, verdict.route))


@pytest.mark.parametrize(
    ("command", "rule"),
    [
        ("git push origin master", "push-to-master"),
        ("git push origin HEAD:master", "push-to-master"),
        ("/usr/bin/git push origin master", "push-to-master"),
        ("sudo -u root git push origin master", "push-to-master"),
        ("while git push origin master; do break; done", "push-to-master"),
        ("git push --force origin other-branch", "force-push-foreign"),
        ("git push origin +other-branch", "force-push-foreign"),
        ("gh pr merge 12 --merge", "merge-route"),
        ("gh -R msoikis/devcycle pr merge 1", "merge-route"),
        ("gh --repo=msoikis/devcycle --hostname github.com pr merge 1", "merge-route"),
        ("gh -R o/r api -X PUT repos/o/r/pulls/12/merge", "merge-route"),
        ("gh --repo o/r pr edit 12 --add-label tier:auto", "tier-label-edit"),
        ("gh -Rmsoikis/devcycle pr merge 1", "merge-route"),
        ("gh pr -R o/r merge 1", "merge-route"),
        ("gh issue --repo=o/r edit 12 --remove-label tier:human", "tier-label-edit"),
        ("xargs --arg-file commands --max-args 1 gh pr merge", "merge-route"),
        ("timeout 60 gh pr merge 1", "merge-route"),
        ("nice gh pr merge 1", "merge-route"),
        ("echo 1 | xargs gh pr merge", "merge-route"),
        ("cd apps && gh pr merge 3", "merge-route"),
        ("if true; then gh pr merge 5; fi", "merge-route"),
        ("echo a # note\ngh pr merge 3", "merge-route"),
        ("curl https://example.com/page#top && gh pr merge 3", "merge-route"),
        ("x=$(gh pr merge 3)", "merge-route"),
        ('sh -ec "gh pr merge 3"', "merge-route"),
        ("gh api -X PUT repos/o/r/pulls/12/merge", "merge-route"),
        ("gh api repos/o/r/pulls/12/merge -fmerge_method=squash", "merge-route"),
        ("gh api -XPUT repos/o/r/pulls/12/merge", "merge-route"),
        ("gh api --method=PUT repos/o/r/pulls/12/merge?x=1", "merge-route"),
        ("gh api repos/o/r/pulls/12/merge -f merge_method=squash", "merge-route"),
        ("gh pr edit 12 --add-label tier:auto", "tier-label-edit"),
        ("gh issue edit 12 --remove-label=tier:human", "tier-label-edit"),
        ("gh issue view 12 --comments", "comment-read"),
        ("gh pr view 12 -c", "comment-read"),
        ("gh issue view 12 --comments=true", "comment-read"),
        ("gh -R o/r pr view 12 --json title,comments", "comment-read"),
        ("gh pr view 12 --json=comments", "comment-read"),
        ("gh issue list --json number,comments", "comment-read"),
        ("gh api repos/o/r/issues/12/comments", "comment-read"),
        ("gh api --paginate repos/o/r/pulls/12/comments?per_page=100", "comment-read"),
        ("gh pr view 12 --json title,reviews", "comment-read"),
        ("gh pr list --json=number,latestReviews", "comment-read"),
        ("gh api repos/o/r/pulls/12/reviews", "comment-read"),
        ("gh api repos/{owner}/{repo}/pulls/12/reviews --jq '.[].state'", "comment-read"),
        ("gh api -X GET repos/o/r/pulls/12/reviews -f per_page=100", "comment-read"),
        ("gh api -ii repos/o/r/pulls/12/reviews", "comment-read"),
        ("gh label delete tier:auto", "tier-label-edit"),
        ("tee ~/Library/LaunchAgents/com.shopapp.x.plist < plist.xml", "protected-path"),
        ("uv run python -m database.migrate apply --target production", "production-migration"),
        ("uv run python -m database.migrate apply --target=production", "production-migration"),
        ("uv run python -m database.migrate --target production apply", "production-migration"),
        ("make deploy --target production", "production-migration"),
        ("DB_USER=dev uv run python -m scripts.foo", "owner-role"),
        ("export DB_USER=dev && uv run pytest", "owner-role"),
        ("env -i DB_USER=dev uv run python -m scripts.foo", "owner-role"),
        ("SHOP_ENV=production uv run python -m database.migrate apply", "owner-role"),
        ("SHOP_ENV=production uv run python -m scripts.production_healthcheck.run", "owner-role"),
        ("psql -d db -c 'UPDATE orders SET x=1'", "production-db-write"),
        ("psql postgresql://dev@localhost/db -f fix.sql", "production-db-write"),
        ("psql -d db <<'EOF'\nDELETE FROM orders WHERE id = 1\nEOF", "production-db-write"),
        ("psql -d db < fix.sql", "production-db-write"),
        ('git commit -m "$(cat <<\'EOF\'\nSupport 27" screens\nEOF\n)" && gh pr merge 12', "merge-route"),
    ],
)
def test_the_warnings(command: str, rule: str, guard_context: GuardContext) -> None:
    verdict = judge_command(command, guard_context)
    assert (verdict.decision, verdict.rule) == ("warn", rule)
    assert all((verdict.reason, verdict.consequence, verdict.route))


@pytest.mark.parametrize(
    "command",
    [
        "gh pr view 293 --json state",
        "gh issue view 12",
        "gh issue view 12 --comments=false",
        "gh api repos/o/r/issues/41/comments --raw-field=body=done",
        "gh api repos/o/r/issues/41/comments -fbody=done",
        "gh pr comment 41 --body '--json=comments'",
        "gh api repos/o/r/pulls/comments/4891112633",
        "gh api --method POST repos/o/r/pulls/12/comments/5/replies -f body=fixed",
        "gh api repos/o/r/issues/12/comments -f body=done",
        "gh pr comment 12 --body done",
        "gh pr review 12 --comment -b 'looks fine'",
        "gh label create tier:auto --color 1F7A4D",
        "gh pr edit 12 --add-label bug",
        "uv run python -m scripts.dev_cycle.merge_gate demote 12 --to B --reason 'budget exceeded'",
        "git push",
        "git push origin feature-x",
        "git push --force-with-lease origin feature-x",
        "git commit -m 'feat: x'",
        "git -C ~/dev/primary log -1",
        "launchctl print gui/501/com.shopapp.shop-web",
        "launchctl kickstart -k gui/501/com.shopapp.shop-web",
        "launchctl bootout gui/501/com.shopapp.ai-search",
        "pkill -f shop_web.main",
        "sudo killall ai-search",
        "pkill -f 'uv run pytest'",
        "dropdb dev_feature",
        "dropdb -U db -h localhost --maintenance-db db dev_feature",
        "psql -d postgres -c 'DROP DATABASE dev_db'",
        "psql -d postgres -c 'DROP DATABASE db_copy'",
        'git commit -m "DROP DATABASE db"',
        "uv run python -m database.migrate apply",
        "uv run python -m database.migrate apply --target test",
        "uv run python -m database.migrate list --target production",
        "psql -X -U shop_dev -d db -c 'SELECT count(*) FROM orders'",
        "psql -U shop_dev -d db -c '\\d orders'",
        "psql -U shop_dev -d db -f dump.sql",
        "psql -d dev_feature -c 'DELETE FROM scratch'",
        "psql -X -U shop_dev -d db --command='SELECT 1'",
        "psql -X postgresql://shop_dev@localhost/db -c 'SELECT 1'",
        "psql -U shop_dev -d db -c 'COPY orders FROM STDIN'",
        "psql -U shop_dev -d db -c '\\i /tmp/write.sql'",
        "gh api repos/o/r/pulls/12/comments -F body=@reply.md",
        "gh api repos/{owner}/{repo}/pulls/12/comments -f commit_id=abc123 -f path=src/a.py -F line=7 "
        "-f side=RIGHT -F body=@/tmp/tmp.Xq3/finding.md",
        "gh pr comment 12 --body-file /tmp/tmp.Xq3/finding.md",
        "gh api repos/o/r/pulls/12/comments/9/replies -F body=@reply.md",
        "gh api repos/o/r/issues/12/comments -f body=@reply.md",
        "gh api --method PATCH repos/o/r/pulls/comments/9 --input correction.json",
        "gh api -X POST repos/o/r/issues/1/comments -f body='[Claude] ok'",
        "gh api -X POST repos/o/r/issues/1/comments --input body.json",
        "gh api repos/o/r/pulls/12/files?per_page=100",
        "gh api -X GET repos/o/r/issues/294 -f per_page=1",
        "gh pr view 12 --json reviewDecision",
        "gh api repos/o/r/pulls/12/reviews -f event=COMMENT",
        "gh api -X GET repos/o/r/pulls/12/merge",
        "gh api --method=get repos/o/r/issues/12/labels",
        "gh api repos/o/r/pulls/12/requested_reviewers",
        "gh api -XGET repos/o/r/pulls/12/merge",
        "gh api -i --paginate=true repos/o/r/pulls/12/comments -XPOST -fbody=ok",
        "docker compose -f infra/docker-compose.yml restart loki",
        "curl https://shop.example.com/",
        "curl -X POST https://hooks.slack.com/services/T/B/x -d '{}'",
        "echo x > apps/shop_web/notes.md",
        "cat > notes.md <<'EOF'\nrm -rf CLAUDE.md\nEOF",
        "cat > notes.md <<'EOF'\nit doesn't\necho x > CLAUDE.md\nEOF",
        'git commit -m "docs: mention gh pr merge and launchctl kickstart"',
        "env FOO=bar uv run pytest",
        "env -S 'FOO=bar uv run pytest'",
        "sudo -nu root git status",
        "/usr/bin/git status",
        "SHOP_ENV=development uv run python -m scripts.dev_db --create",
        'bash -lc "uv run pytest"',
        "DB_NAME=db uv run python -m scripts.some_read_only_script",
        "uv run python -m scripts.dev_cycle.merge_gate deliver 12",
        "install -m 644 build/app.conf /tmp/app.conf",
        "dd if=/dev/zero of=/tmp/blank bs=1m count=1",
        "if true; then gh pr view 5; fi",
        "for x in 1 2; do git push origin feature-x; done",
        "echo if then else do ! gh pr merge 5",
        "[[ -f x ]] && gh pr view 5",
        'git commit -m "$(cat <<\'EOF\'\nSupport 27" screens, it\'s done\nEOF\n)" && gh pr create --title "Fix #12"',
        "gh api repos/o/r/pulls/12/reviews -f event=APPROVE",
        "gh api repos/o/r/issues/12/labels -f labels[]=tier:auto",
        "gh api -X PATCH repos/o/r/issues/12 -F body=@description.md",
        "gh api graphql -f query='mutation { mergePullRequest }'",
        "gh api graphql --input approval.json",
        "git --git-dir=../primary/.git commit -m x",
        "git push origin $BRANCH",
        "gh pr merge --help",
        "gh -R o/r pr view 12",
        "timeout 60 gh pr merge --help",
        "echo 1 | xargs gh pr view",
        "gh api -X PUT repos/o/r/pulls/12/merge --help",
        "gh pr $'merge' 12",
        "gh pr {merge,} 12",
    ],
)
def test_allowed_commands(command: str, guard_context: GuardContext) -> None:
    assert judge_command(command, guard_context).decision == "allow"


def test_a_tier_label_warning_names_both_routes(guard_context: GuardContext) -> None:
    verdict = judge_command("gh pr edit 12 --add-label tier:human", guard_context)
    assert verdict.rule == "tier-label-edit"
    assert ROUTES.demote in verdict.route and ROUTES.promote in verdict.route


def test_the_merge_warning_names_the_merge_route(guard_context: GuardContext) -> None:
    verdict = judge_command("gh pr merge 12", guard_context)
    assert (verdict.decision, verdict.rule, verdict.route) == ("warn", "merge-route", ROUTES.merge)


def test_without_guard_routes_a_warning_names_the_tools_commands(guard_context: GuardContext) -> None:
    bare = replace(guard_context, rules=GuardSection())
    assert judge_command("gh pr merge 12", bare).route == "yesmerge deliver <pr>"


def with_checkouts(context: GuardContext, *others: KnownGit) -> GuardContext:
    """The context whose git facts also know the given checkouts of registered projects."""
    assert isinstance(context.git, KnownGit)
    return replace(context, git=replace(context.git, others=others))


class TestBranchRules:
    def test_a_bare_push_from_the_default_branch(self, master_context: GuardContext) -> None:
        assert judge_command("git push", master_context).rule == "push-to-master"

    @pytest.mark.parametrize("command", ["git commit -m x", "git merge feature-x"])
    def test_a_commit_on_the_default_branch(self, command: str, master_context: GuardContext) -> None:
        assert judge_command(command, master_context).rule == "commit-on-master"

    @pytest.mark.parametrize(
        "command",
        [
            "cd {primary} && git commit -m x",
            "if true; then cd {primary}; fi; git commit -m x",
            "git -C {primary} merge origin/master",
            "cd {primary}/apps && git -C .. commit -m x",
            "git -C {primary} -C . commit -m x",
        ],
    )
    def test_a_commit_moved_into_a_checkout_on_the_default_branch(
        self, command: str, guard_context: GuardContext
    ) -> None:
        primary = guard_context.primary_checkout
        context = with_checkouts(guard_context, KnownGit(primary, "master", "master"))
        assert judge_command(command.format(primary=primary.as_posix()), context).rule == "commit-on-master"

    @pytest.mark.parametrize(
        "command",
        ["cd {worktree} && git merge origin/master", "git -C {worktree} commit -m x", "cd {worktree} && git push"],
    )
    def test_a_write_moved_from_the_default_branch_into_a_feature_checkout(
        self, command: str, master_context: GuardContext
    ) -> None:
        worktree = master_context.cwd.parent / "worktree"
        context = with_checkouts(master_context, KnownGit(worktree, "feature-y", "feature-y"))
        assert judge_command(command.format(worktree=worktree.as_posix()), context).decision == "allow"

    def test_a_push_moved_into_a_checkout_is_judged_by_that_checkouts_branch(self, guard_context: GuardContext) -> None:
        primary = guard_context.primary_checkout
        context = with_checkouts(guard_context, KnownGit(primary, "master", None))
        assert judge_command(f"cd {primary.as_posix()} && git push", context).rule == "push-to-master"
        assert (
            judge_command(f"git -C {primary.as_posix()} push -f origin feature-x", context).rule == "force-push-foreign"
        )

    @pytest.mark.parametrize(
        "command",
        ["cd {scratch} && git commit -m x", "git -C {scratch} commit -m x", "git -C {scratch} push origin feature-z"],
    )
    def test_a_write_in_a_repository_of_no_registered_project(self, command: str, master_context: GuardContext) -> None:
        scratch = master_context.cwd.parent / "scratch"
        assert judge_command(command.format(scratch=scratch.as_posix()), master_context).decision == "allow"

    @pytest.mark.parametrize(
        ("command", "rule"),
        [
            ("git -C {scratch} push origin master", "push-to-master"),
            ("git -C {scratch} push -f origin feature-z", "force-push-foreign"),
        ],
    )
    def test_a_push_from_a_repository_of_no_registered_project_may_still_reach_the_default_branch(
        self, command: str, rule: str, guard_context: GuardContext
    ) -> None:
        scratch = guard_context.cwd.parent / "scratch"
        assert judge_command(command.format(scratch=scratch.as_posix()), guard_context).rule == rule

    @pytest.mark.parametrize("command", ["cd {scratch} && git push", "git -C {scratch} push origin HEAD"])
    def test_a_push_whose_target_the_guard_cannot_tell_is_allowed(
        self, command: str, guard_context: GuardContext
    ) -> None:
        scratch = guard_context.cwd.parent / "scratch"
        assert judge_command(command.format(scratch=scratch.as_posix()), guard_context).decision == "allow"

    def test_the_default_branch_comes_from_the_project(self, guard_context: GuardContext) -> None:
        on_main = replace(guard_context, git=KnownGit(guard_context.cwd, "feature-x", "feature-x", default="main"))
        assert judge_command("git push origin main", on_main).rule == "push-to-master"
        assert judge_command("git push origin master", on_main).decision == "allow"

    def test_a_force_push_to_the_sessions_own_branch(self, guard_context: GuardContext) -> None:
        assert judge_command("git push -f origin feature-x", guard_context).decision == "allow"
        assert judge_command("git push -f", guard_context).decision == "allow"


class TestProductionWrites:
    @pytest.mark.parametrize("fixture", ["guard_context", "master_context", "primary_context"])
    @pytest.mark.parametrize("command", ["SHOP_ENV=production uv run python -m scripts.any_script --any 1"])
    def test_an_owner_assignment_warns_from_any_checkout(
        self, command: str, fixture: str, request: pytest.FixtureRequest
    ) -> None:
        context: GuardContext = request.getfixturevalue(fixture)
        verdict = judge_command(command, context)
        assert (verdict.decision, verdict.rule) == ("warn", "owner-role")
        assert refuses(verdict, "blocking") and not refuses(verdict, "advisory")

    def test_a_production_migration_warns_in_the_primary_checkout(self, primary_context: GuardContext) -> None:
        verdict = judge_command("uv run python -m database.migrate apply --target production", primary_context)
        assert (verdict.decision, verdict.rule) == ("warn", "production-migration")


class TestOwnerRole:
    @pytest.mark.parametrize(
        "command",
        [
            "SHOP_ENV=production uv run python -m database.migrate apply",
            "DB_USER=dev uv run pytest",
        ],
    )
    def test_warned_and_not_refused(self, command: str, guard_context: GuardContext) -> None:
        verdict = judge_command(command, guard_context)
        assert (verdict.decision, verdict.rule) == ("warn", "owner-role")

    def test_the_inherited_environment_counts(self, guard_context: GuardContext) -> None:
        inherited = replace(guard_context, environment={"SHOP_ENV": "production"})
        verdict = judge_command("uv run python -m database.migrate apply", inherited)
        assert (verdict.decision, verdict.rule) == ("warn", "owner-role")

    def test_an_inline_assignment_wins_over_the_inherited_environment(self, guard_context: GuardContext) -> None:
        inherited = replace(guard_context, environment={"SHOP_ENV": "production"})
        command = "SHOP_ENV=development uv run python -m database.migrate apply"
        assert judge_command(command, inherited).decision == "allow"

    def test_inherited_pg_settings_make_plain_psql_a_production_target(self, guard_context: GuardContext) -> None:
        owner = replace(guard_context, environment={"PGDATABASE": "db", "PGUSER": "dev"})
        assert judge_command("psql -c 'SELECT 1'", owner).rule == "production-db-write"
        read_only = replace(guard_context, environment={"PGDATABASE": "db", "PGUSER": "shop_dev"})
        assert judge_command("psql -X -c 'SELECT 1'", read_only).decision == "allow"

    @pytest.mark.parametrize(
        "command",
        [
            "psql -X -U shop_read -d db -c 'SELECT 1'",
            "psql postgresql://shop_read@localhost/db -X -c 'SELECT 1'",
        ],
    )
    def test_production_psql_is_only_the_read_only_role(self, command: str, guard_context: GuardContext) -> None:
        verdict = judge_command(command, guard_context)
        assert verdict.rule == "production-db-write" and "read-only role shop_dev" in verdict.route


class TestModes:
    def test_a_refusal_refuses_in_both_modes(self, guard_context: GuardContext) -> None:
        verdict = judge_command("docker volume rm infra_pg", guard_context)
        assert verdict.decision == "refuse" and refuses(verdict, "advisory") and refuses(verdict, "blocking")

    def test_a_warning_refuses_in_blocking_mode_only(self, guard_context: GuardContext) -> None:
        verdict = judge_command("gh pr merge 12", guard_context)
        assert verdict.decision == "warn" and not refuses(verdict, "advisory") and refuses(verdict, "blocking")

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("gh pr merge --help", ("allow", "")),
            ("gh pr merge 12", ("warn", "merge-route")),
            ("bash -c 'gh pr merge --help'", ("allow", "")),
            ("gh pr merge --help && gh pr merge 12", ("warn", "merge-route")),
            ("DB_USER=dev psql --help", ("allow", "")),
            ("docker volume rm infra_pg --help", ("refuse", "docker-destructive")),
        ],
        ids=["help", "no-help", "nested-help", "help-in-one-command-only", "owner-role-with-help", "refusal-with-help"],
    )
    def test_a_command_that_holds_help_gets_no_warning_and_a_refusal_still_judges_it(
        self, command: str, expected: tuple[str, str], guard_context: GuardContext
    ) -> None:
        verdict = judge_command(command, guard_context)
        assert (verdict.decision, verdict.rule) == expected

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("SHOP_ENV=production uv run python -m scripts.live_read --site x", ("allow", "")),
            ("bash -c 'DB_USER=dev uv run python -m scripts.live_read'", ("allow", "")),
            ("SHOP_ENV=production uv run python -m scripts.live_reader", ("warn", "owner-role")),
            ("SHOP_ENV=production uv run python -m scripts.foo scripts.live_read", ("warn", "owner-role")),
            (
                "uv run python -m scripts.live_read && SHOP_ENV=production uv run python -m scripts.foo",
                ("warn", "owner-role"),
            ),
            ("uv run python -m scripts.live_read; dropdb db", ("refuse", "production-db-drop")),
        ],
        ids=[
            "read",
            "nested-read",
            "longer-word",
            "read-words-later",
            "write-in-another-command",
            "refusal-beside-read",
        ],
    )
    def test_a_production_read_gets_no_production_warning_and_every_other_rule_still_judges_it(
        self, command: str, expected: tuple[str, str], guard_context: GuardContext
    ) -> None:
        verdict = judge_command(command, guard_context)
        assert (verdict.decision, verdict.rule) == expected

    def test_a_production_read_that_writes_a_protected_path_is_still_warned(self, master_context: GuardContext) -> None:
        verdict = judge_command("uv run python -m scripts.live_read > CLAUDE.md", master_context)
        assert (verdict.decision, verdict.rule) == ("warn", "protected-path")

    def test_an_allow_never_refuses(self, guard_context: GuardContext) -> None:
        assert not refuses(judge_command("pkill -f shop_web.main", guard_context), "blocking")


class TestMonitor:
    def test_a_forbidden_command_is_judged(self, guard_context: GuardContext) -> None:
        verdict = judge_call("Monitor", {"command": "DB_USER=dev uv run python -m scripts.foo"}, guard_context)
        assert verdict.rule == "owner-role"

    def test_a_websocket_watch_carries_no_command(self, guard_context: GuardContext) -> None:
        assert judge_call("Monitor", {"ws": {"url": "wss://example.test"}}, guard_context).decision == "allow"


@pytest.mark.parametrize(("command", "expected"), PRODUCTION_COMMANDS.items())
def test_each_production_rule(command: str, expected: tuple[str, str], guard_context: GuardContext) -> None:
    verdict = judge_command(command, guard_context)
    assert (verdict.decision, verdict.rule) == expected


@pytest.mark.parametrize("command", PRODUCTION_COMMANDS)
def test_a_project_without_production_rules_has_none(command: str, guard_context: GuardContext) -> None:
    assert judge_command(command, replace(guard_context, rules=GuardSection())).decision == "allow"


def test_a_folder_named_in_a_cd_is_read_from_the_home_folder(guard_context: GuardContext) -> None:
    """`cd` alone goes home."""
    verdict = judge_command("cd && cd .local/state && rm -rf -- yesmerge", guard_context)
    assert verdict.rule == "guard-state"


#: The place of the home folder in a command of a test. The test fills it in, because each worker of
#: pytest-xdist has a home folder of its own, and the ids of the cases must not differ between workers.
HOME = "<home>"


#: A value in the form of a GitHub token, which the rule `public-text` refuses in a public text.
GITHUB_TOKEN = "ghp_" + "a1" * 18


def with_home(command: str) -> str:
    """The command with the home folder in place of `HOME`."""
    return command.replace(HOME, Path.home().as_posix())


@dataclass
class VisibilityReads:
    """The fact `repository_is_private` of a test: the answer, and each repository and folder that a
    rule asked about."""

    private: bool = False
    asked: list[tuple[str, Path]] = field(default_factory=list[tuple[str, Path]])

    def __call__(self, repository: str, folder: Path) -> bool:
        self.asked.append((repository, folder))
        return self.private


class TestPublicText:
    @pytest.mark.parametrize(
        "command",
        [
            f'gh pr comment 12 --body "see {HOME}/notes.md"',
            f"gh issue create --title t -b 'see {HOME}/x'",
            f"gh pr create --title 'in {HOME}' --body-file body.md",
            f"gh pr edit 12 -b=see{HOME}",
            f"gh pr review 12 --approve --body={HOME}",
            f"gh pr comment 12 --body \"$(cat <<'EOF'\nsee {HOME}/notes.md\nEOF\n)\"",
            f"cat > /tmp/b.md <<'EOF'\nsee {HOME}\nEOF\ngh issue comment 3 --body-file /tmp/b.md",
            f"gh api repos/o/r/issues/3/comments -f body='see {HOME}'",
            f"gh api -X PATCH repos/o/r/issues/3 -F body=see{HOME}",
            f"gh api repos/o/r/issues/3/comments -f body='@octocat see {HOME}'",
            f"gh release create v1 --notes '{HOME}'",
            f"gh issue close 1 --comment 'see {HOME}'",
            f"gh issue reopen 1 -c 'see {HOME}'",
            f"gh pr close 1 --comment='see {HOME}'",
            f"gh pr reopen 1 -c 'see {HOME}'",
        ],
    )
    def test_a_post_of_the_home_folder_to_a_public_repository_is_warned(
        self, command: str, guard_context: GuardContext
    ) -> None:
        verdict = judge_command(with_home(command), replace(guard_context, repository_is_private=VisibilityReads()))
        assert (verdict.decision, verdict.rule) == ("warn", "public-text")
        assert "the home folder" in verdict.reason

    def test_a_file_of_the_post_is_read_for_the_term(self, guard_context: GuardContext) -> None:
        (guard_context.cwd / "body.md").write_text(with_home(f"see {HOME}/notes.md\n"), encoding="utf-8")
        context = replace(guard_context, repository_is_private=VisibilityReads())
        assert judge_command("gh pr comment 12 --body-file body.md", context).rule == "public-text"
        assert judge_command("gh api repos/o/r/issues/3/comments -F body=@body.md", context).rule == "public-text"

    @pytest.mark.parametrize(
        "command",
        [
            "{ printf '[Claude] '; cat draft.md; } > body.md && gh issue comment 3 --body-file body.md",
            "cp draft.md body.md && gh pr comment 12 --body-file body.md",
            "sed 's/a/b/' < draft.md > body.md; gh pr create --title t --body-file body.md",
            "cat draft.md | gh pr comment 12 --body-file -",
            "bash -c 'cat draft.md > body.md' && gh api repos/o/r/issues/3/comments -F body=@body.md",
            f"echo 'see {HOME}/notes.md' > body.md && gh pr comment 12 --body-file body.md",
            "D=draft.md; cat $D > body.md && gh pr comment 12 --body-file body.md",
            "gh pr comment 12 --body-file - < draft.md",
            "gh api repos/o/r/issues/3/comments --input - < draft.md",
        ],
    )
    def test_a_file_from_which_the_call_writes_its_posted_file_is_read_for_the_term(
        self, command: str, guard_context: GuardContext
    ) -> None:
        """The posted file does not exist yet when the guard judges the call, as in the post of #253."""
        (guard_context.cwd / "draft.md").write_text(with_home(f"see {HOME}/notes.md\n"), encoding="utf-8")
        verdict = judge_command(with_home(command), replace(guard_context, repository_is_private=VisibilityReads()))
        assert (verdict.decision, verdict.rule) == ("warn", "public-text")

    @pytest.mark.parametrize(
        ("command", "decision"),
        [
            ("cat draft.md && gh pr comment 12 --body 'all clean'", "allow"),
            ("cat draft.md > body.md && gh pr comment 12 --body-file clean.md", "warn"),
            ("git add draft.md && gh pr create --title t --body-file clean.md", "allow"),
        ],
    )
    def test_a_file_of_a_copier_stops_only_a_post_of_a_file(
        self, command: str, decision: str, guard_context: GuardContext
    ) -> None:
        """A file that a copier names stops a post of a file, also one that the file does not feed, as a
        heredoc does. A file of `git add` reaches no post."""
        (guard_context.cwd / "draft.md").write_text(with_home(f"see {HOME}/notes.md\n"), encoding="utf-8")
        (guard_context.cwd / "clean.md").write_text("all clean\n", encoding="utf-8")
        verdict = judge_command(command, replace(guard_context, repository_is_private=VisibilityReads()))
        assert verdict.decision == decision

    def test_a_file_that_the_guard_cannot_read_gives_no_text(self, guard_context: GuardContext) -> None:
        """The call runs as the same user, so it cannot read the file either."""
        locked = guard_context.cwd / "locked.md"
        locked.write_text("all clean\n", encoding="utf-8")
        locked.chmod(0)
        context = replace(guard_context, repository_is_private=VisibilityReads())
        assert judge_command("cat locked.md > body.md && gh pr comment 12 --body-file body.md", context) == ALLOW

    def test_a_private_name_is_warned_by_its_label_only(self, guard_context: GuardContext, tmp_path: Path) -> None:
        (tmp_path / "private-names.txt").write_text("# names\nsecret-shop\n", encoding="utf-8")
        context = replace(guard_context, repository_is_private=VisibilityReads())
        verdict = judge_command("gh issue comment 3 --body 'the Secret-Shop run failed'", context)
        assert (verdict.rule, "name 2 of the names file" in verdict.reason) == ("public-text", True)
        assert "secret-shop" not in verdict.model_dump_json().casefold()
        alias = private_text.public_text("secret-shop")
        assert f"Write {alias} in place of name 2 of the names file, then post the text." in verdict.model_dump_json()

    @pytest.mark.parametrize(
        "command",
        [
            f"gh pr comment 12 --body-file {HOME}/tmp/body.md",
            f"gh issue view 3 --repo o/r --json body --jq .body > {HOME}/tmp/issue.md",
            f"gh api -X GET search/issues -f q={HOME}",
            f"gh pr comment 12 --body-file - <<'EOF'\nall clean\nEOF\necho {HOME}",
        ],
    )
    def test_a_clean_text_asks_no_visibility(self, command: str, guard_context: GuardContext) -> None:
        reads = VisibilityReads()
        assert judge_command(with_home(command), replace(guard_context, repository_is_private=reads)) == ALLOW
        assert reads.asked == []

    @pytest.mark.parametrize(
        "command",
        [
            f"gh pr comment 12 --body 'the token {GITHUB_TOKEN} failed'",
            f"gh issue create --title t --body \"$(cat <<'EOF'\nAuthorization: Bearer {GITHUB_TOKEN}\nEOF\n)\"",
            f"gh api repos/o/r/issues/3/comments -f body='{GITHUB_TOKEN}'",
            f"gh pr comment 12 --body 'see {HOME}' && gh pr comment 12 --body '{GITHUB_TOKEN}'",
        ],
    )
    def test_a_post_of_a_secret_to_a_public_repository_is_refused(
        self, command: str, guard_context: GuardContext
    ) -> None:
        verdict = judge_command(with_home(command), replace(guard_context, repository_is_private=VisibilityReads()))
        assert (verdict.decision, verdict.rule) == ("refuse", "public-text")
        assert "a GitHub token" in verdict.reason
        assert GITHUB_TOKEN not in verdict.model_dump_json()

    def test_the_post_of_a_secret_is_read_first_and_the_first_public_repository_ends_the_reads(
        self, guard_context: GuardContext
    ) -> None:
        """One read of the visibility per call, so that the reads stay inside the time of the hook."""
        reads = VisibilityReads()
        command = with_home(f"gh -R o/a pr comment 1 --body '{HOME}' && gh -R o/b pr comment 2 --body '{GITHUB_TOKEN}'")
        verdict = judge_command(command, replace(guard_context, repository_is_private=reads))
        assert (verdict.decision, [repository for repository, _folder in reads.asked]) == ("refuse", ["o/b"])

    def test_a_private_repository_of_a_secret_post_moves_the_reads_to_the_next_post(
        self, guard_context: GuardContext
    ) -> None:
        asked: list[str] = []

        def only_a_is_private(repository: str, _folder: Path) -> bool:
            asked.append(repository)
            return repository == "o/a"

        command = f"gh -R o/a pr comment 1 --body '{GITHUB_TOKEN}' && gh -R o/b pr comment 2 --body '{GITHUB_TOKEN}'"
        verdict = judge_command(command, replace(guard_context, repository_is_private=only_a_is_private))
        assert (verdict.decision, asked) == ("refuse", ["o/a", "o/b"])

    def test_the_value_of_a_secret_of_the_machine_is_refused_by_its_variable_only(
        self, guard_context: GuardContext, tmp_path: Path
    ) -> None:
        """The test's machine config folder is `tmp_path`, so the worker environment file is its `worker.env`."""
        value = "oat01-" + "b2" * 20
        (tmp_path / "worker.env").write_text(f"CLAUDE_CODE_OAUTH_TOKEN={value}\n", encoding="utf-8")
        context = replace(guard_context, repository_is_private=VisibilityReads())
        verdict = judge_command(f"gh issue comment 3 --body 'log: {value}'", context)
        assert (verdict.decision, verdict.reason) == (
            "refuse",
            "The call posts to a public repository a text that holds the value of CLAUDE_CODE_OAUTH_TOKEN.",
        )
        assert value not in verdict.model_dump_json()

    def test_a_file_of_the_post_is_read_for_a_secret(self, guard_context: GuardContext) -> None:
        (guard_context.cwd / "body.md").write_text(f"token {GITHUB_TOKEN}\n", encoding="utf-8")
        context = replace(guard_context, repository_is_private=VisibilityReads())
        assert judge_command("gh pr comment 12 --body-file body.md", context).decision == "refuse"

    def test_a_secret_of_a_file_that_writes_the_posted_file_is_refused(self, guard_context: GuardContext) -> None:
        (guard_context.cwd / "draft.md").write_text(f"token {GITHUB_TOKEN}\n", encoding="utf-8")
        context = replace(guard_context, repository_is_private=VisibilityReads())
        verdict = judge_command("cat draft.md > body.md && gh pr comment 12 --body-file body.md", context)
        assert (verdict.decision, "a heredoc or a file that feeds no post" in verdict.model_dump_json()) == (
            "refuse",
            True,
        )

    @pytest.mark.parametrize(
        ("command", "private"),
        [
            (f"gh pr comment 12 --body '{GITHUB_TOKEN}'", True),
            ("gh pr comment 12 --body 'a token has the form ghp_…'", False),
        ],
    )
    def test_a_secret_to_a_private_repository_and_the_form_of_a_secret_are_allowed(
        self, command: str, private: bool, guard_context: GuardContext
    ) -> None:
        context = replace(guard_context, repository_is_private=VisibilityReads(private=private))
        assert judge_command(command, context) == ALLOW

    def test_a_private_repository_gets_the_text(self, guard_context: GuardContext) -> None:
        context = replace(guard_context, repository_is_private=VisibilityReads(private=True))
        assert judge_command(with_home(f"gh pr comment 12 --body '{HOME}'"), context) == ALLOW

    @pytest.mark.parametrize(
        ("command", "repository"),
        [
            (f"gh pr comment 12 --body '{HOME}'", "{owner}/{repo}"),
            (f"gh -R o/r pr comment 12 --body '{HOME}'", "o/r"),
            (f"gh pr comment 12 --repo=o/r --body '{HOME}'", "o/r"),
            (f"gh pr comment https://github.com/o/r/pull/12 --body '{HOME}'", "o/r"),
            (f"gh pr comment --body '{HOME}' https://github.com/o/r/pull/12", "o/r"),
            (f"gh pr review --approve -b '{HOME}' https://github.com/o/r/pull/12", "o/r"),
            (f"gh pr review --comment -b '{HOME}' https://github.com/o/r/pull/12", "o/r"),
            (f"gh issue close --reason completed https://github.com/o/r/issues/1 -c '{HOME}'", "o/r"),
            (f"gh pr comment 12 --body 'https://github.com/a/b/pull/1 {HOME}'", "{owner}/{repo}"),
            (f"gh api /repos/o/r/issues/3/comments -f body={HOME}", "o/r"),
            (f"gh api repos/{{owner}}/{{repo}}/issues/3/comments -f body={HOME}", "{owner}/{repo}"),
        ],
    )
    def test_the_repository_of_the_post(self, command: str, repository: str, guard_context: GuardContext) -> None:
        reads = VisibilityReads()
        judge_command(with_home(f"cd sub && {command}"), replace(guard_context, repository_is_private=reads))
        assert reads.asked == [(repository, guard_context.cwd / "sub")]
