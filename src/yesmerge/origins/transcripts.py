"""The Claude transcripts origin: the facts of a session that no `claude` command prints.

The CLI writes a session's transcript to `~/.claude/projects/<folder>/<session id>.jsonl`, one
JSON record per line, and the records of the session's subagents to
`<session id>/subagents/*.jsonl` beside it. A record that carries a `uuid` belongs to the
conversation. A record without one is the CLI's own bookkeeping, such as a link to a PR, which
the CLI appends whether or not the session acts.

The CLI names `<folder>` by the path of the folder that the session started in, with each character
other than a letter or a digit replaced by `-`, and keeps the project's auto-memory in
`<folder>/memory`."""

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from functools import cached_property, partial
from pathlib import Path
from typing import Literal, Protocol

from pydantic import AwareDatetime, BaseModel, Field, JsonValue

from yesmerge.config.paths import TRANSCRIPTS
from yesmerge.models import FrozenModel, ResponseText
from yesmerge.models.approvals import HumanMessage
from yesmerge.models.skill_loads import MarkedResult, TimedText, TimedToolCall, TranscriptActivity
from yesmerge.models.usage import (
    BASH_TOOL,
    TOOL_LABEL_SEPARATOR,
    AnsweredInput,
    TokenCounts,
    ToolCall,
    TranscriptRead,
    UsageAttribution,
    UsageByModel,
)
from yesmerge.origins.jsonl import read_records, read_records_from

#: The model the CLI names on a message it writes itself, such as an API error. It used no tokens.
SYNTHETIC_MODEL = "<synthetic>"
#: The bytes that each `custom-title` record holds, the record that carries the session's title.
_CUSTOM_TITLE_MARK = b'"custom-title"'
#: How the CLI opens the message that hands a Stop hook's refusal to the model.
_STOP_HOOK_FEEDBACK = "Stop hook feedback:"
#: A notice that the CLI or the desktop app attaches to the human's message inside the same record:
#: a system reminder, or the state of the artifact that the human has open. It is not the human's words.
_ATTACHED_NOTICE = re.compile(r"<(system-reminder|artifact-view-context)\b[^>]*>.*?</\1>", re.DOTALL)
#: The marker that the desktop app writes before each part of Claude's message that the human
#: replies to, such as `<!-- reply 1 -->`. A message that opens with it is the human's words.
_REPLY_MARKER = re.compile(r"<!-- reply( \d+)? -->")
#: The session kind the CLI writes on each record of a background session.
_BACKGROUND = "bg"
#: The characters that the CLI replaces by `-` in the name of a project folder.
_NOT_A_LETTER_OR_DIGIT = re.compile(r"[^A-Za-z0-9]")
#: The stop reason of a model response after which the turn is over.
_END_OF_TURN = "end_turn"
#: The folder of a session's subagent transcripts, under the folder named by the session id.
_SUBAGENTS = "subagents"
#: The suffix of the file name of a transcript, after the session id.
_TRANSCRIPT_SUFFIX = ".jsonl"
#: The start of the file name of a subagent's transcript, before the subagent's id.
_SUBAGENT_FILE = "agent-"
#: The first of these inputs that a tool call carries stands in for the call in a readable tail, so
#: that the line names the file or the command.
_TOOL_HINTS = ("description", "command", "file_path", "path", "url", "pattern", "query", "action", "prompt")
#: The most characters of a line of a readable tail.
TAIL_TEXT_LENGTH = 300
#: The characters of a Bash command that the record of the call keeps, with their line breaks. The
#: strip of the call names the programs of the kept characters and shows their start.
COMMAND_KEPT_LENGTH = 2000
#: The tag that opens the message by which the CLI tells the model that a background task ended.
_NOTIFICATION_TAG = "<task-notification>"
#: The summary of a task notification, and the id of the tool call that started the task.
_NOTIFICATION_SUMMARY = re.compile(r"<summary>(.*?)</summary>", re.DOTALL)
_NOTIFICATION_CALL = re.compile(r"<tool-use-id>(.*?)</tool-use-id>", re.DOTALL)
#: The bytes by which the read of a transcript's activity finds a line worth a parse: a tool call,
#: the start of a turn-end line, and a tool result. The CLI writes each line as JSON without spaces.
_TOOL_USE_MARK = b'"type":"tool_use"'
_TURN_END_MARK = b"GATE: "
_TOOL_RESULT_MARK = b'"type":"tool_result"'
_SYNTHETIC_MARK = f'"model":"{SYNTHETIC_MODEL}"'.encode()


class ConversationRecord(FrozenModel):
    """One record of the conversation, such as a tool result. The two classes below are the
    records this module reads further."""

    uuid: str
    at: AwareDatetime


class ModelResponse(ConversationRecord):
    """One record of a model response. The CLI writes a response with several content blocks as
    several records under one message id, and the last of them carries the final count."""

    message_id: str
    model: str
    counts: TokenCounts
    #: The text blocks of this record, without thinking and tool calls.
    text: str
    #: The kind of the API error, such as `authentication_failed`, when the CLI wrote this record for
    #: a model call that failed. None for a response of the model.
    api_error: str | None = None


class HumanTurn(ConversationRecord, HumanMessage):
    """A message the human typed."""


class StopHookRefusal(ConversationRecord):
    """A Stop hook refused to let the turn end, so the model goes on."""


#: `prompt` names a message of a background session, which is never the human's words, such
#: as the prompt the runner starts a worker with.
Speaker = Literal["human", "prompt", "claude", "ran"]


class TailLine(FrozenModel):
    """One line of a readable tail: words the human or another program wrote, words the model wrote, or
    a tool the model ran."""

    at: AwareDatetime
    speaker: Speaker
    text: str


def transcript_files(session_id: str, projects_root: Path = TRANSCRIPTS) -> list[Path]:
    """The session's transcript in each project folder it ran in, the least recently changed first.
    The CLI copies a session's transcript into the folder the session moves to, so a later copy
    repeats the records of an earlier one. Empty for a session that never ran a turn."""
    found = [
        path for folder in projects_root.iterdir() if (path := folder / f"{session_id}{_TRANSCRIPT_SUFFIX}").is_file()
    ]
    return _least_recently_changed_first(found)


def _least_recently_changed_first(paths: Iterable[Path]) -> list[Path]:
    """The files of `paths` that still exist, the least recently changed first. The CLI can remove a
    transcript after a search found it, and the function leaves out a removed file."""
    changed_at: dict[Path, float] = {}
    for path in paths:
        try:
            changed_at[path] = path.stat().st_mtime
        except FileNotFoundError:
            continue
    return sorted(changed_at, key=changed_at.__getitem__)


class TranscriptLookup(Protocol):
    """The reads of a session's transcripts that a caller needs by session id. This module itself
    serves them, with a search of every project folder on each call, and so does a `TranscriptScan`."""

    def transcript_files(self, session_id: str) -> list[Path]: ...
    def response_texts(self, session_id: str) -> list[ResponseText]: ...
    def last_record_at(self, session_id: str) -> datetime | None: ...


class TranscriptScan:
    """The transcripts of every session under a projects root, as one scan of the project folders
    found them, for a caller that reads the transcripts of many sessions, such as a board build. The
    scan runs at the first read, so a caller that reads no session never reads the folders. It
    parses the conversation of each session once, at its first read. A transcript that a session
    starts after the scan is missing from it, and so is a transcript that the CLI removes after the
    scan."""

    def __init__(self, projects_root: Path) -> None:
        self._projects_root: Path = projects_root
        self._conversations: dict[str, tuple[ConversationRecord, ...]] = {}

    def transcript_files(self, session_id: str) -> list[Path]:
        """As the function `transcript_files`, from the scan."""
        return _least_recently_changed_first(self._files_of_session.get(session_id, ()))

    def transcript_in(self, folder: Path, session_id: str) -> Path:
        """Where the CLI writes the transcript of a session that works in `folder`, also before the
        session wrote a record."""
        return _project_folder(folder, self._projects_root) / f"{session_id}{_TRANSCRIPT_SUFFIX}"

    def response_texts(self, session_id: str) -> list[ResponseText]:
        """As the function `response_texts`, from the scan."""
        return parse_response_texts(self._conversation_of(session_id))

    def last_record_at(self, session_id: str) -> datetime | None:
        """As the function `last_record_at`, from the scan."""
        return parse_last_record_at(self._conversation_of(session_id))

    @cached_property
    def _files_of_session(self) -> dict[str, list[Path]]:
        """The session transcripts of each session, by one read of each project folder. The transcript
        of a subagent lies one folder deeper, and the scan leaves it out."""
        found: dict[str, list[Path]] = {}
        for folder in self._projects_root.iterdir():
            if folder.is_dir():
                for path in folder.glob(f"*{_TRANSCRIPT_SUFFIX}"):
                    if path.is_file():
                        found.setdefault(path.stem, []).append(path)
        return found

    def _conversation_of(self, session_id: str) -> tuple[ConversationRecord, ...]:
        if session_id not in self._conversations:
            self._conversations[session_id] = tuple(_conversation(self.transcript_files(session_id)))
        return self._conversations[session_id]


def scan_transcripts(projects_root: Path = TRANSCRIPTS) -> TranscriptScan:
    """A scan of the session transcripts under `projects_root`, which reads the folders at its first read."""
    return TranscriptScan(projects_root)


def response_texts(session_id: str, projects_root: Path = TRANSCRIPTS) -> list[ResponseText]:
    """The text of each of the session's model responses, oldest first. A response whose turn a Stop
    hook refused has none."""
    return parse_response_texts(_conversation(transcript_files(session_id, projects_root=projects_root)))


def newest_model_response(session_id: str, projects_root: Path = TRANSCRIPTS) -> ModelResponse | None:
    """The newest record of a model response in the session's transcript, or None when the session
    has no model response or no transcript."""
    records = _conversation(transcript_files(session_id, projects_root=projects_root))
    return next(reversed([record for record in records if isinstance(record, ModelResponse)]), None)


def has_answer(session_id: str, projects_root: Path = TRANSCRIPTS) -> bool:
    """Whether the session's transcript holds the text with which Claude ended a turn."""
    return any(
        answered
        for path in transcript_files(session_id, projects_root=projects_root)
        for answered in read_records(path, _is_answer)
    )


def _is_answer(line: bytes) -> bool:
    """Whether `line` holds a text of a model response that ended its turn."""
    if _Line.model_validate_json(line).type != "assistant":
        return False
    message = _AnswerLine.model_validate_json(line).message
    return message.stop_reason == _END_OF_TURN and any(block.type == "text" for block in message.content)


def last_record_at(session_id: str, projects_root: Path = TRANSCRIPTS) -> datetime | None:
    """The time of the last record of the session's own transcript that carries a `uuid`, or None
    without a transcript."""
    return parse_last_record_at(_conversation(transcript_files(session_id, projects_root=projects_root)))


def last_prompt_at(session_id: str, projects_root: Path = TRANSCRIPTS) -> datetime | None:
    """The time of the newest message that the human or a launching program, such as the runner,
    wrote into the session, or None without one. A later turn can begin without such a message, such
    as at a task notification, and the human can type a message while the model works."""
    return parse_last_prompt_at(_conversation(transcript_files(session_id, projects_root=projects_root)))


#: How long after a session last worked in a folder the session still counts as working there, once
#: it moved to another folder.
RECENT_WORK_WINDOW = timedelta(hours=1)


def folders_worked_in(session_id: str, since: datetime, projects_root: Path = TRANSCRIPTS) -> set[Path]:
    """The folders the session worked in at `since` or later, and the folder it works in now: the
    `cwd` of each dated record of its transcripts from `since` on, and of its newest dated record.
    A session that moves to another folder writes that folder on its next record."""
    dated = [
        (line.timestamp, line.cwd)
        for path in transcript_files(session_id, projects_root=projects_root)
        for line in read_records(path, _FolderLine.model_validate_json)
        if line.timestamp is not None and line.cwd is not None
    ]
    newest = max(dated, key=lambda record: record[0], default=None)
    return {folder for at, folder in dated if at >= since} | ({newest[1]} if newest is not None else set())


def usage_by_model(session_id: str, start: datetime, end: datetime, projects_root: Path = TRANSCRIPTS) -> UsageByModel:  # noqa: PLR0913
    """The tokens the session and its subagents spent from `start` up to, not including, `end`."""
    transcripts = transcript_files(session_id, projects_root=projects_root)
    subagents = [path for transcript in transcripts for path in sorted(_subagents_folder(transcript).glob("*.jsonl"))]
    return parse_usage(_conversation([*transcripts, *subagents]), start, end)


def human_messages(since: datetime, projects_root: Path = TRANSCRIPTS) -> list[HumanTurn]:
    """The messages the human typed into any session at `since` or later, oldest first, each once,
    from every transcript changed since then. The transcript of a subagent holds none."""
    changed = [path for path in projects_root.glob("*/*.jsonl") if path.stat().st_mtime >= since.timestamp()]
    turns = [record for record in _conversation(changed) if isinstance(record, HumanTurn) and record.at >= since]
    return sorted(turns, key=lambda turn: turn.at)


def message_texts(projects_root: Path, since: datetime) -> list[str]:
    """The words of each message that a session under `projects_root` took at `since` or later,
    without the attached notices: each message that the human typed, and also each prompt of a
    `claude -p` turn, which `human_messages` leaves out. A meta record counts as no message. A message
    that is a notice of the CLI, such as a `<task-notification>`, counts as a message. A message that
    two copies of a transcript hold counts once, by its `uuid`."""
    messages = {
        uuid: words
        for path in every_transcript(projects_root)
        for uuid, words in read_records(path, partial(_message_words, since=since))
        if words
    }
    return list(messages.values())


def _message_words(line: bytes, since: datetime) -> tuple[str, str]:
    """The `uuid` and the words of the message of a user record at `since` or later, or two empty
    texts for every other line, such as a tool result."""
    kind = _Line.model_validate_json(line)
    if kind.type != "user" or kind.uuid is None:
        return "", ""
    user = _UserLine.model_validate_json(line)
    if user.is_meta or user.timestamp < since:
        return "", ""
    return kind.uuid, _ATTACHED_NOTICE.sub("", _text(user.message.content)).strip()


def readable_tail(  # noqa: PLR0913 -- one model of `window` and `agent_id` would serve only the Usage tab's call
    session_id: str,
    limit: int,
    window: tuple[datetime, datetime] | None = None,
    agent_id: str | None = None,
    projects_root: Path = TRANSCRIPTS,
) -> list[TailLine]:
    """The last `limit` lines of the session's conversation that a reader follows, oldest first. The
    most recently changed copy of the transcript holds the newest records. With `agent_id`, the lines
    are those of that subagent, from the newest copy whose `subagents` folder holds its transcript.
    With `window`, only the lines from its start up to and including its end count. Empty without a
    transcript."""
    copies = transcript_files(session_id, projects_root=projects_root)
    if agent_id is not None:
        copies = [
            path for copy in copies if (path := _subagents_folder(copy) / f"{_SUBAGENT_FILE}{agent_id}.jsonl").is_file()
        ]
    lines = [
        line for path in copies[-1:] for record_lines in read_records(path, parse_tail_lines) for line in record_lines
    ]
    if window is not None:
        lines = [line for line in lines if window[0] <= line.at <= window[1]]
    return lines[-limit:]


def memory_folder(checkout: Path, projects_root: Path = TRANSCRIPTS) -> Path:
    """The folder of the Claude Code auto-memory of the sessions that work in `checkout` or in a
    worktree of `checkout`."""
    return _project_folder(checkout, projects_root) / "memory"


def _project_folder(folder: Path, projects_root: Path) -> Path:
    """The project folder in which the CLI keeps the files of the sessions that work in `folder`."""
    return projects_root / _NOT_A_LETTER_OR_DIGIT.sub("-", str(folder))


def every_transcript(projects_root: Path = TRANSCRIPTS) -> list[Path]:
    """Every transcript under `projects_root`, the transcripts of subagents included."""
    return sorted(projects_root.rglob("*.jsonl"))


def transcript_activity(
    since: datetime, result_marks: Mapping[str, re.Pattern[bytes]], projects_root: Path = TRANSCRIPTS
) -> Iterator[TranscriptActivity]:
    """The activity of each session transcript changed at or after `since`, from its first record, one
    transcript at a time, so that a caller holds one transcript in memory. The transcript of a subagent
    lies one folder deeper, and the read leaves it out. A tool result counts under the name of each
    mark of `result_marks` that its text matches."""
    changed = [path for path in projects_root.glob(f"*/*{_TRANSCRIPT_SUFFIX}") if _changed_since(path, since)]
    for path in changed:
        yield _activity_of(path, result_marks)


def _changed_since(path: Path, since: datetime) -> bool:
    """Whether the file changed at or after `since`. A file that the CLI removed after the search found
    it never changed."""
    try:
        return path.stat().st_mtime >= since.timestamp()
    except FileNotFoundError:
        return False


def _activity_of(path: Path, result_marks: Mapping[str, re.Pattern[bytes]]) -> TranscriptActivity:
    """The activity of one transcript."""
    calls: list[TimedToolCall] = []
    texts: list[TimedText] = []
    marked: dict[str, list[MarkedResult]] = {name: [] for name in result_marks}
    first_record_uuid: str | None = None
    for line in read_records(path, partial(_activity_line, result_marks=result_marks)):
        if line is not None and first_record_uuid is None:
            first_record_uuid = line.uuid
        if isinstance(line, _ActivityLine):
            calls.extend(
                TimedToolCall(at=line.timestamp, cwd=line.cwd, id=block.id, name=block.name, input=block.input)
                for block in line.message.content
                if block.type == "tool_use"
            )
            text = _text(line.message.content)
            if _TURN_END_MARK.decode() in text:
                texts.append(TimedText(at=line.timestamp, text=text))
        elif line is not None:
            for block in _tool_results(line):
                result = _text(block.content).encode()
                for name, mark in result_marks.items():
                    if mark.search(result):
                        marked[name].append(MarkedResult(at=line.timestamp, call_id=block.tool_use_id))
    return TranscriptActivity(
        session_id=path.stem,
        first_record_uuid=first_record_uuid,
        calls=tuple(calls),
        texts=tuple(texts),
        marked_results={name: tuple(results) for name, results in marked.items()},
    )


def _activity_line(line: bytes, result_marks: Mapping[str, re.Pattern[bytes]]) -> _ActivityLine | _ResultLine | None:
    """A model response with a tool call or a turn-end line's start, the record of tool results whose
    bytes match a mark, or None for every other line. The byte tests keep the parse to these lines. A
    record of the CLI's own bookkeeping can hold the same bytes, and has no `uuid`. A response of the
    model `<synthetic>`, such as an API error, can lack `cwd`, and calls no tool."""
    response = _TOOL_USE_MARK in line or _TURN_END_MARK in line
    result = _TOOL_RESULT_MARK in line and any(mark.search(line) for mark in result_marks.values())
    if not (response or result):
        return None
    kind = _Line.model_validate_json(line)
    if kind.uuid is None:
        return None
    if kind.type == "assistant" and response and _SYNTHETIC_MARK not in line:
        return _ActivityLine.model_validate_json(line)
    if kind.type == "user" and result:
        return _ResultLine.model_validate_json(line)
    return None


def _tool_results(line: _ResultLine) -> list[_ResultBlock]:
    """The tool results of a user record."""
    content = line.message.content
    return [] if isinstance(content, str) else [block for block in content if block.type == "tool_result"]


def created_at(path: Path) -> datetime:
    """When the transcript at `path` was created: the creation time of the file where the file system
    records one, as on macOS and Windows. On Linux, the time of the first line that carries a time,
    past each line without one, such as a `custom-title` record. A transcript without such a line
    gives the time of its last change. The CLI appends each line at its own time, so the first timed
    line holds the earliest time, and the read stops there."""
    status = path.stat()
    birth = getattr(status, "st_birthtime", None)
    if birth is not None:
        return datetime.fromtimestamp(birth, UTC)
    timed = (line.timestamp for line in read_records(path, _FolderLine.model_validate_json) if line.timestamp)
    return next(timed, None) or datetime.fromtimestamp(status.st_mtime, UTC)


#: The turn-end line of a response's text, or None. The rule lives in `yesmerge.domain.turn_end`,
#: which this package does not import, so the caller hands it in.
type TurnEndRule = Callable[[str], str | None]


def read_responses(path: Path, start: int, since: datetime | None, turn_end: TurnEndRule) -> TranscriptRead:  # noqa: PLR0913 -- one model of `since` and `turn_end` would serve only this call
    """The tokens and the facts of each response record in the complete lines of the transcript
    `path` from the byte `start`, and the session's title and entry point. A record older than
    `since` is left out, and so is a response of the model `<synthetic>`, which used no tokens.
    `turn_end` gives a response's turn-end line."""
    reading = _Reading(start, since)
    parse = partial(_imported, file_created_at=created_at(path), turn_end=turn_end)
    for record, end in read_records_from(path, start, parse):
        reading.take(record, end)
    return TranscriptRead(
        responses=reading.responses,
        offset=reading.offset(),
        title=reading.title,
        entrypoint=reading.entrypoint,
    )


def session_title(transcript: Path) -> str | None:
    """The newest title that the transcript `transcript` gives its session, such as the title of the
    session in the Claude app. None when the file is missing or holds no title. The function parses
    only the lines that hold a `custom-title` record, so that a read of a large transcript stays
    short."""
    if not transcript.is_file():
        return None
    title = None
    for found in read_records(transcript, _custom_title):
        title = found or title
    return title


def _custom_title(line: bytes) -> str | None:
    """The title of a `custom-title` record, else None."""
    return _ImportedLine.model_validate_json(line).custom_title if _CUSTOM_TITLE_MARK in line else None


def parse_tail_lines(line: bytes) -> list[TailLine]:
    """The readable lines of one transcript line: the words the human typed, as `parse_record` finds
    them, and the model's words and tool calls. None for the CLI's bookkeeping, for what another
    program or the CLI wrote into the conversation, and for the tool results the model read back."""
    kind = _Line.model_validate_json(line)
    if kind.uuid is None:
        return []
    if kind.type != "assistant":
        record = parse_record(line)
        if not isinstance(record, HumanTurn):
            return []
        speaker: Speaker = "prompt" if record.session_kind == _BACKGROUND else "human"
        return [TailLine(at=record.at, speaker=speaker, text=_shortened(record.words))]
    response = _SpokenLine.model_validate_json(line)
    lines: list[TailLine] = []
    for block in response.message.content:
        if block.type == "text" and block.text.strip():
            lines.append(TailLine(at=response.timestamp, speaker="claude", text=_shortened(block.text)))
        elif block.type == "tool_use":
            lines.append(TailLine(at=response.timestamp, speaker="ran", text=_tool_call(block)))
    return lines


def parse_response_texts(records: Iterable[ConversationRecord]) -> list[ResponseText]:
    """The text of each model response, oldest first, joined from its text blocks, at the time of
    its last record. The list leaves out a response whose turn a Stop hook refused. `last_response`
    is set only on the session's newest response, so no item has it when a Stop hook refused that
    newest response."""
    responses = _responses(records)
    return [
        ResponseText(
            text="\n".join(record.text for record in response),
            at=response[-1].at,
            last_response=position == len(responses) - 1,
        )
        for position, response in enumerate(responses)
        if response
    ]


def parse_last_record_at(records: Iterable[ConversationRecord]) -> datetime | None:
    return max((record.at for record in records), default=None)


def parse_last_prompt_at(records: Iterable[ConversationRecord]) -> datetime | None:
    return max((record.at for record in records if isinstance(record, HumanTurn)), default=None)


def parse_usage(records: Iterable[ConversationRecord], start: datetime, end: datetime) -> UsageByModel:
    """The tokens by model of the responses whose final record lies in the window, each response
    counted once by its message id."""
    final: dict[str, ModelResponse] = {}
    for record in records:
        if isinstance(record, ModelResponse) and record.model != SYNTHETIC_MODEL:
            final[record.message_id] = record
    usage: UsageByModel = {}
    for response in final.values():
        if start <= response.at < end:
            usage[response.model] = usage.get(response.model, TokenCounts()) + response.counts
    return usage


def parse_record(line: bytes) -> ConversationRecord | None:
    """What one transcript line records, or None for a record of the CLI's own bookkeeping."""
    kind = _Line.model_validate_json(line)
    if kind.uuid is None:
        return None
    match kind.type:
        case "assistant":
            return _model_response(_AssistantLine.model_validate_json(line))
        case "user":
            user = _UserLine.model_validate_json(line)
            if user.is_meta and _text(user.message.content).startswith(_STOP_HOOK_FEEDBACK):
                return StopHookRefusal(uuid=user.uuid, at=user.timestamp)
            by_human = not user.is_meta and _by_human(user.origin)
            return _record_or_human_turn(user, _human_words(_text(user.message.content)) if by_human else None, line)
        case "attachment":
            # A message the human types while the model works reaches the running turn as a
            # queued command, and the CLI writes no user record for it.
            queued = _AttachmentLine.model_validate_json(line)
            by_human = queued.attachment.type == "queued_command" and _by_human(queued.attachment.origin)
            return _record_or_human_turn(queued, _human_words(queued.attachment.prompt) if by_human else None, line)
        case _:
            return _record_or_human_turn(_ConversationLine.model_validate_json(line), None, line)


def _conversation(files: Iterable[Path]) -> Iterator[ConversationRecord]:
    """The conversation records of the files, each once by its uuid, in the order of the files."""
    seen: set[str] = set()
    for path in files:
        for record in read_records(path, parse_record):
            if record is not None and record.uuid not in seen:
                seen.add(record.uuid)
                yield record


def _responses(records: Iterable[ConversationRecord]) -> list[list[ModelResponse]]:
    """The records of each model response, oldest first, several under one message id when the
    response has several content blocks. A response whose turn a Stop hook refused has no record."""
    responses: list[list[ModelResponse]] = []
    for record in records:
        if isinstance(record, ModelResponse):
            if responses and responses[-1] and responses[-1][0].message_id == record.message_id:
                responses[-1].append(record)
            else:
                responses.append([record])
        elif isinstance(record, StopHookRefusal) and responses:
            responses[-1] = []
    return responses


def session_of(transcript: Path) -> str | None:
    """The session id of a session's own transcript, by its file name. None for the transcript of a
    subagent."""
    return None if transcript.parent.name == _SUBAGENTS else transcript.stem


def _subagents_folder(transcript: Path) -> Path:
    return transcript.with_suffix("") / _SUBAGENTS


def _model_response(line: _AssistantLine) -> ModelResponse:
    return ModelResponse(
        uuid=line.uuid,
        at=line.timestamp,
        message_id=line.message.id,
        model=line.message.model,
        counts=line.message.usage.counts(),
        text=_text(line.message.content),
        api_error=line.error if line.is_api_error_message else None,
    )


class _Imported(FrozenModel):
    """What the usage import reads from one transcript line. At most one of the first three fields
    holds a value."""

    #: The response record, whose `answered` the read fills.
    response: UsageAttribution | None = None
    input: AnsweredInput | None = None
    #: The session's title, which only a `custom-title` record carries.
    title: str | None = None
    #: The session's entry point, which any line can carry.
    entrypoint: str | None = None


class _Reading:
    """The records of one read of a transcript, taken line by line.

    A response record takes as its `answered` the input records that no earlier record took. A
    record that continues the message of the response record before it takes none. The CLI can write
    a tool result between two records of one message, when it runs the first call while the model
    still writes the second. Such a result goes to the next message. A response older than `since`
    is left out, and the next read never starts at its line. Such a response drops the input
    records that wait before it, so no later message takes them."""

    def __init__(self, start: int, since: datetime | None) -> None:
        self.responses: list[UsageAttribution] = []
        self._since = since
        #: The message of the last response record, and whether that record called a tool.
        self._last_message: str | None = None
        self._last_called = False
        self.title: str | None = None
        self.entrypoint: str | None = None
        #: The input records that no response took yet.
        self._waiting: list[AnsweredInput] = []
        #: The first byte of the next line.
        self._next_line = start
        #: The first byte of the line of the last response record that the read kept.
        self._response_line: int | None = None
        #: Where the next read starts while input records wait: the line of the last response record
        #: before the first of them, or the line of the first of them when no response came before.
        self._waiting_start = start

    def take(self, record: _Imported, end: int) -> None:
        """Take the record of the line that ends before the byte `end`."""
        self.entrypoint = self.entrypoint or record.entrypoint
        self.title = record.title or self.title
        if record.input is not None:
            if not self._waiting:
                self._waiting_start = self._next_line if self._response_line is None else self._response_line
            self._waiting.append(record.input)
        elif record.response is not None:
            self._take_response(record.response)
        self._next_line = end

    def offset(self) -> int:
        """The byte where the next read starts. The next read reads again each input record that no
        response took, and the response record before it, so that it knows the message that its
        records continue. A last response record that called a tool is read again too, because the
        CLI can write the call's result before the next record of the same message."""
        if self._waiting:
            return self._waiting_start
        if self._response_line is not None and self._last_called:
            return self._response_line
        return self._next_line

    def _take_response(self, response: UsageAttribution) -> None:
        continues = self._last_message == response.message_id
        kept = self._since is None or response.at >= self._since
        if kept:
            self.responses.append(response.model_copy(update={"answered": () if continues else tuple(self._waiting)}))
        if not continues or not kept:
            self._waiting = []
        self._last_message = response.message_id
        self._last_called = kept and bool(response.called)
        self._response_line = self._next_line if kept else None


def _imported(line: bytes, file_created_at: datetime, turn_end: TurnEndRule) -> _Imported:
    """What the usage import reads from one transcript line. A line of the CLI's own bookkeeping
    holds at most the session's title and its entry point. So does a response of the model
    `<synthetic>`, such as an API error, which can lack the fields of a real response, such as
    `cwd`."""
    kind = _ImportedLine.model_validate_json(line)
    if kind.uuid is None or kind.message.model == SYNTHETIC_MODEL:
        return _Imported(title=kind.custom_title, entrypoint=kind.entrypoint)
    if kind.type == "assistant":
        return _Imported(response=_attributed(line, file_created_at, turn_end), entrypoint=kind.entrypoint)
    return _Imported(input=_input_record(line, kind.type), entrypoint=kind.entrypoint)


def _input_record(line: bytes, kind: str) -> AnsweredInput | None:
    """The input record of a conversation line other than a response: a user record, or the
    attachment of a queued command, as `parse_record` reads it. None for any other line."""
    match kind:
        case "user":
            return _user_input(_InputLine.model_validate_json(line))
        case "attachment":
            queued = _AttachmentLine.model_validate_json(line)
            if queued.attachment.type != "queued_command":
                return None
            return _message_input(queued.attachment.prompt, queued.timestamp)
        case _:
            return None


def _attributed(line: bytes, file_created_at: datetime, turn_end: TurnEndRule) -> UsageAttribution:
    """The tokens and the facts of the response record of one transcript line, without its
    `answered`, which only the records before it give."""
    response = _AttributedLine.model_validate_json(line)
    return UsageAttribution(
        message_id=response.message.id,
        session_id=response.session_id,
        file_created_at=file_created_at,
        at=response.timestamp,
        model=response.message.model,
        cwd=response.cwd,
        **response.message.usage.counts().model_dump(),
        called=tuple(_tool_call_of(block) for block in response.message.content if block.type == "tool_use"),
        agent_id=response.agent_id,
        turn_end=turn_end(_text(response.message.content)),
    )


def _user_input(user: _InputLine) -> AnsweredInput:
    """The input record of a user record: a tool result by its call, or a message."""
    content = user.message.content
    result = None if isinstance(content, str) else next((b for b in content if b.type == "tool_result"), None)
    if result is not None:
        return AnsweredInput(kind="result", at=user.timestamp, label="", call_id=result.tool_use_id)
    return _message_input(_text(content), user.timestamp)


def _message_input(text: str, at: datetime) -> AnsweredInput:
    """The input record of a message: a task notification, by its summary and its call, or any other
    message."""
    if _NOTIFICATION_TAG not in text:
        return AnsweredInput(kind="message", at=at, label="", call_id=None)
    summary = _NOTIFICATION_SUMMARY.search(text)
    call = _NOTIFICATION_CALL.search(text)
    return AnsweredInput(
        kind="notification",
        at=at,
        label=summary[1].strip() if summary else "",
        call_id=call[1].strip() if call else None,
    )


def _record_or_human_turn(record: _ConversationLine, human_words: str | None, line: bytes) -> ConversationRecord:
    """A `HumanTurn` when the human typed `human_words` in `line`, otherwise a plain record."""
    if human_words is None:
        return ConversationRecord(uuid=record.uuid, at=record.timestamp)
    where = _Where.model_validate_json(line)
    return HumanTurn(
        uuid=record.uuid,
        at=record.timestamp,
        words=human_words,
        session_id=where.session_id,
        folder=where.cwd,
        session_kind=where.session_kind,
    )


def _human_words(typed: str) -> str | None:
    """What the human typed, without the attached notices. None when nothing remains, or when what
    remains opens with a tag, as a slash command's `<command-name>` and a shell command's
    `<bash-input>` do. A reply of the desktop app opens with its reply marker, and keeps its words
    whole, the quoted parts included."""
    words = _ATTACHED_NOTICE.sub("", typed).strip()
    return words if words and (not words.startswith("<") or _REPLY_MARKER.match(words)) else None


def _by_human(origin: _Origin | None) -> bool:
    """Whether the CLI records the human as the origin. A task notification, a message from
    another session, a compaction summary and a `claude -p` prompt record another origin or none."""
    return origin is not None and origin.kind == "human"


def _tool_call_of(block: _SpokenBlock) -> ToolCall:
    """The call of `block`. A Bash call also gets the start of its command."""
    command = str(block.input.get("command") or "") if block.name == BASH_TOOL else ""
    return ToolCall(
        id=block.id,
        label=_tool_call(block),
        background=block.input.get("run_in_background") is True,
        command=command[:COMMAND_KEPT_LENGTH] if command else None,
    )


def _tool_call(block: _SpokenBlock) -> str:
    hint = next((str(block.input[key]) for key in _TOOL_HINTS if block.input.get(key)), "")
    return f"{block.name}{TOOL_LABEL_SEPARATOR}{_shortened(hint)}" if hint else block.name


def _shortened(text: str) -> str:
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= TAIL_TEXT_LENGTH else f"{collapsed[:TAIL_TEXT_LENGTH]}…"


def _text(content: str | Sequence[_Block]) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(block.text for block in content if block.type == "text")


# The shapes of the lines, as the CLI writes them. Pydantic ignores every field these leave out.


class _Line(BaseModel):
    type: str
    uuid: str | None = None


class _ModelOfMessage(BaseModel):
    """The model that wrote a message. A message of a user record has none."""

    model: str | None = None


class _ImportedLine(_Line):
    """A line as the usage import first reads it: its kind, the session's entry point, the model of
    a response, and on a `custom-title` record the session's title."""

    entrypoint: str | None = None
    custom_title: str | None = Field(default=None, validation_alias="customTitle")
    message: _ModelOfMessage = Field(default_factory=_ModelOfMessage)


class _ConversationLine(BaseModel):
    uuid: str
    timestamp: AwareDatetime


class _FolderLine(BaseModel):
    """When a line was written, and the folder its session worked in."""

    timestamp: AwareDatetime | None = None
    cwd: Path | None = None


class _Where(BaseModel):
    """Where the human typed a message: the session, its folder and its kind."""

    session_id: str = Field(validation_alias="sessionId")
    cwd: Path
    session_kind: str | None = Field(default=None, validation_alias="sessionKind")


class _Block(BaseModel):
    type: str
    text: str = ""


type _Content = str | list[_Block]


class _AnswerMessage(BaseModel):
    """A model response with the reason why it stopped, such as `tool_use` before a tool call."""

    stop_reason: str | None = None
    content: list[_Block]


class _AnswerLine(BaseModel):
    message: _AnswerMessage


class _Origin(BaseModel):
    kind: str


class _Usage(BaseModel):
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int

    def counts(self) -> TokenCounts:
        return TokenCounts(
            input=self.input_tokens,
            output=self.output_tokens,
            cache_write=self.cache_creation_input_tokens,
            cache_read=self.cache_read_input_tokens,
        )


class _Spent(BaseModel):
    """What a response spent, without its content."""

    id: str
    model: str
    usage: _Usage


class _Response(_Spent):
    content: list[_Block]


class _AssistantLine(_ConversationLine):
    """A model response, or the record that the CLI writes in its place for a failed model call, which
    carries `isApiErrorMessage` and the kind of the error in `error`."""

    message: _Response
    error: str | None = None
    is_api_error_message: bool = Field(default=False, validation_alias="isApiErrorMessage")


class _AttributedMessage(_Spent):
    content: list[_SpokenBlock]


class _AttributedLine(_ConversationLine):
    """A model response, as the tailer reads it. Only a subagent's records carry `agentId`."""

    message: _AttributedMessage
    session_id: str = Field(validation_alias="sessionId")
    cwd: str
    agent_id: str | None = Field(default=None, validation_alias="agentId")


class _InputBlock(_Block):
    """A content block of a user record, with the call that a tool result answers."""

    tool_use_id: str = ""


class _InputMessage(BaseModel):
    content: str | list[_InputBlock]


class _InputLine(_ConversationLine):
    message: _InputMessage


class _Prompt(BaseModel):
    content: _Content


class _UserLine(_ConversationLine):
    message: _Prompt
    is_meta: bool = Field(default=False, validation_alias="isMeta")
    origin: _Origin | None = None


class _Attachment(BaseModel):
    type: str
    origin: _Origin | None = None
    prompt: str = ""


class _AttachmentLine(_ConversationLine):
    attachment: _Attachment


class _SpokenBlock(_Block):
    """A content block of a model response with the tool call it may be. Only a readable tail and
    the usage import read the call, so the other readers never validate a tool's whole input."""

    id: str = ""
    name: str = ""
    input: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])


class _SpokenMessage(BaseModel):
    content: list[_SpokenBlock]


class _SpokenLine(_ConversationLine):
    """A model response, as a readable tail reads it."""

    message: _SpokenMessage


class _ActivityLine(_SpokenLine):
    """A model response, as the read of a transcript's activity reads it."""

    cwd: Path


class _ResultBlock(_InputBlock):
    """A content block of a user record, with its content when the block is a tool result."""

    content: _Content = ""


class _ResultMessage(BaseModel):
    content: str | list[_ResultBlock]


class _ResultLine(_ConversationLine):
    """A user record, as the read of a transcript's activity reads its tool results."""

    message: _ResultMessage
