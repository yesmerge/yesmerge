"""`yesmerge challenge`: the direction check of the direction-check spec. `pr` starts the challenger
of one pull request, acts on its answer, and measures the signal `same-cause` on the file
of the cause outside the pull request. `yesmerge review record` and `yesmerge complexity checkpoint`
run `pr` on each event of a signal that holds no answer. `yesmerge.cli.headless_runs` starts each run,
and retries a failed run once. `pr` starts a second pair of runs when each run of the first pair
exited with an error that a further run can cure. The command acts on the project whose repository holds the current
folder, and the run reads the current folder's checkout."""

import shutil
import tempfile
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from yesmerge.cli import headless_runs, tier
from yesmerge.cli.direction import measure_same_cause
from yesmerge.cli.direction_events import PullRequestCommits, PullRequestRecords, events_of_signal, unanswered_events
from yesmerge.cli.headless_runs import (
    LOGS_FOLDER_NAME,
    Attempt,
    ChallengeRun,
    RunReport,
    answered_attempts,
    arm_environment,
    failures_text,
    log_spent_tries,
    post_comment,
    print_missed_report,
    store_failed_runs,
)
from yesmerge.cli.note import project_database
from yesmerge.cli.work_items import work_item_of_pr
from yesmerge.config import load_machine_config
from yesmerge.domain.approvals import walked_issues
from yesmerge.domain.direction import (
    ANY_SIZE_ITEM,
    CONTRADICTION,
    EXIT_CAUSE_WORDS,
    HUMAN_ANSWERS,
    PROTECTED_CHANGE,
    SIGNALS_WITHOUT_EVENT,
    TRIGGER_OF_SIGNAL,
    ExitCause,
    ReportAnswer,
    SignalEvent,
    SignalOptions,
    answer_words,
    challenge_command,
    challenged_signal,
    event_name,
    exit_cause,
    is_answered,
    read_answer,
    run_name,
    stored_answer,
    verdict_text,
)
from yesmerge.domain.guard.paths import has_path_prefix
from yesmerge.domain.kinds import backlog_issue
from yesmerge.domain.model_roles import ModelRole
from yesmerge.domain.protected_paths import FileTexts
from yesmerge.domain.tiers import CHALLENGE_REASON_PREFIX, answer_reason_words
from yesmerge.models import Project, YesMergeError
from yesmerge.models.challenges import Answer, Challenge, ChallengeSubject, NewChallenge, PullRequestSignal, Signal
from yesmerge.models.complexity import AlarmNumbers
from yesmerge.models.github import (
    Issue,
    IssueReference,
    PullRequest,
    PullRequestComments,
    author_and_time,
    writer,
)
from yesmerge.models.tier_changes import CONTRADICTION_TRIGGER, LIST_ITEM_TRIGGER, Tier
from yesmerge.names import TOOL_NAME
from yesmerge.origins import git, github
from yesmerge.project import ProjectConfig, load_project_config
from yesmerge.prompts import filled_prompt
from yesmerge.store.challenges import add_challenge, challenges_of_work_item
from yesmerge.store.tool_runs import RunPurpose

#: The role whose model runs the challenger of one pull request.
PULL_REQUEST_ROLE: ModelRole = "claude-strong"
#: The prompt of the challenger of a pull request at every signal but `protected-change`.
PULL_REQUEST_PROMPT = "challenger/pull_request.md"
#: The prompt of the small-change check, the run at the signal `protected-change`.
PROTECTED_CHANGE_PROMPT = "challenger/protected_change.md"
#: The folder of the paragraph of each signal of `PULL_REQUEST_PROMPT`, one file per signal, such as
#: `escalation.md`. The code joins only the paragraph of the run's signal into the prompt.
SIGNAL_PARAGRAPHS = "challenger/signals"
#: What `yesmerge challenge pr` prints at `change, rewrite` when the report has no verdict heading.
NO_VERDICT = "the report has no verdict heading; read the comment"
#: The line above the verdict that `yesmerge challenge pr` prints at the stored answer `change-rewrite`:
#: `take the other choice` at the signal `contradiction`, and `change, rewrite` at every other signal.
CHOICE_HEADING, SUBJECT_HEADING = "the choice to take:", "the subject and its rule:"
#: What the implementer's `--reason` names at each signal without an event, as the prompt says it.
_REASON_SUBJECT: dict[PullRequestSignal, str] = {
    "failed-fixes": "the failure",
    CONTRADICTION: "the decision and the two choices",
}
#: The steps that the command prints on each answer of the small-change check, at the signal
#: `protected-change`. The paragraph **Demotion.** of the cycle standard holds the rule of `not small`.
SMALL_CHANGE_STEPS: dict[Answer, str] = {
    "keep": "small: continue the cycle.",
    "change": (
        f"not small: the command moved the PR to tier human on item {ANY_SIZE_ITEM}; act as the paragraph "
        "**Demotion.** of the cycle standard says."
    ),
}
#: The line after a demotion of the small-change check, which names the yes that the gate's check
#: `approval` takes.
SMALL_CHANGE_APPROVAL = (
    "the gate's check approval wants a yes on the PR that the human says after this answer, or a yes on an "
    f"issue above the PR that covers item {ANY_SIZE_ITEM}"
)
#: The skill whose tables say what the session does on each answer of a challenger.
NEXT_STEP_SKILL = "direction-check"
#: The section of `NEXT_STEP_SKILL` whose table says what the implementer does on each answer of a pull request.
NEXT_STEP_SECTION = "Act on the printed answer"
#: The step of the row `keep` of `NEXT_STEP_SECTION`, which the command prints in place of a pointer to the row.
KEEP_STEP = (
    "read the notes of the challenger's report under the heading `## Notes for the implementer`, "
    "act on each note by your own judgment, such as by a backlog issue, and continue the cycle"
)
#: The first words of the line that the command prints when the last two runs failed, a row of `NEXT_STEP_SECTION`.
FAILED_RUNS = "two runs of the challenger failed:"
#: The first words of the line that the command prints when every run exited with an error, such as
#: an API error, a row of `NEXT_STEP_SECTION`. Such runs leave the tier as it was.
EXITED_RUNS = "every run of the challenger exited with an error:"
#: How many pairs of runs the command starts while each run exits with the cause `error`. The second
#: pair replaces the call that the implementer made again by hand before the human. A
#: Cloudflare block and an expired login start no second pair, because a further run repeats them.
EXITED_PAIRS = 2
#: The folder of the logs of each later pair, such as `pair-2`, under the folder of the logs of the first pair.
PAIR_FOLDER = "pair-{pair}"
#: How long one run of the challenger takes, which a command prints before it waits for the run.
RUN_MINUTES = "1 to 5 minutes"
#: The folders of the material that hold each protected change at the merge base and at the head,
#: which `challenger/protected_change.md` names.
MERGE_BASE_FOLDER, HEAD_FOLDER = "merge_base", "head"


class SignalReadError(YesMergeError):
    """A failed read of the events of the signals on a pull request, such as a failed GitHub call."""


@dataclass(frozen=True, kw_only=True)
class PullRequestChallenge:
    """The call of `yesmerge challenge pr`: the pull request, the signal, at the signals `failed-fixes`
    and `contradiction` the implementer's reason, at the signal `escalation` the escalated finding,
    and at the signal `contradiction` the pull request of another session."""

    pr: int
    signal: Signal
    reason: str | None
    finding: int | None
    other: int | None = None


@dataclass(frozen=True)
class ChallengeCase:
    """What the command read before any run: the project and its config, the pull request, its work
    item, its tier, the event, the texts of the protected changes, the time limit of a call to git
    or GitHub, and the other pull request of a contradiction."""

    project: Project
    config: ProjectConfig
    pr: int
    work_item_id: int
    branch: str
    tier: Tier
    signal: PullRequestSignal
    event: SignalEvent | None
    #: The texts of each protected path that the event of the signal `protected-change` names, and
    #: none at any other signal.
    protected_texts: Mapping[str, FileTexts]
    timeout: float
    #: The pull request of another session that the signal `contradiction` names, and None at every
    #: other signal.
    other: PullRequest | None = None


def challenge_pr(request: PullRequestChallenge) -> int:
    """Find the event, start the run, act on the answer, and print what the command did. Exit 1 when no run answered, and after the acts when the report did not reach the
    pull request in full. When no run answered, a tier-auto pull request moves to tier human, unless
    every run exited with an error. An error outside the change, such as an API error, keeps the
    tier. The gate then prints the command again for an event without an answer. A later call can
    then run the challenger again."""
    options = SignalOptions(finding=request.finding, reason=request.reason, other=request.other)
    signal = challenged_signal(request.signal, options)
    with _pull_request_records(request.pr) as records:
        case = _case(records, request, signal)
        environment = arm_environment(records.project)
    checkout = records.checkout
    attempts = _attempts(case, request, checkout, environment)
    store_failed_runs(_subject(case), attempts)
    last = attempts[-1]
    if last.answer is not None:
        return _act(case, last.run, last.answer)
    cause = _exit_cause(attempts)
    failures = failures_text(attempts) + ("" if cause is None else f"\ncause: {EXIT_CAUSE_WORDS[cause]}")
    row = FAILED_RUNS if cause is None else EXITED_RUNS
    print(f"{row}\n{failures}")
    heading = f"**{_heading(case.signal)}, {len(attempts)} failed runs**"
    _comment(case, f"{heading} · {_event_words(case)} · answer none\n\n{failures}")
    if cause is not None:
        print(
            f"PR #{case.pr} keeps tier {case.tier}; after the human's ruling, {_command_again(case)} can run the challenger again"
        )
    else:
        _to_human(case, TRIGGER_OF_SIGNAL[case.signal], f"{len(attempts)} runs of {run_name(case.signal)} failed")
    print(next_step_of_row(row))
    return 1


def challenge_unanswered_events(pr: int, signals: Sequence[PullRequestSignal]) -> int:
    """Run `challenge_pr` on each event of the `signals` on the pull request that holds no answer, in
    the order of `signals`. Read the events again after each run, because an answer that moves the
    pull request to tier human ends the events that fire at tier auto alone. Exit 1 when one call of
    `challenge_pr` exits 1. A failed read of the events raises `SignalReadError`."""
    tried: set[tuple[PullRequestSignal, str]] = set()
    status = 0
    while (event := _next_unanswered_event(pr, signals, tried)) is not None:
        tried.add((event.signal, event.key))
        print(f"signal {event.signal} fired, and its event holds no answer: {event.line}")
        name = run_name(event.signal)
        print(
            f"  running {name} on {event_name(event)} as `yesmerge challenge pr` does; "
            f"the command waits for {name}'s answer, which takes {RUN_MINUTES}"
        )
        request = PullRequestChallenge(pr=pr, signal=event.signal, reason=None, finding=event.finding_id)
        status = max(status, challenge_pr(request))
    return status


def _next_unanswered_event(
    pr: int, signals: Sequence[PullRequestSignal], tried: set[tuple[PullRequestSignal, str]]
) -> SignalEvent | None:
    """The first event of the `signals` on the pull request that holds no answer and whose signal and
    key are not in `tried`. Two signals can share a key, such as `forecast` and `complexity` at one
    checkpoint."""
    try:
        with _pull_request_records(pr) as records:
            events = unanswered_events(records, signals)
    except YesMergeError as error:
        raise SignalReadError(str(error)) from error
    return next((event for event in events if (event.signal, event.key) not in tried), None)


@contextmanager
def _pull_request_records(pr: int) -> Generator[PullRequestRecords]:
    """The records of the pull request's work item, in the project whose repository holds the current
    folder, with the checkout of the current folder."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = git.top_folder(Path.cwd(), timeout)
    with project_database() as (connection, project):
        yield PullRequestRecords(
            connection, project, work_item_of_pr(connection, project, pr, timeout), checkout, timeout
        )


def _case(records: PullRequestRecords, request: PullRequestChallenge, signal: PullRequestSignal) -> ChallengeCase:
    """Find the event of the work item, and read the other pull request of a contradiction."""
    connection, item = records.connection, records.item
    answers = challenges_of_work_item(connection, item.id)
    event = None if signal in SIGNALS_WITHOUT_EVENT else _event(records, request, signal, answers)
    other = None if request.other is None else _other_pull_request(records, request.pr, request.other)
    changes = records.protected_changes if signal == PROTECTED_CHANGE else None
    return ChallengeCase(
        project=records.project,
        config=records.config,
        pr=request.pr,
        work_item_id=item.id,
        branch=item.branch,
        tier=tier.tier_state_of(connection, item).tier,
        signal=signal,
        event=event,
        protected_texts={} if changes is None else changes.texts,
        timeout=records.timeout,
        other=other,
    )


def _other_pull_request(records: PullRequestRecords, pr: int, other: int) -> PullRequest:
    """The pull request `other` of the records' repository, which a contradiction names beside `pr`.
    The pull request `pr` itself, a number under which the repository holds no pull request, such as
    an issue, and a pull request that closed without a merge, whose choice no code holds, are refused.
    A failed read of GitHub raises."""
    repo = records.project.repo
    if other == pr:
        raise YesMergeError(
            f"--other names PR #{pr} itself; name the PR of another session that makes the other choice"
        )
    try:
        pull = github.pull_request(repo, other, records.timeout)
    except github.PullRequestGoneError as error:
        raise YesMergeError(f"--other names #{other}, which is no PR of {repo}") from error
    if pull.state == "CLOSED":
        raise YesMergeError(f"--other names PR #{other}, which closed without a merge; name an open or a merged PR")
    return pull


def _event(  # noqa: PLR0913
    records: PullRequestRecords, request: PullRequestChallenge, signal: PullRequestSignal, answers: list[Challenge]
) -> SignalEvent:
    """The event that the call answers. A finding that names no event of the signal `escalation`,
    a signal that has not fired, and an event that already holds an answer are refused."""
    events = events_of_signal(records, signal)
    if request.finding is not None:
        events = [event for event in events if event.finding_id == request.finding]
        if not events:
            raise YesMergeError(
                f"finding {request.finding} names no event of the signal escalation on PR #{request.pr}"
            )
    if not events:
        raise YesMergeError(f"the signal {signal} has not fired on PR #{request.pr}")
    event = events[0]
    if is_answered(event, answers):
        raise YesMergeError(f"{event_name(event)} holds an answer already")
    return event


def _attempts(  # noqa: PLR0913
    case: ChallengeCase, request: PullRequestChallenge, checkout: Path, environment: dict[str, str]
) -> list[Attempt[ReportAnswer]]:
    """Start the run, and once more after a failed run. Start a further pair of runs while each run
    exited with the cause `error`, up to `EXITED_PAIRS` pairs. A failed start check of the agent CLI
    starts no further pair. When every run failed, write one line of spent retries to the log of tool
    runs."""
    material = write_material(case, checkout)
    try:
        prompt = pull_request_prompt(request, case, material)
        logs = git.git_folder(checkout, case.timeout) / LOGS_FOLDER_NAME / _log_name(request)
        started = ChallengeRun(
            role=PULL_REQUEST_ROLE,
            prompt=prompt,
            checkout=checkout,
            environment=environment,
            logs=logs,
            purpose=RunPurpose(name="the challenger", pr=request.pr),
        )
        attempts: list[Attempt[ReportAnswer]] = []
        for pair in range(1, EXITED_PAIRS + 1):
            if pair > 1:
                print(f"each run exited with an error; the command starts the challenger again, pair {pair}")
                started = replace(started, logs=logs / PAIR_FOLDER.format(pair=pair))
            attempts += answered_attempts(started, lambda report: read_answer(report, case.signal, checkout))
            if attempts[-1].run.start_failed or _exit_cause(attempts) != "error":
                break
        log_spent_tries(started.purpose, attempts)
        return attempts
    finally:
        shutil.rmtree(material)


def _exit_cause(attempts: Sequence[Attempt[ReportAnswer]]) -> ExitCause | None:
    """The cause that the output of any run names when each run exited with an error, such as an API
    error, which says nothing of the change, and None when a run exited 0. The cause is `killed` when
    YesMerge killed the last run at a limit."""
    if any(attempt.run.exit_status == 0 for attempt in attempts):
        return None
    if attempts[-1].run.stopped is not None:
        return "killed"
    return exit_cause("\n".join(attempt.run.report for attempt in attempts))


def _subject(case: ChallengeCase) -> ChallengeSubject:
    """The work item, the signal and the event that each run of the challenger of the case answers."""
    return ChallengeSubject(
        project_id=case.project.id,
        kind="pr",
        work_item_id=case.work_item_id,
        signal=case.signal,
        event_key=None if case.event is None else case.event.key,
        path=None,
        issue=None,
    )


def _act(case: ChallengeCase, run: RunReport, answered: ReportAnswer) -> int:
    """Store the answer, post the report and act on the answer. When the report did not reach the
    pull request in full, print the command that reads the stored report before the acts, and exit 1
    after them, since the human then misses some or all of the report."""
    score = None if case.event is None else case.event.score
    answer = stored_answer(case.signal, answered.answer, score)
    with project_database() as (connection, _):
        stored = add_challenge(
            connection,
            NewChallenge(
                **_subject(case).model_dump(),
                model=run.model,
                session_id=run.session_id,
                answer=answer,
                cause=answered.cause,
                outside_path=answered.outside_path,
                report=run.report,
                started_at=run.started_at,
                ended_at=run.ended_at,
                usage=run.usage,
            ),
        )
    words = answer_words(case.signal, answered.answer)
    header = f"**{_heading(case.signal)} {run.model}** · {_event_words(case)} · answer `{words}`"
    posted = _comment(case, f"{header}\n\n{run.report.strip()}")
    if not posted:
        print_missed_report(run_name(case.signal), case.pr, stored.id)
    minutes = (run.ended_at - run.started_at).total_seconds() / 60
    item = f", list item {ANY_SIZE_ITEM}" if case.signal == PROTECTED_CHANGE and answer in HUMAN_ANSWERS else ""
    print(f"{run_name(case.signal)} {run.model}, {minutes:.0f} minutes: {words}{item}, answer {stored.id}")
    if answer != answered.answer:
        print(f"the signal {case.signal} stores the answer {answer}")
    _print_outside(answered, case.project)
    if answered.outside_path is not None:
        _measure_same_cause(case, answered.outside_path)
    if answer in HUMAN_ANSWERS or case.signal == CONTRADICTION:
        _demote_on_answer(case, answer, stored.id)
    if answer == "change-rewrite":
        verdict = verdict_text(run.report)
        heading = CHOICE_HEADING if case.signal == CONTRADICTION else SUBJECT_HEADING
        print(f"{heading}\n{NO_VERDICT if verdict is None else verdict}")
    print(next_step(case.signal, answer))
    return 0 if posted else 1


def _demote_on_answer(case: ChallengeCase, answer: Answer, answer_id: int) -> None:
    """Move a tier-auto pull request to tier human on the stored answer `answer_id`, with the trigger
    of `_demotion_trigger`, and print the yes that the gate's check `approval` then takes. An answer
    of the signal `contradiction` other than `ask the human` takes no yes said after the answer. Such
    an answer moves the tier only while `[tiers.human] contradictions` is at `human`, and the PR then
    takes the yes of a tier-human PR."""
    _to_human(case, _demotion_trigger(case.signal, answer), answer_reason_words(case.signal, answer, answer_id))
    if case.signal == PROTECTED_CHANGE:
        print(SMALL_CHANGE_APPROVAL)
    elif answer in HUMAN_ANSWERS:
        print("the gate's check approval wants a yes that the human says after this answer")


def _demotion_trigger(signal: PullRequestSignal, answer: Answer) -> str:
    """The trigger of a move on the stored `answer` at `signal`. The `not small` of the small-change
    check demotes with the trigger `list-item` on `ANY_SIZE_ITEM`, so that a yes on an issue that
    covers the item covers the pull request. At the signal `contradiction`, `ask the human` demotes
    with the trigger `list-item` on the item of the disagreements. Each other answer there moves with
    the trigger `contradiction`, which `tier.move` keeps at `auto` of the switch
    `[tiers.human] contradictions`. Every other answer demotes with the trigger of the signal."""
    if signal == PROTECTED_CHANGE or (signal == CONTRADICTION and answer in HUMAN_ANSWERS):
        return LIST_ITEM_TRIGGER
    return CONTRADICTION_TRIGGER if signal == CONTRADICTION else TRIGGER_OF_SIGNAL[signal]


def next_step(signal: PullRequestSignal, answer: Answer) -> str:
    """At the signal `protected-change`, the step of `SMALL_CHANGE_STEPS`. At the signal
    `contradiction`, the sentence that sends the implementer to the skill's row of the answer. At every
    other signal, the step itself at `keep`, and at every other answer that sentence."""
    if signal == PROTECTED_CHANGE:
        return SMALL_CHANGE_STEPS[answer]
    if answer == "keep" and signal != CONTRADICTION:
        return f"keep: {KEEP_STEP}."
    return next_step_of_row(answer_words(signal, answer))


def next_step_of_row(row: str) -> str:
    """The sentence that sends the implementer to the row of `NEXT_STEP_SECTION` whose first cell quotes `row`."""
    return skill_row_step(f"`{row}`", NEXT_STEP_SECTION)


def skill_row_step(row: str, section: str) -> str:
    """The sentence that sends the session to the row of `section` of `NEXT_STEP_SKILL` whose first cell is `row`."""
    return f"Invoke the `{NEXT_STEP_SKILL}` skill, and act on the row {row} of *{section}*."


def _measure_same_cause(case: ChallengeCase, outside_path: str) -> None:
    """Measure the signal `same-cause` on the cause outside the pull request, and print what the measure did."""
    with project_database() as (connection, _):
        measured = measure_same_cause(connection, case.project, outside_path, case.timeout)
    if measured is not None:
        print(measured)


def _print_outside(answered: ReportAnswer, project: Project) -> None:
    """Print the cause outside the pull request that the report names."""
    if answered.outside_path is not None:
        print(f"cause outside this pull request: {answered.outside_path}")
        protected_paths = load_project_config(project.primary_checkout).process_document_paths
        if has_path_prefix(answered.outside_path, protected_paths):
            print(
                "the cause is a process document: file one backlog issue on it with "
                "`yesmerge backlog file`, unless an open issue names the same cause"
            )


def _to_human(case: ChallengeCase, trigger: str, reason: str) -> None:
    """Move a tier-auto pull request to tier human with `trigger`. A tier-human pull request keeps its tier."""
    if case.tier == "human":
        print(f"PR #{case.pr} is tier human already and keeps its tier")
        return
    tier.move(tier.TierMove("demote", case.pr, "human", trigger, f"{CHALLENGE_REASON_PREFIX}{reason}"))


def _heading(signal: PullRequestSignal) -> str:
    """The name of the run at the start of a comment on the pull request, such as "The small-change check"."""
    return run_name(signal).capitalize()


def _comment(case: ChallengeCase, body: str) -> bool:
    return post_comment(case.project.repo, case.pr, body, case.timeout)


def _event_words(case: ChallengeCase) -> str:
    words = f"signal `{case.signal}`"
    return words if case.event is None else f"{words} · {event_name(case.event)}"


def _command_again(case: ChallengeCase) -> str:
    """The command that runs the challenger on the event again. A signal of `SIGNALS_WITHOUT_EVENT`
    has no event, so there the same command with its reason runs the challenger again."""
    if case.event is None:
        return "the same command"
    return f"`{challenge_command(case.pr, case.signal, case.event.finding_id)}`"


def _log_name(request: PullRequestChallenge) -> str:
    finding = "" if request.finding is None else f"-finding-{request.finding}"
    other = "" if request.other is None else f"-other-{request.other}"
    return f"pr-{request.pr}-{request.signal}{finding}{other}"


def pull_request_prompt(request: PullRequestChallenge, case: ChallengeCase, material: Path) -> str:
    """The prompt of the challenger of a pull request with its slots filled: `challenger/protected_change.md`
    at the signal `protected-change`, and `challenger/pull_request.md` at every other signal, with only the
    paragraph of the run's signal from `SIGNAL_PARAGRAPHS`. Only the signals of `SIGNALS_WITHOUT_EVENT` have no
    event, and there the implementer's reason takes the place of the event's line."""
    event = case.event
    event_text = (
        f"The signal `{request.signal}` has no recorded event. The session that wrote the change gave this "
        f"reason, which names {_REASON_SUBJECT[case.signal]}: {request.reason}"
        if event is None
        else f"The event: {event.line}."
    )
    values = config_values(case.config)
    slots = {"pr": request.pr, "signal": request.signal, "event": event_text, "material": material, **values}
    if request.signal == PROTECTED_CHANGE:
        return filled_prompt(PROTECTED_CHANGE_PROMPT, **slots)
    paragraph = filled_prompt(f"{SIGNAL_PARAGRAPHS}/{request.signal}.md", **values).strip()
    return filled_prompt(PULL_REQUEST_PROMPT, **slots, signal_answers=paragraph)


def config_values(config: ProjectConfig) -> dict[str, str]:
    """The values of `yesmerge.toml` that the prompts of the challenger of a pull request name, so
    that the run does not read them."""
    folders = (config.project.specs_dir, config.project.plans_dir)
    return {
        "forecast_overrun_multiple": f"{config.tiers.forecast_overrun_multiple:g}",
        "auto_max_cognitive_delta": str(config.tiers.auto_max_cognitive_delta),
        "review_fix_ratio": f"{(config.complexity or AlarmNumbers()).review_fix_ratio:g}",
        "plan_folders": ", ".join(f"`{folder.as_posix()}`" for folder in folders if folder is not None),
        "protected_paths": ", ".join(f"`{path}`" for path in config.process_document_paths),
        "small_change_max_growth_bytes": str(config.tiers.small_change_max_growth_bytes),
    }


def write_material(case: ChallengeCase, checkout: Path) -> Path:
    """Write the material folder of a pull request under `MATERIAL_ROOT`: the requirement, the diff,
    the review comments, the texts of the protected changes, a copy of each evidence file of
    `checkout`, and the files of a contradiction. The caller removes the folder."""
    repo = case.project.repo
    folder = Path(tempfile.mkdtemp(prefix=f"{TOOL_NAME}-challenge-pr-{case.pr}-", dir=headless_runs.MATERIAL_ROOT))
    try:
        (folder / "requirement.md").write_text(requirement(case), encoding="utf-8")
        (folder / "diff.patch").write_text(pull_request_diff(case, case.pr), encoding="utf-8")
        if case.other is not None:
            write_contradiction(case, case.other, folder)
        (folder / "review.md").write_text(
            review_text(github.pull_request_comments(repo, case.pr, case.timeout)), encoding="utf-8"
        )
        write_protected_texts(case.protected_texts, folder)
        copy_evidence(case.project, checkout, folder)
    except BaseException:
        shutil.rmtree(folder)
        raise
    return folder


def pull_request_diff(case: ChallengeCase, number: int) -> str:
    """The diff of pull request `number` of the case's repository from GitHub. When GitHub refuses a
    diff this large, the diff from the primary checkout: of an open pull request, between the merge
    base with the base branch and the head that GitHub gives, and of a merged pull request, between
    the first parent of its merge commit and the merge commit. The base branch holds the head of a
    merged pull request, so the merge base with the base branch is that head itself."""
    repo, timeout, checkout = case.project.repo, case.timeout, case.project.primary_checkout
    try:
        return github.diff(repo, number, timeout)
    except github.DiffTooLargeError:
        pull = github.pull_request(repo, number, timeout)
        if pull.merge_sha is not None:
            return PullRequestCommits(checkout, number, f"{pull.merge_sha}^1", pull.merge_sha, timeout).diff()
        base = github.compare(repo, pull.base_branch, pull.head_sha, timeout).merge_base
        return PullRequestCommits(checkout, number, base, pull.head_sha, timeout).diff()


def write_contradiction(case: ChallengeCase, other: PullRequest, folder: Path) -> None:
    """Write the files of a contradiction into the material folder `folder`: `pull_request.md`, the
    title and the body of the case's pull request, which can record a choice under **Decisions I
    made** on a backlog branch too, and `other.md` and `other.patch`, the text and the diff of the
    other pull request."""
    pull = github.pull_request(case.project.repo, case.pr, case.timeout)
    (folder / "pull_request.md").write_text(pull_request_text(pull), encoding="utf-8")
    (folder / "other.md").write_text(other_text(other), encoding="utf-8")
    (folder / "other.patch").write_text(pull_request_diff(case, other.number), encoding="utf-8")


def pull_request_text(pull: PullRequest) -> str:
    """The number, the writer, the title and the body of a pull request, as the material holds them."""
    return f"# Pull request #{pull.number} by {writer(pull)}: {pull.title}\n\n{pull.body}\n"


def other_text(other: PullRequest) -> str:
    """The other pull request of a contradiction as `other.md` holds it: the text of
    `pull_request_text`, with its state, open or its merge time, below the heading."""
    state = "open" if other.merged_at is None else f"merged at {other.merged_at:%Y-%m-%d %H:%M} UTC"
    heading, body = pull_request_text(other).split("\n\n", 1)
    return f"{heading}\n\nState: {state}\n\n{body}"


def write_protected_texts(texts: Mapping[str, FileTexts], folder: Path) -> None:
    """Write the text of each protected path at the merge base under `MERGE_BASE_FOLDER` of the
    material folder `folder`, and its text at the head under `HEAD_FOLDER`, each at its path."""
    for path, text in texts.items():
        for name, version in ((MERGE_BASE_FOLDER, text.before), (HEAD_FOLDER, text.after)):
            file = folder / name / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(version, encoding="utf-8")


def copy_evidence(project: Project, checkout: Path, folder: Path) -> None:
    """Copy each file of `[direction] evidence` in `checkout` into the folder `evidence/` of the
    material folder `folder`. Raise `YesMergeError` when an evidence file is missing, and when two
    evidence files share a file name."""
    evidence = folder / "evidence"
    evidence.mkdir()
    for name in load_project_config(project.primary_checkout).direction.evidence:
        source, copy = checkout / name, evidence / Path(name).name
        if not source.is_file():
            raise YesMergeError(f"the evidence file {source} of [direction] evidence does not exist")
        if copy.exists():
            raise YesMergeError(f"two files of [direction] evidence share the file name {copy.name}")
        shutil.copy(source, copy)


def requirement(case: ChallengeCase) -> str:
    """What the pull request must do: the issues of a `backlog/<n>` branch as `backlog_requirement`
    gives them, or else the writer, the title and the body of the pull request."""
    repo = case.project.repo
    number = backlog_issue(case.branch)
    if number is not None:
        return backlog_requirement(case, IssueReference(repo=repo, number=number))
    return pull_request_text(github.pull_request(repo, case.pr, case.timeout))


def backlog_requirement(case: ChallengeCase, start: IssueReference) -> str:
    """The writer, the title and the body of backlog issue `start` and of each issue above it up to the
    top, nearest first, in any repository. A task that `yesmerge backlog split` filed holds its goal in its parent
    issue. The sandbox of the challenger refuses `gh`, so the challenger reads the goal only here."""
    issues: dict[IssueReference, Issue] = {}

    def read(reference: IssueReference) -> Issue:
        issues[reference] = github.issue(reference.repo, reference.number, case.timeout)
        return issues[reference]

    walked = walked_issues(start, read, None)
    return "\n".join(
        f"# {'Backlog' if reference == start else 'Parent'} issue {reference.name_in(start.repo)} "
        f"by {writer(issues[reference])}: "
        f"{issues[reference].title}\n\n{issues[reference].body}\n"
        for reference in walked
    )


def review_text(comments: PullRequestComments) -> str:
    """The review comments on the diff and the comments of the conversation, oldest first."""
    on_diff = [
        f"### {comment.path}:{comment.line or 'file'}, comment {comment.id}"
        + ("" if comment.in_reply_to_id is None else f", a reply to comment {comment.in_reply_to_id}")
        + f", {author_and_time(comment)}\n\n{comment.body}\n"
        for comment in comments.on_diff
    ]
    conversation = [
        f"### Conversation comment {comment.id}, {author_and_time(comment)}\n\n{comment.body}\n"
        for comment in comments.conversation
    ]
    return "\n".join(["## Comments on the diff\n", *on_diff, "## The conversation\n", *conversation])
