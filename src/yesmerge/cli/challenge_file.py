"""`yesmerge challenge file` and `yesmerge challenge close`: the challenger of one file, for the
worker of a direction issue. `yesmerge challenge choice`: the human's choice of a judge's list after
a run of designs with `--path`. The command acts on the project whose repository holds the current
folder, and the run reads the current folder's checkout."""

import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args

from yesmerge.cli import headless_runs
from yesmerge.cli.backlog import IssueClose, close_backlog_issue
from yesmerge.cli.backlog_line import startable_line
from yesmerge.cli.challenge import FAILED_RUNS, copy_evidence, review_text, skill_row_step
from yesmerge.cli.gate import new_run
from yesmerge.cli.headless_runs import (
    LOGS_FOLDER_NAME,
    ChallengeRun,
    arm_environment,
    failures_text,
    post_comment,
    print_missed_report,
    run_until_answered,
    store_failed_runs,
)
from yesmerge.cli.note import project_database
from yesmerge.config import load_machine_config
from yesmerge.domain.backlog import parse_body
from yesmerge.domain.direction import (
    DIRECTION_LABEL,
    FileAnswer,
    FileCase,
    PathHistory,
    answer_words,
    file_counts,
    names_path,
    pause_of,
    pull_requests_of_subjects,
    read_file_answer,
)
from yesmerge.domain.model_roles import ModelRole
from yesmerge.models import Project, YesMergeError
from yesmerge.models.challenges import (
    NO_ENTRY,
    Cause,
    Challenge,
    ChallengeKind,
    ChallengeSubject,
    ChosenEntry,
    FileSignal,
    NewChallenge,
    RankedChoice,
)
from yesmerge.models.github import IssueSummary, writer
from yesmerge.names import TOOL_NAME
from yesmerge.origins import git, github
from yesmerge.prompts import filled_prompt
from yesmerge.services.github_cache import BACKLOG_ISSUES
from yesmerge.store.challenges import (
    add_challenge,
    add_ranked_choice,
    challenges_of_path,
    is_ranked_judge,
    newest_ranked_judge,
    ranked_choice,
)
from yesmerge.store.tool_runs import RunPurpose

#: The role whose model runs the challenger of one file.
FILE_ROLE: ModelRole = "claude-strong"
#: How far back the material of a file reaches: the issues created and the pull requests merged.
MATERIAL_DAYS = 30
#: The kinds of the earlier reports that a material folder holds: the challengers' answers.
SHOWN_KINDS: frozenset[ChallengeKind] = frozenset({"pr", "file"})
#: The section of the `direction-check` skill whose table says what the session does on each answer of a file.
FILE_SECTION = "Act on the answer of the file"
#: The row of `FILE_SECTION` after two failed runs, which quotes the line that the command prints.
FAILED_RUNS_ROW = f"`{FAILED_RUNS}`"
#: The first cell of the row of `FILE_SECTION` for each cause of a `change`.
CHANGE_ROW_OF_CAUSE: dict[Cause, str] = {
    "code": "`change`, cause `code`",
    "requirement": "`change`, cause `requirement` or `design`",
    "design": "`change`, cause `requirement` or `design`",
}
#: The step of the row `keep` of `FILE_SECTION`, which the command prints with the number of the direction issue.
KEEP_STEP = 'close the direction issue with `yesmerge challenge close {issue} --note "<what the check concluded>"`'
_FILE_SIGNAL_OF_TEXT: dict[str, FileSignal] = {signal: signal for signal in get_args(FileSignal)}


def challenge_file(issue: int) -> int:
    """Write the file's material folder, run the challenger, store its answer and post its report on
    the issue. Print the answer, the cause and the fate of each waiting issue. Exit 1 after two
    failed runs, and after the prints when the report did not reach the issue in full."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = git.top_folder(Path.cwd(), timeout)
    with project_database() as (_, project):
        environment = arm_environment(project)
    case = file_case(project, issue, checkout, timeout)
    material = write_path_material(
        project,
        PathMaterial(history=case, waiting=case.waiting, hidden_report=None, name=f"file-{issue}"),
        checkout,
        timeout,
    )
    try:
        prompt = filled_prompt("challenger/file.md", path=case.path, counts=file_counts(case), material=material)
        logs = git.git_folder(checkout, timeout) / LOGS_FOLDER_NAME / f"file-{issue}"
        started = ChallengeRun(
            role=FILE_ROLE,
            prompt=prompt,
            checkout=checkout,
            environment=environment,
            logs=logs,
            purpose=RunPurpose(name=f"the challenger of issue #{issue}"),
        )
        attempts = run_until_answered(
            started, lambda report: read_file_answer(report, [waiting.number for waiting in case.waiting])
        )
    finally:
        shutil.rmtree(material)
    subject = ChallengeSubject(
        project_id=project.id,
        kind="file",
        work_item_id=None,
        signal=case.signal,
        path=case.path,
        issue=issue,
    )
    store_failed_runs(subject, attempts)
    last = attempts[-1]
    if last.answer is None:
        failures = failures_text(attempts)
        print(f"{FAILED_RUNS}\n{failures}")
        post_comment(
            project.repo,
            issue,
            f"**Challenger, two failed runs** · file `{case.path}` · answer none\n\n{failures}",
            timeout,
        )
        print(skill_row_step(FAILED_RUNS_ROW, FILE_SECTION))
        return 1
    answered = last.answer
    with project_database() as (connection, _):
        stored = add_challenge(
            connection,
            NewChallenge(
                **subject.model_dump(),
                model=last.run.model,
                session_id=last.run.session_id,
                answer=answered.answer,
                cause=answered.cause,
                outside_path=None,
                report=last.run.report,
                started_at=last.run.started_at,
                ended_at=last.run.ended_at,
                usage=last.run.usage,
            ),
        )
    header = f"**Challenger {stored.model}** · file `{case.path}` · {_answer_words(answered)}"
    posted = post_comment(project.repo, issue, f"{header}\n\n{stored.report.strip()}", timeout)
    _print_answer(stored, answered)
    print(next_step(issue, answered))
    if posted:
        return 0
    print_missed_report("the challenger", issue, stored.id)
    return 1


def close_check(issue: int, note: str, entry: ChosenEntry | None) -> int:
    """Record the human's choice of the newest judge's list of the issue, post the note, close the
    direction issue as completed, and close the open work item of its branch as `yesmerge backlog
    drop` does. An issue whose judge stored its ranked list needs `entry` or a recorded choice, and
    an `entry` that differs from a recorded choice is refused. Any other issue refuses `entry`."""
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (_, project):
        repo = project.repo
    if DIRECTION_LABEL not in github.issue(repo, issue, timeout).labels:
        raise YesMergeError(f"{repo}#{issue} is no direction issue; it carries no label {DIRECTION_LABEL}")
    with project_database() as (connection, _):
        judge = newest_ranked_judge(connection, project.id, issue)
        chosen = None if judge is None else ranked_choice(connection, judge.id)
    if judge is None:
        if entry is not None:
            raise YesMergeError(f"no judge ranked the designs of {repo}#{issue}; leave out --entry")
    elif chosen is None:
        if entry is None:
            raise YesMergeError(
                f"the judge's answer {judge.id} ranked the designs of {repo}#{issue}, and the human's choice is not "
                f"recorded; add --entry <the rank of the entry that the human chose>, or --entry {NO_ENTRY}"
            )
        _add_choice(judge.id, entry)
    elif entry is not None and entry.rank != chosen.rank:
        raise YesMergeError(f"the judge's answer {judge.id} holds the human's choice already: {chosen.words}")
    print(
        close_backlog_issue(
            repo, timeout, issue, IssueClose(reason="completed", comment=note, verb="closed", text=note)
        )
    )
    return 0


def record_choice(answer: int, entry: ChosenEntry) -> int:
    """Record the human's choice of the list of the judge's answer `answer`, for a run with `--path`,
    which has no direction issue to close. Any other answer, such as a judge's answer that stored no
    ranked list, is refused."""
    with project_database() as (connection, project):
        if not is_ranked_judge(connection, project.id, answer):
            raise YesMergeError(f"answer {answer} is no answer of a judge that stored its ranked list")
    _add_choice(answer, entry)
    return 0


def _add_choice(judge_id: int, entry: ChosenEntry) -> None:
    """Store the chosen entry of the judge's list now, and print it."""
    with project_database() as (connection, _):
        add_ranked_choice(connection, RankedChoice(judge_id=judge_id, rank=entry.rank, chosen_at=datetime.now(UTC)))
    print(f"recorded the human's choice of the judge's answer {judge_id}: {entry.words}")


def file_case(project: Project, issue: int, checkout: Path, timeout: float) -> FileCase:  # noqa: PLR0913
    """The file, the signal and the counts of the open direction issue `issue`. The waiting issues are
    those that the pause of the issue holds in the runner's backlog line. An issue without the
    label `direction`, a closed one, and one whose Source line names no signal on a file are refused."""
    found = github.issue(project.repo, issue, timeout)
    if DIRECTION_LABEL not in found.labels or found.state != "open":
        raise YesMergeError(f"{project.repo}#{issue} is no open direction issue")
    body = parse_body(found.body)
    signal = _FILE_SIGNAL_OF_TEXT.get(body.source or "")
    if len(body.paths) != 1 or signal is None or body.why is None:
        raise YesMergeError(
            f"{project.repo}#{issue} names no one file in its Where line, or no signal on a file in its Source line"
        )
    (path,) = body.paths
    with project_database() as (connection, _):
        run = new_run(connection, project, cached=False)
        line = startable_line(run, run.read(BACKLOG_ISSUES, "")).issues
    paused = pause_of(line, {path: issue}).waiting
    waiting = tuple(backlog for backlog in line if backlog.number in paused)
    file = checkout / path
    history = path_history(project, path, checkout, timeout)
    before = git.file_before(checkout, path, history.since, timeout)
    return FileCase(
        path=path,
        since=history.since,
        issues=history.issues,
        pull_requests=history.pull_requests,
        lines=len(file.read_text(encoding="utf-8").splitlines()) if file.is_file() else None,
        lines_before=None if before is None else len(before.splitlines()),
        signal=signal,
        signal_line=body.why,
        waiting=tuple(sorted(waiting, key=lambda backlog: backlog.number)),
    )


def path_history(project: Project, path: str, checkout: Path, timeout: float) -> PathHistory:  # noqa: PLR0913
    """The issues that name the path `path` and the pull requests that changed it, in the last
    `MATERIAL_DAYS` days. A direction issue is left out."""
    since = datetime.now(UTC) - timedelta(days=MATERIAL_DAYS)
    issues = tuple(
        listed
        for listed in github.issues_changed_since(project.repo, since, timeout)
        if listed.created_at >= since
        and DIRECTION_LABEL not in listed.labels
        and names_path(parse_body(listed.body).paths, path)
    )
    return PathHistory(
        path=path,
        since=since,
        issues=tuple(sorted(issues, key=lambda listed: listed.number)),
        pull_requests=tuple(pull_requests_of_subjects(git.subjects_of_file(checkout, path, since, timeout))),
    )


@dataclass(frozen=True)
class PathMaterial:
    """What the material folder that the challenger reads holds: the history of the path, the
    waiting issues however old, the earlier report that the runs may not read, and the name of the
    folder."""

    history: PathHistory
    waiting: tuple[IssueSummary, ...]
    hidden_report: int | None
    name: str


def write_path_material(project: Project, material: PathMaterial, checkout: Path, timeout: float) -> Path:  # noqa: PLR0913
    """Write the material folder of a path under `MATERIAL_ROOT`: the issues that name the path, the
    commits that changed it, the pull requests that changed it with their review comments, each issue,
    PR and comment with its writer, the earlier challengers' reports on
    the path and on those pull requests, and a copy of each evidence file. The caller removes the folder."""
    repo, history = project.repo, material.history
    folder = Path(tempfile.mkdtemp(prefix=f"{TOOL_NAME}-challenge-{material.name}-", dir=headless_runs.MATERIAL_ROOT))
    try:
        named = {listed.number: listed for listed in (*material.waiting, *history.issues)}
        issues = [
            f"# #{number} by {writer(named[number])}: {named[number].title}\n\n{named[number].body}\n"
            for number in sorted(named)
        ]
        (folder / "issues.md").write_text("\n".join(issues), encoding="utf-8")
        # A run whose commands are denied, such as an `agy` inventor, reads the git history only here.
        (folder / "commits.md").write_text(
            git.log_of_file(checkout, history.path, history.since, timeout), encoding="utf-8"
        )
        pulls = folder / "pull_requests"
        pulls.mkdir()
        for number in history.pull_requests:
            pull = github.pull_request(repo, number, timeout)
            comments = review_text(github.pull_request_comments(repo, number, timeout))
            (pulls / f"{number}.md").write_text(
                f"# Pull request #{number} by {writer(pull)}: {pull.title}\n\n{pull.body}\n\n{comments}",
                encoding="utf-8",
            )
        with project_database() as (connection, _):
            reports = challenges_of_path(connection, project.id, history.path, history.pull_requests)
        shown = [report for report in reports if report.kind in SHOWN_KINDS and report.id != material.hidden_report]
        (folder / "earlier_reports.md").write_text("\n".join(map(_report_text, shown)), encoding="utf-8")
        copy_evidence(project, checkout, folder)
    except BaseException:
        shutil.rmtree(folder)
        raise
    return folder


def _report_text(row: Challenge) -> str:
    on = f"PR work item {row.work_item_id}" if row.kind == "pr" else f"file `{row.path}`, direction issue #{row.issue}"
    answer = "none" if row.answer is None else answer_words(row.signal, row.answer)
    heading = f"## Report {row.id}: {row.kind} on {on}, signal `{row.signal}`, answer `{answer}`"
    return f"{heading}, ended {row.ended_at:%Y-%m-%d %H:%M} UTC\n\n{row.report.strip()}\n"


def _answer_words(answered: FileAnswer) -> str:
    return f"answer `{answered.answer}` · cause {answered.cause or 'none'}"


def _print_answer(stored: Challenge, answered: FileAnswer) -> None:
    minutes = (stored.ended_at - stored.started_at).total_seconds() / 60
    print(f"challenger {stored.model}, {minutes:.0f} minutes: {_answer_words(answered)}, answer {stored.id}")
    for number, fate in answered.fates.items():
        print(f"#{number}: {fate}")


def next_step(issue: int, answered: FileAnswer) -> str:
    """The step itself at `keep`, the one answer that names no cause, and at `change` the sentence that
    sends the session to the skill's row of the answer and its cause."""
    if answered.cause is None:
        return f"keep: {KEEP_STEP.format(issue=issue)}."
    return skill_row_step(CHANGE_ROW_OF_CAUSE[answered.cause], FILE_SECTION)
