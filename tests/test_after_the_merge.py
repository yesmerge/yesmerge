"""The reading of the section "After the merge" of a PR body."""

import pytest

from yesmerge.domain.after_the_merge import (
    after_the_merge_commands,
    fenced,
    has_after_the_merge,
    has_destructive_command,
    lines_above_the_commands,
)

FENCE = "```"


@pytest.mark.parametrize(
    ("body", "commands"),
    [
        ("Tier: auto — a fix\n\nNo section.", ()),
        ("## After the merge\n\nNo command. `yesmerge deliver` applies the migration.", ()),
        (
            f"## After the merge\n\nRun these:\n\n{FENCE}bash\nyesmerge sql 'x'\n{FENCE}\n\n"
            f"~~~\nfirst line\n# a comment, no heading\nsecond line\n~~~\n",
            ("yesmerge sql 'x'", "first line\n# a comment, no heading\nsecond line"),
        ),
        (
            f"## Test plan\n\n{FENCE}\nuv run pytest\n{FENCE}\n\n### After the merge\n\n{FENCE}\none\n{FENCE}\n\n"
            f"#### A part of the section\n\n{FENCE}\ntwo\n{FENCE}\n\n## Notes\n\n{FENCE}\nnot a command\n{FENCE}\n",
            ("one", "two"),
        ),
        (f"## after the merge\r\n\r\n{FENCE}\r\n\r\n{FENCE}\r\n{FENCE}\r\nlast\r\n", ("last",)),
        (f"## After the merge\n\n````\ncat <<'EOF'\n{FENCE}\nEOF\n`````\n", (f"cat <<'EOF'\n{FENCE}\nEOF",)),
    ],
    ids=["no-section", "no-code-block", "two-blocks", "between-headings", "blank-then-unclosed", "inner-fences"],
)
def test_after_the_merge_commands_are_the_code_blocks_of_the_section(body: str, commands: tuple[str, ...]) -> None:
    assert after_the_merge_commands(body) == commands


@pytest.mark.parametrize(
    ("section", "lines"),
    [
        (f"Two steps.\r\n\r\nRestart the dashboard:\r\n\r\n{FENCE}\r\none\r\n{FENCE}\r\n", ("Restart the dashboard:",)),
        (f"Restart it:\n{FENCE}\none\n{FENCE}\n\n{FENCE}\ntwo\n{FENCE}\n", ("Restart it:", "")),
        (f"{FENCE}\none\n{FENCE}\n\nThen say two:\n\n{FENCE}\ntwo\n{FENCE}\n", ("", "Then say two:")),
        (f"Sign in again:\n\n(human)\n\n{FENCE}\none\n{FENCE}\n", ("Sign in again:",)),
        ("No command.", ()),
    ],
    ids=["last-of-two-lines", "two-blocks-under-one-line", "no-line-above-the-first", "a-mark", "no-command"],
)
def test_the_line_above_each_command_is_the_last_text_above_its_code_block(
    section: str, lines: tuple[str, ...]
) -> None:
    body = f"Above the section.\n\n## After the merge\n\n{section}\n## Notes\n\n{FENCE}\nno command\n{FENCE}\n"
    assert lines_above_the_commands(body) == lines


@pytest.mark.parametrize(
    "command", ["yesmerge sql 'x'", f"cat <<'EOF'\n{FENCE}\nEOF", "a `` b"], ids=["plain", "a-fence", "a-short-run"]
)
def test_a_fenced_command_reads_back_as_itself(command: str) -> None:
    assert after_the_merge_commands(f"## After the merge\n\n{fenced(command)}\n") == (command,)


@pytest.mark.parametrize(
    ("body", "holds"),
    [
        ("## After the merge\n", True),
        ("After the merge, run it", False),
        ("##After the merge\n", False),
        (f"## Example\n\n{FENCE}markdown\n## After the merge\n{FENCE}\n", False),
    ],
    ids=["heading", "sentence", "no-space-after-marks", "inside-a-code-block"],
)
def test_has_after_the_merge_reads_the_heading(body: str, holds: bool) -> None:
    assert has_after_the_merge(body) is holds


@pytest.mark.parametrize(
    ("body", "destructive"),
    [
        (f"## After the merge\n\n(human)\n\n{FENCE}\nlaunchctl kickstart -k gui/501/job\n{FENCE}\n", False),
        (f"## After the merge\n\n(Destructive)\n\n{FENCE}\nrm -r /srv/app/uploads\n{FENCE}\n", True),
        (f"## After the merge\n\n{FENCE}\nrm -r /srv/app/uploads  # (destructive)\n{FENCE}\n", True),
        (f"## After the merge\n\n{FENCE}\nyesmerge sql 'drop table notes'\n{FENCE}\n", True),
        (f"## After the merge\n\n{FENCE}\npsql -c 'DELETE FROM sessions'\n{FENCE}\n", True),
        (f"## After the merge\n\n{FENCE}\npsql -c 'TRUNCATE events'\n{FENCE}\n", True),
        (f"## After the merge\n\n{FENCE}\nyesmerge sql 'ALTER TABLE runs DROP COLUMN notes'\n{FENCE}\n", True),
        (f"## After the merge\n\n{FENCE}\nyesmerge sql 'select drop_count from runs'\n{FENCE}\n", False),
        (
            f"## Notes\n\n(destructive)\n\n{FENCE}\nDROP TABLE notes;\n{FENCE}\n\n## After the merge\n\n{FENCE}\nx\n{FENCE}\n",
            False,
        ),
        ("Tier: auto — a fix\n\n(destructive)", False),
    ],
    ids=[
        "an-install-step",
        "the-mark",
        "the-mark-in-the-block",
        "drop-table",
        "delete-from",
        "truncate",
        "drop-column",
        "a-read",
        "outside-the-section",
        "no-section",
    ],
)
def test_has_destructive_command_reads_the_mark_and_deleting_sql(body: str, destructive: bool) -> None:
    assert has_destructive_command(body) is destructive
