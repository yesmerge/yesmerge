"""The rule `stdin-read` warns on a command that reads stdin with no pipe, no `<` and no heredoc
into it. The shell reader tells which simple command a pipe feeds."""

import pytest

from yesmerge.domain.guard import judge_command
from yesmerge.domain.guard.shell import simple_commands
from yesmerge.domain.guard.verdicts import GuardContext


@pytest.mark.parametrize(
    "command",
    [
        'cat > "$TMPDIR/body.md" 2>/dev/null || true; gh pr create --body-file "$TMPDIR/body.md"',
        "cat >> notes.md",
        "cat",
        "cat - > notes.md",
        "cat header.md - > notes.md",
        "cat -u > notes.md",
        "tee notes.md",
        "sudo tee -a notes.md > /dev/null",
        "python3 -",
        "python3 -I - x",
        "python3.14 -",
        "echo a; cat > notes.md",
        "echo a || cat > notes.md",
        "bash -c 'cat > notes.md'",
    ],
)
def test_a_read_of_stdin_without_input_is_warned(command: str, guard_context: GuardContext) -> None:
    verdict = judge_command(command, guard_context)
    assert (verdict.decision, verdict.rule) == ("warn", "stdin-read")


@pytest.mark.parametrize(
    "command",
    [
        "cat > notes.md <<'EOF'\nbody\nEOF",
        "cat <<-EOF > notes.md\n\tbody\n\tEOF",
        "cat <<< 'body' > notes.md",
        "cat < draft.md > notes.md",
        "cat draft.md > notes.md",
        "cat -n draft.md",
        "cat -- -notes.md",
        "echo body | cat > notes.md",
        "echo body |& tee notes.md",
        "echo body | (cat > notes.md)",
        "echo body |tee notes.md",
        "(echo body)|cat > notes.md",
        "cat <&3 > notes.md",
        "cat 0<&3 > notes.md",
        "cat <(echo body) > notes.md",
        "python3 -I - $(basename draft).md <<'EOF'\nprint(1)\nEOF",
        "python3 - <<'EOF'\nprint(1)\nEOF",
        "python3 -I script.py -",
        "python3 -c 'print(1)'",
        "tee --help",
        "gh pr create --body \"$(cat <<'EOF'\nbody\nEOF\n)\"",
        "uv run pytest -q",
    ],
)
def test_a_command_with_its_own_input_is_allowed(command: str, guard_context: GuardContext) -> None:
    assert judge_command(command, guard_context).rule != "stdin-read"


def test_the_reader_marks_each_command_that_a_pipe_feeds(guard_context: GuardContext) -> None:
    commands = simple_commands("a | b; c || d && e |& f", guard_context) or []
    assert [(command.words[0], command.after_pipe) for command in commands] == [
        ("a", False),
        ("b", True),
        ("c", False),
        ("d", False),
        ("e", False),
        ("f", True),
    ]


def test_a_command_cut_by_a_substitution_gets_no_warning(guard_context: GuardContext) -> None:
    """The accepted gap: the reader cuts `cat` at `$(`, so the rule cannot see that no heredoc follows.
    A warning there would also fall on `python3 - $(name) <<'EOF'`, whose heredoc follows the cut."""
    assert judge_command("cat > $(mktemp)", guard_context).rule != "stdin-read"
