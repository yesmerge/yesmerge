"""The writer of the log of masked GitHub texts, `masked-github-texts-<year>-<month>.jsonl`, which the
health monitor reads. A write of `origins.github` to a public repository masks each private name and
the home folder in its text, as `yesmerge.config.private_text` says. The write logs one line at
WARNING before the post, so that the weekly health report counts the paths by which private text
reaches a public text. A post that GitHub then refuses keeps its line. A line holds the repository,
the write, its issue, PR or comment, and the labels of the masked terms. It never holds a term or
the text.

The daily scan of the public texts logs one line of another form for each text in which it found a
term after the post. That line keeps the original lines, because the scan replaces the text on GitHub
and the human deletes the earlier revision there. It never holds the value of a secret."""

import sys
from datetime import UTC, datetime

from pydantic import computed_field

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.store.logs import append_log_line

MASKED_GITHUB_TEXTS_LOG = "masked-github-texts"


class GithubWrite(FrozenModel):
    """One write of text to a repository. `write` is the name of the write's function in
    `origins.github`, such as `add_comment`. `target` is the number of the issue or the PR, or the id of
    the comment, that the write changes, or None for a new issue."""

    repo: str
    write: str
    target: int | None


class MaskedTextLine(FrozenModel):
    """One line of the log: the write, and the label of each term that the write masked."""

    repo: str
    write: str
    target: int | None
    terms: tuple[str, ...]

    @computed_field
    @property
    def message(self) -> str:
        """The text whose signature the health monitor counts: the write and the labels, without the
        target, so that one signature counts one path."""
        return f"{self.write} masked {', '.join(self.terms)}"


class ReplacedTextLine(FrozenModel):
    """One line of the log for a text that the daily scan found on GitHub: its page, its author, its
    kind, such as `comment`, the label of each term and secret, and the cause when GitHub refused the
    replacement. `original_lines` holds each line of the text with a private name or the home folder, as
    it stood, with the mask in place of a secret."""

    repo: str
    place: str
    author: str
    kind: str
    terms: tuple[str, ...]
    original_lines: tuple[str, ...]
    error: str | None

    @computed_field
    @property
    def message(self) -> str:
        """The text whose signature the health monitor counts, without the place and the lines."""
        did = "replaced" if self.error is None else "could not replace"
        return f"the daily scan {did} {', '.join(self.terms)} ({self.kind})"


def log_masked_text(write: GithubWrite, terms: tuple[str, ...]) -> None:
    """Append the line of `write` and the labels `terms` to the log."""
    _log(MaskedTextLine(**write.model_dump(), terms=terms))


def log_replaced_text(line: ReplacedTextLine) -> None:
    """Append the line of a text that the daily scan replaced, or could not replace, to the log."""
    _log(line)


def _log(line: MaskedTextLine | ReplacedTextLine) -> None:
    """Append `line` to the log. When the log cannot be written, the function prints the error to
    standard error, and the caller goes on."""
    try:
        append_log_line(MASKED_GITHUB_TEXTS_LOG, datetime.now(UTC), "WARNING", line)
    except (OSError, YesMergeError) as log_error:
        print(f"yesmerge: the log of masked GitHub texts could not be written: {log_error}", file=sys.stderr)
