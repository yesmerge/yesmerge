"""`yesmerge terms`: the glossary of the *Terms* sections of the standards, the skills and the prompts
of this release, and of the list of building blocks of the current checkout, as one markdown table."""

from pathlib import Path

from yesmerge.config import load_machine_config
from yesmerge.domain.glossary import glossary
from yesmerge.domain.markdown import markdown_table
from yesmerge.origins import git

GLOSSARY_HEADER = ("term", "definition", "document")


def terms() -> int:
    """Print one row per entry of the glossary, in the order of the term. The current checkout's document
    is named after the folder of the primary checkout, also in a linked worktree. Outside a checkout, the
    glossary holds the entries of the package alone."""
    timeout = load_machine_config().call_timeout_seconds
    found = git.top_folder_and_branch(Path.cwd(), timeout)
    projects = () if found is None else ((git.primary_checkout(found[0], timeout).name, found[0]),)
    entries = glossary(projects)
    print(markdown_table(GLOSSARY_HEADER, ((entry.term, entry.meaning, entry.document) for entry in entries)))
    return 0
