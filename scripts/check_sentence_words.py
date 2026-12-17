"""The check of the rule **One idea** of the writing standard that runs without a model: each sentence
that the worktree adds or changes in an instruction document holds at most 30 words. An instruction
document is a markdown file below `src/yesmerge/standards/`, `plugin/skills/` or
`src/yesmerge/prompts/`, or a prompt of an add-on below `addons/`. The test `tests/test_check_sentence_words.py` runs the check on this
repository in `yesmerge evidence run`, and an agent can run
`uv run python scripts/check_sentence_words.py origin/main` before a commit.

The argument names the branch that the PR merges into, such as `origin/main`. A sentence that this
branch holds, or that the merge base of `HEAD` and this branch holds, is no change of the PR. A code
block holds no sentence. For each new sentence of more than 30 words, the check prints the file, the
line and the count, and exits 1. The agent that wrote the sentence then shortens it."""

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from yesmerge.config import load_machine_config
from yesmerge.domain.glossary import DOCUMENT_FOLDERS
from yesmerge.domain.instruction_text import MAXIMUM_SENTENCE_WORDS, Sentence, long_new_sentences, word_count
from yesmerge.domain.places import ADDON_PROMPTS_BELOW_CHECKOUT, path_below_checkout
from yesmerge.origins import git

#: The words of a long sentence that its report line quotes, so that the reader finds the sentence.
QUOTED_WORDS = 8
#: The line under the report lines.
HOW_TO_FIX = (
    f"The rule **One idea** of the writing standard allows at most {MAXIMUM_SENTENCE_WORDS} words in a sentence, "
    "and a code span counts as one word. Shorten or split each sentence above."
)


@dataclass(frozen=True)
class Comparison:
    """The worktree whose top folder is `top`, and the two commits whose sentences are no change of the
    PR: the merge base, and the tip of the branch that the PR merges into."""

    top: Path
    merge_base: str
    target_branch: str
    timeout: float

    def changed_documents(self) -> list[str]:
        """The instruction documents that differ between the merge base and the worktree, relative to
        `top`."""
        pathspecs = [f"{path_below_checkout(folder).as_posix()}/*.md" for folder in DOCUMENT_FOLDERS]
        pathspecs.append(f":(glob){ADDON_PROMPTS_BELOW_CHECKOUT}")
        return sorted(
            path
            for pathspec in pathspecs
            for path in git.tracked_files_changed_since(self.top, self.merge_base, pathspec, self.timeout)
        )

    @cached_property
    def renamed_from(self) -> dict[str, str]:
        """The old path of each file that the worktree renamed since the merge base, by its new path."""
        return git.renamed_files_since(self.top, self.merge_base, self.timeout)

    def earlier_texts(self, path: str) -> tuple[str, ...]:
        """The text of the document in the merge base and in the target branch, at its path and at the
        path that the worktree renamed it from, when the commit holds the document there."""
        earlier_paths = {path, self.renamed_from.get(path, path)}
        return tuple(
            git.file_at_ref(self.top, ref, earlier_path, self.timeout)
            for ref in (self.merge_base, self.target_branch)
            for earlier_path in sorted(earlier_paths)
            if git.holds_file(self.top, ref, earlier_path, self.timeout)
        )


def report_line(path: str, sentence: Sentence) -> str:
    """The line that names a long sentence: its file, its line, its count and its first words."""
    first_words = " ".join(sentence.text.split()[:QUOTED_WORDS])
    return f"{path}:{sentence.line}: {word_count(sentence.text)} words: {first_words} …"


def long_sentence_reports(folder: Path, branch: str, timeout: float) -> list[str]:
    """The report line of each new sentence of more than 30 words in the worktree that holds `folder`,
    against `branch`, the branch that the PR merges into."""
    top = git.top_folder(folder, timeout)
    comparison = Comparison(top, git.merge_base(top, branch, "HEAD", timeout), branch, timeout)
    return [
        report_line(path, sentence)
        for path in comparison.changed_documents()
        for sentence in long_new_sentences((top / path).read_text(encoding="utf-8"), comparison.earlier_texts(path))
    ]


def main(arguments: Sequence[str]) -> int:
    match arguments:
        case [branch]:
            pass
        case _:
            raise SystemExit("usage: check_sentence_words.py <the branch that the PR merges into>")
    reports = long_sentence_reports(Path.cwd(), branch, load_machine_config().call_timeout_seconds)
    if not reports:
        return 0
    print("\n".join([*reports, HOW_TO_FIX]))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
