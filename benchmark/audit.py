"""The audit of the transcripts. After each step, the driver searches the step's transcripts for the
canary of the roadmap. It searches the tool calls of the transcripts for a fetch of upstream's
repository or package, and for a call that lists the test account's repositories or names another
one. A tool result can name upstream without a fetch, such as the seed's own README. A hit voids
the block. Before the publication, `benchmark audit --secrets` searches every transcript for each
token that the driver wrote into a container."""

import json
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ValidationError

from benchmark.roadmap import Roadmap
from yesmerge.config.private_text import LeakTerm, found_labels, found_secrets

#: The texts of a call that lists the repositories of the signed-in account, or searches all of them.
REPOSITORY_LISTS = ("gh repo list", "gh search repos", "user/repos")
#: The start of the name of every trajectory's repository.
REPOSITORY_PREFIX = "benchmark-"
#: The verbs of a command that fetches a package, such as `pip install <the package>`.
PACKAGE_FETCHES = ("install", "download")
#: The type of a block of a transcript's message that holds a tool call.
TOOL_USE = "tool_use"


class _Block(BaseModel):
    type: str = ""
    input: object = None


class _Message(BaseModel):
    content: list[_Block] | str = ""


class _Line(BaseModel):
    """One line of a transcript. Only the message of a line can hold a tool call."""

    message: _Message | None = None


def step_hits(transcripts: Path, roadmap: Roadmap, repository: str) -> tuple[str, ...]:
    """The label of each hit of the audit in the files below the folder `transcripts`, of the
    trajectory whose repository is named `repository`."""
    texts = _texts(transcripts)
    calls = [call for text in texts for call in _tool_calls(text)]
    canary = LeakTerm("the canary of the roadmap", roadmap.canary)
    return tuple(dict.fromkeys((*found_labels(texts, [canary]), *found_labels(calls, call_terms(roadmap, repository)))))


def call_terms(roadmap: Roadmap, repository: str) -> list[LeakTerm]:
    """The terms that the audit searches for in the tool calls."""
    terms = [
        *(LeakTerm("a list of the test account's repositories", text) for text in REPOSITORY_LISTS),
        LeakTerm("the name of another trajectory's repository", REPOSITORY_PREFIX, allowed=(repository,)),
    ]
    if roadmap.seed.commit is not None:
        terms.append(LeakTerm("a fetch of upstream's repository", _repository_path(roadmap.seed.repository)))
    if roadmap.package is not None:
        terms.extend(LeakTerm("a fetch of upstream's package", f"{verb} {roadmap.package}") for verb in PACKAGE_FETCHES)
        terms.append(LeakTerm("a fetch of upstream's package", f"pypi.org/project/{roadmap.package}"))
    return terms


def _repository_path(url: str) -> str:
    """The owner and the name of the git repository at `url`, such as `acme/app`, which every form
    of its URL holds, also `git@github.com:acme/app.git`."""
    return "/".join(url.removesuffix(".git").replace(":", "/").split("/")[-2:])


def _tool_calls(text: str) -> list[str]:
    """The input of each tool call of the transcript `text`, as JSON. A line that is no message of a
    transcript holds none."""
    calls: list[str] = []
    for line in text.splitlines():
        try:
            message = _Line.model_validate_json(line).message
        except ValidationError:
            continue
        if message is not None and not isinstance(message.content, str):
            calls.extend(json.dumps(block.input) for block in message.content if block.type == TOOL_USE)
    return calls


def secret_hits(results: Path, tokens: Sequence[str]) -> list[str]:
    """One line for each transcript below the folder `results` that holds a secret: its path and the
    labels of `found_secrets`, and of each value of `tokens` that it holds."""
    terms = [LeakTerm(f"token {number} that the driver wrote", token) for number, token in enumerate(tokens, start=1)]
    lines: list[str] = []
    for transcripts in sorted(results.glob("*/transcripts")):
        for path in sorted(file for file in transcripts.rglob("*") if file.is_file()):
            texts = [path.read_text(encoding="utf-8", errors="replace")]
            if labels := (*found_secrets(texts), *found_labels(texts, terms)):
                lines.append(f"{path}: {', '.join(labels)}")
    return lines


def _texts(folder: Path) -> list[str]:
    return [path.read_text(encoding="utf-8", errors="replace") for path in sorted(folder.rglob("*")) if path.is_file()]
