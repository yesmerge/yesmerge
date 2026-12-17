"""What the table *Skill loads* of the weekly health numbers reads from one session transcript: the
session's tool calls, the texts of its responses that may end a turn, and the tool results that match
each given mark."""

from pathlib import Path

from pydantic import AwareDatetime, JsonValue

from yesmerge.models import FrozenModel


class TimedToolCall(FrozenModel):
    """One tool call of a model response, with the folder that the session worked in."""

    at: AwareDatetime
    cwd: Path
    #: The id of the call, which the call's tool result names.
    id: str
    name: str
    input: dict[str, JsonValue]


class TimedText(FrozenModel):
    """The text blocks of one record of a model response."""

    at: AwareDatetime
    text: str


class MarkedResult(FrozenModel):
    """One tool result that matches a mark: its time and the id of the call that it answers."""

    at: AwareDatetime
    call_id: str


class TranscriptActivity(FrozenModel):
    """The activity of one session transcript. A session that moved to another folder has a copy of
    its transcript in each folder, and each copy repeats the records of the copy before it. A session
    that Claude Code resumed under a new session id has a transcript under the new id, which repeats
    the first records of the old transcript, each with its uuid."""

    session_id: str
    #: The uuid of the first record that the read kept, or None when the read kept no record.
    first_record_uuid: str | None
    calls: tuple[TimedToolCall, ...]
    #: The texts that hold a turn-end line's start, `GATE: `, and so may end a turn.
    texts: tuple[TimedText, ...]
    #: For the name of each mark that the reader was given, each tool result whose text matches the
    #: mark.
    marked_results: dict[str, tuple[MarkedResult, ...]]

    @property
    def session_key(self) -> str:
        """The key that the copies of one session share: the uuid of the first kept record, or the
        session id when the read kept no record. Each copy and each resumed transcript starts with the
        same records, so the first kept record of each is the same record. Two transcripts whose
        repeated records hold no kept record share no moment either."""
        return self.first_record_uuid or self.session_id
