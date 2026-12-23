"""`yesmerge challenge rule`: the test of rules of an instruction document. Pairs of sessions run one
task, each pair once with the document as it stands and once with the rules removed, and one blind
judge says for each pair whether the two outputs differ in what the rules ask for. With `--base`,
each pair runs once with the document as it stands and once with the document at the base commit.
The screen, `--plain`, runs sessions that read no document, and one judge says for each output and
each rule whether the output follows the rule. The pacing rule of the runner checks each batch of
sessions before it starts. Each call with a result appends one line to the log `rule-tests`, which
outlives the worktree. The command acts on the project whose repository holds the current folder."""

import hashlib
import json
import random
import shutil
import tempfile
import uuid
from collections.abc import Callable, Generator, Sequence, Sized
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from yesmerge.cli import headless_runs
from yesmerge.cli.challenge_designs import whole_report
from yesmerge.cli.headless_runs import (
    LOGS_FOLDER_NAME,
    Attempt,
    ChallengeRun,
    HeadlessCommand,
    RunReport,
    arm_environment,
    failures_text,
    run_headless,
    run_until_answered,
)
from yesmerge.cli.note import project_database
from yesmerge.cli.usage import pacing_now
from yesmerge.config import load_machine_config
from yesmerge.domain.direction import ReportRefusedError
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, WORKER_ROLE, ModelRole
from yesmerge.domain.rule_test import (
    BlindPair,
    Effect,
    PairAnswer,
    base_line,
    blind_pairs,
    broken_outputs,
    effect,
    output_with_rule,
    read_answers,
    read_screen_answers,
    result_line,
    screen_line,
    without_rules,
)
from yesmerge.models import YesMergeError
from yesmerge.origins import claude, git
from yesmerge.prompts import filled_prompt
from yesmerge.store.logs import append_log_line
from yesmerge.store.slot_locks import held_lock
from yesmerge.store.tool_runs import RunPurpose

#: The role whose model and effort run each session of a pair and of the screen: the worker's role, so
#: that a session reads a document at the model and the effort of a worker.
SESSION_ROLE: ModelRole = WORKER_ROLE
#: The role of the blind judge of the pairs and of the screen.
JUDGE_ROLE: ModelRole = "claude-strong"
#: The name of the output style that holds the document in a session's folder.
STYLE_NAME = "rule-test"
#: The number of pairs when the call names none. A third pair runs only when the judge answers SAME
#: on both.
FIRST_PAIRS = 2
#: The cap on the output tokens of each response of a session of a pair or of the screen, thinking
#: included. On 2026-11-06 a session wrote the stage-D check of a PR in one response of 4,200 to 5,000
#: tokens. A run of a session that writes tool calls as text ends after four responses at the cap,
#: 64,000 tokens, and `run_until_answered` starts the session a second time. Without the cap, one such
#: run wrote one response up to the limit of 128,000 tokens, and ran for ten minutes or more.
SESSION_MAX_OUTPUT_TOKENS = 16_000
#: The number of sessions of the screen.
SCREEN_SESSIONS = 3
#: How many sessions run at the same time.
PARALLEL_SESSIONS = 6
#: The name of the folder under `headless_runs.MATERIAL_ROOT` that holds the slots. A slot is one folder in
#: which one session or one judge runs at a time. Claude Code keeps the transcripts of one folder in one
#: project folder, so a fixed set of slots keeps the project folders of the sessions to a fixed count.
SLOTS_FOLDER_NAME = "yesmerge-rule-test"
#: The number of slots: one for each session of a batch, and one for the judge.
SLOTS = PARALLEL_SESSIONS + 1
#: How long a session or a judge waits before it looks again for a free slot, when other batches hold every slot.
SLOT_WAIT_SECONDS = 5.0
#: The log of the results, one line per call with a result.
RULE_TESTS_LOG = "rule-tests"
#: What the judge's prompt says each session of a pair read, and which session the judge cannot
#: name, in a test without a base commit.
_SIDES_WITHOUT_RULES = (
    "one session read the document with the rules, and the other session read the document without the rules",
    "the session that read the rules",
)
#: The same two texts in a test against a base commit.
_SIDES_AT_BASE = (
    "one session read the document as it stands, and the other session read the document at an earlier "
    "commit, which may state the rules in other words or not at all",
    "the session that read the document as it stands",
)

#: The two sides of a pair. In a test against a base commit, `with` reads the document as it stands
#: and `without` reads the document at the base commit.
type Side = Literal["with", "without"]
SIDES: tuple[Side, Side] = ("with", "without")


@dataclass(frozen=True, kw_only=True)
class RuleRequest:
    """The call of `yesmerge challenge rule`: the instruction document, the rules, the task file, the
    number of pairs, None for 2 pairs and a third only on SAME, whether the call runs the screen, and
    the base commit whose document the pairs compare with the document as it stands, or None to
    compare with the document without the rules."""

    document: Path
    rules: tuple[str, ...]
    task: Path
    pairs: int | None
    plain: bool
    base: str | None = None


@dataclass(frozen=True)
class RuleTexts:
    """What the sessions and the judge read: the rules, the task, the document on each side, and the
    base commit of the side `without`, or None when that side reads the document without the rules."""

    rules: tuple[str, ...]
    task: str
    documents: dict[Side, str]
    base: str | None = None


@dataclass
class SessionPlace:
    """Where the sessions run: the folder of the slots, the environment, the folder of logs, and the
    count of the runs that started."""

    slots: Path
    environment: dict[str, str]
    logs: Path
    started: int = 0

    def count(self, attempts: Sized) -> None:
        """Add the runs of `attempts` to the count."""
        self.started += len(attempts)


@dataclass(frozen=True)
class JudgeCall:
    """One run of a judge: its prompt, and the name of its folder of logs."""

    prompt: str
    logs_name: str


@dataclass(frozen=True)
class JudgedPair:
    """One pair after the judge: the judge's answer, the blind order and what the rules did."""

    answer: PairAnswer
    pair: BlindPair
    effect: Effect


@dataclass(frozen=True)
class RuleOutcome:
    """The end of a call: its exit status, the effect of each judged pair, and for the screen, in how
    many outputs a session broke each rule, and whether the call started no session because the
    document is the same at the base commit. Both tuples are empty when the call has no result."""

    exit_status: int
    effects: tuple[Effect, ...] = ()
    broken: tuple[int, ...] = ()
    same_document: bool = False

    @property
    def has_result(self) -> bool:
        """Whether the call judged a pair or the screen's outputs."""
        return bool(self.effects or self.broken)


class RuleTestLine(BaseModel):
    """The line of the log `rule-tests` for one call with a result. The log keeps the result after the
    worktree, and with it the folder of the session logs, goes away."""

    document: str
    rules: list[str]
    task_sha256: str
    plain: bool
    base: str | None
    effects: list[Effect]
    broken: list[int]
    sessions_started: int
    logs: str


def challenge_rule(request: RuleRequest) -> int:
    """Run the test of `request` as `rule_outcome` says, and exit with the outcome's exit status."""
    return rule_outcome(request).exit_status


def rule_outcome(request: RuleRequest) -> RuleOutcome:
    """Run the screen, or the pairs and the judge, and print the result, the sessions that started
    and the folder of the logs. A call with a result appends one line to the log `rule-tests`. Exit 1
    when the pacing rule refused a batch, a session failed, or the judge did. A call with a base
    commit whose document equals the document as it stands starts no session and exits 0."""
    if request.plain and request.base is not None:
        raise YesMergeError("--plain runs sessions without the document, so it takes no --base")
    request = _with_base_commit(request)
    texts = RuleTexts(rules=request.rules, task=_read(request.task), documents=_documents(request), base=request.base)
    if request.base is not None and texts.documents["with"].strip() == texts.documents["without"].strip():
        print(f"the document is the same at {request.base}, so no session starts")
        return RuleOutcome(exit_status=0, same_document=True)
    place = _session_place()
    outcome = _screen(place, texts) if request.plain else _pairs(place, texts, request.pairs)
    _log_result(request, texts, place, outcome)
    print(f"sessions started: {place.started}")
    print(f"the logs of the sessions and of the judge: {place.logs}")
    return outcome


def _with_base_commit(request: RuleRequest) -> RuleRequest:
    """`request` with its base named by the commit id, so that the log `rule-tests` keeps the commit
    after a branch or `HEAD` moves."""
    if request.base is None:
        return request
    timeout = load_machine_config().call_timeout_seconds
    return replace(request, base=git.commit_of(request.document.resolve().parent, request.base, timeout))


def _documents(request: RuleRequest) -> dict[Side, str]:
    """The document on each side of a pair: as it stands, and without the rules or at the base commit."""
    document = _read(request.document)
    if request.base is None:
        return {"with": document, "without": without_rules(document, request.rules)}
    timeout = load_machine_config().call_timeout_seconds
    top = git.top_folder(request.document.resolve().parent, timeout)
    path = request.document.resolve().relative_to(top).as_posix()
    return {"with": document, "without": git.file_at_ref(top, request.base, path, timeout)}


def _log_result(request: RuleRequest, texts: RuleTexts, place: SessionPlace, outcome: RuleOutcome) -> None:  # noqa: PLR0913
    """Append the line of a call with a result to the log `rule-tests`. A call without a result
    appends nothing. The function takes the task's text from `texts`, the text that the sessions
    read, and not from a second read of the task file, which needs the fourth parameter."""
    if not outcome.has_result:
        return
    line = RuleTestLine(
        document=str(request.document.resolve()),
        rules=list(request.rules),
        task_sha256=hashlib.sha256(texts.task.encode()).hexdigest(),
        plain=request.plain,
        base=request.base,
        effects=list(outcome.effects),
        broken=list(outcome.broken),
        sessions_started=place.started,
        logs=str(place.logs),
    )
    append_log_line(RULE_TESTS_LOG, datetime.now(UTC), "INFO", line)


def _read(path: Path) -> str:
    if not path.is_file():
        raise YesMergeError(f"{path} is no file")
    return path.read_text(encoding="utf-8")


def _session_place() -> SessionPlace:
    """The place of the sessions, with a new folder of logs in the checkout's git folder and the folder
    of the slots outside the checkout."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = git.top_folder(Path.cwd(), timeout)
    with project_database() as (_, project):
        environment = arm_environment(project)
    logs_root = git.git_folder(checkout, timeout) / LOGS_FOLDER_NAME
    logs_root.mkdir(parents=True, exist_ok=True)
    # The random end of the name keeps apart the logs of two runs that start in the same second.
    logs = Path(tempfile.mkdtemp(prefix=f"rule-{datetime.now(UTC):%Y%m%dT%H%M%S}-", dir=logs_root))
    slots = headless_runs.MATERIAL_ROOT / SLOTS_FOLDER_NAME
    slots.mkdir(parents=True, exist_ok=True)
    return SessionPlace(slots=slots, environment=environment, logs=logs)


@contextmanager
def held_slot(slots: Path) -> Generator[Path]:
    """Hold a slot of the folder `slots` that no other process or thread holds, and yield its folder,
    emptied. The lock file `slot-<k>.lock` beside the folder holds the slot until the `with` block of
    the caller ends. When every slot is held, wait and look again."""
    locks = [slots / f"slot-{number}.lock" for number in range(1, SLOTS + 1)]
    with held_lock(locks, SLOT_WAIT_SECONDS) as lock:
        folder = lock.path.with_suffix("")
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir()
        yield folder


def _refused_by_pacing() -> bool:
    """Whether the runner's pacing rule refuses a session on the model of `SESSION_ROLE` now. The
    function prints the reason of a refusal."""
    with project_database() as (connection, _):
        result = pacing_now(connection, load_machine_config().usage, MODEL_OF_ROLE[SESSION_ROLE], datetime.now(UTC))
    if result.refusal is not None:
        print(f"the pacing rule of the runner refuses the sessions: {result.refusal.reason}")
    return result.refusal is not None


def _pairs(place: SessionPlace, texts: RuleTexts, pairs: int | None) -> RuleOutcome:
    """Run the pairs and judge them, with a third pair after two SAME answers when the call named no
    number of pairs, and print the result line and the judge's reason for each pair. When the third
    pair fails, print the result of the first pairs and exit 1."""
    judged = _run_and_judge(place, texts, list(range(1, (pairs or FIRST_PAIRS) + 1)))
    if judged is None:
        return RuleOutcome(exit_status=1)
    exit_status = 0
    if pairs is None and all(one.effect == "same" for one in judged):
        third = _run_and_judge(place, texts, [FIRST_PAIRS + 1])
        if third is None:
            exit_status = 1
        else:
            judged += third
    _print_judged(judged, texts)
    return RuleOutcome(exit_status=exit_status, effects=tuple(one.effect for one in judged))


def _print_judged(judged: Sequence[JudgedPair], texts: RuleTexts) -> None:
    """Print the result line of the judged pairs, and the judge's reason for each pair."""
    effects: list[Effect] = [one.effect for one in judged]
    print(result_line(effects, len(texts.rules)) if texts.base is None else base_line(effects, texts.base))
    tested = "the rule" if texts.base is None else "the document as it stands"
    for one in judged:
        print(
            f"- pair {one.answer.number}, {tested} in output {output_with_rule(one.pair)}: "
            f"{one.effect} — {one.answer.reason}"
        )


def _run_and_judge(place: SessionPlace, texts: RuleTexts, numbers: list[int]) -> list[JudgedPair] | None:
    """Run the pairs of `numbers` and judge them in one run of the judge. None after a refusal of the
    pacing rule or a failure, which the function prints."""
    sessions = [(f"pair-{number}-{side}", texts.documents[side]) for number in numbers for side in SIDES]
    reports = _run_sessions(place, texts.task, sessions)
    if reports is None:
        return None
    outputs: list[dict[Side, str]] = [{side: reports[f"pair-{number}-{side}"] for side in SIDES} for number in numbers]
    blind = blind_pairs(numbers, random.Random())
    answers = _judge(
        place,
        JudgeCall(prompt=_judge_prompt(texts, outputs, blind), logs_name=f"judge-{numbers[0]}"),
        lambda report: read_answers(report, numbers),
    )
    if answers is None:
        return None
    return [
        JudgedPair(answer=answer, pair=pair, effect=effect(answer, pair))
        for answer, pair in zip(answers, blind, strict=True)
    ]


def _screen(place: SessionPlace, texts: RuleTexts) -> RuleOutcome:
    """Run the sessions of the screen without the document, judge each output against each rule, and
    print for each rule in how many outputs a session broke the rule, with the judge's reasons."""
    sessions = [(f"plain-{number}", None) for number in range(1, SCREEN_SESSIONS + 1)]
    reports = _run_sessions(place, texts.task, sessions)
    if reports is None:
        return RuleOutcome(exit_status=1)
    outputs = [reports[name] for name, _ in sessions]
    answers = _judge(
        place,
        JudgeCall(prompt=_screen_prompt(texts, outputs), logs_name="judge"),
        lambda report: read_screen_answers(report, len(outputs), len(texts.rules)),
    )
    if answers is None:
        return RuleOutcome(exit_status=1)
    broken: list[int] = []
    for number, rule in enumerate(texts.rules, start=1):
        of_rule = [answer for answer in answers if answer.rule == number]
        broken.append(broken_outputs(of_rule))
        print(f"rule {number}, {screen_line(of_rule)}: {rule}")
        for answer in of_rule:
            print(f"- output {answer.output}: {'follows' if answer.follows else 'breaks'} — {answer.reason}")
    return RuleOutcome(exit_status=0, broken=tuple(broken))


def _run_sessions(place: SessionPlace, task: str, sessions: Sequence[tuple[str, str | None]]) -> dict[str, str] | None:
    """Start each session of `sessions`, a name and the document of its output style or None for no
    document, in a slot of its own, after the pacing rule allowed the batch. Wait for all of them,
    and return the output of each session by its name. None when the pacing rule refused the batch or
    a session failed, which the function prints."""
    if _refused_by_pacing():
        return None

    def run_one(session: tuple[str, str | None]) -> list[Attempt[str]]:
        name, document = session
        with held_slot(place.slots) as folder:
            session_run = ChallengeRun(
                role=SESSION_ROLE,
                prompt=task,
                checkout=_session_folder(folder, document),
                environment=place.environment,
                logs=place.logs / name,
                purpose=RunPurpose(name=f"the rule-test session {name}"),
            )
            return run_until_answered(session_run, session_answer, run_session)

    with ThreadPoolExecutor(max_workers=PARALLEL_SESSIONS) as pool:
        attempts = list(pool.map(run_one, sessions))
    for tries in attempts:
        place.count(tries)
    failed = [attempt for tries in attempts if tries[-1].answer is None for attempt in tries]
    if failed:
        print(f"a session failed, and the judge does not run:\n{failures_text(failed)}")
        return None
    # After the check of `failed`, every session has an answer, and the test of None only narrows the type.
    answers = {name: tries[-1].answer for (name, _), tries in zip(sessions, attempts, strict=True)}
    return {name: answer for name, answer in answers.items() if answer is not None}


def session_answer(report: str) -> str:
    """The answer of a session of a pair or of the screen, from the `claude.ToolLessResult` of the
    result line that the session printed. A report that holds no such result, an empty answer, and an
    answer that Claude Code resumed after the output cap fail."""
    try:
        result = claude.ToolLessResult.model_validate_json(claude.result_line(report) or "")
    except ValidationError as error:
        raise ReportRefusedError("the report holds no JSON result of Claude Code") from error
    if result.num_turns > 1:
        raise ReportRefusedError(
            f"the answer reached the output cap of {SESSION_MAX_OUTPUT_TOKENS} tokens, and Claude Code resumed it "
            f"over {result.num_turns} turns, so the report holds only its last turn"
        )
    return whole_report(result.result)


def _judge[Answers](place: SessionPlace, call: JudgeCall, read: Callable[[str], Answers]) -> Answers | None:
    """Run the judge of `call` in a slot until `read` takes its answer lines, after the pacing rule
    allowed the judge. None when the pacing rule refused the judge or the judge failed, which the
    function prints."""
    if _refused_by_pacing():
        return None
    with held_slot(place.slots) as folder:
        judge = ChallengeRun(
            role=JUDGE_ROLE,
            prompt=call.prompt,
            checkout=folder,
            environment=place.environment,
            logs=place.logs / call.logs_name,
            purpose=RunPurpose(name=f"the rule-test judge {call.logs_name}"),
        )
        judged = run_until_answered(judge, read)
    place.count(judged)
    if judged[-1].answer is None:
        print(f"the judge failed:\n{failures_text(judged)}")
    return judged[-1].answer


def _session_folder(folder: Path, document: str | None) -> Path:
    """Write into the empty `folder` of one session `document` as the project output style that its
    settings choose, or nothing when `document` is None."""
    if document is None:
        return folder
    styles = folder / ".claude" / "output-styles"
    styles.mkdir(parents=True)
    front_matter = (
        f"---\nname: {STYLE_NAME}\ndescription: the document under test\nkeep-coding-instructions: true\n---\n\n"
    )
    (styles / f"{STYLE_NAME}.md").write_text(front_matter + document, encoding="utf-8")
    (folder / ".claude" / "settings.json").write_text(json.dumps({"outputStyle": STYLE_NAME}), encoding="utf-8")
    return folder


def run_session(started: ChallengeRun, log: Path) -> RunReport:
    """Start one session of a pair or of the screen in the checkout of `started`, at the effort of its
    role, with the project settings of the folder alone, no tools and the output cap
    `SESSION_MAX_OUTPUT_TOKENS`, wait for it, and return what it printed, as `run_headless` says."""
    model = MODEL_OF_ROLE[started.role]
    session = claude.HeadlessSession(
        session_id=str(uuid.uuid4()), model=model, effort=EFFORT_OF_ROLE[started.role], settings=None
    )
    headless = HeadlessCommand(
        model=model,
        session_id=session.session_id,
        argv=claude.headless_command(session, started.prompt),
        last_message=None,
        purpose=started.purpose,
    )
    capped = started.environment | {claude.MAX_OUTPUT_TOKENS_VARIABLE: str(SESSION_MAX_OUTPUT_TOKENS)}
    return run_headless(headless, started.checkout, capped, log)


def _rules_text(rules: Sequence[str]) -> str:
    return "\n".join(f"RULE {number}: {rule}" for number, rule in enumerate(rules, start=1))


def _judge_prompt(texts: RuleTexts, outputs: list[dict[Side, str]], blind: list[BlindPair]) -> str:
    """The prompt `challenger/rule_judge.md` with what each side read and the outputs of each pair in
    their blind order."""
    sides, hidden_side = _SIDES_WITHOUT_RULES if texts.base is None else _SIDES_AT_BASE
    shown: list[str] = []
    for pair, of_pair in zip(blind, outputs, strict=True):
        first, second = ("with", "without") if pair.rule_in_a else ("without", "with")
        shown.append(
            f"### Pair {pair.number}\n\n<output_A>\n{of_pair[first].strip()}\n</output_A>\n\n"
            f"<output_B>\n{of_pair[second].strip()}\n</output_B>\n"
        )
    return filled_prompt(
        "challenger/rule_judge.md",
        rules=_rules_text(texts.rules),
        task=texts.task.strip(),
        outputs="\n".join(shown),
        sides=sides,
        hidden_side=hidden_side,
    )


def _screen_prompt(texts: RuleTexts, outputs: list[str]) -> str:
    """The prompt `challenger/rule_screen_judge.md` with the rules and the numbered outputs."""
    shown = "\n".join(
        f"### Output {number}\n\n<output>\n{text.strip()}\n</output>\n" for number, text in enumerate(outputs, start=1)
    )
    return filled_prompt(
        "challenger/rule_screen_judge.md", rules=_rules_text(texts.rules), task=texts.task.strip(), outputs=shown
    )
