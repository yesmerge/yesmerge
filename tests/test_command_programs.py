"""The programs that a Bash call's command runs, as the strip of the call names them."""

import pytest

from yesmerge.domain.command_programs import programs_of


@pytest.mark.parametrize(
    ("command", "programs"),
    [
        (
            'uv run pytest -q 2>&1 | tail -1 && git commit -q -m "fix\n\nmore" && git push -q; gh pr edit 7 --body-file b.md',
            ("pytest", "git commit", "git push", "gh pr edit"),
        ),
        ("yesmerge evidence run 25 2>&1 | tail -6 | cut -c1-300", ("yesmerge evidence run",)),
        ("S=/tmp/x; python3 -I -c 'print(1)' $S; cd /a && date", ("python3", "date")),
        ("uv run --frozen ruff check src", ("ruff",)),
        ("uv sync && uvx ruff check", ("uv sync", "ruff")),
        ("git -C /repo status", ("git",)),
        ("yesmerge deliver 26; gh api repos/o/r/pulls/1", ("yesmerge deliver", "gh api")),
        ("yesmerge deliver 26", ("yesmerge deliver",)),
        ("FLAG=1", ()),
        ('echo "an open quote', ()),
        ("2>/dev/null git status", ("git status",)),
    ],
    ids=[
        "a-chain-with-pipes",
        "yesmerge-with-filters",
        "assignments-and-cd",
        "a-runner-option",
        "uv-without-run",
        "a-git-option",
        "arguments-after-the-subcommand",
        "the-new-name-of-the-tool",
        "only-an-assignment",
        "an-open-quote",
        "a-leading-redirect",
    ],
)
def test_the_programs_are_each_simple_command_in_order_without_output_filters_and_cd(
    command: str, programs: tuple[str, ...]
) -> None:
    assert programs_of(command) == programs
