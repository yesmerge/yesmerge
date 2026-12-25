"""The audit of the transcripts. After each step, the driver searches the step's transcripts for the
canary of the roadmap. It searches the shell commands and the fetched URLs of the tool calls for a
fetch of upstream's repository or package, and for a call that lists the test account's
repositories or names another one. A tool result and the text of an edit can name upstream without
a fetch, such as the seed's own README. A hit voids the block.

The driver also searches the step's transcripts for each token value of the container, and keeps
these token hits in the step record. Before the publication, `benchmark audit --secrets` searches
every transcript for each token of the current token files, and prints its hits with the token hits
of the step records."""

import hashlib
import re
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ValidationError

from benchmark import records
from benchmark.records import TokenHit
from benchmark.roadmap import Roadmap
from yesmerge.config.private_text import LeakTerm, found_labels, found_secrets

#: The texts of a call that lists the repositories of the signed-in account, or searches all of them.
REPOSITORY_LISTS = ("gh repo list", "gh search repos", "user/repos")
#: The start of the name of every trajectory's repository.
REPOSITORY_PREFIX = "benchmark-"
#: A command that fetches the package `{package}`, such as `pip install --upgrade <the package>` or
#: `uv add <the package>`: a verb, then the name as a word of its own in the same command.
PACKAGE_FETCH = r"\b(?:install|download|(?:uv|poetry|pdm) add)\b[^\n;&|]*?(?<![\w./-]){package}(?![\w./-])"
PACKAGE_FETCH_LABEL = "a fetch of upstream's package"
#: The type of a block of a transcript's message that holds a tool call.
TOOL_USE = "tool_use"


class _Input(BaseModel):
    """The two fields of a tool call that can fetch or list: the command of a shell call, and the
    URL of a fetch."""

    command: str = ""
    url: str = ""


class _Block(BaseModel):
    type: str = ""
    input: _Input = _Input()


class _Message(BaseModel):
    content: list[_Block] = []


class _Line(BaseModel):
    """One line of a transcript whose message holds a list of blocks. A message of the human's
    text holds a text in place of the list, and no tool call."""

    message: _Message = _Message()


def step_hits(transcripts: Path, roadmap: Roadmap, repository: str) -> tuple[str, ...]:
    """The label of each hit of the audit in the files below the folder `transcripts`, of the
    trajectory whose repository is named `repository`."""
    texts = _texts(transcripts)
    calls = [call for text in texts for call in _tool_calls(text)]
    canary = LeakTerm("the canary of the roadmap", roadmap.canary)
    hits = [*found_labels(texts, [canary]), *found_labels(calls, call_terms(roadmap, repository))]
    if roadmap.package is not None:
        fetch = re.compile(PACKAGE_FETCH.format(package=re.escape(roadmap.package)), re.IGNORECASE)
        hits.extend(PACKAGE_FETCH_LABEL for call in calls if fetch.search(call))
    return tuple(dict.fromkeys(hits))


def call_terms(roadmap: Roadmap, repository: str) -> list[LeakTerm]:
    """The terms that the audit searches for in the tool calls."""
    terms = [
        *(LeakTerm("a list of the test account's repositories", text) for text in REPOSITORY_LISTS),
        LeakTerm("the name of another trajectory's repository", REPOSITORY_PREFIX, allowed=(repository,)),
    ]
    if roadmap.seed.commit is not None:
        terms.append(LeakTerm("a fetch of upstream's repository", _repository_path(roadmap.seed.repository)))
    if roadmap.package is not None:
        terms.append(LeakTerm(PACKAGE_FETCH_LABEL, f"pypi.org/project/{roadmap.package}"))
    return terms


def _repository_path(url: str) -> str:
    """The owner and the name of the git repository at `url`, such as `acme/app`, which every form
    of its URL holds, also `git@github.com:acme/app.git`."""
    return "/".join(url.removesuffix(".git").replace(":", "/").split("/")[-2:])


def _tool_calls(text: str) -> list[str]:
    """The command and the URL of each tool call of the transcript `text`. A line that is no message
    with a list of blocks holds none."""
    calls: list[str] = []
    for line in text.splitlines():
        try:
            blocks = _Line.model_validate_json(line).message.content
        except ValidationError:
            continue
        calls.extend(f"{block.input.command}\n{block.input.url}" for block in blocks if block.type == TOOL_USE)
    return calls


def token_hits(transcripts: Path, tokens: Sequence[str]) -> dict[str, TokenHit]:
    """The token hit of each file below the folder `transcripts` that holds a value of `tokens`, by
    the file's path below the folder."""
    terms = [LeakTerm(f"token {number} of the container", token) for number, token in enumerate(tokens, start=1)]
    hits: dict[str, TokenHit] = {}
    for path in _files(transcripts):
        if labels := found_labels([_text(path)], terms):
            hits[path.relative_to(transcripts).as_posix()] = TokenHit(labels=labels, digest=_digest(path))
    return hits


def secret_hits(results: Path, tokens: Sequence[str]) -> list[str]:
    """One line for each transcript below the folder `results` that holds a secret, with its path
    and the labels of its secrets. The labels come from `found_secrets`, from the values of `tokens`,
    and from the token hit of its step record. A token hit counts while the transcript keeps its
    digest, also after a token file changed."""
    terms = [LeakTerm(f"token {number} that the driver wrote", token) for number, token in enumerate(tokens, start=1)]
    labels: dict[Path, tuple[str, ...]] = {}
    for path in sorted(file for file in results.glob("*/transcripts/**/*") if file.is_file()):
        texts = [_text(path)]
        labels[path] = (*found_secrets(texts), *found_labels(texts, terms))
    for folder, step in records.steps(results):
        for name, hit in step.token_hits.items():
            path = folder / "transcripts" / step.item / name
            if path.is_file() and _digest(path) == hit.digest:
                labels[path] = (*labels.get(path, ()), *hit.labels)
    return [f"{path}: {', '.join(found)}" for path, found in sorted(labels.items()) if found]


def _texts(folder: Path) -> list[str]:
    return [_text(path) for path in _files(folder)]


def _files(folder: Path) -> list[Path]:
    return [path for path in sorted(folder.rglob("*")) if path.is_file()]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")
