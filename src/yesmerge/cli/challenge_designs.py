"""`yesmerge challenge designs`: the inventors and the judge.
One inventor of each seat of `[direction] inventors` reviews one path alone and proposes designs of
other kinds. The judge checks the facts of their reports and of the challenger's report, and ranks
every option and design. The judge's report ends with its ranked list as data, which the command
stores in the tables of the ranked list. With `--challenge`, for the first `SHADOW_CASES` cases, a
shadow run does the jobs of the inventor and of the judge in one run, and the command stores its
ranked list beside the judge's, shown to no one. The command acts on the project whose repository
holds the current folder, and each run reads the current folder's checkout."""

import random
import shutil
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from yesmerge.cli.challenge_file import PathMaterial, file_case, path_history, write_path_material
from yesmerge.cli.headless_runs import (
    DESIGNS_HIDDEN_TABLES,
    LOGS_FOLDER_NAME,
    Attempt,
    ChallengeRun,
    RunReport,
    blind_arm_environment,
    failures_text,
    post_comment,
    print_missed_report,
    run_until_answered,
    store_failed_runs,
)
from yesmerge.cli.note import project_database
from yesmerge.cli.usage import attribute_transcripts
from yesmerge.config import load_machine_config
from yesmerge.domain.direction import ReportRefusedError, file_counts, path_counts
from yesmerge.domain.later_reviewer import LaterReviewer, later_reviewer
from yesmerge.domain.model_roles import ModelRole
from yesmerge.domain.ranked_list import JudgeReport, read_judge_report, read_shadow_report
from yesmerge.domain.vendors import VENDORS
from yesmerge.models import Project, YesMergeError
from yesmerge.models.challenges import Challenge, ChallengeSubject, NewChallenge, NewShadowRanking, ShadowEntry
from yesmerge.models.reviews import Vendor
from yesmerge.origins import agent_clis, git
from yesmerge.project import load_project_config
from yesmerge.prompts import filled_prompt
from yesmerge.store.challenges import (
    add_challenge,
    add_judge,
    add_shadow_ranking,
    challenge_of_id,
    newest_ranked_judge,
    shadow_ranking_count,
)
from yesmerge.store.tool_runs import RunPurpose
from yesmerge.store.usage import attributions_of_sessions, newest_sample

#: The role of the judge: the strongest Claude role, so that the judge checks the facts of the Claude inventor
#: on the inventor's own model. The judge also runs on another model than a Claude challenger.
JUDGE_ROLE: ModelRole = "claude-strongest"
#: The names of the reports that the judge reads, in the order of their files: one per inventor seat
#: of the vendors of `Vendor`, and the challenger's.
REPORT_LETTERS = "ABCD"
#: The folder of the run's logs that holds the judge's and each inventor's report of a run with `--path`.
REPORTS_FOLDER = "reports"
#: How many cases of `--challenge` get a shadow run, counted over every project of the database. The
#: shadow run on `JUDGE_ROLE` reads the challenger's report and the material, and gives a ranked list.
#: Its first entry waits beside the judge's, so that a later session can compare both with the human's
#: choice, and decide whether one run can replace the inventors and the judge.
SHADOW_CASES = 6
#: The file of the shadow run's material folder that holds the challenger's report.
CHALLENGER_REPORT_FILE = "challenger_report.md"
#: The kinds of the rows that the command stores.
type DesignsKind = Literal["inventor", "judge"]


@dataclass(frozen=True, kw_only=True)
class DesignsRequest:
    """The call of `yesmerge challenge designs`: the answer of a challenger, or the path that the
    human named. The call names one of the two."""

    challenge: int | None
    path: str | None


@dataclass(frozen=True)
class DesignsCase:
    """What the command read before any run: the project, the challenger's row, the counts of the
    prompts, and what the material folder holds."""

    project: Project
    challenger: Challenge | None
    counts: str
    material: PathMaterial


@dataclass(frozen=True)
class RunPlace:
    """Where each run of the command starts: the checkout, the environment and the folder of logs.
    `time_limit_seconds` is the time limit of each run."""

    checkout: Path
    environment: dict[str, str]
    logs: Path
    time_limit_seconds: float


@dataclass(frozen=True)
class NamedReport:
    """A report that the judge reads under its letter, and the stored row of the run that wrote it:
    an inventor's row, or the challenger's row."""

    letter: str
    row: Challenge

    @property
    def author(self) -> str:
        """Who wrote the report, for the key of the reports under the judge's report."""
        role = "inventor" if self.row.kind == "inventor" else "challenger"
        return f"{role} {self.row.model}, answer {self.row.id}"


@dataclass(frozen=True)
class Judged:
    """The reports under their letters, the judge's run and what its report says. Also every run that
    started, the failed ones included."""

    named: list[NamedReport]
    judge: RunReport
    judge_report: JudgeReport
    every_run: list[RunReport]


def challenge_designs(request: DesignsRequest) -> int:
    """Run the inventors, then the judge, then post the judge's report and each inventor's report.
    Run the shadow run beside them, and store its answer after the posts. Exit 1 when every inventor
    failed, when the judge did, or when the post of a report failed. The shadow run changes no exit."""
    machine = load_machine_config()
    timeout = machine.call_timeout_seconds
    checkout = git.top_folder(Path.cwd(), timeout)
    with project_database() as (connection, project):
        environment = blind_arm_environment(project, DESIGNS_HIDDEN_TABLES)
        challenger = None if request.challenge is None else challenge_of_id(connection, project.id, request.challenge)
        codex = later_reviewer(newest_sample(connection, "codex"), datetime.now(UTC), machine.usage)
    seats = _seats_on_the_path(load_project_config(project.primary_checkout).direction.inventors, environment)
    roles = _inventor_roles(seats, codex)
    case = _case(project, challenger, request.path, checkout, timeout)
    logs_root = git.git_folder(checkout, timeout) / LOGS_FOLDER_NAME
    logs_root.mkdir(parents=True, exist_ok=True)
    # The random end of the name keeps apart the logs of two runs that start in the same second.
    logs = Path(tempfile.mkdtemp(prefix=f"designs-{datetime.now(UTC):%Y%m%dT%H%M%S}-", dir=logs_root))
    place = RunPlace(
        checkout=checkout, environment=environment, logs=logs, time_limit_seconds=machine.design_run_timeout_seconds()
    )
    material = write_path_material(project, case.material, checkout, timeout)
    try:
        shadow_run = _shadow_run(case, material, place)
        with ThreadPoolExecutor(max_workers=1) as pool:
            shadow = None if shadow_run is None else pool.submit(shadow_run)
            judged = _invent_and_judge(case, roles, material, place)
    finally:
        shutil.rmtree(material)
    if judged is None:
        return 1
    published = _publish(case, judged, logs / REPORTS_FOLDER, timeout)
    if shadow is not None:
        _store_shadow(case, shadow.result())
    return 0 if published else 1


def _shadow_run(case: DesignsCase, material: Path, place: RunPlace) -> Callable[[], list[Attempt[ShadowEntry]]] | None:
    """The shadow run of the case, on a copy of `material` that holds the challenger's report and no
    inventor's report. The copy leaves when the run ends. None for a case without a challenger, and
    once `SHADOW_CASES` shadow runs answered."""
    challenger = case.challenger
    if challenger is None:
        return None
    with project_database() as (connection, _):
        if shadow_ranking_count(connection) >= SHADOW_CASES:
            return None
    copy = Path(tempfile.mkdtemp(prefix=f"{material.name}-shadow-", dir=material.parent))
    shutil.copytree(material, copy, dirs_exist_ok=True)
    (copy / CHALLENGER_REPORT_FILE).write_text(challenger.report, encoding="utf-8")
    prompt = filled_prompt("challenger/shadow.md", path=case.material.history.path, counts=case.counts, material=copy)
    started = _challenge_run(place, JUDGE_ROLE, prompt, "shadow")

    def shadow() -> list[Attempt[ShadowEntry]]:
        try:
            return run_until_answered(started, read_shadow_report)
        finally:
            shutil.rmtree(copy)

    return shadow


def _store_shadow(case: DesignsCase, attempts: list[Attempt[ShadowEntry]]) -> None:
    """Store the shadow run's answer beside the judge's row that the command stored for the case, and
    print the judge's answer but nothing of the shadow run's report. Print why a failed shadow run
    failed."""
    run, first = attempts[-1].run, attempts[-1].answer
    if first is None:
        print(f"the shadow run failed, and the command stores no shadow ranking:\n{failures_text(attempts)}")
        return
    assert case.challenger is not None, "only a case with a challenger starts the shadow run"
    with project_database() as (connection, project):
        judge = newest_ranked_judge(connection, project.id, _direction_issue(case.challenger))
        assert judge is not None, "the command stored the judge's row before the shadow run's"
        shadow = NewShadowRanking(
            judge_id=judge.id,
            model=run.model,
            session_id=run.session_id,
            report=run.report,
            first_title=first.title,
            first_kind=first.kind,
            usage=run.usage,
            started_at=run.started_at,
            ended_at=run.ended_at,
        )
        add_shadow_ranking(connection, shadow)
    print(f"the shadow run's ranked list waits, unread, beside the judge's answer {judge.id}")


def _seats_on_the_path(seats: list[Vendor], environment: Mapping[str, str]) -> list[Vendor]:
    """The vendors of `seats` whose agent CLI the PATH of `environment` finds, such as no Codex seat on
    a machine without `codex`. The command then starts no inventor that fails its start check."""
    found: list[Vendor] = []
    for vendor in seats:
        program = VENDORS[vendor].program
        if agent_clis.on_the_path(program, environment):
            found.append(vendor)
        else:
            print(f"the command leaves out the {vendor} inventor, because its agent CLI `{program}` is not on the PATH")
    return found


def _inventor_roles(seats: list[Vendor], codex: LaterReviewer) -> list[ModelRole]:
    """The inventor role of each vendor of `seats`. The Codex seat is left out while the later
    reviewer is the Claude model, because the Codex week is then at or over its lower line, or the
    Codex five-hour window is at its ceiling. Raises when no seat is left."""
    if "codex" in seats and codex.vendor != "codex":
        print(f"the Codex inventor is left out, because {codex.reason}")
        seats = [vendor for vendor in seats if vendor != "codex"]
    if not seats:
        raise YesMergeError("no inventor seat of `[direction] inventors` can run, so no inventor starts")
    return [VENDORS[vendor].inventor_role for vendor in seats]


def _invent_and_judge(case: DesignsCase, roles: list[ModelRole], material: Path, place: RunPlace) -> Judged | None:  # noqa: PLR0913
    """Start the inventors, store each one that answered, write the reports into `material`, and
    start the judge. Store and print the failed runs. None when every inventor failed, or the judge
    did."""
    inventors = _invent(case, roles, material, place)
    store_failed_runs(_subject(case, "inventor"), [attempt for attempts in inventors for attempt in attempts])
    answered = [attempts[-1].run for attempts in inventors if attempts[-1].answer is not None]
    failed = [attempt for attempts in inventors if attempts[-1].answer is None for attempt in attempts]
    if failed:
        said = "one inventor failed, and the judge reads the other" if answered else "every inventor failed"
        print(f"{said}:\n{failures_text(failed)}")
    if not answered:
        return None
    named = _named_reports(case.challenger, [_store_inventor(case, run) for run in answered])
    for report in named:
        (material / f"report_{report.letter}.md").write_text(report.row.report, encoding="utf-8")
    letters = [report.letter for report in named]

    def judge_report(report: str) -> JudgeReport:
        return read_judge_report(whole_report(report), letters)

    judge = _challenge_run(place, JUDGE_ROLE, _judge_prompt(case, material, named), "judge")
    judged = run_until_answered(judge, judge_report)
    store_failed_runs(_subject(case, "judge"), judged)
    answer = judged[-1].answer
    if answer is None:
        print(f"the judge failed:\n{failures_text(judged)}")
        return None
    every_run = [attempt.run for attempts in [*inventors, judged] for attempt in attempts]
    return Judged(named=named, judge=judged[-1].run, judge_report=answer, every_run=every_run)


def _publish(  # noqa: PLR0913 -- one model of the folder and the timeout would serve only this call
    case: DesignsCase, judged: Judged, reports_folder: Path, timeout: float
) -> bool:
    """Store the judge's report with the key of the reports, and its ranked list, and print the
    tokens. Then give the human the judge's report and each inventor's report. Each inventor's report
    waits until the judge ended, so that no judge reads a model name. With `--challenge`, post each
    report as a comment of its own on the direction issue. With `--path`, print the judge's report,
    and write the judge's report and each inventor's report into `reports_folder`. False when a post
    failed, since the human then misses some or all of a report."""
    key = "\n".join(f"- Report {report.letter}: {report.author}" for report in judged.named)
    report = f"{judged.judge_report.text}\n\n## The reports\n\n{key}\n"
    report_ids = {named.letter: named.row.id for named in judged.named}
    with project_database() as (connection, _):
        stored = add_judge(
            connection, _new_row(case, "judge", judged.judge, report), judged.judge_report.ranked, report_ids
        )
    print(_tokens_line(judged.every_run))
    print(f"the judge's report is answer {stored.id}")
    inventors = [
        ReportComment(_inventor_header(case, report), "inventor", report.row)
        for report in judged.named
        if report.row.kind == "inventor"
    ]
    count = "1 inventor" if len(inventors) == 1 else f"{len(inventors)} inventors"
    judge = ReportComment(f"**Judge {stored.model}** · path `{case.material.history.path}` · {count}", "judge", stored)
    if case.challenger is None:
        print(stored.report)
        _write_reports([judge, *inventors], reports_folder)
        return True
    issue = _direction_issue(case.challenger)
    # A list, not a generator, so that every later report still posts after a failed post.
    posted = [_post(case.project.repo, issue, comment, timeout) for comment in [judge, *inventors]]
    return all(posted)


@dataclass(frozen=True)
class ReportComment:
    """A report that the human reads: its header, who wrote it, and its stored row."""

    header: str
    author: Literal["inventor", "judge"]
    row: Challenge


def _inventor_header(case: DesignsCase, report: NamedReport) -> str:
    """The header of an inventor's report, which names its model and its letter in the judge's key."""
    return f"**Inventor {report.row.model}** · report {report.letter} · path `{case.material.history.path}`"


def _post(  # noqa: PLR0913 -- one model of the repository, the issue and the timeout would only wrap post_comment's
    repo: str, issue: int, comment: ReportComment, timeout: float
) -> bool:
    """Post the report under its header on the direction issue. Print a missed report when the post
    failed, and return False."""
    if post_comment(repo, issue, f"{comment.header}\n\n{comment.row.report}", timeout):
        return True
    print_missed_report(f"the {comment.author}", issue, comment.row.id)
    return False


def _write_reports(reports: list[ReportComment], folder: Path) -> None:
    """Write each report under its header into a file of `folder`, and print the folder. The folder
    lies in the logs of the run, which leave with the worktree."""
    folder.mkdir()
    for comment in reports:
        (folder / f"answer_{comment.row.id}.md").write_text(
            f"{comment.header}\n\n{comment.row.report}", encoding="utf-8"
        )
    print(f"the reports are in {folder}")


def _case(  # noqa: PLR0913
    project: Project, challenger: Challenge | None, path: str | None, checkout: Path, timeout: float
) -> DesignsCase:
    """The path and its counts: the file of a direction issue, or the path that the human named. The
    inventors never read the challenger's report."""
    if challenger is not None:
        found = file_case(project, _direction_issue(challenger), checkout, timeout)
        material = PathMaterial(history=found, waiting=found.waiting, hidden_report=challenger.id, name="designs")
        return DesignsCase(project, challenger, file_counts(found), material)
    assert path is not None, "the parser asks for --challenge or --path"
    if not (checkout / path).exists():
        raise YesMergeError(f"the path {path} is no file or folder of the checkout {checkout}")
    history = path_history(project, path, checkout, timeout)
    material = PathMaterial(history=history, waiting=(), hidden_report=None, name="designs")
    return DesignsCase(project, None, path_counts(history), material)


def _direction_issue(challenger: Challenge) -> int:
    """The direction issue of the answer of a challenger of one file. Another answer is refused."""
    if challenger.kind != "file" or challenger.issue is None:
        raise YesMergeError(f"answer {challenger.id} is no answer of a challenger of a file")
    return challenger.issue


def _invent(case: DesignsCase, roles: list[ModelRole], material: Path, place: RunPlace) -> list[list[Attempt[str]]]:  # noqa: PLR0913
    """Start one inventor of each role at the same time, wait for all of them, and return the
    attempts of each role."""
    prompt = filled_prompt(
        "challenger/inventor.md", path=case.material.history.path, counts=case.counts, material=material
    )

    def invent(role: ModelRole) -> list[Attempt[str]]:
        return run_until_answered(_challenge_run(place, role, prompt, f"inventor-{role}"), whole_report)

    with ThreadPoolExecutor(max_workers=len(roles)) as pool:
        return list(pool.map(invent, roles))


def _challenge_run(  # noqa: PLR0913 -- one model of the role, the prompt and the name would serve only this call
    place: RunPlace, role: ModelRole, prompt: str, name: str
) -> ChallengeRun:
    """How the run `name` of `role` starts on `prompt` at `place`."""
    return ChallengeRun(
        role=role,
        prompt=prompt,
        checkout=place.checkout,
        environment=place.environment,
        logs=place.logs / name,
        purpose=RunPurpose(name=f"the design run {name}"),
        time_limit_seconds=place.time_limit_seconds,
    )


def whole_report(report: str) -> str:
    """The report of an inventor or a judge, which ends with no answer line. An empty report fails."""
    if not report.strip():
        raise ReportRefusedError("the report is empty")
    return report


def _named_reports(challenger: Challenge | None, inventors: list[Challenge]) -> list[NamedReport]:
    """The inventors' reports and the challenger's report in a random order, named by the letters of
    `REPORT_LETTERS`."""
    rows = [*inventors, *([] if challenger is None else [challenger])]
    random.shuffle(rows)
    return [NamedReport(letter, row) for letter, row in zip(REPORT_LETTERS[: len(rows)], rows, strict=True)]


def _judge_prompt(case: DesignsCase, material: Path, named: list[NamedReport]) -> str:
    """The prompt `challenger/judge.md` with its slots filled. The reports name no model."""
    files = [f"`report_{report.letter}.md`" for report in named]
    listed = files[0] if len(files) == 1 else f"{', '.join(files[:-1])} and {files[-1]}"
    authors = (
        "Every report comes from an inventor, which proposes designs."
        if case.challenger is None
        else "One report comes from a challenger and gives options. "
        "Every other report comes from an inventor, which proposes designs."
    )
    reports = f"The reports are {listed} in the material folder. {authors} No report names the model that wrote it."
    return filled_prompt(
        "challenger/judge.md", reports=reports, path=case.material.history.path, counts=case.counts, material=material
    )


def _store_inventor(case: DesignsCase, run: RunReport) -> Challenge:
    """Store the row of an inventor that answered."""
    with project_database() as (connection, _):
        return add_challenge(connection, _new_row(case, "inventor", run, run.report))


def _new_row(  # noqa: PLR0913 -- one model of the kind, the run and the report would serve only this call
    case: DesignsCase, kind: DesignsKind, run: RunReport, report: str
) -> NewChallenge:
    """The row of an inventor or of the judge, with the subject that `_subject` gives, and the tokens
    of the run."""
    return NewChallenge(
        **_subject(case, kind).model_dump(),
        model=run.model,
        session_id=run.session_id,
        answer=None,
        cause=None,
        outside_path=None,
        report=report,
        started_at=run.started_at,
        ended_at=run.ended_at,
        usage=run.usage,
    )


def _subject(case: DesignsCase, kind: DesignsKind) -> ChallengeSubject:
    """The path of the case, and the work item, the signal and the direction issue of the challenger's
    row, when one exists."""
    challenger = case.challenger
    return ChallengeSubject(
        project_id=case.project.id,
        kind=kind,
        work_item_id=None if challenger is None else challenger.work_item_id,
        signal=None if challenger is None else challenger.signal,
        path=case.material.history.path,
        issue=None if challenger is None else challenger.issue,
    )


def _tokens_line(runs: list[RunReport]) -> str:
    """The tokens of each run: a Claude run's from the usage records of its session, and another
    run's from the tokens that its report carries."""
    sessions = {run.session_id for run in runs if run.session_id is not None}
    with project_database() as (connection, _):
        attribute_transcripts(connection)
        rows = attributions_of_sessions(connection, sessions, min(run.started_at for run in runs))
    tokens = Counter[str | None]()
    for row in rows:
        tokens[row.session_id] += row.counts.total
    counted = [
        tokens[run.session_id] if run.usage is None else sum(counts.total for counts in run.usage.values())
        for run in runs
    ]
    used = [
        f"{run.model} {count:,}" if count else f"{run.model} not counted"
        for run, count in zip(runs, counted, strict=True)
    ]
    return f"tokens: {'; '.join(used)}"
