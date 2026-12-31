"""`origins.transcripts`: the parse functions over transcript lines recorded on this machine, the
reads of a session's files, and the contract tests against this machine's transcripts."""

import json
import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import RECORDED_FINDINGS_LINE, modified_at
from transcript_lines import call, compact, response_line, result_line, text, write_transcript

from yesmerge.config import paths
from yesmerge.domain.review_launch import VENDOR_OUTAGE_MARK
from yesmerge.domain.turn_end import TurnEndLine, last_turn_end_line, newest_turn_end_line, turn_end_line
from yesmerge.models import ResponseText, YesMergeError
from yesmerge.models.skill_loads import MarkedResult
from yesmerge.models.usage import AnsweredInput, TokenCounts, ToolCall, UsageAttribution
from yesmerge.origins import transcripts
from yesmerge.origins.jsonl import read_records
from yesmerge.origins.transcripts import (
    ConversationRecord,
    HumanTurn,
    ModelResponse,
    Speaker,
    StopHookRefusal,
    TailLine,
)
from yesmerge.store.rows import fetch_all
from yesmerge.store.usage import store_transcript_read

SESSION = "659e4c87-0e05-4375-84bf-8841fe31e7e2"
WIDGET = Path("/src/widget")
OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5"

#: One line of each shape the module reads, recorded on this machine from 2026-09-20 to
#: 2026-09-25 with CLI versions 2.1.275 to 2.1.280, and one line of the older CLI that attached
#: its notices to the human's message. Each line keeps a few of the fields the module ignores.
#: The ids are shortened, and the words are replaced with test words.
LINES = {
    "queued": '{"type":"queue-operation","operation":"enqueue","timestamp":"2026-09-24T16:18:32.933Z","sessionId":"659e4c87","content":"go ahead"}',
    "typed": '{"parentUuid":null,"isSidechain":false,"type":"user","message":{"role":"user","content":"go  ahead\\n"},"uuid":"u-typed","timestamp":"2026-09-24T16:18:32.963Z","promptSource":"typed","origin":{"kind":"human"},"entrypoint":"claude-desktop","cwd":"/src/widget","sessionId":"659e4c87","version":"2.1.280"}',
    "thinking": '{"parentUuid":"u-typed","isSidechain":false,"message":{"model":"claude-opus-5-5","id":"msg_A","type":"message","role":"assistant","content":[{"type":"thinking","thinking":"","signature":"CAQS1xk"}],"usage":{"input_tokens":4,"cache_creation_input_tokens":2503,"cache_read_input_tokens":648467,"output_tokens":2,"output_tokens_details":{"thinking_tokens":0},"service_tier":"standard"}},"requestId":"req_A","type":"assistant","uuid":"a-thinking","timestamp":"2026-09-24T16:18:40.588Z","sessionId":"659e4c87"}',
    "text": '{"parentUuid":"a-thinking","isSidechain":false,"message":{"model":"claude-opus-5-5","id":"msg_A","type":"message","role":"assistant","content":[{"type":"text","text":"Merging now."}],"usage":{"input_tokens":4,"cache_creation_input_tokens":2503,"cache_read_input_tokens":648467,"output_tokens":180,"output_tokens_details":{"thinking_tokens":94},"service_tier":"standard"}},"requestId":"req_A","type":"assistant","uuid":"a-text","timestamp":"2026-09-24T16:18:43.081Z","sessionId":"659e4c87"}',
    "tool_call": '{"parentUuid":"a-text","isSidechain":false,"message":{"model":"claude-sonnet-5","id":"msg_B","type":"message","role":"assistant","content":[{"type":"tool_use","id":"toolu_B","name":"Bash","input":{"command":"gh pr view"},"caller":{"type":"direct"}}],"usage":{"input_tokens":2,"cache_creation_input_tokens":905,"cache_read_input_tokens":663850,"output_tokens":520,"output_tokens_details":{"thinking_tokens":0}}},"type":"assistant","uuid":"a-tool-call","timestamp":"2026-09-24T16:19:03.164Z","sessionId":"659e4c87"}',
    "tool_result": '{"parentUuid":"a-tool-call","isSidechain":false,"type":"user","message":{"role":"user","content":[{"tool_use_id":"toolu_B","type":"tool_result","content":"merge it"}]},"uuid":"u-tool-result","timestamp":"2026-09-24T16:19:03.517Z","toolUseResult":{"stdout":"merge it"},"sourceToolAssistantUUID":"a-tool-call","sessionId":"659e4c87"}',
    "absorbed": '{"parentUuid":"u-tool-result","isSidechain":false,"attachment":{"type":"queued_command","prompt":"merge it","source_uuid":"1185b126","commandMode":"prompt","origin":{"kind":"human"},"timestamp":"2026-09-24T16:19:05.836Z","humanTurn":true},"type":"attachment","uuid":"t-absorbed","timestamp":"2026-09-24T16:19:05.836Z","rendered":[{"content":"<system-reminder>\\nThe user sent a new message"}],"cwd":"/src/widget","sessionId":"659e4c87"}',
    "notification": '{"parentUuid":"t-absorbed","isSidechain":false,"attachment":{"type":"queued_command","prompt":"<task-notification>\\n<task-type>agent</task-type>","source_uuid":"1a052daf","commandMode":"task-notification","origin":{"kind":"task-notification"}},"type":"attachment","uuid":"t-notification","timestamp":"2026-09-24T16:19:06.167Z","sessionId":"659e4c87"}',
    "skill_text": '{"parentUuid":"t-notification","isSidechain":false,"type":"user","message":{"role":"user","content":[{"type":"text","text":"merge it"}]},"isMeta":true,"uuid":"u-skill-text","timestamp":"2026-09-24T16:19:07.933Z","sessionId":"659e4c87"}',
    "task_notice": '{"parentUuid":"u-skill-text","isSidechain":false,"type":"user","message":{"role":"user","content":"<task-notification>\\n<task-id>b1</task-id>\\n</task-notification>"},"uuid":"u-task-notice","timestamp":"2026-09-24T16:19:08.100Z","origin":{"kind":"task-notification"},"sessionId":"659e4c87"}',
    "compact_summary": '{"parentUuid":"u-task-notice","isSidechain":false,"type":"user","message":{"role":"user","content":"This session is being continued from a previous conversation."},"isVisibleInTranscriptOnly":true,"isCompactSummary":true,"uuid":"u-compact","timestamp":"2026-09-24T16:19:09.241Z","sessionId":"659e4c87"}',
    "sdk_prompt": '{"parentUuid":null,"isSidechain":false,"type":"user","message":{"role":"user","content":"merge it"},"uuid":"u-sdk","timestamp":"2026-09-24T16:19:10.293Z","permissionMode":"bypassPermissions","promptSource":"sdk","entrypoint":"sdk-cli","sessionId":"659e4c87"}',
    "reminder_typed": '{"parentUuid":"u-sdk","isSidechain":false,"type":"user","message":{"role":"user","content":"<system-reminder>\\nThe user started a task.\\n</system-reminder>\\n\\nmerge it"},"uuid":"u-reminder-typed","timestamp":"2026-09-24T16:19:11.000Z","origin":{"kind":"human"},"cwd":"/src/widget/docs","sessionId":"659e4c87","version":"2.1.229"}',
    "artifact_typed": '{"parentUuid":"u-reminder-typed","isSidechain":false,"type":"user","message":{"role":"user","content":"<artifact-view-context artifact=\\"b90df5c5\\">\\n{\\"context\\":{\\"mode\\":\\"edit\\",\\"rev\\":7}}\\n(The JSON line above is this viewer\'s live state in the artifact.)\\n</artifact-view-context>\\n\\n#786 is approved"},"uuid":"u-artifact-typed","timestamp":"2026-09-24T16:19:11.500Z","origin":{"kind":"human"},"cwd":"/src/widget","sessionId":"659e4c87","version":"2.1.308","entrypoint":"claude-desktop"}',
    "artifact_only": '{"parentUuid":"u-artifact-typed","isSidechain":false,"type":"user","message":{"role":"user","content":"<artifact-view-context artifact=\\"b90df5c5\\">\\n{\\"context\\":{\\"rev\\":7}}\\n</artifact-view-context>"},"uuid":"u-artifact-only","timestamp":"2026-09-24T16:19:11.700Z","origin":{"kind":"human"},"sessionId":"659e4c87"}',
    "reminder_only": '{"parentUuid":"u-reminder-typed","isSidechain":false,"type":"user","message":{"role":"user","content":"<system-reminder>go ahead</system-reminder>"},"uuid":"u-reminder-only","timestamp":"2026-09-24T16:19:12.000Z","origin":{"kind":"human"},"sessionId":"659e4c87"}',
    "shell_input": '{"parentUuid":"u-reminder-only","isSidechain":false,"type":"user","message":{"role":"user","content":"<bash-input>git status</bash-input>"},"uuid":"u-shell-input","timestamp":"2026-09-24T16:19:13.000Z","origin":{"kind":"human"},"sessionId":"659e4c87"}',
    "api_error": '{"parentUuid":"u-shell-input","isSidechain":false,"type":"assistant","uuid":"a-api-error","timestamp":"2026-09-24T16:19:15.457Z","message":{"id":"144ca7a3","model":"<synthetic>","role":"assistant","type":"message","usage":{"output_tokens_details":null,"input_tokens":0,"output_tokens":0,"cache_creation_input_tokens":0,"cache_read_input_tokens":0},"content":[{"type":"text","text":"API Error: Cannot reach the API server"}]},"error":"server_error","isApiErrorMessage":true,"sessionId":"659e4c87"}',
    "closing": '{"parentUuid":"a-api-error","isSidechain":false,"message":{"model":"claude-opus-5-5","id":"msg_C","type":"message","role":"assistant","content":[{"type":"text","text":"Merged.\\n\\n  GATE: done  \\n"}],"usage":{"input_tokens":2,"cache_creation_input_tokens":1783,"cache_read_input_tokens":665334,"output_tokens":186,"output_tokens_details":{"thinking_tokens":0}}},"type":"assistant","uuid":"a-closing","timestamp":"2026-09-24T16:19:20.144Z","sessionId":"659e4c87"}',
    "stop_hook": '{"parentUuid":"a-closing","isSidechain":false,"type":"system","subtype":"stop_hook_summary","hookCount":4,"preventedContinuation":false,"level":"suggestion","timestamp":"2026-09-24T16:19:23.797Z","uuid":"s-stop-hook","sessionId":"659e4c87"}',
    "pr_link": '{"type":"pr-link","sessionId":"659e4c87","prNumber":708,"prRepository":"acme/shop-app","timestamp":"2026-09-24T17:00:18.897Z"}',
    "last_prompt": '{"type":"last-prompt","lastPrompt":"go ahead","leafUuid":"a-closing","sessionId":"659e4c87"}',
}
#: The message the CLI wrote on 2026-09-23 when a Stop hook refused the end of a turn, with the text of
#: the hook replaced and the ids shortened.
REFUSAL = '{"parentUuid":"a-closing","isSidechain":false,"type":"user","message":{"role":"user","content":"Stop hook feedback:\\n[yesmerge hook stop --gate-checks]: The Stop hook refused the end of this turn."},"isMeta":true,"uuid":"u-refusal","timestamp":"2026-09-24T16:19:21.922Z","sessionKind":"bg","sessionId":"659e4c87"}'
AT = {
    name: datetime.fromisoformat(stamp)
    for name, stamp in {
        "typed": "2026-09-24T16:18:32.963Z",
        "text": "2026-09-24T16:18:43.081Z",
        "tool_call": "2026-09-24T16:19:03.164Z",
        "absorbed": "2026-09-24T16:19:05.836Z",
        "reminder_typed": "2026-09-24T16:19:11.000Z",
        "artifact_typed": "2026-09-24T16:19:11.500Z",
        "closing": "2026-09-24T16:19:20.144Z",
        "refusal": "2026-09-24T16:19:21.922Z",
        "stop_hook": "2026-09-24T16:19:23.797Z",
    }.items()
}
#: The text of the response of the `closing` line.
CLOSING_TEXT = "Merged.\n\n  GATE: done  \n"
OPUS_TEXT = TokenCounts(input=4, output=180, cache_write=2503, cache_read=648467)
SONNET_TOOL_CALL = TokenCounts(input=2, output=520, cache_write=905, cache_read=663850)
OPUS_CLOSING = TokenCounts(input=2, output=186, cache_write=1783, cache_read=665334)


def human_turn(uuid: str, words: str, at: datetime, folder: Path = WIDGET) -> HumanTurn:  # noqa: PLR0913
    return HumanTurn(uuid=uuid, at=at, words=words, session_id="659e4c87", folder=folder, session_kind=None)


def parsed(*names: str) -> list[ConversationRecord]:
    return [record for name in names if (record := transcripts.parse_record(LINES[name].encode())) is not None]


def refusal() -> ConversationRecord:
    record = transcripts.parse_record(REFUSAL.encode())
    assert record is not None
    return record


def response(message_id: str, text: str, at: datetime = AT["closing"]) -> ModelResponse:
    return ModelResponse(
        uuid=f"{message_id}-{text}", at=at, message_id=message_id, model=OPUS, counts=TokenCounts(), text=text
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("queued", None),
        ("pr_link", None),
        ("last_prompt", None),
        ("typed", human_turn("u-typed", "go  ahead", AT["typed"])),
        ("absorbed", human_turn("t-absorbed", "merge it", AT["absorbed"])),
        ("reminder_typed", human_turn("u-reminder-typed", "merge it", AT["reminder_typed"], WIDGET / "docs")),
        ("artifact_typed", human_turn("u-artifact-typed", "#786 is approved", AT["artifact_typed"])),
        (
            "text",
            ModelResponse(
                uuid="a-text", at=AT["text"], message_id="msg_A", model=OPUS, counts=OPUS_TEXT, text="Merging now."
            ),
        ),
        (
            "tool_call",
            ModelResponse(
                uuid="a-tool-call",
                at=AT["tool_call"],
                message_id="msg_B",
                model=SONNET,
                counts=SONNET_TOOL_CALL,
                text="",
            ),
        ),
        ("stop_hook", ConversationRecord(uuid="s-stop-hook", at=AT["stop_hook"])),
    ],
    ids=[
        "queued",
        "pr-link",
        "last-prompt",
        "typed",
        "absorbed",
        "reminder-typed",
        "artifact-typed",
        "text",
        "tool-call",
        "stop-hook",
    ],
)
def test_each_recorded_line_reads_as_what_it_records(name: str, expected: ConversationRecord | None) -> None:
    assert transcripts.parse_record(LINES[name].encode()) == expected


@pytest.mark.parametrize(
    "name",
    [
        "tool_result",
        "notification",
        "skill_text",
        "task_notice",
        "compact_summary",
        "sdk_prompt",
        "reminder_only",
        "artifact_only",
        "shell_input",
    ],
)
def test_a_record_the_human_did_not_type_is_no_human_turn(name: str) -> None:
    (record,) = parsed(name)
    assert type(record) is ConversationRecord


@pytest.mark.parametrize(
    ("records", "expected"),
    [
        (parsed(*LINES), "GATE: done"),
        (parsed("typed", "text"), None),
        (parsed("closing", "tool_call"), None),
        ([response("msg_C", "Merged."), response("msg_C", "GATE: approval #5")], "GATE: approval #5"),
        ([response("msg_B", "GATE: done"), response("msg_C", "Merged.")], None),
        ([], None),
        ([*parsed("closing"), refusal()], None),
        ([*parsed("closing"), refusal(), response("msg_D", "The brief.\nGATE: decision")], "GATE: decision"),
    ],
    ids=[
        "recorded-turn",
        "no-gate",
        "a-later-response-mid-turn",
        "text-blocks-of-one-response",
        "an-earlier-response",
        "no-response",
        "a-refused-turn",
        "the-turn-after-a-refusal",
    ],
)
def test_the_turn_end_line_of_the_session_is_that_of_its_last_response(
    records: list[ConversationRecord], expected: str | None
) -> None:
    assert last_turn_end_line(transcripts.parse_response_texts(records)) == expected


@pytest.mark.parametrize(
    ("records", "expected"),
    [
        (parsed(*LINES), TurnEndLine(line="GATE: done", at=AT["closing"], text=CLOSING_TEXT, last_response=True)),
        (
            parsed("closing", "tool_call"),
            TurnEndLine(line="GATE: done", at=AT["closing"], text=CLOSING_TEXT, last_response=False),
        ),
        (
            [response("msg_C", "Merged.", AT["text"]), response("msg_C", "GATE: approval #5")],
            TurnEndLine(
                line="GATE: approval #5", at=AT["closing"], text="Merged.\nGATE: approval #5", last_response=True
            ),
        ),
        (parsed("typed", "text"), None),
        ([*parsed("closing"), refusal()], None),
        (
            [response("msg_B", "GATE: waiting CI", AT["text"]), *parsed("closing"), refusal()],
            TurnEndLine(line="GATE: waiting CI", at=AT["text"], text="GATE: waiting CI", last_response=False),
        ),
    ],
    ids=[
        "recorded-turn",
        "a-turn-in-progress",
        "text-blocks-of-one-response",
        "no-gate",
        "a-refused-turn",
        "the-turn-before-a-refused-one",
    ],
)
def test_the_newest_turn_end_line_is_that_of_the_newest_response_that_carries_one(
    records: list[ConversationRecord], expected: TurnEndLine | None
) -> None:
    assert newest_turn_end_line(transcripts.parse_response_texts(records)) == expected


@pytest.mark.parametrize(
    ("records", "expected"),
    [
        (
            [response("msg_C", "Merged.", AT["text"]), response("msg_C", "GATE: approval #5")],
            [ResponseText(text="Merged.\nGATE: approval #5", at=AT["closing"], last_response=True)],
        ),
        (
            [response("msg_B", "GATE: waiting CI", AT["text"]), *parsed("closing"), refusal()],
            [ResponseText(text="GATE: waiting CI", at=AT["text"], last_response=False)],
        ),
    ],
    ids=["text-blocks-of-one-response", "a-refused-newest-response"],
)
def test_the_response_texts_join_the_blocks_and_leave_out_a_refused_response(
    records: list[ConversationRecord], expected: list[ResponseText]
) -> None:
    assert transcripts.parse_response_texts(records) == expected


def test_a_stop_hook_refusal_reads_as_one() -> None:
    assert refusal() == StopHookRefusal(uuid="u-refusal", at=AT["refusal"])


def answer_line(stop_reason: str | None, block: str) -> str:
    """One record of a model response that stopped for `stop_reason` and holds one block of the type `block`."""
    message = {"stop_reason": stop_reason, "content": [{"type": block}]}
    return json.dumps({"type": "assistant", "uuid": "a-answer", "message": message})


@pytest.mark.parametrize(
    ("lines", "answered"),
    [
        ([LINES["typed"], answer_line("end_turn", "thinking"), answer_line("end_turn", "text")], True),
        ([LINES["typed"], answer_line("end_turn", "thinking")], False),
        ([LINES["typed"], answer_line("tool_use", "text")], False),
        ([LINES["queued"], LINES["typed"], LINES["text"]], False),
    ],
    ids=["an-answer", "only-thinking", "a-text-before-a-tool-call", "no-stop-reason"],
)
def test_a_session_has_an_answer_once_a_text_ends_a_turn(tmp_path: Path, lines: list[str], answered: bool) -> None:
    assert not transcripts.has_answer(SESSION, tmp_path)
    write_lines(tmp_path / "-src-widget" / f"{SESSION}.jsonl", lines, time.time())
    assert transcripts.has_answer(SESSION, tmp_path) == answered


def test_the_last_record_is_the_last_of_the_conversation_not_of_the_bookkeeping() -> None:
    assert transcripts.parse_last_record_at(parsed(*LINES)) == AT["stop_hook"]
    assert transcripts.parse_last_record_at([]) is None


def test_the_last_prompt_is_the_newest_human_turn_not_a_later_record() -> None:
    """Records of the model, a task notification and the CLI follow the newest typed message."""
    assert transcripts.parse_last_prompt_at(parsed(*LINES)) == AT["artifact_typed"]
    assert transcripts.parse_last_prompt_at(parsed("thinking", "notification")) is None


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (AT["typed"], AT["stop_hook"], {OPUS: OPUS_TEXT + OPUS_CLOSING, SONNET: SONNET_TOOL_CALL}),
        (AT["text"], AT["closing"], {OPUS: OPUS_TEXT, SONNET: SONNET_TOOL_CALL}),
        (AT["tool_call"], AT["closing"] + timedelta(microseconds=1), {OPUS: OPUS_CLOSING, SONNET: SONNET_TOOL_CALL}),
        (AT["stop_hook"], AT["stop_hook"] + timedelta(hours=1), {}),
    ],
    ids=["whole-turn", "end-excluded", "start-included", "no-response"],
)
def test_usage_counts_each_response_once_by_its_final_record(
    start: datetime, end: datetime, expected: dict[str, TokenCounts]
) -> None:
    assert transcripts.parse_usage(parsed(*LINES), start, end) == expected


def in_folder(line: str) -> str:
    """The line with the folder of its session, which the usage import reads on each response."""
    return json.dumps({"cwd": str(WIDGET)} | json.loads(line))


#: The second record of the response `msg_B`: a second tool call, which the CLI writes after the
#: result of the first call when it runs the first call while the model still writes the second.
SECOND_CALL = (
    LINES["tool_call"]
    .replace("a-tool-call", "a-second-call")
    .replace("toolu_B", "toolu_E")
    .replace('"command":"gh pr view"', '"command":"uv run pytest","run_in_background":true')
    .replace("16:19:03.164Z", "16:19:04.000Z")
)
SECOND_RESULT = (
    LINES["tool_result"]
    .replace("u-tool-result", "u-second-result")
    .replace("toolu_B", "toolu_E")
    .replace("16:19:03.517Z", "16:19:05.000Z")
)
#: The lines of `LINES` in their order as one transcript, with the second record of `msg_B` and its
#: result after the result of the first call.
RECORDED = [
    in_folder(text)
    for name, text in LINES.items()
    for text in ([text, SECOND_CALL, SECOND_RESULT] if name == "tool_result" else [text])
]
#: A task notification as the CLI queues it while the model works, with its summary and its call.
NOTIFICATION = LINES["notification"].replace(
    "<task-type>agent</task-type>",
    '<tool-use-id>toolu_N</tool-use-id>\\n<summary>Agent \\"Judge\\" finished</summary>',
)


def message_input(at: str) -> AnsweredInput:
    return AnsweredInput(kind="message", at=datetime.fromisoformat(at), label="", call_id=None)


@pytest.mark.usefixtures("claude_home")
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (LINES["typed"], message_input("2026-09-24T16:18:32.963Z")),
        (
            LINES["tool_result"],
            AnsweredInput(
                kind="result", at=datetime.fromisoformat("2026-09-24T16:19:03.517Z"), label="", call_id="toolu_B"
            ),
        ),
        (LINES["absorbed"], message_input("2026-09-24T16:19:05.836Z")),
        (
            LINES["task_notice"],
            AnsweredInput(
                kind="notification", at=datetime.fromisoformat("2026-09-24T16:19:08.100Z"), label="", call_id=None
            ),
        ),
        (
            NOTIFICATION,
            AnsweredInput(
                kind="notification",
                at=datetime.fromisoformat("2026-09-24T16:19:06.167Z"),
                label='Agent "Judge" finished',
                call_id="toolu_N",
            ),
        ),
    ],
    ids=["typed-message", "tool-result", "queued-message", "notification", "queued-notification-with-its-call"],
)
def test_a_response_answers_the_input_record_before_it_by_its_kind(
    tmp_path: Path, line: str, expected: AnsweredInput
) -> None:
    path = write_lines(tmp_path / "s.jsonl", [line, in_folder(LINES["closing"])], modified=time.time())
    [closing] = transcripts.read_responses(path, 0, None, turn_end_line).responses
    assert closing.answered == (expected,)


@pytest.mark.usefixtures("claude_home")
@pytest.mark.parametrize(
    "line",
    [
        '{"type":"attachment","attachment":{"type":"output_style","style":"yesmerge-standards"},'
        '"uuid":"t-style","timestamp":"2026-09-24T16:19:06.000Z","sessionId":"659e4c87"}',
        LINES["stop_hook"],
    ],
    ids=["attachment-of-another-kind", "system-record"],
)
def test_a_line_that_is_no_input_record_is_answered_by_no_response(tmp_path: Path, line: str) -> None:
    path = write_lines(tmp_path / "s.jsonl", [line, in_folder(LINES["closing"])], modified=time.time())
    [closing] = transcripts.read_responses(path, 0, None, turn_end_line).responses
    assert closing.answered == ()


@pytest.mark.usefixtures("claude_home")
def test_a_read_leaves_out_an_api_error_without_a_folder_and_takes_no_input_record_for_it(tmp_path: Path) -> None:
    """The CLI writes an API error, such as a revoked token's 401, without `cwd`. The read once
    failed on such a line, and the tailer stopped at it on every later run."""
    lines = [LINES["typed"], LINES["api_error"], in_folder(LINES["closing"])]
    path = write_lines(tmp_path / "s.jsonl", lines, modified=time.time())
    [closing] = transcripts.read_responses(path, 0, None, turn_end_line).responses
    assert closing.answered == (message_input("2026-09-24T16:18:32.963Z"),)


@pytest.mark.usefixtures("claude_home")
def test_a_response_lists_each_tool_call_with_its_label_and_whether_it_runs_in_the_background(tmp_path: Path) -> None:
    path = write_lines(tmp_path / "s.jsonl", [in_folder(LINES["tool_call"]), in_folder(SECOND_CALL)], time.time())
    assert [response.called for response in transcripts.read_responses(path, 0, None, turn_end_line).responses] == [
        (ToolCall(id="toolu_B", label="Bash: gh pr view", background=False, command="gh pr view"),),
        (ToolCall(id="toolu_E", label="Bash: uv run pytest", background=True, command="uv run pytest"),),
    ]


@pytest.mark.usefixtures("claude_home")
def test_a_response_of_a_subagent_names_the_subagent(tmp_path: Path) -> None:
    subagent = json.dumps(json.loads(in_folder(LINES["closing"])) | {"agentId": "a13e494176bd97bed"})
    path = write_lines(tmp_path / "s.jsonl", [in_folder(LINES["text"]), subagent], modified=time.time())
    assert [response.agent_id for response in transcripts.read_responses(path, 0, None, turn_end_line).responses] == [
        None,
        "a13e494176bd97bed",
    ]


@pytest.mark.usefixtures("claude_home")
def test_a_response_keeps_the_turn_end_line_of_its_text(tmp_path: Path) -> None:
    path = write_lines(tmp_path / "s.jsonl", [in_folder(LINES["text"]), in_folder(LINES["closing"])], time.time())
    assert [response.turn_end for response in transcripts.read_responses(path, 0, None, turn_end_line).responses] == [
        None,
        "GATE: done",
    ]


@pytest.mark.usefixtures("claude_home")
def test_the_next_message_answers_the_results_between_two_records_of_one_message_and_the_later_inputs(
    tmp_path: Path,
) -> None:
    path = write_lines(tmp_path / "s.jsonl", RECORDED, modified=time.time())
    read = transcripts.read_responses(path, 0, None, turn_end_line)
    answered = {response.message_id: response.answered or () for response in reversed(read.responses)}
    assert answered["msg_A"] == (message_input("2026-09-24T16:18:32.963Z"),)
    assert answered["msg_B"] == ()
    assert [(found.kind, found.label, found.call_id) for found in answered["msg_C"]] == [
        ("result", "", "toolu_B"),
        ("result", "", "toolu_E"),
        ("message", "", None),
        ("notification", "", None),
        ("message", "", None),
        ("notification", "", None),
        *[("message", "", None)] * 7,
    ]
    assert (read.offset, read.title, read.entrypoint) == (path.stat().st_size, None, "claude-desktop")


@pytest.mark.usefixtures("claude_home")
def test_a_read_split_at_any_line_stores_the_facts_of_one_read(tmp_path: Path, connection: sqlite3.Connection) -> None:
    path = tmp_path / "s.jsonl"

    def store_in_two_reads(split: int) -> list[tuple[object, ...]]:
        connection.execute("DELETE FROM usage_attributions")
        connection.execute("DELETE FROM usage_cursors")
        for lines in (RECORDED[:split], RECORDED):
            write_lines(path, lines, modified=time.time())
            store_transcript_read(
                connection, path, lambda offset: transcripts.read_responses(path, offset or 0, None, turn_end_line)
            )
        rows = fetch_all(connection, UsageAttribution, "SELECT * FROM usage_attributions")
        return sorted((row.message_id, row.answered, row.called, row.turn_end) for row in rows)

    one_read = store_in_two_reads(len(RECORDED))
    assert [message_id for message_id, *_facts in one_read] == ["msg_A", "msg_B", "msg_C"]
    for split in range(len(RECORDED)):
        assert store_in_two_reads(split) == one_read, f"split before line {split + 1}"


@pytest.mark.usefixtures("claude_home")
def test_a_read_keeps_the_newest_title_and_the_first_entry_point(tmp_path: Path) -> None:
    titles = [
        json.dumps({"type": "custom-title", "customTitle": title, "sessionId": "659e4c87"})
        for title in ("first", "backlog/1979")
    ]
    path = write_lines(tmp_path / "s.jsonl", [titles[0], LINES["typed"], titles[1], LINES["sdk_prompt"]], time.time())
    read = transcripts.read_responses(path, 0, None, turn_end_line)
    assert (read.title, read.entrypoint) == ("backlog/1979", "claude-desktop")


def title_line(title: str) -> str:
    return json.dumps({"type": "custom-title", "customTitle": title, "sessionId": "659e4c87"}, separators=(",", ":"))


@pytest.mark.parametrize(
    ("lines", "title"),
    [
        ([title_line("first"), LINES["typed"], title_line("backlog/1979"), LINES["closing"]], "backlog/1979"),
        ([LINES["typed"], LINES["closing"]], None),
        ([LINES["typed"], json.dumps({"type": "custom-title", "customTitle": "spaced"})], "spaced"),
    ],
    ids=["the-newest-title", "no-title", "spaced-json"],
)
def test_the_session_title_is_the_newest_custom_title(tmp_path: Path, lines: list[str], title: str | None) -> None:
    assert transcripts.session_title(write_lines(tmp_path / "s.jsonl", lines, time.time())) == title


def test_a_title_line_still_being_written_and_a_missing_transcript_give_no_title(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    assert transcripts.session_title(path) is None
    path.write_text(title_line("half written"))
    assert transcripts.session_title(path) is None


def write_lines(path: Path, lines: Sequence[str], modified: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    os.utime(path, (modified, modified))
    return path


#: A response of a subagent, later than every record of the session's own transcript.
SUBAGENT_CLOSING = (
    LINES["closing"]
    .replace("a-closing", "sub-closing")
    .replace("msg_C", "msg_S")
    .replace("GATE: done", "GATE: hold")
    .replace("2026-09-24T16:19:20.144Z", "2026-09-24T16:30:00.000Z")
)


@pytest.fixture
def projects(tmp_path: Path) -> Path:
    """A projects folder where the session began in a worktree and moved to the primary checkout,
    which copied its transcript there, with one subagent, beside another session."""
    root = tmp_path / "projects"
    now = time.time()
    lines = list(LINES.values())
    write_lines(root / "-src-widget-worktrees-T1" / f"{SESSION}.jsonl", lines[:5], now - 60)
    main = write_lines(root / "-src-widget" / f"{SESSION}.jsonl", lines, now)
    write_lines(main.with_suffix("") / "subagents" / "agent-a1.jsonl", [SUBAGENT_CLOSING], now)
    write_lines(root / "-src-widget" / "another-session.jsonl", [LINES["typed"]], now)
    return root


def test_the_transcripts_of_a_session_are_found_in_every_folder(projects: Path) -> None:
    assert transcripts.transcript_files(SESSION, projects) == [
        projects / "-src-widget-worktrees-T1" / f"{SESSION}.jsonl",
        projects / "-src-widget" / f"{SESSION}.jsonl",
    ]


def test_the_session_reads_count_a_copied_record_once_and_its_subagents_only_in_usage(projects: Path) -> None:
    window = (AT["typed"], AT["stop_hook"] + timedelta(hours=1))
    assert transcripts.usage_by_model(SESSION, *window, projects) == {
        OPUS: OPUS_TEXT + OPUS_CLOSING + OPUS_CLOSING,
        SONNET: SONNET_TOOL_CALL,
    }
    assert last_turn_end_line(transcripts.response_texts(SESSION, projects)) == "GATE: done"
    assert newest_turn_end_line(transcripts.response_texts(SESSION, projects)) == TurnEndLine(
        line="GATE: done", at=AT["closing"], text=CLOSING_TEXT, last_response=True
    )
    assert transcripts.last_record_at(SESSION, projects) == AT["stop_hook"]


def test_the_folder_a_session_works_in_now_is_that_of_its_newest_record_whichever_copy_changed_last(
    tmp_path: Path,
) -> None:
    """The copy in the worktree's project folder changed last, and the copy in the primary
    checkout's project folder holds the newest record."""
    root, now = tmp_path / "projects", datetime.now(UTC)

    def line(at: datetime, folder: str) -> str:
        return f'{{"type":"user","timestamp":"{at.isoformat()}","cwd":"{folder}"}}'

    moved = now - timedelta(hours=2)
    write_lines(root / "-src-widget" / f"{SESSION}.jsonl", [line(moved, "/src/widget")], time.time() - 60)
    write_lines(
        root / "-src-widget-T1" / f"{SESSION}.jsonl", [line(moved - timedelta(hours=1), "/src/widget/T1")], time.time()
    )
    assert transcripts.folders_worked_in(SESSION, now - timedelta(hours=1), root) == {Path("/src/widget")}
    assert transcripts.folders_worked_in(SESSION, now - timedelta(hours=4), root) == {
        Path("/src/widget"),
        Path("/src/widget/T1"),
    }


@pytest.mark.parametrize("session_id", [SESSION, "another-session", "00000000-0000-0000-0000-000000000000"])
def test_a_scan_of_the_transcript_folders_reads_a_session_as_the_search_of_every_folder_does(
    projects: Path, session_id: str
) -> None:
    """A file beside the project folders, such as the `.DS_Store` of macOS, is no project folder."""
    (projects / ".DS_Store").write_bytes(b"")
    scan = transcripts.scan_transcripts(projects)
    assert scan.transcript_files(session_id) == transcripts.transcript_files(session_id, projects)
    assert scan.response_texts(session_id) == transcripts.response_texts(session_id, projects)
    assert scan.last_record_at(session_id) == transcripts.last_record_at(session_id, projects)


def test_a_scan_leaves_out_a_transcript_that_the_cli_removed_after_the_scan(projects: Path) -> None:
    scan = transcripts.scan_transcripts(projects)
    worktree_copy, main_copy = scan.transcript_files(SESSION)
    worktree_copy.unlink()
    assert scan.transcript_files(SESSION) == [main_copy]


def test_a_scan_reads_no_folder_before_its_first_read(tmp_path: Path) -> None:
    scan = transcripts.scan_transcripts(tmp_path / "missing")
    with pytest.raises(FileNotFoundError):
        scan.transcript_files(SESSION)


def test_a_scan_parses_each_transcript_of_a_session_once(projects: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    read: list[Path] = []

    def counted[T](path: Path, parse: Callable[[bytes], T]) -> Iterator[T]:
        read.append(path)
        return read_records(path, parse)

    monkeypatch.setattr(transcripts, "read_records", counted)
    scan = transcripts.scan_transcripts(projects)
    scan.response_texts(SESSION)
    scan.last_record_at(SESSION)
    assert read == transcripts.transcript_files(SESSION, projects)


def test_a_session_without_a_transcript_has_no_facts(projects: Path) -> None:
    unknown = "00000000-0000-0000-0000-000000000000"
    assert transcripts.transcript_files(unknown, projects) == []
    assert last_turn_end_line(transcripts.response_texts(unknown, projects)) is None
    assert newest_turn_end_line(transcripts.response_texts(unknown, projects)) is None
    assert transcripts.last_record_at(unknown, projects) is None
    assert transcripts.usage_by_model(unknown, AT["typed"], AT["stop_hook"], projects) == {}
    assert transcripts.readable_tail(unknown, 10, projects_root=projects) == []


@pytest.mark.parametrize(
    ("name", "speaker", "text"),
    [
        ("typed", "human", "go ahead"),
        ("absorbed", "human", "merge it"),
        ("text", "claude", "Merging now."),
        ("tool_call", "ran", "Bash: gh pr view"),
        ("closing", "claude", "Merged. GATE: done"),
    ],
)
def test_a_readable_line_says_who_wrote_what_or_which_tool_ran(name: str, speaker: Speaker, text: str) -> None:
    assert transcripts.parse_tail_lines(LINES[name].encode()) == [TailLine(at=AT[name], speaker=speaker, text=text)]


#: A reply that the human typed from the desktop app into a session that started as a background
#: job, recorded on 2026-11-20 with CLI version 2.1.326. The record carries no `sessionKind`. The
#: ids are shortened, and the words are replaced with test words.
DESKTOP_REPLY = '{"parentUuid":"165a5fec","isSidechain":false,"promptId":"4423ac4b","type":"user","message":{"role":"user","content":"<!-- reply 1 -->\\n> Please run this:\\n> \\n> yesmerge tier set 7 auto\\n\\nrun it yourself\\n\\n\\ni already agreed"},"uuid":"u-reply","timestamp":"2026-11-20T08:38:57.409Z","permissionMode":"bypassPermissions","origin":{"kind":"human"},"promptSource":"sdk","turnOrigin":"human","clientPlatform":"desktop_app","userType":"external","entrypoint":"claude-desktop","cwd":"/src/widget","sessionId":"659e4c87","version":"2.1.326"}'


#: The human's reply, as the record `DESKTOP_REPLY` holds it.
REPLY = "<!-- reply 1 -->\n> Please run this:\n> \n> yesmerge tier set 7 auto\n\nrun it yourself\n\n\ni already agreed"
UNNUMBERED_REPLY = "<!-- reply -->\n> gets a line a day\n\nwhy once a day?"


@pytest.mark.parametrize(
    ("content", "words"),
    [(REPLY, REPLY), (UNNUMBERED_REPLY, UNNUMBERED_REPLY), ("<!-- a note -->\nmerge it", None)],
    ids=["numbered-reply", "reply-without-number", "other-comment"],
)
def test_a_desktop_reply_is_the_human_turn_whole_and_another_tag_is_not(content: str, words: str | None) -> None:
    line = json.loads(DESKTOP_REPLY) | {"message": {"role": "user", "content": content}}
    record = transcripts.parse_record(json.dumps(line).encode())
    assert (record.words if isinstance(record, HumanTurn) else None) == words


def test_a_message_of_a_background_session_reads_as_a_prompt() -> None:
    line = LINES["typed"].replace('"sessionId"', '"sessionKind":"bg","sessionId"')
    assert transcripts.parse_tail_lines(line.encode()) == [TailLine(at=AT["typed"], speaker="prompt", text="go ahead")]


@pytest.mark.parametrize(
    "name",
    ["queued", "thinking", "tool_result", "notification", "skill_text", "task_notice", "compact_summary", "stop_hook"],
)
def test_what_the_human_did_not_type_and_the_bookkeeping_have_no_readable_line(name: str) -> None:
    assert transcripts.parse_tail_lines(LINES[name].encode()) == []


def test_the_readable_tail_is_the_last_lines_of_the_newest_copy(projects: Path) -> None:
    tail = transcripts.readable_tail(SESSION, 2, projects_root=projects)
    assert [(line.speaker, line.text) for line in tail] == [
        ("claude", "API Error: Cannot reach the API server"),
        ("claude", "Merged. GATE: done"),
    ]


@pytest.mark.parametrize(
    ("window", "agent_id", "expected"),
    [
        (
            (AT["typed"], AT["tool_call"]),
            None,
            [("human", "go ahead"), ("claude", "Merging now."), ("ran", "Bash: gh pr view")],
        ),
        (None, "a1", [("claude", "Merged. GATE: hold")]),
        ((AT["typed"], AT["closing"]), "a1", []),
        (None, "a2", [("claude", "Merged. GATE: done")]),
        (None, "a9", []),
    ],
)
def test_the_readable_lines_of_a_block_are_those_of_its_window_and_its_subagent(  # noqa: PLR0913 -- pytest passes each parametrized value as its own argument
    projects: Path, window: tuple[datetime, datetime] | None, agent_id: str | None, expected: list[tuple[str, str]]
) -> None:
    older_copy = projects / "-src-widget-worktrees-T1" / SESSION / "subagents" / "agent-a2.jsonl"
    write_lines(older_copy, [LINES["closing"]], time.time())
    tail = transcripts.readable_tail(SESSION, 10, window, agent_id, projects)
    assert [(line.speaker, line.text) for line in tail] == expected


def test_a_long_readable_line_stops_at_its_length() -> None:
    line = LINES["text"].replace("Merging now.", "word " * 100)
    (tail,) = transcripts.parse_tail_lines(line.encode())
    assert tail.text == f"{('word ' * 60)[: transcripts.TAIL_TEXT_LENGTH]}…"


def test_the_human_messages_are_those_of_every_session_since_a_time_each_once(projects: Path) -> None:
    background = (
        LINES["typed"]
        .replace("u-typed", "u-background")
        .replace("2026-09-24T16:18:32.963Z", "2026-09-24T16:30:00.000Z")
        .replace('"sessionId":"659e4c87"', '"sessionKind":"bg","sessionId":"b1"')
    )
    write_lines(projects / "-src-widget" / "b1.jsonl", [background], time.time())
    unchanged = LINES["typed"].replace("u-typed", "u-unchanged")
    write_lines(projects / "-src-old" / "old.jsonl", [unchanged], AT["typed"].timestamp() - 1)
    messages = transcripts.human_messages(AT["typed"], projects)
    assert [(message.words, message.at, message.session_id, message.session_kind) for message in messages] == [
        ("go  ahead", AT["typed"], "659e4c87", None),
        ("merge it", AT["absorbed"], "659e4c87", None),
        ("merge it", AT["reminder_typed"], "659e4c87", None),
        ("#786 is approved", AT["artifact_typed"], "659e4c87", None),
        ("go  ahead", datetime(2026, 9, 24, 16, 30, tzinfo=UTC), "b1", "bg"),
    ]
    assert [message.at for message in transcripts.human_messages(AT["absorbed"], projects)][0] == AT["absorbed"]


@pytest.mark.parametrize("copied_session", ["659e4c87", "f1"], ids=["first-session-kept", "session-rewritten"])
def test_a_message_that_a_forked_session_copied_is_one_message_that_both_sessions_hold(
    tmp_path: Path, copied_session: str
) -> None:
    copied = LINES["typed"].replace('"sessionId":"659e4c87"', f'"sessionId":"{copied_session}"')
    write_lines(tmp_path / "-src-widget" / "659e4c87.jsonl", [LINES["typed"]], time.time())
    write_lines(tmp_path / "-src-widget" / "f1.jsonl", [copied], time.time())
    (message,) = transcripts.human_messages(AT["typed"], tmp_path)
    assert message.held_by == {"659e4c87", "f1"}


@pytest.mark.parametrize(
    ("first_kind", "fork_kind", "fork_age", "counted_kind"),
    [(None, "bg", 0, None), ("bg", None, 0, "bg"), (None, "bg", 10, "bg"), ("bg", None, 10, "bg")],
    ids=["background-fork", "interactive-fork", "background-fork-at-one-time", "interactive-fork-at-one-time"],
)
def test_the_session_created_first_gives_the_kind_of_a_copied_message(  # noqa: PLR0913 -- the fixtures and the case
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first_kind: str | None,
    fork_kind: str | None,
    fork_age: float,
    counted_kind: str | None,
) -> None:
    monkeypatch.setattr(transcripts, "created_at", modified_at)
    now = time.time()
    # The folder `-a` and the folder `-z` each hold a fork, so that one of them is listed before the first session.
    for folder, session, kind, age in (
        ("-a", "a1", fork_kind, fork_age),
        ("-m", "659e4c87", first_kind, 10),
        ("-z", "z1", fork_kind, fork_age),
    ):
        line = json.loads(LINES["typed"]) | {"sessionId": session} | ({"sessionKind": kind} if kind else {})
        write_lines(tmp_path / folder / f"{session}.jsonl", [json.dumps(line)], now - age)
    (message,) = transcripts.human_messages(AT["typed"], tmp_path)
    assert message.session_kind == counted_kind
    assert message.held_by == {"a1", "659e4c87", "z1"}


def test_a_last_line_the_cli_is_still_writing_is_left_out(tmp_path: Path) -> None:
    path = tmp_path / "transcript.jsonl"
    path.write_text(f"{LINES['typed']}\n{LINES['closing'][:40]}")
    assert list(read_records(path, transcripts.parse_record)) == parsed("typed")


@pytest.mark.parametrize(
    "unreadable",
    [
        "not json",
        LINES["closing"].replace('"usage"', '"no_usage"'),
        LINES["typed"].replace('"timestamp":"2026-09-24T16:18:32.963Z"', '"timestamp":"2026-09-24T16:18:32"'),
    ],
    ids=["not-json", "response-without-usage", "time-without-zone"],
)
def test_an_unreadable_line_raises_an_error_that_names_the_file_and_the_line(tmp_path: Path, unreadable: str) -> None:
    path = tmp_path / "transcript.jsonl"
    path.write_text(f"{LINES['typed']}\n{unreadable}\n{LINES['closing']}\n")
    with pytest.raises(YesMergeError, match=re.escape(f"{path}, line 2:")):
        list(read_records(path, transcripts.parse_record))


def recent_transcripts(within: timedelta) -> list[Path]:
    since = time.time() - within.total_seconds()
    found = [*paths.TRANSCRIPTS.glob("*/*.jsonl"), *paths.TRANSCRIPTS.glob("*/*/subagents/*.jsonl")]
    return [path for path in found if path.stat().st_mtime >= since]


@pytest.mark.contract
def test_every_transcript_of_the_last_day_reads() -> None:
    paths = recent_transcripts(timedelta(days=1))
    assert paths
    for path in paths:
        for _record in read_records(path, transcripts.parse_record):
            pass


@pytest.mark.contract
def test_the_tailer_reads_every_transcript_of_the_last_day() -> None:
    since = time.time() - timedelta(days=1).total_seconds()
    paths = [path for path in transcripts.every_transcript() if path.stat().st_mtime >= since]
    assert paths
    for path in paths:
        transcripts.read_responses(path, 0, None, turn_end_line)


@pytest.mark.contract
def test_the_session_of_this_run_has_a_transcript_with_a_recent_record() -> None:
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if session_id is None:
        pytest.skip("this run is not inside a Claude session")
    now = datetime.now(UTC)
    assert transcripts.transcript_files(session_id)
    last = transcripts.last_record_at(session_id)
    assert last is not None and now - timedelta(days=1) < last <= now
    assert transcripts.usage_by_model(session_id, now - timedelta(days=1), now)


@pytest.mark.parametrize(
    ("checkout", "folder"),
    [
        (Path("/Users/ada/dev/yesmerge"), "-Users-ada-dev-yesmerge"),
        (Path("/Users/ada/my_app.v2"), "-Users-ada-my-app-v2"),
    ],
    ids=["slashes", "underscore and dot"],
)
def test_the_memory_folder_names_the_checkout_with_each_other_character_as_a_dash(checkout: Path, folder: str) -> None:
    assert transcripts.memory_folder(checkout, Path("/claude")) == Path("/claude") / folder / "memory"


def assistant_record(message_id: str, text: str, **failure: object) -> str:
    """One assistant record of the session `s-1`, with the `failure` fields of the record that the CLI
    writes for a failed model call."""
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    message = {"id": message_id, "model": OPUS, "content": [{"type": "text", "text": text}], "usage": usage}
    record = {"type": "assistant", "uuid": f"u-{message_id}", "timestamp": AT["text"].isoformat(), "message": message}
    return json.dumps(record | failure)


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([], None),
        ([assistant_record("m-1", "Merging now.")], ("Merging now.", None)),
        (
            [
                assistant_record("m-1", "Merging now."),
                assistant_record(
                    "m-2", "Failed to authenticate.", error="authentication_failed", isApiErrorMessage=True
                ),
            ],
            ("Failed to authenticate.", "authentication_failed"),
        ),
        ([assistant_record("m-1", "a quoted error", error="authentication_failed")], ("a quoted error", None)),
    ],
    ids=["no-transcript", "a-model-response", "a-failed-call-last", "an-error-field-without-the-api-error-mark"],
)
def test_the_newest_model_response_carries_the_kind_of_its_api_error(
    tmp_path: Path, lines: list[str], expected: tuple[str, str | None] | None
) -> None:
    if lines:
        folder = tmp_path / "-src-widget"
        folder.mkdir()
        (folder / "s-1.jsonl").write_text("".join(f"{line}\n" for line in lines))
    newest = transcripts.newest_model_response("s-1", projects_root=tmp_path)
    assert (None if newest is None else (newest.text, newest.api_error)) == expected


#: The days of the transcripts of the activity read, and the marks of a marked tool result, by name.
SINCE = datetime(2026, 11, 1, tzinfo=UTC)
MARK = "~/notes/outage.md"
MARKS = {"outage": re.compile(re.escape(MARK.encode())), "finding": re.compile(rb"with [1-9] findings")}


def test_the_activity_of_a_changed_transcript_holds_its_calls_turn_end_texts_and_marked_results(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "-src-widget"
    at = [SINCE + timedelta(hours=hour) for hour in range(-1, 5)]
    bookkeeping = compact(
        {"type": "api-request-blob", "body": [{"type": "tool_use"}, {"type": "tool_result", "content": MARK}]}
    )
    two_results = [
        {"tool_use_id": "toolu_2", "type": "tool_result", "content": [{"type": "text", "text": "with 3 findings"}]},
        {"tool_use_id": "toolu_3", "type": "tool_result", "content": [{"type": "text", "text": "with 0 findings"}]},
        {"type": "text", "text": f"a typed note on {MARK}"},
    ]
    parallel = compact(
        {"type": "user", "uuid": "u-2", "timestamp": at[5].isoformat(), "message": {"content": two_results}}
    )
    write_transcript(
        folder,
        "s-1",
        [
            response_line(at[0], WIDGET, call("Bash", command="an old call")),
            response_line(at[1], WIDGET, text("Reading."), call("Bash", command="yesmerge review record")),
            response_line(at[2], WIDGET, text("Waiting for the yes.\n\nGATE: approval #12")),
            response_line(at[3], WIDGET, text("No turn end here.")),
            result_line(at[4], f"Read {MARK} for the status."),
            result_line(at[5], "an unmarked result, with 0 findings"),
            result_line(at[5], f"with 2 findings after {MARK}", call_id="toolu_Bash"),
            parallel,
            bookkeeping,
            response_line(at[5], WIDGET, text("GATE: done"), model="<synthetic>"),
        ],
    )
    write_transcript(
        folder / "s-1" / "subagents", "agent-a", [response_line(at[1], WIDGET, call("Read", file_path="/x"))]
    )
    old = write_transcript(folder, "s-2", [response_line(at[1], WIDGET, call("Bash", command="ls"))])
    os.utime(old, (SINCE.timestamp() - 1, SINCE.timestamp() - 1))
    (activity,) = transcripts.transcript_activity(SINCE, MARKS, projects_root=tmp_path)
    assert activity.session_id == "s-1"
    assert activity.first_record_uuid == f"a-{at[0].timestamp()}"
    assert [(item.at, item.cwd, item.id, item.name, item.input) for item in activity.calls] == [
        (at[0], WIDGET, "toolu_Bash", "Bash", {"command": "an old call"}),
        (at[1], WIDGET, "toolu_Bash", "Bash", {"command": "yesmerge review record"}),
    ]
    assert [(item.at, item.text) for item in activity.texts] == [(at[2], "Waiting for the yes.\n\nGATE: approval #12")]
    assert activity.marked_results == {
        "outage": (MarkedResult(at=at[4], call_id="toolu_1"), MarkedResult(at=at[5], call_id="toolu_Bash")),
        "finding": (MarkedResult(at=at[5], call_id="toolu_Bash"), MarkedResult(at=at[5], call_id="toolu_2")),
    }


@pytest.mark.contract
def test_the_activity_of_every_transcript_of_the_last_day_reads() -> None:
    marks = {
        "recorded finding": RECORDED_FINDINGS_LINE,
        "failed run": re.compile(re.escape(VENDOR_OUTAGE_MARK.encode())),
    }
    assert list(transcripts.transcript_activity(datetime.now(UTC) - timedelta(days=1), marks))
