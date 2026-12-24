"""This package holds every prompt that YesMerge gives an agent. Each subfolder holds the templates
of one kind of agent run, or of one text that YesMerge writes, such as an issue body:

- `worker/`: the task prompt of a worker.
- `reviewer/`: the prompt of a reviewer run.
- `challenger/`: the prompts of a challenger, an inventor, the judge of the designs, the shadow run
  of the designs, the judge of a rule test, and the judge of the screen. The judge of the screen says for each output of a session
  without the document whether the output follows each rule of the document.
- `vendors/`: the body of the issue of the weekly vendor check, and the sentences of a moved weekly
  issue, which the issue of the weekly release takes too.
- `release/`: the body of the issue of the weekly release.
- `step/`: the first message of the session in which the human takes a step that only the human can do,
  and the text that follows it when the first turn runs in the background.
- `init/`: the files that `yesmerge init` writes into a project as `AGENTS.md` and `CLAUDE.md`.

The files of `init/` have other names than `AGENTS.md` and `CLAUDE.md`, so that an agent that
works in this package loads none of them as its own instructions.

A slot is a word that starts with `$` in a template. The code replaces a slot, such as `$pr`, with
a value, such as the PR number. The code replaces a slot that no value fills with the text of the
shared file of the same name, such as `$reading_list` with `shared/reading_list.md`. A template
takes a shared text from the `shared/` folder of its own subfolder first, and else from the
`shared/` folder of this package.

Share a text between two templates by these rules:

1. Write each template so that its own file holds its whole text, except a shared block, a text
   that the code picks by a condition, and a sentence whose exact words the code reads.
2. Put a block of two or more sentences that two or more templates use unchanged in a shared file,
   such as a group of paragraphs, a section or a list. Name the block in each template by a slot on
   a line of its own.
3. Write one sentence that two templates share in each template, except a sentence whose exact
   words the code or another file reads.
4. Put a text that the code picks by a condition in a file of its own, also when the text is one
   sentence. An example is `reviewer/findings_writing_codex.md`, which the code picks for a Codex
   reviewer.
5. Keep a sentence whose exact words the code or another file reads in one shared file. Put the
   slot of that sentence where the sentence stands, also in the middle of a line. An example is
   `shared/reading_list.md`: `init/agents_instructions.md` quotes its first words, "Your reading
   list is".
6. Name no shared text in another shared text."""

from collections.abc import Mapping
from pathlib import Path
from string import Template

from yesmerge.models import YesMergeError

PACKAGE_PROMPTS = Path(__file__).parent
#: The folder of a prompt subfolder that holds the texts that its templates share.
SHARED_FOLDER = "shared"
#: The folder that holds the texts that templates of two or more subfolders share.
_COMMON_SHARED = PACKAGE_PROMPTS / SHARED_FOLDER


def filled_prompt(name: str, **values: object) -> str:
    """The template `name`, a path below this folder such as `worker/headless_rules.md`, with its slots
    filled from `values` and from the shared texts, as `filled_template` says."""
    path = PACKAGE_PROMPTS / name
    return filled_template(path, path.parent, values)


def filled_template(template: Path, folder: Path, values: Mapping[str, object]) -> str:
    """The text of the file `template` with its slots filled from `values`, and each other slot with
    the shared text that bears the slot's name, itself filled from `values`. The shared text of
    `folder` wins over the shared text of `PACKAGE_PROMPTS`. A slot that neither fills raises
    `YesMergeError`, which names the template and the slot. When the slot stands in a shared text,
    the error names the shared file too."""
    return _filled(template.read_text(encoding="utf-8"), f"the template {template}", folder, values)


def _filled(text: str, source: str, folder: Path, values: Mapping[str, object]) -> str:  # noqa: PLR0913
    """`text` with its slots filled as `filled_template` says. `_filled` fills a shared text the same
    way, so a shared text may name another shared text. `source` names the file that holds `text`.
    The four parameters stand because a recursion through `filled_template`, with three, would lose
    the chain of files that an error names."""
    files = {slot: shared_file(slot, folder) for slot in Template(text).get_identifiers() if slot not in values}
    shared = {
        slot: _filled(file.read_text(encoding="utf-8").strip(), f"the shared text {file} of {source}", folder, values)
        for slot, file in files.items()
        if file
    }
    return _substituted(text, source, {**values, **shared})


def _substituted(text: str, source: str, values: Mapping[str, object]) -> str:
    """`text` with its slots filled from `values`. A slot without a value, or a `$` that names no slot,
    raises `YesMergeError`, which starts with `source`, the words that name the file that holds `text`."""
    try:
        return Template(text).substitute(values)
    except KeyError as error:
        raise YesMergeError(f"{source} names the slot ${error.args[0]}, which no value fills") from error
    except ValueError as error:
        raise YesMergeError(f"{source} holds a $ that names no slot; write $$ for a dollar sign: {error}") from error


def shared_file(slot: str, folder: Path) -> Path | None:
    """The shared file that bears the name of `slot`, in `folder`'s shared folder or else in the
    shared folder of `PACKAGE_PROMPTS`, or None when neither holds one."""
    candidates = (folder / SHARED_FOLDER / f"{slot}.md", _COMMON_SHARED / f"{slot}.md")
    return next((file for file in candidates if file.is_file()), None)
