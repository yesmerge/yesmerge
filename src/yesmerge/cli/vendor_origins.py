"""The functions by which YesMerge starts and reads the headless runs of each vendor, one row per
vendor: the command line of a run, whether the run hands in its report as the file of its last
message, the step that writes that file from a printed answer, the command line and the report of a
run that writes a report, the session id of a run, and the tokens of a reviewer session by model. The decisions of
`yesmerge.domain.vendors` stand apart, because the domain package imports no origin module."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, JsonValue, ValidationError

from yesmerge.domain.review_launch import FINDINGS_ANSWER_SCHEMA, FINDINGS_FIELD, Arm
from yesmerge.models import YesMergeError
from yesmerge.models.reviews import ReviewRun, Vendor
from yesmerge.models.usage import UsageByModel
from yesmerge.origins import antigravity, claude, codex, transcripts

#: The field of the answer of an `agy` run that holds its written report, such as an inventor's.
REPORT_FIELD = "report"
#: The JSON schema of such an answer. `agy` refuses a schema whose root is no object.
REPORT_ANSWER_SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "properties": {REPORT_FIELD: {"type": "string"}},
    "required": [REPORT_FIELD],
}


@dataclass(frozen=True, kw_only=True)
class VendorOrigin:
    """How YesMerge starts and reads the headless runs of one vendor.

    `command` gives the command line of the run `arm` on a prompt, with the settings file of the run
    and the file of its last message, None for no file. `reports_in_last_message` marks a run that hands
    in its report, such as the findings of a reviewer, as the file of its last message, in place of a
    file-writing tool or its printed output. `writes_last_message` writes that file from the text of
    the run's log, for a CLI that prints its answer, such as `agy`, and is None for a CLI that writes
    the file itself. Only the launch of a reviewer run calls it. `report_command` gives the command
    line of a run that hands in a written report in place of findings, such as an inventor.
    `report_of_log` gives that report from the text that such a run printed, for a CLI that prints its
    answer, such as `agy`, or that prints a stream of JSON lines, such as `claude -p`. It is None for a
    CLI whose report is its printed text or its last message. `text_of_log` gives, from the log of a
    CLI that prints a stream of JSON lines, such as `claude -p`, the text that the CLI prints in its
    text format, and is None for a CLI whose log holds its printed text. `session_id` gives the id of
    a run from the id that the run started with, None for a CLI that names its own, and the text of the run's log.
    The launch calls it after each run that started. For a CLI whose tokens stand only in the printed
    answer, such as `agy`, the function also keeps that answer under the id. `usage_by_model`
    counts the tokens of a reviewer session from its first review run of the work item until a time.
    `session_usage` gives the tokens by model of one headless run from its session id and its model,
    and raises when YesMerge cannot read the session. It is None for Claude, whose sessions the usage
    records of Claude Code cover. YesMerge stops a run whose logs are still empty after `first_output_seconds`. The value is None for
    a CLI without such a limit, such as `claude -p`.
    `at_usage_limit` says from the text of a run's log whether the run stopped at the usage limit of the
    subscription, for a CLI whose printed answer says it, such as `agy`. It is None for a CLI whose last
    line of the log says it, as `usage_limit_line` of `yesmerge.domain.vendors` names the line.
    `servers_unavailable` says from the text of a run's log whether the servers of the run's model were
    unavailable, for a CLI whose printed answer says it, such as `agy`, and is None for every other CLI."""

    command: Callable[[Arm, str, Path, Path | None], list[str]]
    reports_in_last_message: bool
    writes_last_message: Callable[[str, Path], None] | None
    report_command: Callable[[Arm, str, Path, Path | None], list[str]]
    report_of_log: Callable[[str], str] | None
    text_of_log: Callable[[str], str] | None
    session_id: Callable[[str | None, str], str | None]
    usage_by_model: Callable[[str, ReviewRun, datetime], UsageByModel]
    session_usage: Callable[[str, str], UsageByModel] | None
    first_output_seconds: float | None
    at_usage_limit: Callable[[str], bool] | None
    servers_unavailable: Callable[[str], bool] | None


def _claude_command(arm: Arm, prompt: str, settings: Path, _last_message: Path | None) -> list[str]:  # noqa: PLR0913
    """A Claude run starts with the session id and the plugin folder of `arm`, and with the settings
    file `settings`. The function takes four parameters, the parameters of `arm_command`, because a
    model that groups `settings` and `last_message` would serve only the rows of this table."""
    assert arm.session_id is not None, "a Claude headless run starts with its session id"
    session = claude.HeadlessSession(
        session_id=arm.session_id,
        model=arm.model,
        effort=arm.effort,
        settings=settings,
        plugin_folder=arm.plugin_folder,
    )
    return claude.headless_command(session, prompt)


def _codex_command(arm: Arm, prompt: str, _settings: Path, last_message: Path | None) -> list[str]:  # noqa: PLR0913
    """A Codex run writes its last message to the file `last_message` when the call names one. The
    function takes four parameters, the parameters of `arm_command`, because a model that groups
    `settings` and `last_message` would serve only the rows of this table."""
    return codex.exec_command(codex.ExecRun(model=arm.model, effort=arm.effort, last_message=last_message), prompt)


def _gemini_command(arm: Arm, prompt: str, _settings: Path, _last_message: Path | None) -> list[str]:  # noqa: PLR0913
    """An `agy` reviewer run answers by the findings schema. Its own settings deny the tools of
    `antigravity.DENIED_TOOLS`, so the run reads no Claude settings file. The function takes four
    parameters, the parameters of `arm_command`, because a model that groups `settings` and
    `last_message` would serve only the rows of this table."""
    run = antigravity.PrintRun(model=arm.model, effort=arm.effort, answer_schema=json.dumps(FINDINGS_ANSWER_SCHEMA))
    return antigravity.print_command(run, prompt)


def _gemini_report_command(arm: Arm, prompt: str, _settings: Path, _last_message: Path | None) -> list[str]:  # noqa: PLR0913
    """An `agy` run that writes a report, such as an inventor, answers by `REPORT_ANSWER_SCHEMA`, with the
    deny rules of every `agy` run. The function takes the four parameters of `arm_command`."""
    run = antigravity.PrintRun(model=arm.model, effort=arm.effort, answer_schema=json.dumps(REPORT_ANSWER_SCHEMA))
    return antigravity.print_command(run, prompt)


def _finished_answer(log: str, product: str) -> antigravity.Answer | None:
    """The answer in the log of an `agy` run that finished its turn. None, with a line that says why the
    run wrote no `product`, such as its findings, for a run that printed no answer or whose answer
    reports a failure."""
    answer = antigravity.answer_of_log(log)
    if answer is None:
        print(f"the agy run printed no answer, so it wrote no {product}")
        return None
    if answer.status != antigravity.SUCCESS:
        print(
            f"the agy run {answer.conversation_id} ended with the status {answer.status}, so it wrote no {product}: "
            f"{answer.error or 'the answer names no error'}"
        )
        return None
    return answer


class _ReportAnswer(BaseModel):
    """The answer of an `agy` run by `REPORT_ANSWER_SCHEMA`."""

    report: str


def _gemini_report(log: str) -> str:
    """The report of the answer in the log of an `agy` run. A run that printed no answer, whose answer
    reports a failure or whose answer holds no report gives an empty report, which the caller counts as
    a failed run."""
    answer = _finished_answer(log, "report")
    if answer is None:
        return ""
    try:
        return _ReportAnswer.model_validate(answer.structured_output).report
    except ValidationError as error:
        print(f"the answer of the agy run {answer.conversation_id} holds no text in `{REPORT_FIELD}`: {error}")
        return ""


class _FindingsAnswer(BaseModel):
    """The answer of a reviewer run by `FINDINGS_ANSWER_SCHEMA`. The launch validates each finding."""

    findings: list[JsonValue]


def _gemini_last_message(log: str, last_message: Path) -> None:
    """Write the findings of the answer in the log of an `agy` run to the file `last_message` as one
    JSON list. A run that printed no answer, or whose answer reports a failure,
    writes no file, and the launch then counts the run as failed. An answer of a finished run whose
    findings break the schema raises."""
    answer = _finished_answer(log, "findings")
    if answer is None:
        return
    try:
        findings = _FindingsAnswer.model_validate(answer.structured_output).findings
    except ValidationError as error:
        raise YesMergeError(
            f"the answer of the agy run {answer.conversation_id} holds no list in `{FINDINGS_FIELD}`: {error}"
        ) from error
    last_message.write_text(json.dumps(findings), encoding="utf-8")


def _claude_session_id(started_with: str | None, _log: str) -> str | None:
    """A Claude run keeps the session id that it started with."""
    return started_with


def _codex_session_id(_started_with: str | None, log: str) -> str | None:
    """A Codex run names its own session id in its log. `codex exec` has no option that sets the id."""
    return codex.session_id_of_log(log)


def _gemini_session_id(_started_with: str | None, log: str) -> str | None:
    """An `agy` run names its conversation id in its answer. `agy --print` has no option that sets the id.
    Keep the answer under the id, so that the close counts the tokens of each started run, also of a run
    whose launch then fails, such as a run that changed the checkout."""
    answer = antigravity.answer_of_log(log)
    if answer is None:
        return None
    antigravity.keep(answer)
    return answer.conversation_id


def _claude_usage(session_id: str, first_run: ReviewRun, until: datetime) -> UsageByModel:
    """A Claude reviewer holds no lease, so its session counts from the start of its first run until
    `until`."""
    return transcripts.usage_by_model(session_id, first_run.started_at, until)


def _codex_usage(session_id: str, first_run: ReviewRun, _until: datetime) -> UsageByModel:
    """A Codex reviewer counts its whole rollout. A rollout that is missing or not the only match
    counts as none, with a note, so one bad session id never fails a close. A rollout that the tool
    cannot read raises."""
    found = codex.rollouts(session_id)
    if len(found) != 1:
        print(
            f"note: the close counts no tokens of the Codex reviewer of review run {first_run.id}: "
            f"{len(found)} rollouts carry the session id {session_id}"
        )
        return {}
    return codex.usage_by_model(session_id)


def _codex_session_usage(session_id: str, _model: str) -> UsageByModel:
    """A Codex rollout names the model of each turn, so the read needs no model of the run."""
    return codex.usage_by_model(session_id)


def _gemini_usage(session_id: str, first_run: ReviewRun, _until: datetime) -> UsageByModel:
    """An `agy` reviewer counts the answer that YesMerge kept of its run, on the model of the run. A
    missing answer counts as none, with a note, so one lost answer never fails a close."""
    try:
        return antigravity.usage_by_model(session_id, first_run.model)
    except YesMergeError as error:
        print(f"note: the close counts no tokens of the Gemini reviewer of review run {first_run.id}: {error}")
        return {}


VENDOR_ORIGINS: dict[Vendor, VendorOrigin] = {
    "claude": VendorOrigin(
        command=_claude_command,
        reports_in_last_message=False,
        writes_last_message=None,
        report_command=_claude_command,
        report_of_log=claude.printed_text,
        text_of_log=claude.printed_text,
        session_id=_claude_session_id,
        usage_by_model=_claude_usage,
        session_usage=None,
        first_output_seconds=None,
        at_usage_limit=None,
        servers_unavailable=None,
    ),
    "codex": VendorOrigin(
        command=_codex_command,
        reports_in_last_message=True,
        writes_last_message=None,
        report_command=_codex_command,
        report_of_log=None,
        text_of_log=None,
        session_id=_codex_session_id,
        usage_by_model=_codex_usage,
        session_usage=_codex_session_usage,
        first_output_seconds=codex.FIRST_OUTPUT_SECONDS,
        at_usage_limit=None,
        servers_unavailable=None,
    ),
    "gemini": VendorOrigin(
        command=_gemini_command,
        reports_in_last_message=True,
        writes_last_message=_gemini_last_message,
        report_command=_gemini_report_command,
        report_of_log=_gemini_report,
        text_of_log=None,
        session_id=_gemini_session_id,
        usage_by_model=_gemini_usage,
        session_usage=antigravity.usage_by_model,
        first_output_seconds=None,
        at_usage_limit=antigravity.at_usage_limit,
        servers_unavailable=antigravity.servers_unavailable,
    ),
}
