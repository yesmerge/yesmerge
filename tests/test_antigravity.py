"""The Antigravity origin: the command line of an `agy` run, its printed answer, the answer that
YesMerge keeps, the functions of the vendor gemini in `VENDOR_ORIGINS`, and the reading of the
limits of each group of models."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from yesmerge.cli import vendor_origins
from yesmerge.domain.review_launch import FINDINGS_ANSWER_SCHEMA, Arm
from yesmerge.models import YesMergeError
from yesmerge.models.reviews import ReviewRun
from yesmerge.models.usage import FailedRow, TokenCounts
from yesmerge.origins import antigravity

CONVERSATION = "714e39d8-d5f5-48f4-9d63-d6436add3d7e"
MODEL = "gemini-4-argon-high"
FINDING = {"path": "code.py", "line": 2, "tag": "must-fix", "principle": "Fail loud", "body": "**must-fix** x"}


def answer_line(status: str = antigravity.SUCCESS, structured_output: object = None) -> str:
    """One answer as `agy --print --output-format json` prints it, with the usage of a test run of
    2026-11-14."""
    answer = {
        "conversation_id": CONVERSATION,
        "status": status,
        "response": json.dumps(structured_output),
        "duration_seconds": 38.2,
        "num_turns": 1,
        "structured_output": structured_output,
        "usage": {
            "input_tokens": 17584,
            "output_tokens": 1374,
            "thinking_tokens": 974,
            "cache_read_tokens": 12860,
            "total_tokens": 18958,
        },
    }
    return json.dumps(answer)


def gemini_last_message(log: str, findings_file: Path) -> None:
    """Write the findings file of an `agy` run from its log, by the row of the vendor gemini."""
    write_last_message = vendor_origins.VENDOR_ORIGINS["gemini"].writes_last_message
    assert write_last_message is not None, "an agy run prints its answer"
    write_last_message(log, findings_file)


@pytest.fixture(autouse=True)
def answers_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder of the kept answers, under the test's folder."""
    root = tmp_path / "answers"
    monkeypatch.setattr(antigravity, "ANSWERS_ROOT", root)
    return root


@pytest.mark.parametrize(("effort", "effort_flags"), [("high", ["--effort", "high"]), (None, [])])
def test_a_run_prints_its_answer_as_json_by_its_schema_with_the_deny_rules(
    effort: str | None, effort_flags: list[str]
) -> None:
    run = antigravity.PrintRun(model=MODEL, effort=effort, answer_schema='{"type": "object"}')
    assert antigravity.print_command(run, "review it") == [
        "agy",
        "--print",
        "review it",
        "--model",
        MODEL,
        *effort_flags,
        "--output-format",
        "json",
        "--json-schema",
        '{"type": "object"}',
        "--settings",
        '{"permissions": {"deny": ["write_file(*)", "command(*)", "read_url(*)", "execute_url(*)", "download_url(*)"]}}',
    ]


@pytest.mark.parametrize(
    ("log", "conversation"),
    [
        (answer_line() + "\n", CONVERSATION),
        ("I1114 the log of the CLI\n{not an answer}\n" + answer_line() + "\n", CONVERSATION),
        (answer_line() + '\n{"other": "object"}\n', CONVERSATION),
        ("You are not logged into Antigravity.\n", None),
        ("", None),
    ],
    ids=["answer", "answer-after-other-lines", "object-after-answer", "no-answer", "empty"],
)
def test_the_answer_of_a_log_is_its_last_line_that_parses_as_an_answer(log: str, conversation: str | None) -> None:
    answer = antigravity.answer_of_log(log)
    assert (None if answer is None else answer.conversation_id) == conversation


def test_a_kept_answer_counts_its_tokens_on_the_model_of_its_run(answers_root: Path) -> None:
    answer = antigravity.answer_of_log(answer_line())
    assert answer is not None
    assert antigravity.keep(answer) == answers_root / f"{CONVERSATION}.json"
    assert antigravity.usage_by_model(CONVERSATION, MODEL) == {
        MODEL: TokenCounts(input=17584, output=1374, cache_read=12860)
    }


def test_the_tokens_of_a_conversation_without_a_kept_answer_raise() -> None:
    with pytest.raises(YesMergeError, match=f"kept no Antigravity answer of the conversation {CONVERSATION}"):
        antigravity.usage_by_model(CONVERSATION, MODEL)


def test_the_findings_of_a_finished_answer_go_to_the_findings_file(tmp_path: Path) -> None:
    findings_file = tmp_path / "findings.json"
    gemini_last_message(answer_line(structured_output={"findings": [FINDING]}), findings_file)
    assert json.loads(findings_file.read_text()) == [FINDING]


@pytest.mark.parametrize(
    ("log", "printed"),
    [
        ("You are not logged into Antigravity.\n", "the agy run printed no answer"),
        (answer_line(status="ERROR"), f"the agy run {CONVERSATION} ended with the status ERROR"),
    ],
    ids=["no-answer", "failed-status"],
)
def test_a_run_without_a_finished_answer_writes_no_findings_file(  # noqa: PLR0913
    tmp_path: Path, capsys: pytest.CaptureFixture[str], log: str, printed: str
) -> None:
    findings_file = tmp_path / "findings.json"
    gemini_last_message(log, findings_file)
    assert not findings_file.exists()
    assert printed in capsys.readouterr().out


def test_a_finished_answer_without_a_list_of_findings_raises(tmp_path: Path) -> None:
    with pytest.raises(YesMergeError, match="holds no list in `findings`"):
        gemini_last_message(answer_line(structured_output={"other": []}), tmp_path / "findings.json")


def test_the_run_answers_by_the_findings_schema() -> None:
    started = vendor_origins.VENDOR_ORIGINS["gemini"].command(
        Arm(vendor="gemini", model=MODEL, effort="high", session_id=None),
        "review it",
        Path("/settings.json"),
        Path("/tmp/findings.json"),
    )
    assert json.loads(started[started.index("--json-schema") + 1]) == FINDINGS_ANSWER_SCHEMA


@pytest.mark.parametrize(("log", "session"), [(answer_line(), CONVERSATION), ("", None)], ids=["answer", "none"])
def test_the_session_of_a_run_is_the_conversation_of_its_answer_which_is_kept(
    answers_root: Path, log: str, session: str | None
) -> None:
    assert vendor_origins.VENDOR_ORIGINS["gemini"].session_id(None, log) == session
    assert [path.stem for path in answers_root.glob("*.json")] == ([] if session is None else [session])


def test_a_reviewer_without_a_kept_answer_counts_no_tokens_with_a_note(capsys: pytest.CaptureFixture[str]) -> None:
    run = ReviewRun(
        id=3,
        work_item_id=1,
        head_sha="a" * 40,
        review_number=1,
        vendor="gemini",
        model=MODEL,
        implementer_model="claude-opus-5-5",
        role="scheduled",
        status="ok",
        independence="clean",
        independence_note=None,
        started_at=datetime(2026, 11, 14, tzinfo=UTC),
        duration_s=1.0,
        recorded_at=datetime(2026, 11, 14, tzinfo=UTC),
        reviewer_session_id=CONVERSATION,
    )
    assert vendor_origins.VENDOR_ORIGINS["gemini"].usage_by_model(CONVERSATION, run, datetime.now(UTC)) == {}
    assert "the close counts no tokens of the Gemini reviewer of review run 3" in capsys.readouterr().out


def gemini_report(log: str) -> str:
    """The report of an `agy` run that writes a report, from its log, by the row of the vendor gemini."""
    report_of_log = vendor_origins.VENDOR_ORIGINS["gemini"].report_of_log
    assert report_of_log is not None, "an agy run prints its answer"
    return report_of_log(log)


def test_a_run_that_writes_a_report_answers_by_the_report_schema_and_its_report_is_read() -> None:
    started = vendor_origins.VENDOR_ORIGINS["gemini"].report_command(
        Arm(vendor="gemini", model=MODEL, effort="high", session_id=None), "invent", Path("/settings.json"), None
    )
    assert json.loads(started[started.index("--json-schema") + 1]) == vendor_origins.REPORT_ANSWER_SCHEMA
    assert gemini_report(answer_line(structured_output={"report": "## 1. The goal"})) == "## 1. The goal"


@pytest.mark.parametrize(
    ("log", "printed"),
    [
        ("You are not logged into Antigravity.\n", "the agy run printed no answer, so it wrote no report"),
        (
            answer_line(status="ERROR"),
            f"the agy run {CONVERSATION} ended with the status ERROR, so it wrote no report: the answer names no error",
        ),
        (
            json.dumps(json.loads(answer_line(status="ERROR")) | {"error": "Individual quota reached."}),
            "so it wrote no report: Individual quota reached.",
        ),
        (answer_line(structured_output={"other": "x"}), f"the agy run {CONVERSATION} holds no text in `report`"),
    ],
    ids=["no-answer", "failed-status", "quota", "no-report"],
)
def test_a_run_without_a_finished_report_gives_an_empty_report(
    capsys: pytest.CaptureFixture[str], log: str, printed: str
) -> None:
    assert gemini_report(log) == ""
    assert printed in capsys.readouterr().out


#: The groups of the answer of `agy --print /usage --output-format json` on 2026-11-15, with `agy`
#: 1.5.9, without the descriptions. On 2026-12-09, `agy usage --json` of `agy` 1.5.27 printed the
#: same fields.
USAGE_GROUPS: list[dict[str, object]] = [
    {
        "name": "Gemini Models",
        "buckets": [
            {"window": "weekly", "remaining_fraction": 0.9803347587585449, "reset_time": "2026-11-21T23:22:07Z"},
            {"window": "5h", "remaining_fraction": 0.932708740234375, "reset_time": "2026-11-15T11:23:15Z"},
        ],
    },
    {
        "name": "Claude and GPT models",
        "buckets": [
            {"window": "weekly", "remaining_fraction": 1, "reset_time": "2026-11-22T11:16:02Z"},
            {"window": "5h", "remaining_fraction": 1, "reset_time": "2026-11-15T16:16:02Z"},
        ],
    },
    {
        "name": "Gemini 4 Argon",
        "buckets": [{"window": "weekly", "remaining_fraction": 0, "reset_time": "2026-11-21T05:53:59Z"}],
    },
]
USAGE_AT = datetime(2026, 11, 15, 11, 16, tzinfo=UTC)


def usage_answer(groups: object = USAGE_GROUPS, status: str = antigravity.SUCCESS) -> str:
    """The answer of `USAGE_COMMAND` with `groups`, as `agy` printed it on 2026-11-15."""
    usage = {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}
    answer = {
        "conversation_id": "",
        "status": status,
        "usage": usage,
        "command": {"name": "usage", "data": {"groups": groups}},
    }
    return json.dumps(answer)


def test_a_usage_answer_gives_the_used_share_of_each_group_of_models() -> None:
    samples = antigravity.usage_samples(usage_answer(), USAGE_AT)
    assert isinstance(samples, list)
    found = [
        (sample.model_group, sample.seven_day_percent, sample.five_hour_percent, sample.five_hour_resets_at)
        for sample in samples
    ]
    assert found == [
        ("Gemini Models", 1.97, 6.73, datetime(2026, 11, 15, 11, 23, 15, tzinfo=UTC)),
        ("Claude and GPT models", 0.0, 0.0, datetime(2026, 11, 15, 16, 16, 2, tzinfo=UTC)),
        ("Gemini 4 Argon", 100.0, None, None),
    ]
    argon = samples[2]
    assert (argon.at, argon.seven_day_resets_at, argon.window_started_at, argon.fable_percent) == (
        USAGE_AT,
        datetime(2026, 11, 21, 5, 53, 59, tzinfo=UTC),
        datetime(2026, 11, 14, 5, 53, 59, tzinfo=UTC),
        None,
    )


WEEK_BUCKET = {"window": "weekly", "remaining_fraction": 0.5, "reset_time": "2026-11-21T05:53:59Z"}
FIVE_HOUR_BUCKET = {"window": "5h", "remaining_fraction": 0.5, "reset_time": "2026-11-15T16:16:02Z"}
#: A bucket whose window has not started, as `agy` gave the unused group "Claude and GPT models"
#: on 2026-12-09: the whole share remains, and the bucket has no reset time.
UNSTARTED_WEEK = {"window": "weekly", "remaining_fraction": 1}
UNSTARTED_FIVE_HOURS = {"window": "5h", "remaining_fraction": 1}
#: A five-hour bucket that does not apply, as `agy` 1.6.0 gave the group "Gemini Models" on
#: 2026-12-18, after its week was spent: a used share, and no reset time.
DISABLED_FIVE_HOURS = {"window": "5h", "disabled": True, "remaining_fraction": 0.5890178680419922}


@pytest.mark.parametrize(
    ("groups", "found"),
    [
        (
            [
                {"name": "Gemini Models", "buckets": [WEEK_BUCKET, FIVE_HOUR_BUCKET]},
                {"name": "Claude and GPT models", "buckets": [UNSTARTED_WEEK, UNSTARTED_FIVE_HOURS]},
            ],
            [("Gemini Models", 50.0, 50.0, datetime(2026, 11, 15, 16, 16, 2, tzinfo=UTC))],
        ),
        (
            [{"name": "Gemini Models", "buckets": [WEEK_BUCKET, UNSTARTED_FIVE_HOURS]}],
            [("Gemini Models", 50.0, None, None)],
        ),
        ([{"name": "Gemini Models", "buckets": [UNSTARTED_WEEK]}], []),
        (
            [{"name": "Gemini Models", "buckets": [WEEK_BUCKET | {"remaining_fraction": 0}, DISABLED_FIVE_HOURS]}],
            [("Gemini Models", 100.0, None, None)],
        ),
        (
            [{"name": "Gemini Models", "buckets": [WEEK_BUCKET, FIVE_HOUR_BUCKET | {"disabled": True}]}],
            [("Gemini Models", 50.0, None, None)],
        ),
    ],
    ids=[
        "unstarted-group",
        "unstarted-five-hours",
        "no-started-week",
        "disabled-five-hours",
        "disabled-five-hours-with-reset",
    ],
)
def test_a_group_without_a_started_week_gives_no_sample_and_unstarted_or_disabled_five_hours_give_none(
    groups: list[dict[str, object]], found: list[tuple[object, ...]]
) -> None:
    samples = antigravity.usage_samples(usage_answer(groups), USAGE_AT)
    assert isinstance(samples, list)
    assert [
        (sample.model_group, sample.seven_day_percent, sample.five_hour_percent, sample.five_hour_resets_at)
        for sample in samples
    ] == found


@pytest.mark.parametrize(
    ("groups", "fields"),
    [
        ([], ("command.data.groups",)),
        ([{"name": "Gemini 4 Argon", "buckets": [FIVE_HOUR_BUCKET]}], ("command.data.groups.0",)),
        (
            [{"name": "Gemini 4 Argon", "buckets": [WEEK_BUCKET, FIVE_HOUR_BUCKET, FIVE_HOUR_BUCKET]}],
            ("command.data.groups.0",),
        ),
        ([{"name": "Gemini 4 Argon", "buckets": [WEEK_BUCKET]}] * 2, ("command.data",)),
        (
            [{"name": "Gemini 4 Argon", "buckets": [WEEK_BUCKET | {"remaining_fraction": 1.5}]}],
            ("command.data.groups.0.buckets.0.remaining_fraction",),
        ),
        ([{"name": "", "buckets": [WEEK_BUCKET]}], ("command.data.groups.0.name",)),
        (
            [{"name": "Gemini Models", "buckets": [WEEK_BUCKET | {"reset_time": None}]}],
            ("command.data.groups.0.buckets.0",),
        ),
        (
            [{"name": "Gemini Models", "buckets": [{"window": "weekly", "disabled": True, "remaining_fraction": 0.3}]}],
            ("command.data.groups.0.buckets.0",),
        ),
    ],
    ids=[
        "no-group",
        "no-week",
        "two-five-hours",
        "two-groups-of-one-name",
        "share-above-one",
        "no-name",
        "used-share-without-reset",
        "disabled-week-without-reset",
    ],
)
def test_an_unreadable_usage_answer_gives_an_invalid_answer_with_its_fields(
    groups: list[dict[str, object]], fields: tuple[str, ...]
) -> None:
    assert antigravity.usage_samples(usage_answer(groups), USAGE_AT) == FailedRow(
        at=USAGE_AT, kind="invalid_answer", fields=fields
    )


def test_an_answer_that_is_no_json_gives_an_invalid_answer_without_a_field() -> None:
    assert antigravity.usage_samples("Update available", USAGE_AT) == FailedRow(at=USAGE_AT, kind="invalid_answer")


def test_a_failed_status_without_groups_gives_a_failed_command() -> None:
    """A failed run names its cause in `error`, and its answer holds no `command`."""
    failed: dict[str, object] = {"conversation_id": "", "status": "ERROR", "error": "Individual quota reached"}
    assert antigravity.usage_samples(json.dumps(failed), USAGE_AT) == FailedRow(at=USAGE_AT, kind="command_failed")


def test_the_reading_runs_the_usage_command_and_a_failed_run_gives_a_failed_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[tuple[str, ...]] = []

    def run(command: tuple[str, ...], timeout: float) -> str:
        commands.append(command)
        if len(commands) > 1:
            raise YesMergeError("agy exited 1")
        return usage_answer()

    monkeypatch.setattr(antigravity, "run", run)
    samples = antigravity.read_usage(USAGE_AT, 30.0)
    assert isinstance(samples, list)
    assert [sample.model_group for sample in samples] == ["Gemini Models", "Claude and GPT models", "Gemini 4 Argon"]
    assert antigravity.read_usage(USAGE_AT, 30.0) == FailedRow(at=USAGE_AT, kind="command_failed")
    assert commands == [("agy", "usage", "--json")] * 2


#: The standard output and the standard error of an `agy` 1.5.9 run on the empty Argon week, on 2026-11-16, which
#: the log of a reviewer run holds in one file.
QUOTA_ANSWER = (
    '{"conversation_id":"48474014-b19b-4eb7-8ad1-6ffbbfc970b8","status":"ERROR","response":"",'
    '"error":"Individual quota reached. Please upgrade your subscription to increase your limits. Resets in '
    '119h5m6s.","duration_seconds":0,"num_turns":1,"usage":{"input_tokens":0,"output_tokens":0,'
    '"thinking_tokens":0,"cache_read_tokens":0,"total_tokens":0},"finished_reason":"error"}\n'
)
QUOTA_ERROR_LINES = (
    "error: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 119h5m6s.\n"
    'AGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): Individual quota reached.","error_code":429}\n'
)


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        (QUOTA_ANSWER, True),
        (QUOTA_ANSWER + QUOTA_ERROR_LINES, True),
        (QUOTA_ERROR_LINES, False),
        (answer_line(status="ERROR"), False),
        (answer_line(), False),
        ("", False),
    ],
    ids=["quota-answer", "quota-answer-before-the-error-lines", "no-answer", "other-error", "success", "empty"],
)
def test_a_run_stopped_at_the_usage_limit_when_its_answer_names_the_quota(log: str, expected: bool) -> None:
    assert antigravity.at_usage_limit(log) is expected


#: The answer of an `agy` reviewer run on 2026-12-08, with the error that the Antigravity log of the
#: run printed, after nine minutes of retries.
UNAVAILABLE_ANSWER = (
    json.dumps(
        json.loads(answer_line(status="ERROR"))
        | {
            "error": "Our servers are experiencing high traffic right now, please try again in a minute. "
            "(UNAVAILABLE (code 503): No capacity available for model gemini-4-hydrogen-high on the server)"
        }
    )
    + "\n"
)


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        (UNAVAILABLE_ANSWER, True),
        (QUOTA_ANSWER, False),
        (answer_line(status="ERROR"), False),
        (json.dumps(json.loads(answer_line()) | {"error": "UNAVAILABLE (code 503)"}), False),
        ("error: UNAVAILABLE (code 503)\n", False),
    ],
    ids=["unavailable-answer", "quota-answer", "other-error", "success", "no-answer"],
)
def test_a_run_found_the_servers_unavailable_when_its_failed_answer_names_the_503(log: str, expected: bool) -> None:
    assert antigravity.servers_unavailable(log) is expected
