"""`yesmerge review replay`: round 1 again on merged PRs of the project whose repository holds the
current folder, for a blind comparison of reviewers. Each named reviewer reviews each named PR with
the round-1 prompt of `yesmerge review launch`, at the head that `review_runs` gives the PR's newest
round 1. Each reviewer run gets a shared clone of its own, whose `origin/<base branch>` is the PR's
base at that head, so that the reviewer's diff is the diff that round 1 saw. Claude Code installs the
YesMerge plugin per project folder, and no install covers a clone, so a Claude run gets the plugin
folder that a session of the primary checkout loads. The replay posts nothing and records nothing in
the database. It writes the files of `yesmerge.domain.review_replay` into the output folder, one
folder per PR."""

import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import product
from pathlib import Path

from yesmerge import workers
from yesmerge.cli import plugin_check
from yesmerge.cli.headless_runs import (
    REVIEWER_HIDDEN_TABLES,
    HeadlessCommand,
    RunReport,
    arm_command,
    blind_arm_environment,
    last_message_file,
    new_arm,
    run_headless,
)
from yesmerge.cli.note import project_database
from yesmerge.cli.review import (
    CONTEXT_FILE_NAME,
    FINDINGS_FILE_NAME,
    FINDINGS_ROOT,
    before_a_run_without_commands,
    changed_during_run,
    launch_prompt,
    read_findings,
    sole_launch,
    write_context,
)
from yesmerge.cli.vendor_origins import VENDOR_ORIGINS
from yesmerge.cli.worker_start import machine_worker_environment, plugin_list_environment
from yesmerge.config import load_machine_config
from yesmerge.domain.direction import first_round_head
from yesmerge.domain.review_launch import LaunchRequest, ReviewerFinding
from yesmerge.domain.review_replay import (
    HeadSource,
    ReplayedHead,
    ReplayReviewer,
    ReplayRun,
    blind_findings,
    replay_reviewers,
)
from yesmerge.domain.vendors import VENDORS
from yesmerge.models import Project, YesMergeError
from yesmerge.models.github import ChangedFile, PullRequest
from yesmerge.models.reviews import Vendor
from yesmerge.names import TOOL_NAME
from yesmerge.origins import git, github
from yesmerge.store.connection import Connection
from yesmerge.store.reviews import review_runs_of
from yesmerge.store.tool_runs import RunPurpose
from yesmerge.store.work import find_work_item_of_pr

#: How many reviewer runs of a replay run at once, as in the study of the dated report
#: `2026-11-06-round-1-codex-reviewer.md` in the maintainer's private repository.
PARALLEL_RUNS = 4
#: The file of a PR's folder that holds its blind findings, which a judge reads.
BLIND_FILE_NAME = "findings.json"
#: The file of a PR's folder that maps each blind id to its reviewer, which no judge reads.
KEY_FILE_NAME = "key.json"
#: What `git fetch` prints when the remote no longer gives a commit, such as the head of a PR before
#: a force-push.
GONE_COMMIT = "not our ref"
#: The folder of a reviewer run's scratch folder that holds the run's clone.
CLONE_FOLDER_NAME = "checkout"


@dataclass(frozen=True)
class ReplayedPullRequest:
    """One merged PR ready for its reviewer runs: its commits, the PR, the files that it changes at
    the replayed head, its scratch folder, which holds its context file and a folder per reviewer
    run, and its folder in the output folder."""

    replayed: ReplayedHead
    pull_request: PullRequest
    files: list[ChangedFile]
    scratch: Path
    out: Path

    def run_file(self, reviewer: ReplayReviewer) -> Path:
        return self.out / f"{reviewer.label}.json"


@dataclass(frozen=True)
class ReplayFolders:
    """The folders of a replay: `scratch`, which holds the clone, the findings files and the context
    file of each PR, and `out`, the output folder."""

    scratch: Path
    out: Path


@dataclass(frozen=True)
class ReviewerFolder:
    """The scratch folder of one reviewer run: the run's clone, its findings file, and the tree of the
    clone's files before a run whose settings deny every command, None for a run of another vendor."""

    clone: Path
    findings_file: Path
    tree_before: str | None


@dataclass(frozen=True)
class ReplayJob:
    """One reviewer run of a replay: `reviewer` on `target`, a PR of `project`, in `environment`. A Claude
    run loads the YesMerge plugin of `plugin_folder`, which is None for a run of another vendor."""

    project: Project
    target: ReplayedPullRequest
    reviewer: ReplayReviewer
    environment: dict[str, str]
    plugin_folder: Path | None


def replay(prs: list[int], reviewer_specs: list[str], out: Path) -> int:
    """Run each reviewer of `reviewer_specs` on each merged PR of `prs`, `PARALLEL_RUNS` at a time, and
    write the files of each PR into `out`. A reviewer run whose file in `out` holds findings at the
    same head keeps that file and runs no second time, so a replay run again after a kill runs only
    the runs that are left. A PR that `prs` names twice gets one replay. Exit 1 when a reviewer run
    failed. A replay with a Claude reviewer is refused before its first run when a session of the
    primary checkout would not load the YesMerge plugin."""
    prs = list(dict.fromkeys(prs))
    reviewers = replay_reviewers(reviewer_specs)
    with project_database() as (connection, project):
        round_1_heads = {pr: _round_1_head(connection, project, pr) for pr in prs}
        environment = blind_arm_environment(project, REVIEWER_HIDDEN_TABLES)
    plugin_folder = _claude_plugin_folder(project, reviewers, environment)
    with tempfile.TemporaryDirectory(prefix=f"{TOOL_NAME}-replay-", dir=FINDINGS_ROOT) as scratch:
        folders = ReplayFolders(Path(scratch), out)
        targets = [_ready(project, pr, round_1_heads[pr], folders) for pr in prs]
        jobs = [
            ReplayJob(project, target, reviewer, environment, plugin_folder if reviewer.vendor == "claude" else None)
            for target, reviewer in product(targets, reviewers)
        ]
        with ThreadPoolExecutor(PARALLEL_RUNS) as pool:
            list(pool.map(_run_unless_kept, jobs))
    failed = [_write_blind_findings(target, reviewers) for target in targets]
    return int(any(failed))


def _claude_plugin_folder(
    project: Project, reviewers: list[ReplayReviewer], environment: dict[str, str]
) -> Path | None:
    """The folder of the YesMerge plugin that a session of the primary checkout of `project` loads in the
    reviewers' `environment`, or None when `reviewers` names no Claude reviewer."""
    if all(reviewer.vendor != "claude" for reviewer in reviewers):
        return None
    timeout = load_machine_config().call_timeout_seconds
    list_environment = plugin_list_environment(machine_worker_environment(), environment)
    return plugin_check.loaded_folder(project.primary_checkout, list_environment, timeout)


def _round_1_head(connection: Connection, project: Project, pr: int) -> str | None:
    """The head of the newest round 1 of PR `pr` in `review_runs`, or None when the database holds none."""
    item = find_work_item_of_pr(connection, project.id, pr)
    return None if item is None else first_round_head(review_runs_of(connection, item.id))


def _ready(  # noqa: PLR0913 -- a bundle of the four would serve this one call
    project: Project, pr: int, round_1_head: str | None, folders: ReplayFolders
) -> ReplayedPullRequest:
    """PR `pr` of `project` ready for its reviewer runs, with its context file in a folder of its own
    under `folders.scratch`, and its output folder under `folders.out`. The base is
    the merge base of the head and the first parent of the PR's merge commit. The function refuses a
    PR that has not merged."""
    timeout = load_machine_config().call_timeout_seconds
    pull_request = github.pull_request(project.repo, pr, timeout)
    if pull_request.merge_sha is None:
        raise YesMergeError(f"PR #{pr} has not merged, and the replay reviews merged PRs only")
    primary = project.primary_checkout
    git.fetch_commit(primary, pull_request.merge_sha, timeout)
    head, source = _replayed_head(primary, pull_request, round_1_head, timeout)
    base = git.merge_base(primary, head, f"{pull_request.merge_sha}^1", timeout)
    folder = folders.scratch / f"pr-{pr}"
    folder.mkdir()
    write_context(project, pull_request, folder / CONTEXT_FILE_NAME, timeout)
    out = folders.out / f"pr-{pr}"
    out.mkdir(parents=True, exist_ok=True)
    return ReplayedPullRequest(
        replayed=ReplayedHead(pr=pr, head=head, base=base, head_source=source),
        pull_request=pull_request,
        files=github.compared_files(project.repo, base, head, timeout),
        scratch=folder,
        out=out,
    )


def _replayed_head(  # noqa: PLR0913 -- a bundle of the four would serve this one call
    primary: Path, pull_request: PullRequest, round_1_head: str | None, timeout: float
) -> tuple[str, HeadSource]:
    """The head to replay, fetched into `primary`: the head of round 1, or the PR's final head when
    the database holds no round 1 or GitHub no longer gives its head, such as after a force-push. A
    failed fetch for another cause, such as a network timeout, raises."""
    if round_1_head is not None and _fetched(primary, round_1_head, timeout):
        return round_1_head, "round 1"
    print(
        f"PR #{pull_request.number}: the database holds no round 1 or GitHub no longer gives its head, so the replay reviews the final head"
    )
    git.fetch_commit(primary, pull_request.head_sha, timeout)
    return pull_request.head_sha, "final"


def _fetched(primary: Path, commit: str, timeout: float) -> bool:
    """Fetch `commit` into `primary`, and return whether GitHub still gives it. A failed fetch for
    another cause than a gone commit raises."""
    try:
        git.fetch_commit(primary, commit, timeout)
    except YesMergeError as error:
        if GONE_COMMIT not in str(error):
            raise
        print(f"the commit {commit} is gone: {error}")
        return False
    return True


def _kept(target: ReplayedPullRequest, reviewer: ReplayReviewer) -> bool:
    """Whether the run file of `reviewer` on `target` holds the findings of an earlier replay at the
    same head, which the replay keeps."""
    path = target.run_file(reviewer)
    if not path.is_file():
        return False
    earlier = ReplayRun.model_validate_json(path.read_text(encoding="utf-8"))
    return earlier.failure is None and earlier.replayed == target.replayed


def _run_unless_kept(job: ReplayJob) -> None:
    """Run the reviewer of `job`, unless its run file keeps the findings of an earlier replay, as
    `_kept` says. Hold the lock of `sole_launch` on the run's log from the check to the write of the
    run file. A second replay into the same output folder then refuses the run that this replay runs.
    The reviewer inherits the descriptor of the lock, so that the lock lasts after a kill of the
    replay while the reviewer still runs."""
    target, reviewer = job.target, job.reviewer
    with sole_launch(target.run_file(reviewer).with_suffix(".log")) as lock_descriptor:
        if _kept(target, reviewer):
            print(f"PR #{target.replayed.pr}: {reviewer.label} keeps its findings of an earlier replay", flush=True)
            return
        _run(job, lock_descriptor)


def _run(job: ReplayJob, lock_descriptor: int) -> None:
    """Run the reviewer of `job` in the clone of its PR, wait for the run, and write the run to its run
    file. The run writes its output to the log beside the run file, and inherits `lock_descriptor`,
    the descriptor of the lock on that log."""
    target, reviewer = job.target, job.reviewer
    pr = target.replayed.pr
    folder = _reviewer_folder(job)
    findings_file = folder.findings_file
    request = LaunchRequest(
        pr=pr, review_number=1, vendor=reviewer.vendor, files=None, prior=None, prompt=None, spec_pr=False, reuse=False
    )
    prompt = launch_prompt(request, job.project, target.pull_request, target.files, findings_file)
    arm = new_arm(reviewer.vendor, reviewer.model, reviewer.effort).model_copy(
        update={"plugin_folder": job.plugin_folder}
    )
    last_message = last_message_file(reviewer.vendor, findings_file)
    started = HeadlessCommand(
        model=reviewer.model,
        session_id=arm.session_id,
        argv=arm_command(arm, prompt, workers.REVIEWER_SETTINGS_FILE, last_message),
        last_message=last_message,
        purpose=RunPurpose(name=f"the replay of {reviewer.label}", pr=pr),
        inherited_descriptors=(lock_descriptor,),
    )
    report = run_headless(started, folder.clone, job.environment, target.run_file(reviewer).with_suffix(".log"))
    failure, findings = _outcome(reviewer.vendor, report, findings_file)
    if changed_during_run(folder.clone, folder.tree_before, load_machine_config().call_timeout_seconds):
        failure, findings = f"the reviewer run changed the files of its clone {folder.clone}", []
    run = ReplayRun(
        reviewer=reviewer,
        replayed=target.replayed,
        started_at=report.started_at,
        duration_s=(report.ended_at - report.started_at).total_seconds(),
        exit_status=report.exit_status,
        # `run_headless` reads the id of a Codex run only. An `agy` run names its id in its printed answer.
        session_id=report.session_id
        or VENDOR_ORIGINS[reviewer.vendor].session_id(None, report.log.read_text(encoding="utf-8")),
        failure=failure,
        findings=findings,
    )
    # The rename replaces the run file whole, so a kill during the write leaves no half-written file.
    written = target.run_file(reviewer).with_suffix(".json.part")
    written.write_text(run.model_dump_json(indent=2), encoding="utf-8")
    written.replace(target.run_file(reviewer))
    print(f"PR #{pr}: {reviewer.label} {failure or f'gave {len(findings)} findings'}", flush=True)


def _reviewer_folder(job: ReplayJob) -> ReviewerFolder:
    """Make the scratch folder of the reviewer run of `job`: a shared clone of its own at the replayed
    head, whose `origin/<base branch>` is the base, and a copy of the PR's context file beside the run's
    findings file. Each run has a clone of its own, so that the check of a run whose settings deny every
    command sees no file of another run. Before such a run, write its diff as
    `before_a_run_without_commands` says."""
    target = job.target
    timeout = load_machine_config().call_timeout_seconds
    folder = target.scratch / job.reviewer.label
    clone = folder / CLONE_FOLDER_NAME
    git.shared_clone(job.project.primary_checkout, clone, target.replayed.head, timeout)
    git.set_branch(clone, target.pull_request.base_branch, target.replayed.base, timeout)
    findings_file = folder / FINDINGS_FILE_NAME
    shutil.copyfile(target.scratch / CONTEXT_FILE_NAME, findings_file.with_name(CONTEXT_FILE_NAME))
    tree_before = (
        before_a_run_without_commands(clone, target.pull_request, findings_file, timeout)
        if VENDORS[job.reviewer.vendor].commands_denied
        else None
    )
    return ReviewerFolder(clone, findings_file, tree_before)


def _outcome(vendor: Vendor, report: RunReport, findings_file: Path) -> tuple[str | None, list[ReviewerFinding]]:
    """Why the reviewer run of `vendor` that `report` names gave no findings, or None, and the findings
    of its `findings_file`."""
    if report.stopped is not None:
        return f"yesmerge stopped the run at its {report.stopped} limit; read {report.log}", []
    # A failed start check of the agent CLI exits non-zero too, and writes its failure to the log.
    if report.exit_status != 0:
        return f"the run exited {report.exit_status}; read {report.log}", []
    try:
        return None, read_findings(vendor, report.log, findings_file)
    except YesMergeError as error:
        return str(error), []


def _write_blind_findings(target: ReplayedPullRequest, reviewers: list[ReplayReviewer]) -> bool:
    """Write the blind findings of the runs of `reviewers` on `target` and their key into the PR's
    folder, print where, and return whether a run failed."""
    runs = [
        ReplayRun.model_validate_json(target.run_file(reviewer).read_text(encoding="utf-8")) for reviewer in reviewers
    ]
    blind, key = blind_findings(target.replayed, runs)
    (target.out / BLIND_FILE_NAME).write_text(blind.model_dump_json(indent=2), encoding="utf-8")
    (target.out / KEY_FILE_NAME).write_text(key.model_dump_json(indent=2), encoding="utf-8")
    print(
        f"PR #{target.replayed.pr}: {len(blind.findings)} blind findings in {target.out / BLIND_FILE_NAME}; failed runs: {key.failed_reviewers}"
    )
    return bool(key.failed_reviewers)
