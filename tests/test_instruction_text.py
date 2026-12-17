"""The words of a sentence, and the long sentences that a document adds to its earlier texts."""

import pytest

from yesmerge.domain.instruction_text import MAXIMUM_SENTENCE_WORDS, long_new_sentences, sentences, word_count


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Write `Escape. None.` when no PR brought it. Then stop.",
            ["Write `Escape. None.` when no PR brought it.", "Then stop."],
        ),
        (
            "Run the tests. `yesmerge evidence run` records them.",
            ["Run the tests.", "`yesmerge evidence run` records them."],
        ),
    ],
    ids=["period inside a code span", "code span after a period"],
)
def test_sentences_split_at_a_sentence_end_outside_a_code_span_only(text: str, expected: list[str]) -> None:
    assert [sentence.text for sentence in sentences((text,))] == expected


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (
            "| `change` | - File the issue.<br>- Drop the `close` issues.<br>- Close it. |",
            ["`change`", "- File the issue.", "- Drop the `close` issues.", "- Close it."],
        ),
        (
            "| `keep` | Read the notes<br>of the report. |",
            ["`keep`", "Read the notes<br>of the report."],
        ),
        (
            "| `quote` | Write `Line one.<br>Line two` in the cell. |",
            ["`quote`", "Write `Line one.<br>Line two` in the cell."],
        ),
        (
            "| `example` | Name a case, e.g.<br>when the run fails. |",
            ["`example`", "Name a case, e.g.<br>when the run fails."],
        ),
    ],
    ids=[
        "line break after a sentence end",
        "line break inside a sentence",
        "line break in a code span",
        "line break after an abbreviation",
    ],
)
def test_sentences_split_a_table_cell_at_a_line_break_after_a_sentence_end_only(row: str, expected: list[str]) -> None:
    assert [sentence.text for sentence in sentences((row,))] == expected


def test_a_long_sentence_with_a_period_in_a_code_span_is_long() -> None:
    """The text `first` counts as three words: `Write`, the code span and `and`. So the sentence holds one
    word over the limit."""
    text = f"# Title\n\n{sentence_of(MAXIMUM_SENTENCE_WORDS - 1, first='Write `Escape. None.` and')}\n"
    [long] = long_new_sentences(text, ())
    assert (long.line, word_count(long.text)) == (3, MAXIMUM_SENTENCE_WORDS + 1)


def test_a_long_sentence_of_a_table_cell_that_goes_on_after_a_line_break_is_long() -> None:
    sentence = sentence_of(MAXIMUM_SENTENCE_WORDS + 1).replace(" word", "<br>word", 1)
    [long] = long_new_sentences(f"| Head | Cell |\n|---|---|\n| `row` | {sentence} |\n", ())
    assert (long.line, word_count(long.text)) == (3, MAXIMUM_SENTENCE_WORDS + 1)


def sentence_of(words: int, first: str = "Each") -> str:
    """A sentence of exactly `words` words, whose first word is `first`."""
    return first + " word" * (words - 1) + "."


@pytest.mark.parametrize(
    ("sentence", "count"),
    [
        ("Run the tests before you push.", 6),
        ("- **Report**: Report each place.", 4),
        ("2. Run `yesmerge evidence run <pr>` from the worktree.", 5),
        ("## The steps of a round", 5),
        ("Write the reason — the one that the test supports.", 9),
        ("Read the notes<br>of the report.", 6),
    ],
    ids=["plain", "list item", "code span", "heading", "dash", "line break of a table cell"],
)
def test_word_count_counts_each_word_and_a_code_span_as_one(sentence: str, count: int) -> None:
    assert word_count(sentence) == count


def test_a_new_sentence_over_the_limit_is_long_and_one_at_the_limit_is_not() -> None:
    text = f"# Title\n\n{sentence_of(MAXIMUM_SENTENCE_WORDS + 1)}\n\n{sentence_of(MAXIMUM_SENTENCE_WORDS)}\n"
    [long] = long_new_sentences(text, ("# Title\n",))
    assert (long.line, word_count(long.text)) == (3, MAXIMUM_SENTENCE_WORDS + 1)


def test_a_long_sentence_that_an_earlier_text_holds_on_other_lines_is_not_new() -> None:
    earlier = f"Intro.\n\n{sentence_of(40)}\n"
    rewrapped = "Intro.\n\n" + sentence_of(40).replace(" word word", " word\nword") + "\n"
    assert long_new_sentences(rewrapped, ("# Other\n", earlier)) == ()


@pytest.mark.parametrize("earlier_marker", ["", "- ", "1. "], ids=["paragraph", "bullet", "other number"])
def test_a_long_sentence_whose_list_marker_alone_changes_is_not_new(earlier_marker: str) -> None:
    earlier = f"Intro.\n\n{earlier_marker}{sentence_of(40)}\n"
    assert long_new_sentences(f"Intro.\n\n2. {sentence_of(40)}\n", (earlier,)) == ()


def test_a_long_line_of_a_code_block_holds_no_sentence() -> None:
    assert long_new_sentences(f"```text\n{sentence_of(40)}\n```\n", ()) == ()
