"""Transcript lines in the shape that the CLI writes them, compact JSON without spaces, for the tests of
the read of a transcript's activity and of the table *Skill loads*."""

import json
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

type Block = dict[str, object]


def compact(record: Mapping[str, object]) -> str:
    return json.dumps(record, separators=(",", ":"))


def response_line(at: datetime, cwd: Path, *blocks: Block, model: str = "claude-opus-5-5") -> str:
    """One model response record with `blocks` as its content."""
    usage = {"input_tokens": 1, "output_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    message = {
        "id": f"msg-{at.timestamp()}",
        "model": model,
        "role": "assistant",
        "content": list(blocks),
        "usage": usage,
    }
    record = {
        "type": "assistant",
        "uuid": f"a-{at.timestamp()}",
        "timestamp": at.isoformat(),
        "cwd": str(cwd),
        "message": message,
    }
    return compact(record)


def result_line(at: datetime, text: str, call_id: str = "toolu_1") -> str:
    """One tool result record whose result is `text`, for the call `call_id`."""
    content = [{"tool_use_id": call_id, "type": "tool_result", "content": text}]
    record = {
        "type": "user",
        "uuid": f"u-{at.timestamp()}",
        "timestamp": at.isoformat(),
        "message": {"role": "user", "content": content},
    }
    return compact(record)


def call(name: str, **tool_input: object) -> Block:
    return {"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": tool_input}


def text(words: str) -> Block:
    return {"type": "text", "text": words}


def write_transcript(folder: Path, session_id: str, lines: list[str]) -> Path:
    """The transcript of the session in the project folder `folder`, with `lines`."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{session_id}.jsonl"
    path.write_text("".join(f"{line}\n" for line in lines))
    return path
