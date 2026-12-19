"""`yesmerge claude-file write`: the paths and the front matter that the command refuses, and the
command end to end in a clone of a bare `origin`, from its worktree of a feature branch."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import MakeRepository, git

from yesmerge.cli import claude_file, main
from yesmerge.domain.claude_files import check_front_matter, check_path
from yesmerge.models import YesMergeError
from yesmerge.store.logs import log_folder

YESMERGE_TOML = '[project]\ndefault_branch = "main"\n'
SKILL = ".claude/skills/redact-name/SKILL.md"
SKILL_TEXT = "---\nname: redact-name\ndescription: Use when the human asks to remove a name.\n---\n\n# Redact a name\n"


@pytest.mark.parametrize(
    "relative",
    [
        SKILL,
        ".claude/skills/redact-name/scripts/run.py",
        ".claude/commands/ship.md",
        ".claude/agents/checker.md",
        ".github/workflows/tests.yml",
        ".pre-commit-config.yaml",
    ],
)
def test_a_writable_path_passes(relative: str) -> None:
    check_path(relative)


@pytest.mark.parametrize(
    "relative",
    [
        ".claude/settings.json",
        ".claude/settings.local.json",
        ".claude/notes/a.md",
        "CLAUDE.md",
        "plugin/skills/escape-line/SKILL.md",
        ".github",
        ".pre-commit-config.yaml/hooks.py",
        "packages/shop/.pre-commit-config.yaml",
    ],
)
def test_every_other_path_is_refused(relative: str) -> None:
    with pytest.raises(YesMergeError, match="lies outside"):
        check_path(relative)


@pytest.mark.parametrize(
    ("relative", "text"),
    [
        (SKILL, SKILL_TEXT),
        (SKILL, "# A skill without front matter\n"),
        (SKILL, "---\n---\n# Empty front matter\n"),
        (".claude/agents/checker.md", "---\nname: checker\ntools: Read, Grep\nmodel: sonnet\n---\n"),
        (".claude/skills/redact-name/scripts/run.py", "---\nhooks: not front matter of a script\n---\n"),
        (".github/ISSUE_TEMPLATE/bug.md", "---\nname: Bug\nhooks: not read by Claude Code\n---\n"),
        (".github/pull_request_template.md", "---\nA line below a rule\n"),
    ],
)
def test_front_matter_without_a_refused_key_passes(relative: str, text: str) -> None:
    check_front_matter(relative, text)


AGENT = ".claude/agents/checker.md"


@pytest.mark.parametrize(
    ("relative", "text", "problem"),
    [
        (AGENT, "---\nname: x\nallowed-tools: Bash(rm:*)\n---\n", "sets allowed-tools"),
        (AGENT, "\ufeff---\nhooks:\n  PreToolUse: []\n---\n", "sets hooks"),
        (AGENT, "---\npermissionMode: bypassPermissions\nmcpServers: {}\n---\n", "sets permissionMode, mcpServers"),
        (AGENT, "---\nname: x\n", "has no closing --- line"),
        (AGENT, "---\nname: [x\n---\n", "is no YAML"),
        (AGENT, "---\n- a list\n---\n", "is no mapping of keys"),
        (AGENT, "---\nfalse\n---\n", "is no mapping of keys"),
        # A case-insensitive file system, such as the default of macOS, opens `SKILL.MD` as `SKILL.md`.
        (".claude/skills/redact-name/SKILL.MD", "---\nhooks: {}\n---\n", "sets hooks"),
    ],
)
def test_refused_front_matter_names_its_problem(relative: str, text: str, problem: str) -> None:
    with pytest.raises(YesMergeError, match=problem):
        check_front_matter(relative, text)


@pytest.fixture
def checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """The primary checkout on `main`, a clone of a bare `origin`."""
    return make_repository.cloned(tmp_path, {"yesmerge.toml": YESMERGE_TOML})


@pytest.fixture
def worktree(checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The worktree of the feature branch `backlog/7`, as the current folder."""
    folder = tmp_path / "worktrees" / "backlog-7"
    git(checkout, "worktree", "add", "--quiet", "-b", "backlog/7", str(folder))
    monkeypatch.chdir(folder)
    return folder.resolve()


@pytest.fixture
def draft(tmp_path: Path) -> Path:
    path = tmp_path / "draft.md"
    path.write_text(SKILL_TEXT)
    return path


#: A run of the command on the draft that must fail, with the path to write: its error output.
type Refusal = Callable[[str], str]


@pytest.fixture
def refusal(draft: Path, capsys: pytest.CaptureFixture[str]) -> Refusal:
    def refused(path: str) -> str:
        assert main(["claude-file", "write", path, "--from", str(draft)]) != 0
        return capsys.readouterr().err

    return refused


@pytest.fixture
def default_branch_worktree(checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A worktree of `main`, the default branch, as the current folder, beside the primary checkout on
    the branch `parked`."""
    git(checkout, "checkout", "--quiet", "-b", "parked")
    folder = tmp_path / "worktrees" / "main"
    git(checkout, "worktree", "add", "--quiet", str(folder), "main")
    monkeypatch.chdir(folder)
    return folder


def logged_lines() -> list[dict[str, object]]:
    paths = sorted(log_folder().glob(f"{claude_file.CLAUDE_FILES_LOG}-*.jsonl"))
    return [json.loads(line) for path in paths for line in path.read_text().splitlines()]


def test_the_command_writes_the_draft_into_the_worktree_and_logs_the_write(
    worktree: Path, draft: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["claude-file", "write", SKILL, "--from", str(draft)]) == 0
    assert (worktree / SKILL).read_text() == SKILL_TEXT
    assert capsys.readouterr().out == f"wrote {SKILL} on the branch backlog/7\n"
    [line] = logged_lines()
    assert (line["level"], line["branch"], line["wrote"], line["worktree"]) == (
        "WARNING",
        "backlog/7",
        f"wrote {SKILL}",
        str(worktree),
    )


@pytest.mark.parametrize("path", [".github/workflows/tests.yml", ".pre-commit-config.yaml"])
def test_the_command_writes_a_protected_file_outside_the_claude_folder(worktree: Path, draft: Path, path: str) -> None:
    assert main(["claude-file", "write", path, "--from", str(draft)]) == 0
    assert (worktree / path).read_text() == SKILL_TEXT
    assert [line["wrote"] for line in logged_lines()] == [f"wrote {path}"]


def test_the_command_refuses_a_settings_file_and_writes_nothing(worktree: Path, refusal: Refusal) -> None:
    assert "lies outside" in refusal(".claude/settings.local.json")
    assert not (worktree / ".claude").exists()
    assert logged_lines() == []


def test_the_command_refuses_a_link_that_leads_out_of_a_writable_folder(worktree: Path, refusal: Refusal) -> None:
    (worktree / ".claude" / "skills").mkdir(parents=True)
    (worktree / ".claude" / "skills" / "linked").symlink_to(worktree / ".claude")
    assert ".claude/settings.json lies outside" in refusal(".claude/skills/linked/settings.json")
    assert not (worktree / ".claude" / "settings.json").exists()


def test_the_command_refuses_a_path_outside_the_worktree(worktree: Path, tmp_path: Path, refusal: Refusal) -> None:
    assert "lies outside the worktree" in refusal(str(tmp_path / SKILL))
    assert logged_lines() == []


def test_the_command_refuses_a_missing_draft(
    worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["claude-file", "write", SKILL, "--from", str(tmp_path / "missing.md")]) != 0
    assert "is no file" in capsys.readouterr().err


def test_the_command_refuses_the_primary_checkout(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, refusal: Refusal
) -> None:
    git(checkout, "checkout", "--quiet", "-b", "feature")
    monkeypatch.chdir(checkout)
    assert "is the primary checkout" in refusal(SKILL)
    assert not (checkout / SKILL).exists()


def test_the_command_refuses_a_detached_head(worktree: Path, refusal: Refusal) -> None:
    git(worktree, "checkout", "--quiet", "--detach")
    assert "has a detached HEAD" in refusal(SKILL)


def test_the_command_refuses_the_default_branch_in_a_worktree(default_branch_worktree: Path, refusal: Refusal) -> None:
    assert "is on the default branch main" in refusal(SKILL)
    assert not (default_branch_worktree / SKILL).exists()
