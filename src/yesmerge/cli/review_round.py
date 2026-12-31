"""`yesmerge review launch`: the launch of every reviewer run of a round, which a launch without
`--vendor` and without `--reuse` asks for, or of the one reviewer run of `--vendor` or `--reuse`.
Each reviewer run runs in a launch of one reviewer run of its own, the same command with
`IN_THIS_PROCESS_FLAG`, which `command.start_detached` starts outside the process tree of the
command, and which `review.launch` runs. A kill of the command, such as at the timeout of the call
that ran it, therefore ends no reviewer run, and the same command run again waits for the same
reviewer runs. Each launch of one reviewer run writes its output to the file of `review.OUTPUT_SUFFIX` in
the round's launch folder, and holds the file open until the launch ends. Round 1 skips the run of a
vendor whose agent CLI the PATH of a reviewer run does not find, such as `agy` on a machine without
Antigravity. Round 1 also skips the run of a vendor whose week is full, as `yesmerge.domain.round1_pace`
says. For each skip, round 1 writes the run's launch file with the reason, which the implementer
records with the status `skipped`. The week of a Gemini run is the week of the group of models of its
role. A later round runs the substitute of its picked vendor when the PATH of a reviewer run does not
find the agent CLI of the picked vendor. A launch of round 1 starts no reviewer run before the gate's
check `evidence` passes at the head, and a later round starts none at a head with a failed check, as
`_refuse_without_evidence` says."""

import shlex
import sys
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import NoReturn, get_args

from yesmerge.cli import review
from yesmerge.cli.headless_runs import arm_environment
from yesmerge.cli.heartbeat import CHECK_SECONDS, newest_line
from yesmerge.cli.note import project_database
from yesmerge.cli.work_items import numbered_work_item_of_pr, work_item_of_pr
from yesmerge.config import load_machine_config
from yesmerge.domain import gate
from yesmerge.domain.approvals import Quote
from yesmerge.domain.failed_launch import EarlierLaunches
from yesmerge.domain.file_category import CODE_CATEGORIES, file_category
from yesmerge.domain.model_fallback import FALLBACK_OF_ROLE, GROUP_OF_ROLE
from yesmerge.domain.model_roles import ModelRole
from yesmerge.domain.review_launch import ArmRun, LaunchRequest, arm_of_round, round1_role
from yesmerge.domain.round1_pace import round1_skip_reason
from yesmerge.domain.vendors import REUSE_VENDOR, VENDORS
from yesmerge.models import Project, YesMergeError
from yesmerge.models.github import ChangedFile
from yesmerge.models.reviews import Vendor
from yesmerge.models.usage import ONE_WEEK_VENDORS, Sample
from yesmerge.origins import agent_clis, child_processes, command, git, github, processes
from yesmerge.project import ProjectConfig, load_project_config
from yesmerge.store.connection import Connection
from yesmerge.store.evidence import evidence_at
from yesmerge.store.tool_runs import RunPurpose
from yesmerge.store.usage import newest_group_sample, newest_sample

#: The interpreter of the round's launch, unbuffered so that each line of a launch's output file
#: stands in the order of its print, and the Python code that runs `yesmerge` with the arguments
#: after it. Each launch of one reviewer run runs the same release as the round's launch.
_LAUNCH_PROGRAM = (sys.executable, "-I", "-u", "-c", "import sys; from yesmerge.entry import main; sys.exit(main())")
#: The hidden flag of `yesmerge review launch` that runs the one reviewer run in this process.
IN_THIS_PROCESS_FLAG = "--in-this-process"
#: The hidden flag of a launch of one reviewer run that marks the run of round 2 that substitutes the
#: failed run of the other vendor.
SUBSTITUTE_FLAG = "--substitute"
#: The hidden flag of a launch of one reviewer run that names how one earlier launch of the run ended,
#: given once for each earlier launch, the oldest first.
FAILED_END_FLAG = "--failed-end"


@dataclass(frozen=True)
class RoundRun:
    """One reviewer run of a round: the reviewer run of `vendor`, or the reuse reviewer with `reuse`.
    `skip_reason` says why the round skips the run, and is None for a run that the round starts."""

    vendor: Vendor
    reuse: bool
    skip_reason: str | None = None

    @property
    def stem(self) -> str:
        return review.run_stem(self.vendor, reuse=self.reuse)

    @property
    def flags(self) -> list[str]:
        """The flags of `yesmerge review launch` that name the reviewer run."""
        return ["--reuse"] if self.reuse else ["--vendor", self.vendor]


@dataclass(frozen=True)
class RoundFolder:
    """The launch folder `path` of a round at the checkout's commit `head`, read with `timeout`
    seconds for each call of `lsof`."""

    path: Path
    head: str
    timeout: float

    def output(self, stem: str) -> Path:
        """The file of the output of the launch of the reviewer run of `stem`."""
        return self.path / f"{stem}{review.OUTPUT_SUFFIX}"

    def launch_file(self, stem: str) -> Path:
        """The launch file of the reviewer run of `stem`."""
        return self.path / f"{stem}{review.LAUNCH_FILE_SUFFIX}"

    def runs(self, stem: str) -> bool:
        """Whether a launch of the reviewer run of `stem` still runs and holds its output file open."""
        output = self.output(stem)
        return output.is_file() and bool(processes.holders(output, self.timeout))

    def ended(self, stem: str) -> bool:
        """Whether a launch of the reviewer run of `stem` at the head ended: its output file ends with
        its exit status, and its launch file names the head."""
        launch_file = self.launch_file(stem)
        if exit_status(self.output(stem)) is None or not launch_file.is_file():
            return False
        return review.read_file(ArmRun, launch_file).head_sha == self.head

    def started(self, stem: str) -> bool:
        """Whether a launch of the reviewer run of `stem` at the head still runs or ended."""
        return self.runs(stem) or self.ended(stem)


@dataclass(frozen=True)
class RoundVendors:
    """The vendors of a round's reviewer runs: `round1`, which gives the vendors of round 1 in the
    order of their key of `[review.round1]`, `picked_later`, which picks the one vendor of a later round, and
    `round1_skip`, which says why round 1 skips the run of a vendor, or gives None."""

    round1: Callable[[], tuple[Vendor, ...]]
    picked_later: Callable[[], Vendor]
    round1_skip: Callable[[Vendor], str | None]


def launch(request: LaunchRequest, *, in_this_process: bool, earlier: EarlierLaunches) -> int:
    """Launch the reviewer run that the request names, or every reviewer run of the round when the
    request names no vendor, and wait for each launch. With `in_this_process`, run the one reviewer
    run in this process after its `earlier` launches, as `review.launch` does."""
    if in_this_process:
        return review.launch(request, earlier, _run_the_installed_release)
    timeout = load_machine_config().call_timeout_seconds
    checkout = Path.cwd()
    folder = RoundFolder(review.launch_folder(checkout, request, timeout), git.head_commit(checkout, timeout), timeout)
    with project_database() as (connection, project):
        review.refuse_a_forbidden_launch(connection, project, request)

        def picked_vendor() -> Vendor:
            item = numbered_work_item_of_pr(connection, project, request.pr)
            return _vendor_on_the_path(arm_environment(project), review.later_vendor(connection, item.id, request))

        changed_paths = partial(_changed_paths, project.repo, request.pr, timeout)
        round1 = partial(round1_vendors, load_project_config(project.primary_checkout), changed_paths)

        def skip(vendor: Vendor) -> str | None:
            return _program_skip(arm_environment(project), vendor) or _round1_skip(connection, request.spec_pr, vendor)

        runs = runs_of_round(request, folder, RoundVendors(round1, picked_vendor, skip))
        # The same command run again may start no run, and only wait, so it then needs no evidence.
        if any(_starts(request, run, folder) for run in runs):
            _refuse_without_evidence(connection, project, request, folder)
    started = {run.stem: _start_unless_started(request, run, folder) for run in runs}
    return _wait_for({stem: output for stem, output in started.items() if output is not None}, timeout)


def _starts(request: LaunchRequest, run: RoundRun, folder: RoundFolder) -> bool:
    """Whether the launch of `request` starts `run`, as `_start_unless_started` does."""
    return run.skip_reason is None and not folder.runs(run.stem) and not _keeps_the_ended_launch(request, run, folder)


def _keeps_the_ended_launch(request: LaunchRequest, run: RoundRun, folder: RoundFolder) -> bool:
    """Whether a launch of `run` ended at the folder's head and a round's launch keeps it. A launch that names
    its reviewer run runs it again."""
    return request.vendor is None and folder.ended(run.stem)


def _refuse_without_evidence(  # noqa: PLR0913 -- a bundle of the four would serve this one call
    connection: Connection, project: Project, request: LaunchRequest, folder: RoundFolder
) -> None:
    """Refuse a launch of round 1 before the gate's check `evidence` passes at the folder's head. A check that
    still runs or that failed can ask for an edit of the worktree while the reviewer runs read it. The whole
    suite runs again only after the last round, so refuse a later round only at a head with a failed check.
    A project without `[checks]` has no check to wait for."""
    section = load_project_config(project.primary_checkout).checks
    if section is None:
        return
    pr = request.pr
    item = work_item_of_pr(connection, project, pr, folder.timeout)
    checks = evidence_at(connection, item.id, folder.head)
    if request.review_number > 1:
        if failed := [check.check for check in checks if not check.passed]:
            raise YesMergeError(
                f"a later round of PR #{pr} does not start at the head {folder.head}, where a check failed: "
                f"{', '.join(failed)}. Fix the cause, commit and push, then launch again, because the fix changes "
                "the files that the reviewer run reads"
            )
        return
    files = _changed_files(project.repo, pr, folder.timeout)
    outcome = gate.evidence(files, checks, section)
    if not outcome.passed:
        raise YesMergeError(
            f"a review of PR #{pr} starts only after the gate's check `evidence` passes at the head {folder.head}, "
            f"and the check says: {outcome.detail}. Let `yesmerge evidence run {pr}` end and record stage D, then "
            "launch again, because a fix of a failed check changes the files that the reviewer runs read"
        )


def _program_skip(environment: Mapping[str, str], vendor: Vendor) -> str | None:
    """Why round 1 skips the run of `vendor` whose agent CLI the PATH of `environment` does not find,
    or None. Round 1 skips no run of a vendor that it cannot go without, such as Claude."""
    rules = VENDORS[vendor]
    if rules.round1_required or agent_clis.on_the_path(rules.program, environment):
        return None
    return f"its agent CLI `{rules.program}` is not on the PATH"


def _vendor_on_the_path(environment: Mapping[str, str], vendor: Vendor) -> Vendor:
    """`vendor`, the picked vendor of a later round, or the vendor that substitutes it when the PATH of
    `environment` does not find the agent CLI of `vendor`, such as `codex` on a machine without Codex.
    The round then starts no run that fails its start check."""
    rules = VENDORS[vendor]
    if agent_clis.on_the_path(rules.program, environment):
        return vendor
    print(f"the round runs {rules.substitute} in place of {vendor}: its agent CLI `{rules.program}` is not on the PATH")
    return rules.substitute


def _round1_skip(connection: Connection, spec_pr: bool, vendor: Vendor) -> str | None:
    """Why round 1 skips the run of `vendor` on a spec PR with `spec_pr`, as `round1_skip_reason` says
    of the newest sample of the run's week, or None. Round 1 skips no run of a vendor that it cannot go
    without, such as Claude, and no run of a role with a fallback, such as `gemini-strong`, which runs on
    the model of its fallback role instead, as `yesmerge.cli.review` says."""
    role = round1_role(vendor, spec_pr=spec_pr)
    if VENDORS[vendor].round1_required or role in FALLBACK_OF_ROLE:
        return None
    week = _week_of_run(connection, vendor, role)
    return round1_skip_reason(week, datetime.now(UTC), load_machine_config().usage)


def _week_of_run(connection: Connection, vendor: Vendor, role: ModelRole) -> Sample | None:
    """The newest sample of the week that a run of `vendor` on `role` spends: the vendor's own week for
    a vendor of one week, such as Codex, and the week of the role's group of models for a Gemini role,
    as `newest_group_sample` reads it. None while no such sample exists."""
    if vendor in ONE_WEEK_VENDORS:
        return newest_sample(connection, vendor)
    return newest_group_sample(connection, GROUP_OF_ROLE[role])


def round1_vendors(config: ProjectConfig, changed_paths: Callable[[], list[str]]) -> tuple[Vendor, ...]:
    """The vendors of round 1 by the project's `config`: `[review.round1] code` on a PR whose
    `changed_paths` hold a file of code or test code, and `[review.round1] all` on every other PR. A
    list that leaves out a vendor that round 1 cannot go without, such as Claude, is refused."""
    section = config.review.round1
    if any(file_category(path, config) in CODE_CATEGORIES for path in changed_paths()):
        key, vendors = "code", tuple(section.code)
    else:
        key, vendors = "all", tuple(section.all)
    if missing := [vendor for vendor, rules in VENDORS.items() if rules.round1_required and vendor not in vendors]:
        raise YesMergeError(f"[review.round1] {key} leaves out {', '.join(missing)}, which round 1 cannot go without")
    return vendors


def _changed_files(repo: str, pr: int, timeout: float) -> list[ChangedFile]:
    """Every file that the PR changes on GitHub."""
    return github.whole_file_list(github.files(repo, pr, timeout), pr)


def _changed_paths(repo: str, pr: int, timeout: float) -> list[str]:
    """The path of every file that the PR changes on GitHub."""
    return [file.path for file in _changed_files(repo, pr, timeout)]


def runs_of_round(request: LaunchRequest, folder: RoundFolder, vendors: RoundVendors) -> list[RoundRun]:
    """The reviewer runs to launch: the one reviewer run that the request names, or every reviewer run
    of the round. Round 1 runs the vendors that `vendors.round1` gives, each with the skip reason of
    `vendors.round1_skip`, and the reuse reviewer too on a spec PR. A later round runs one vendor:
    the vendor whose launch at the folder's head started already, so that the round's launch run
    again waits for the same reviewer run, or else the vendor that `vendors.picked_later` picks."""
    if request.vendor is not None:
        return [RoundRun(request.vendor, reuse=request.reuse)]
    if request.review_number == 1:
        runs = [RoundRun(vendor, reuse=False, skip_reason=vendors.round1_skip(vendor)) for vendor in vendors.round1()]
        return [*runs, RoundRun(REUSE_VENDOR, reuse=True)] if request.spec_pr else runs
    started = next((vendor for vendor in get_args(Vendor) if folder.started(vendor)), None)
    if started is None:
        return [RoundRun(vendors.picked_later(), reuse=False)]
    print(f"review {request.review_number} runs {started}, whose launch at {folder.head} started already")
    return [RoundRun(started, reuse=False)]


def launch_arguments(request: LaunchRequest, run: RoundRun) -> list[str]:
    """The arguments of `yesmerge` that launch `run` alone, with the flags of `request`. The reuse
    reviewer of a round's launch gets no `--prompt`, because the file replaces the review request of
    the two reviewer runs and not the reuse reviewer's own request."""
    arguments = ["review", "launch", "--pr", str(request.pr), "--review-number", str(request.review_number)]
    arguments += run.flags
    if request.files is not None:
        arguments += ["--files", request.files]
    if request.prompt is not None and run.reuse == request.reuse:
        arguments += ["--prompt", str(request.prompt.absolute())]
    if request.spec_pr:
        arguments.append("--spec-pr")
    return arguments + _authorization_flags(request.authorization)


def _authorization_flags(authorization: Quote | None) -> list[str]:
    """The flags `--quote` and `--said-at` that hand the human's authorization of a review after review 1
    to the launch of each reviewer run of the round, or no flag without an authorization."""
    if authorization is None:
        return []
    said_at = [] if authorization.said_at is None else ["--said-at", authorization.said_at.isoformat()]
    return ["--quote", authorization.words, *said_at]


def _run_the_installed_release(request: LaunchRequest, earlier: EarlierLaunches) -> NoReturn:
    """Replace this launch of the one reviewer run of `request` with the same launch run by the release
    installed now, which starts the next launch of the run after its `earlier` launches, as
    `child_processes.replace_this_process` says. The new process keeps the output file, so the round's launch
    waits for it as before."""
    assert request.vendor is not None, "a launch of one reviewer run names its vendor"
    flags = [IN_THIS_PROCESS_FLAG, *([SUBSTITUTE_FLAG] if earlier.substitute else [])]
    for end in earlier.ends:
        flags += [FAILED_END_FLAG, end]
    arguments = launch_arguments(request, RoundRun(request.vendor, request.reuse))
    child_processes.replace_this_process(_LAUNCH_PROGRAM[0], [*_LAUNCH_PROGRAM, *arguments, *flags])


def exit_status(output: Path) -> int | None:
    """The exit status that ends the output file of a launch, or None when the file is missing or
    ends with another line, as the file of a launch that still runs or that was killed does."""
    if not output.is_file():
        return None
    return command.detached_exit_status(newest_line(output))


def _start_unless_started(request: LaunchRequest, run: RoundRun, folder: RoundFolder) -> Path | None:
    """Start the launch of `run`, and return the file of the launch's output. A launch of `run` that
    still runs gets no second launch, and neither does a launch of a round's run that ended at the
    folder's head. A run with a skip reason gets no launch either: it gets the launch file of
    `_write_skipped_run`, and None stands for the file of its output."""
    output = folder.output(run.stem)
    if folder.runs(run.stem):
        print(f"{run.stem}: an earlier launch still runs, so the round waits for it", flush=True)
    elif _keeps_the_ended_launch(request, run, folder):
        relaunch = shlex.join(["yesmerge", *launch_arguments(request, run)])
        print(f"{run.stem}: a launch at {folder.head} ended already; run `{relaunch}` to run it again", flush=True)
    elif run.skip_reason is not None:
        _write_skipped_run(request, run, folder)
        return None
    else:
        # A mark file of an earlier launch, such as one at an older head, would say that the run read already.
        (folder.path / f"{run.stem}{review.READ_MARK_SUFFIX}").unlink(missing_ok=True)
        program = [*_LAUNCH_PROGRAM, *launch_arguments(request, run), IN_THIS_PROCESS_FLAG]
        purpose = RunPurpose(name=f"the {run.stem} review launch", pr=request.pr)
        command.start_detached(program, Path.cwd(), output, purpose=purpose)
        print(f"{run.stem}: started, with its output in {output}", flush=True)
    return output


def _write_skipped_run(request: LaunchRequest, run: RoundRun, folder: RoundFolder) -> None:
    """Write the launch file of `run`, which the round skips at the folder's head, and print the
    record that the run takes. The skipped run took no time and named no session."""
    assert run.skip_reason is not None, "a skipped run says why the round skips it"
    arm = arm_of_round(run.vendor, request.review_number, spec_pr=request.spec_pr, new_session_id=str(uuid.uuid4()))
    now = datetime.now(UTC)
    skipped = ArmRun(
        vendor=arm.vendor,
        model=arm.model,
        effort=arm.effort,
        head_sha=folder.head,
        review_started_at=now,
        finished_at=now,
        duration_s=0,
        exit_status=0,
        reviewer_session_id=None,
        comment_urls=[],
        timed_out=False,
        head_moved=False,
        skip_reason=run.skip_reason,
        status="skipped",
        role="scheduled",
    )
    launch_file = folder.launch_file(run.stem)
    review.write_run(launch_file, skipped)
    print(
        f"{run.stem}: skipped, because {run.skip_reason}; record its launch file {launch_file} with no findings",
        flush=True,
    )


def _wait_for(outputs: Mapping[str, Path], timeout: float) -> int:
    """Wait for the launch of each file of `outputs` in turn, and print its output, as `_ended`
    says. Then print the exit status of each launch, and return 1 when a launch exited non-zero or
    ended without its exit status."""
    statuses = {stem: _ended(stem, output, timeout) for stem, output in outputs.items()}
    ends = (f"{stem} {_end_text(status)}" for stem, status in statuses.items())
    print(f"the round ended: {', '.join(ends)}")
    return 0 if all(status == 0 for status in statuses.values()) else 1


def _end_text(status: int | None) -> str:
    return "ended without its exit status" if status is None else f"exited {status}"


def _ended(stem: str, output: Path, timeout: float) -> int | None:
    """Wait until no process holds `output` open, checking every `CHECK_SECONDS`, then print the
    output of the ended launch of the reviewer run of `stem`, and return its exit status."""
    while processes.holders(output, timeout):
        time.sleep(CHECK_SECONDS)
    print(f"== {stem}: {output} ==")
    print(output.read_text(encoding="utf-8"), end="", flush=True)
    return exit_status(output)
