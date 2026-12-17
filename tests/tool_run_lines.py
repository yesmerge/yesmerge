"""The lines of the log of tool runs, as the tests read them."""

import json

from yesmerge.store.logs import log_folder
from yesmerge.store.tool_runs import TOOL_RUNS_LOG


def tool_runs() -> list[dict[str, object]]:
    """Every field but the time of every line of the log of tool runs, oldest first."""
    paths = sorted(log_folder().glob(f"{TOOL_RUNS_LOG}-*.jsonl"))
    lines: list[dict[str, object]] = [json.loads(text) for path in paths for text in path.read_text().splitlines()]
    return [{key: value for key, value in line.items() if key != "at"} for line in lines]
