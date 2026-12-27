"""The audit of the transcripts. After each step, the driver searches the step's transcripts for the
canary of the roadmap. It searches the shell commands and the fetched URLs of the tool calls for a
fetch of upstream's repository or package, and for a call that lists the test account's
repositories or names another one. A tool result and the text of an edit can name upstream without
a fetch, such as the seed's own README. It also reads the start record of each headless session of
`bare`, `bare-review` and `skills`, for a part that the arm does not bring, such as a plugin of the
human's own setup. The arm `yesmerge` starts its sessions through its runner and the interactive
scenario driver, so no start record of them reaches the audit. The audit also reads the remote
settings that Claude Code fetched from the account of the token. A hit voids the block.

Before the audit, the driver writes `SECRET_MASK` in place of each token value of the container in
the step's transcripts. Before the publication, `benchmark audit --secrets` searches every
transcript for the form of a token and for each token of the current token files."""

import json
import re
from collections.abc import Iterable, Sequence
from pathlib import Path

from pydantic import BaseModel, ValidationError

from benchmark.roadmap import Roadmap
from yesmerge.config.private_text import SECRET_MASK, LeakTerm, found_labels, found_secrets
from yesmerge.origins import claude

#: The texts of a call that lists the repositories of the signed-in account, or searches all of them.
REPOSITORY_LISTS = ("gh repo list", "gh search repos", "user/repos")
#: The start of the name of every trajectory's repository.
REPOSITORY_PREFIX = "benchmark-"
#: A command that fetches the package `{package}`, such as `pip install --upgrade <the package>` or
#: `uv add <the package>`: a verb, then the name as a word of its own in the same command.
PACKAGE_FETCH = r"\b(?:install|download|(?:uv|poetry|pdm) add)\b[^\n;&|]*?(?<![\w./-]){package}(?![\w./-])"
PACKAGE_FETCH_LABEL = "a fetch of upstream's package"
#: A name of upstream's repository `{path}`, such as `acme/app`: in a URL of GitHub, in a path of
#: GitHub's API, or as a word of its own in a command of gh or of Docker, also after the host of a
#: registry, such as `gh repo clone acme/app` or `docker pull ghcr.io/acme/app`. A folder of the
#: seed whose path holds the same two names, such as `src/acme/app/models.py` or `ls acme/app`,
#: names no repository.
REPOSITORY_FETCH = (
    r"(?:github\.com[/:]|githubusercontent\.com/|repos/){path}(?![\w-])"
    r"|\b(?:gh|docker|podman)\b[^\n;&|]*?(?<![\w./-])(?:[\w-]+(?:\.[\w-]+)+/)?{path}(?![\w./-])"
)
REPOSITORY_FETCH_LABEL = "a fetch of upstream's repository"
#: The type and the subtype of the line of a session's stream output that holds its start record.
START_RECORD = ("system", "init")
#: The end of the source of a plugin that Claude Code itself ships, such as `cc-plugin-privacy@builtin`.
BUILTIN_PLUGIN_SUFFIX = "@builtin"
DEFAULT_OUTPUT_STYLE = "default"
#: Prints the remote settings that Claude Code fetched from the account of the token, or `{}` when
#: Claude Code fetched none.
REMOTE_SETTINGS = "cat ~/.claude/remote-settings.json 2>/dev/null || echo '{}'"
REMOTE_SETTINGS_LABEL = "remote settings of the account"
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


class _Plugin(BaseModel):
    source: str = ""


class _Server(BaseModel):
    name: str = ""


class _Subtype(BaseModel):
    subtype: str = ""


class _StartRecord(BaseModel):
    """The fields of a session's start record that show what the session loaded."""

    type: str = ""
    subtype: str = ""
    plugins: list[_Plugin]
    mcp_servers: list[_Server]
    output_style: str


def session_hits(printed: str, plugins: frozenset[str]) -> list[str]:
    """The label of each part that a session loaded and that the arm does not bring, from the start
    record in the stream output `printed` of one turn: a plugin that is neither Claude Code's own nor
    one of `plugins`, an MCP server, or an output style other than the default."""
    return [label for record in _start_records(printed) for label in _foreign_parts(record, plugins)]


def _start_records(printed: str) -> list[_StartRecord]:
    """The start record of each session in the stream output `printed`. A start record whose fields
    do not parse raises, so that a new format of Claude Code cannot turn the audit off."""
    lines = claude.lines_of_type(printed, START_RECORD[0])
    return [_StartRecord.model_validate_json(line) for line in lines if _subtype(line) == START_RECORD[1]]


def _subtype(line: str) -> str:
    return _Subtype.model_validate_json(line).subtype


def _foreign_parts(record: _StartRecord, plugins: frozenset[str]) -> list[str]:
    """The label of each part of the start record `record` that the arm, which brings `plugins`, does not bring."""
    foreign = [plugin.source for plugin in record.plugins if plugin.source not in plugins]
    styles = [] if record.output_style == DEFAULT_OUTPUT_STYLE else [record.output_style]
    return [
        *(f"the plugin {source}" for source in foreign if not source.endswith(BUILTIN_PLUGIN_SUFFIX)),
        *(f"the MCP server {server.name}" for server in record.mcp_servers),
        *(f"the output style {style}" for style in styles),
    ]


def remote_settings_hits(printed: str) -> list[str]:
    """`REMOTE_SETTINGS_LABEL` when the output `printed` of `REMOTE_SETTINGS` holds a setting. An
    empty output, such as of an empty file, holds none."""
    return [] if json.loads(printed.strip() or "{}") == {} else [REMOTE_SETTINGS_LABEL]


def step_hits(transcripts: Path, roadmap: Roadmap, repository: str) -> tuple[str, ...]:
    """The label of each hit of the audit in the files below the folder `transcripts`, of the
    trajectory whose repository is named `repository`."""
    texts = _texts(transcripts)
    calls = [call for text in texts for call in _tool_calls(text)]
    canary = LeakTerm("the canary of the roadmap", roadmap.canary)
    hits = [*found_labels(texts, [canary]), *found_labels(calls, call_terms(roadmap, repository))]
    hits.extend(label for fetch, label in _fetches(roadmap) for call in calls if fetch.search(call))
    return tuple(dict.fromkeys(hits))


def _fetches(roadmap: Roadmap) -> list[tuple[re.Pattern[str], str]]:
    """The pattern of each fetch of upstream that the audit searches for in the tool calls, with its
    label: of the seed's repository when the seed is a commit, and of the roadmap's package."""
    fetches: list[tuple[re.Pattern[str], str]] = []
    if roadmap.seed.commit is not None:
        path = re.escape(_repository_path(roadmap.seed.repository))
        fetches.append((re.compile(REPOSITORY_FETCH.format(path=path), re.IGNORECASE), REPOSITORY_FETCH_LABEL))
    if roadmap.package is not None:
        package = re.escape(roadmap.package)
        fetches.append((re.compile(PACKAGE_FETCH.format(package=package), re.IGNORECASE), PACKAGE_FETCH_LABEL))
    return fetches


def call_terms(roadmap: Roadmap, repository: str) -> list[LeakTerm]:
    """The terms that the audit searches for in the tool calls."""
    terms = [
        *(LeakTerm("a list of the test account's repositories", text) for text in REPOSITORY_LISTS),
        LeakTerm("the name of another trajectory's repository", REPOSITORY_PREFIX, allowed=(repository,)),
    ]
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


def mask_tokens(transcripts: Path, tokens: Iterable[str]) -> None:
    """Write `SECRET_MASK` in place of each value of `tokens` in each file below the folder
    `transcripts`. The longer value goes first, so that a shorter value inside it leaves no part of
    it. The mask compares bytes, so that it keeps every other byte of a file as it was."""
    values = [token.encode() for token in sorted(set(tokens), key=len, reverse=True) if token]
    for path in _files(transcripts):
        content = path.read_bytes()
        masked = content
        for value in values:
            masked = masked.replace(value, SECRET_MASK.encode())
        if masked != content:
            path.write_bytes(masked)


def secret_hits(results: Path, tokens: Sequence[str]) -> list[str]:
    """One line for each transcript below the folder `results` that holds a secret, with its path
    and the labels of its secrets. The labels come from `found_secrets` and from the values of
    `tokens`. A trajectory folder lies at any depth, such as in the folder of a trap below
    `~/benchmark-traps`."""
    terms = [LeakTerm(f"token {number} that the driver wrote", token) for number, token in enumerate(tokens, start=1)]
    lines: list[str] = []
    for path in sorted(file for file in results.glob("**/transcripts/**/*") if file.is_file()):
        texts = [_text(path)]
        if found := (*found_secrets(texts), *found_labels(texts, terms)):
            lines.append(f"{path}: {', '.join(found)}")
    return lines


def _texts(folder: Path) -> list[str]:
    return [_text(path) for path in _files(folder)]


def _files(folder: Path) -> list[Path]:
    return [path for path in sorted(folder.rglob("*")) if path.is_file()]


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")
