"""The lines of the runner's error log, as the tests read them."""

import json

from yesmerge.store.logs import log_folder
from yesmerge.store.runner_errors import RUNNER_ERRORS_LOG, RunnerErrorLine


def runner_errors() -> list[tuple[str | None, str, str]]:
    """The project, the error and the level of every line of the runner's error log, oldest first."""
    fields = runner_error_fields()
    lines = [RunnerErrorLine.model_validate(line) for line in fields]
    return [(line.project, line.error, str(field["level"])) for line, field in zip(lines, fields, strict=True)]


def runner_error_fields() -> list[dict[str, object]]:
    """Every field but the time of every line of the runner's error log, oldest first."""
    paths = sorted(log_folder().glob(f"{RUNNER_ERRORS_LOG}-*.jsonl"))
    lines: list[dict[str, object]] = [json.loads(text) for path in paths for text in path.read_text().splitlines()]
    return [{key: value for key, value in line.items() if key != "at"} for line in lines]
