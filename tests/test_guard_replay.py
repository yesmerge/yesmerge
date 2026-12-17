"""Each refused call of the guard's log of 2026-09-26 to 2026-10-04, judged with no lease, gets the
verdict and the rule that its record expects: 12 warnings and 78 allowed calls. The records keep the
shape of each call, and name a made-up home folder and made-up projects."""

from pathlib import Path

import pytest
from conftest import GUARD_RULES, WORKER_ENVIRONMENT_FILE, KnownGit
from pydantic import BaseModel

from yesmerge.domain.guard import judge_call
from yesmerge.domain.guard.verdicts import GuardContext

REPLAY = Path(__file__).parent / "hook_samples" / "guard_replay.jsonl"
#: The made-up home folder that the records name.
RECORDED_HOME = "/Users/alex"
#: The home folder of the test in the records, with forward slashes, because a backslash in a JSON
#: string starts an escape.
HOME = Path.home().as_posix()
#: The checkout of every folder, on a feature branch.
EVERY_FOLDER = Path("/")


class Expected(BaseModel):
    verdict: str
    rule: str


class Record(BaseModel):
    tool: str
    folder: str
    input: str
    expected: Expected


def _at_home(text: str) -> str:
    return text.replace(RECORDED_HOME, HOME)


RECORDS = [Record.model_validate_json(_at_home(line)) for line in REPLAY.read_text(encoding="utf-8").splitlines()]


def _test_id(record: Record) -> str:
    """Name the record by its tool and the start of its input, with `~` for the home folder. Each pytest-xdist
    worker runs in its own temporary home folder, and the workers must collect the same names."""
    return f"{record.tool}:{record.input.replace(HOME, '~')[:40]}"


@pytest.mark.parametrize("record", RECORDS, ids=_test_id)
def test_each_refused_call_gets_its_expected_verdict(record: Record) -> None:
    context = GuardContext(
        rules=GUARD_RULES,
        cwd=Path(record.folder),
        primary_checkout=EVERY_FOLDER,
        git=KnownGit(EVERY_FOLDER, "feature-x", "feature-x"),
        environment={},
        worker_environment_file=WORKER_ENVIRONMENT_FILE,
    )
    field = "command" if record.tool == "Bash" else "file_path"
    verdict = judge_call(record.tool, {field: record.input}, context)
    assert (verdict.decision, verdict.rule) == (record.expected.verdict, record.expected.rule)


def test_the_replay_holds_12_warnings_and_78_allowed_calls() -> None:
    counts = {verdict: sum(record.expected.verdict == verdict for record in RECORDS) for verdict in ("refuse", "warn")}
    assert (len(RECORDS), counts) == (90, {"refuse": 0, "warn": 12})
