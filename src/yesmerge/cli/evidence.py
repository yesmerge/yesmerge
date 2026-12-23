"""`yesmerge evidence record|run|show`: the results of pre-commit, the tests and the end-to-end check
at the head of a PR. Each command acts on the project whose repository holds the current folder, and
on the work item that `work_item_of_pr` of `yesmerge.cli.work_items` finds for the PR."""

import os
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from time import sleep

from yesmerge.cli import complexity
from yesmerge.cli.lease import SESSION_MARKER_VARIABLE
from yesmerge.cli.note import project_database
from yesmerge.cli.test_slots import EVIDENCE_RUN, test_slot
from yesmerge.cli.work_items import work_item_of_pr
from yesmerge.config import load_machine_config
from yesmerge.domain.code_change import SourcePair, changes_no_code
from yesmerge.domain.evidence import (
    STAGE_D_SKIP_PREFIX,
    coverage_problem,
    coverage_shortfall,
    evidence_verdict,
    is_stage_d_skip,
)
from yesmerge.domain.tiers import (
    INSTRUCTION_TEXT_FOLDERS,
    documentation_only_detail,
    is_documentation_only,
    is_instruction_text_only,
)
from yesmerge.domain.vendors import VENDORS
from yesmerge.models import FrozenModel, Project, YesMergeError
from yesmerge.models.evidence import CheckResult, EvidenceAtHead, EvidenceCheck
from yesmerge.models.github import OpenPullRequest
from yesmerge.origins import command, git, github
from yesmerge.platform import project_shell
from yesmerge.project import NO_COMMAND, ChecksSection, ComplexitySection, default_branch_of, load_project_config
from yesmerge.store.evidence import evidence_at, latest_check, newest_passed_tests, put_evidence_check
from yesmerge.store.tool_runs import RunPurpose

#: The folder, inside the git folder of the checkout, that keeps the output of each check of `run`.
LOG_FOLDER = "yesmerge-evidence"
#: The line of the `[checks] coverage` command, diff-cover, that prints the changed-line coverage.
_COVERAGE_LINE = re.compile(r"^Coverage: (?P<percent>\d+(?:\.\d+)?)%$", re.MULTILINE)
#: The line diff-cover prints in place of the coverage when the diff changes no measured line.
_NO_MEASURED_LINE = "No lines with coverage information in this diff."
#: The changed-line coverage of a diff that changes no measured line.
_FULL_COVERAGE = 100.0
#: A terminal control sequence, such as the colour codes pytest prints under `FORCE_COLOR`.
_CONTROL_SEQUENCE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
#: How many times `run` reads the PR's head after it pushed a merge, and how long it waits between reads,
#: because GitHub may show the PR's old head for a moment after the push.
PUSHED_HEAD_READS = 5
PUSHED_HEAD_WAIT_SECONDS = 2.0
#: The `--exercised` text of the stage-D skip that `run` records for a PR of instruction text.
INSTRUCTION_TEXT_SKIP = f"{STAGE_D_SKIP_PREFIX} instruction text, a change to the text of a standard or a skill"


class _CheckPlace(FrozenModel):
    """Where the checks of `run` run: the checkout `top`, the folder `logs` of their output, the PR
    `pr` whose checks run, and the descriptor `slot` of the held test slot, which the tests command
    inherits. `slot` is None outside the slot."""

    top: Path
    logs: Path
    pr: int
    slot: int | None = None


class _RunInputs(FrozenModel):
    """What `run` reads before the checks run: the `[checks]` and `[complexity]` sections of the
    project's `yesmerge.toml`, once `[checks]` is known to be there, why the tests do not run,
    which is None unless the PR's changed files on GitHub make it documentation-only, whether those
    files make it a PR of instruction text, and the project's default branch. `carried_tests` is the
    `tests` result that an earlier head gives the head, as `_carried_tests` says."""

    checks: ChecksSection
    complexity: ComplexitySection | None
    untested_because: str | None
    instruction_text: bool
    default_branch: str
    carried_tests: CheckResult | None = None


def record(pr: int, result: CheckResult) -> int:
    """Store the result at the head of the current checkout, in place of the result of the same check
    at that head, and post a `stage_d` result on the PR. A head that differs from the PR's head, read
    live from GitHub, raises."""
    timeout = load_machine_config().call_timeout_seconds
    head = git.head_commit(Path.cwd(), timeout)
    project = _store(pr, [result], head, timeout)
    if result.check == "stage_d":
        url = github.add_comment(project.repo, pr, stage_d_comment(result, head), timeout)
        print(f"posted the stage D check on PR #{pr}: {url}")
    return 0


def carry_over_stage_d(pr: int) -> int:
    """Record at the head of the current checkout the `--exercised` text of the PR's newest `stage_d`
    result, with a detail that names that result's head, as `record` records a result. The agent runs
    this when no commit since that head changed what a person or a program sees. A PR without a
    `stage_d` result, with a failed newest one, or with its newest one at the current head raises."""
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (connection, project):
        earlier = latest_check(connection, work_item_of_pr(connection, project, pr, timeout).id, "stage_d")
    if earlier is None:
        raise YesMergeError(f"PR #{pr} holds no stage_d record to carry over; run the stage-D check, and record it")
    if not earlier.passed:
        raise YesMergeError(
            f"the newest stage_d record of PR #{pr}, at {earlier.head_sha[:8]}, failed; run the stage-D check again,"
            " and record it"
        )
    if earlier.head_sha == git.head_commit(Path.cwd(), timeout):
        raise YesMergeError(f"the newest stage_d record of PR #{pr} already stands at {earlier.head_sha[:8]}")
    detail = (
        f"carried over from {earlier.head_sha[:8]}, because no later commit changed what a person or a program sees"
    )
    return record(pr, CheckResult(check="stage_d", passed=True, exercised=earlier.exercised, detail=detail))


def stage_d_comment(result: CheckResult, head_sha: str) -> str:
    """The PR comment that says what the end-to-end check ran and observed at the head. The comment
    starts with `[Claude]` when Claude Code runs the command. Outside Claude Code only the human runs
    the command, so the comment then starts with no prefix."""
    prefix = f"{VENDORS['claude'].identity} " if os.environ.get(SESSION_MARKER_VARIABLE) else ""
    outcome = "passed" if result.passed else "failed"
    return (
        f"{prefix}Stage D, the end-to-end check, {outcome} at {head_sha[:8]}.\n\n"
        f"**Exercised:** {result.exercised}\n\n**Ran and observed:** {result.detail}"
    )


def run(pr: int) -> int:
    """Run the `[checks]` commands of the project in the current checkout, write the output of each
    to a log file, and store `precommit` and `tests` at the checkout's head. On a documentation-only
    PR, store `tests` without running the tests, as `_untested_result` says. When the change from an
    earlier head with passed tests changes no code, store at the head the `tests` result of that
    earlier head, as `_carried_tests` says, in place of a run of the tests. The tests command runs
    while `run` holds the machine's test slot of `yesmerge.cli.test_slots`. A checkout behind
    `origin/<the default branch>` merges `origin/<the default branch>` first and pushes the merge.
    When every check passed and the project has `[complexity]`, record the feature checkpoint at the
    head. When every check passed on a PR that is not documentation-only, settle the `stage_d` record
    at the head, as `_settle_stage_d` says. Exits 1 when a check failed. A checkout
    with uncommitted files, at a head other than the PR's head, or whose merge conflicts raises
    before any check runs. The PR's work item gets its PR number and its first tier row before any
    check runs, as `work_item_of_pr` says, so that the inbox reads the PR's tier during the checks. A
    PR that gives its untiered work item no tier raises before any check runs."""
    machine = load_machine_config()
    timeout = machine.call_timeout_seconds
    top = git.top_folder(Path.cwd(), timeout)
    with project_database() as (connection, project):
        config, head = _ready_checkout(project, pr, top, timeout)
        earlier = newest_passed_tests(connection, work_item_of_pr(connection, project, pr, timeout).id, head)
    if config.untested_because is None and earlier is not None:
        config = config.model_copy(update={"carried_tests": _carried_tests(earlier, config.checks, top, timeout)})
    logs = git.git_folder(top, timeout) / LOG_FOLDER
    logs.mkdir(exist_ok=True)
    results = _check_results(config, _CheckPlace(top=top, logs=logs, pr=pr))
    if git.head_commit(top, timeout) != head:
        raise YesMergeError(f"HEAD moved from {head} while the checks ran; nothing was recorded")
    _require_nothing_uncommitted(top, timeout)
    _store(pr, results, head, timeout)
    if not all(result.passed for result in results):
        return 1
    if config.complexity is None:
        print("the project's yesmerge.toml has no [complexity], so no feature checkpoint was recorded")
        status = 0
    else:
        status = complexity.checkpoint("feature", "")
    if config.untested_because is None:
        _settle_stage_d(pr, head, config, timeout)
    return status


def _settle_stage_d(pr: int, head_sha: str, config: _RunInputs, timeout: float) -> None:  # noqa: PLR0913 -- a bundle of the PR and its head would serve this one call, and every read here takes the timeout
    """When the PR holds no `stage_d` result at the head, which the gate's check `evidence` needs,
    record the skip of a PR of instruction text that holds no `stage_d` result at any head yet, or the
    skip that `_carried_skip` carries over. Otherwise print the command that records stage D, also
    after a review fix of a PR of instruction text, so that the agent judges the skip again."""
    with project_database() as (connection, project):
        item_id = work_item_of_pr(connection, project, pr, timeout).id
        if any(check.check == "stage_d" for check in evidence_at(connection, item_id, head_sha)):
            return
        earlier = latest_check(connection, item_id, "stage_d")
    if config.instruction_text and earlier is None:
        folders = " or ".join(f"{folder}/" for folder in INSTRUCTION_TEXT_FOLDERS)
        detail = f"every changed file is a .md file under {folders}, and `{config.checks.tests}` passed at this head"
        record(pr, CheckResult(check="stage_d", passed=True, exercised=INSTRUCTION_TEXT_SKIP, detail=detail))
        print(
            f"the stage-D skip of instruction text stands at {head_sha[:8]} until a stage_d record at that head replaces it"
        )
    elif (carried := _carried_skip(earlier, config.default_branch, timeout)) is not None:
        _store(pr, [carried], head_sha, timeout)
    else:
        print(
            f"PR #{pr} has no stage_d record at {head_sha[:8]}, and the gate's check `evidence` needs one. At stage D,"
            f" run the check or record its skip, then record the result at this head with"
            f' `yesmerge evidence record {pr} stage_d --passed|--failed --exercised "…" --detail "…"`. When no commit'
            " since the last stage_d record changed what a person or a program sees, run"
            f" `yesmerge evidence record {pr} stage_d --carry-over` instead"
        )


def _carried_skip(earlier: EvidenceCheck | None, default_branch: str, timeout: float) -> CheckResult | None:
    """The stage-D skip `earlier` for the head of the current folder, when each commit after the head
    of `earlier` that `origin/<default_branch>` lacks is a clean merge, as `git.is_clean_merge` says.
    None when `earlier` is no skip, or when another commit, such as a review fix, came after it."""
    if earlier is None or not is_stage_d_skip(earlier):
        return None
    top = Path.cwd()
    known = git.commit_of_prefix(top, earlier.head_sha, timeout) == earlier.head_sha
    if not known or not git.is_ancestor(top, earlier.head_sha, "HEAD", timeout):
        return None
    new_commits = git.commits_of(top, "HEAD", [earlier.head_sha, f"origin/{default_branch}"], timeout)
    if not all(git.is_clean_merge(top, commit, timeout) for commit in new_commits):
        return None
    detail = f"carried over from {earlier.head_sha[:8]}, because each later commit is a clean merge of {default_branch}"
    return CheckResult(check="stage_d", passed=True, exercised=earlier.exercised, detail=detail)


def show(pr: int, head_sha: str) -> int:
    """Print as JSON the results of the PR at the head, and their verdict."""
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (connection, project):
        checks = evidence_at(connection, work_item_of_pr(connection, project, pr, timeout).id, head_sha)
    verdict = evidence_verdict(checks, load_project_config(project.primary_checkout).checks)
    print(EvidenceAtHead(pr=pr, head_sha=head_sha, checks=checks, verdict=verdict).model_dump_json())
    return 0


def _ready_checkout(project: Project, pr: int, top: Path, timeout: float) -> tuple[_RunInputs, str]:  # noqa: PLR0913
    """The inputs of `run` and the head of the checkout at `top`, after the checkout passed every
    condition that `run` sets before the checks run, and after a checkout at the PR's head that was
    behind `origin/<the default branch>` merged `origin/<the default branch>` and pushed the merge.
    The PR's changed files are read after the head, so that they describe that head or a later one,
    which `_store` refuses."""
    config = load_project_config(project.primary_checkout)
    if config.checks is None:
        raise YesMergeError(f"{project.primary_checkout} has no [checks] in its yesmerge.toml")
    _require_nothing_uncommitted(top, timeout)
    branch = _pr_branch(project, pr, top, timeout)
    default_branch = default_branch_of(config.project, top, timeout)
    git.fetch(top, default_branch, timeout)
    if not git.is_ancestor(top, f"origin/{default_branch}", "HEAD", timeout):
        _merge_and_push(top, default_branch, branch, timeout)
        _wait_for_pr_head(project, pr, git.head_commit(top, timeout), timeout)
    head = git.head_commit(top, timeout)
    files = github.whole_file_list(github.files(project.repo, pr, timeout), pr)
    untested_because = documentation_only_detail(files) if is_documentation_only(files, config.checks) else None
    inputs = _RunInputs(
        checks=config.checks,
        complexity=config.complexity,
        untested_because=untested_because,
        instruction_text=is_instruction_text_only(files),
        default_branch=default_branch,
    )
    return inputs, head


def _pr_branch(project: Project, pr: int, top: Path, timeout: float) -> str:  # noqa: PLR0913
    """The PR's branch, after the checkout at `top` proved to be on that branch and at the PR's head,
    both read live from GitHub."""
    pull_request = _require_pr_head(project, pr, git.head_commit(top, timeout), timeout)
    branch = git.current_branch(top, timeout)
    if branch != pull_request.head_branch:
        raise YesMergeError(
            f"{top} is on {branch or 'a detached HEAD'}, not on {pull_request.head_branch}, the branch of PR #{pr}"
        )
    return pull_request.head_branch


def _merge_and_push(top: Path, default_branch: str, branch: str, timeout: float) -> None:  # noqa: PLR0913
    """Merge `origin/<default_branch>` into `branch`, the branch of the checkout at `top`, and push the
    merge to `branch` of `origin`. A merge that conflicts raises, naming the files with a conflict, and
    leaves the checkout in the merge for the agent to resolve."""
    try:
        git.merge(top, f"origin/{default_branch}", timeout)
    except YesMergeError as error:
        conflicts = git.unmerged_files(top, timeout)
        if not conflicts:
            raise
        raise YesMergeError(
            f"the merge of origin/{default_branch} into {branch} conflicts in {', '.join(conflicts)}. Resolve each"
            " conflict by the intent of both sides, commit the merge, push, and run the checks again"
        ) from error
    git.push(top, branch, timeout)
    print(f"merged origin/{default_branch} into {branch} and pushed {git.head_commit(top, timeout)[:8]}")


def _wait_for_pr_head(project: Project, pr: int, head: str, timeout: float) -> None:  # noqa: PLR0913
    """Read the PR's head up to `PUSHED_HEAD_READS` times, until GitHub shows the pushed `head`, and
    raise as `_require_pr_head` does when GitHub still shows another head after the last read."""
    for _ in range(PUSHED_HEAD_READS - 1):
        if _open_pull_request(project, pr, timeout).head_sha == head:
            return
        sleep(PUSHED_HEAD_WAIT_SECONDS)
    _require_pr_head(project, pr, head, timeout)


def _store(pr: int, results: Sequence[CheckResult], checkout_head_sha: str, timeout: float) -> Project:  # noqa: PLR0913
    """Store each result at `checkout_head_sha`, after GitHub confirms it is the PR's head, and return
    the project of the PR."""
    with project_database() as (connection, project):
        _require_pr_head(project, pr, checkout_head_sha, timeout)
        item = work_item_of_pr(connection, project, pr, timeout)
        for result in results:
            check = EvidenceCheck(
                **result.model_dump(), work_item_id=item.id, head_sha=checkout_head_sha, at=datetime.now(UTC)
            )
            put_evidence_check(connection, check)
            outcome = "passed" if result.passed else "failed"
            print(f"recorded {result.check} of PR #{pr} at {checkout_head_sha[:8]}: {outcome}")
    return project


def _require_pr_head(project: Project, pr: int, checkout_head_sha: str, timeout: float) -> OpenPullRequest:  # noqa: PLR0913
    """The PR, read live from GitHub. Raise unless the PR is open and its head is `checkout_head_sha`."""
    pull_request = _open_pull_request(project, pr, timeout)
    if pull_request.head_sha != checkout_head_sha:
        raise YesMergeError(
            f"the current checkout is at {checkout_head_sha}, but GitHub's head of PR #{pr} of {project.repo} is"
            f" {pull_request.head_sha}. Record the result from a checkout at the PR's head"
        )
    return pull_request


def _open_pull_request(project: Project, pr: int, timeout: float) -> OpenPullRequest:
    """The PR, read live from GitHub. A PR that is not open raises."""
    open_prs = github.open_pull_requests(project.repo, timeout)
    pull_request = next((found for found in open_prs.pull_requests if found.number == pr), None)
    if pull_request is None:
        raise YesMergeError(f"PR #{pr} of {project.repo} is not open")
    return pull_request


def _require_nothing_uncommitted(top: Path, timeout: float) -> None:
    """Raise, naming the files, when the checkout holds changed or untracked files that git does not ignore."""
    if uncommitted := git.changed_files_matching(top, "**", timeout):
        raise YesMergeError(
            f"the checkout holds files that differ from HEAD: {', '.join(uncommitted)}. Commit them or remove"
            " them, then run the checks again"
        )


def _check_results(config: _RunInputs, place: _CheckPlace) -> list[CheckResult]:
    """The result of `precommit`, and of `tests` when pre-commit passed."""
    checks = config.checks
    precommit = _precommit_result(checks, place)
    if not precommit.passed:
        return [precommit]
    if config.untested_because is not None:
        return [precommit, _untested_result(checks, config.untested_because)]
    if config.carried_tests is not None:
        return [precommit, config.carried_tests]
    return [precommit, _tests_result(checks, place)]


def _precommit_result(checks: ChecksSection, place: _CheckPlace) -> CheckResult:
    """The result of the `precommit` command, passed with the reason in the detail when the project
    has no such command."""
    precommit_command = checks.precommit_command()
    if precommit_command is None:
        reason = f"[checks] precommit is {NO_COMMAND}"
        print(f"pre-commit did not run: {reason}")
        return CheckResult(check="precommit", passed=True, detail=f"not run: {reason}")
    log = place.logs / "precommit.log"
    passed = _run_logged(precommit_command, place, log) == 0
    return CheckResult(check="precommit", passed=passed, detail=_detail(precommit_command, passed, log))


def _carried_tests(earlier: EvidenceCheck, checks: ChecksSection, top: Path, timeout: float) -> CheckResult | None:  # noqa: PLR0913 -- a bundle of `top` and `timeout` would serve this one call, and every git read takes both
    """The `tests` result of the earlier head, with a detail that names that head, when the earlier
    result ran the `[checks] tests` command, `coverage_problem` finds no problem in its coverage, and
    the change from the earlier head to the `HEAD` of the checkout at `top` changes no code, as
    `changes_no_code` says. None otherwise, and when the repository no longer holds the earlier head,
    so that the tests run."""
    old = earlier.head_sha
    if (
        earlier.test_command != checks.tests
        or coverage_problem(earlier.changed_line_coverage, checks)
        or git.commit_of_prefix(top, old, timeout) != old
    ):
        return None

    def sources(path: str) -> SourcePair:
        return _text_at(top, old, path, timeout), _text_at(top, "HEAD", path, timeout)

    if not changes_no_code(git.files_between(top, old, "HEAD", timeout), sources):
        return None
    print(
        f"`{checks.tests}` did not run: the change from {old[:8]} changes only comment lines, blank lines and docstrings of Python files"
    )
    return CheckResult(
        check="tests",
        passed=True,
        detail=f"carried from {old[:8]}, whose code the head keeps: {earlier.detail}",
        test_command=earlier.test_command,
        changed_line_coverage=earlier.changed_line_coverage,
    )


def _text_at(top: Path, ref: str, path: str, timeout: float) -> str | None:  # noqa: PLR0913 -- the same four as `git.file_at_ref`, which this reads
    """The text of the file at `path` at `ref`, or None when the commit holds no such file."""
    return git.file_at_ref(top, ref, path, timeout) if git.holds_file(top, ref, path, timeout) else None


def _untested_result(checks: ChecksSection, reason: str) -> CheckResult:
    """The `tests` result of a documentation-only PR: passed, with the reason in the detail, and
    with no test command and no coverage, so `evidence_verdict` rejects the row. Only the gate's
    `evidence` check passes such a PR, because that check reads the PR's files at the gate's head."""
    print(f"`{checks.tests}` did not run: {reason}")
    return CheckResult(
        check="tests",
        passed=True,
        detail=f"not run: {reason}",
    )


def _tests_result(checks: ChecksSection, place: _CheckPlace) -> CheckResult:
    """The result of the tests command, with the changed-line coverage when the tests passed. The
    tests pass only when the coverage command passes too, and the coverage is at or above
    `[checks] min_changed_line_coverage`. A project without a coverage command gets the result of the
    tests command alone, with no coverage. Only the tests command runs in the machine's test slot."""
    tests_log = place.logs / "tests.log"
    with test_slot(EVIDENCE_RUN, place.pr, place.top) as slot:
        tests_passed = _run_logged(checks.tests, place.model_copy(update={"slot": slot}), tests_log) == 0
    summary = _summary_line(tests_log)
    if not tests_passed:
        return CheckResult(
            check="tests",
            passed=False,
            detail=f"{summary}; {_detail(checks.tests, False, tests_log)}",
            test_command=checks.tests,
        )
    coverage_command = checks.coverage_command()
    if coverage_command is None:
        return CheckResult(
            check="tests",
            passed=True,
            detail=f"{summary}; no changed-line coverage, because [checks] coverage is {NO_COMMAND}",
            test_command=checks.tests,
        )
    coverage_log = place.logs / "coverage.log"
    coverage_passed = _run_logged(coverage_command, place, coverage_log) == 0
    coverage = _changed_line_coverage(coverage_log)
    if coverage_passed and coverage is None:
        raise YesMergeError(f"{coverage_log} holds no `Coverage: <n>%` line and no {_NO_MEASURED_LINE!r}")
    detail = f"{summary}; {_detail(coverage_command, coverage_passed, coverage_log)}"
    shortfall = None if coverage is None else coverage_shortfall(coverage, checks)
    if shortfall:
        detail += f"; {shortfall}"
    return CheckResult(
        check="tests",
        passed=coverage_passed and shortfall is None,
        detail=detail,
        test_command=checks.tests,
        changed_line_coverage=coverage,
    )


def _run_logged(check_command: str, place: _CheckPlace, log: Path) -> int:
    """Run the command through the login shell of `project_shell` in the checkout of `place`, as
    `[setup]` steps run, write its whole output to `log`, print where the output is, and return its
    exit status. A command run in the test slot inherits the slot's descriptor, so the slot stays held
    while the command runs. The command runs at low OS priority, so that the human's apps stay
    responsive."""
    status = command.run_to_log(
        [*project_shell(), check_command],
        place.top,
        dict(os.environ),
        log,
        purpose=RunPurpose(name=f"the check {log.stem}", pr=place.pr),
        inherited_descriptors=() if place.slot is None else (place.slot,),
        low_priority=True,
    )
    print(f"`{check_command}` exited {status}; its output is in {log}")
    return status


def _detail(check_command: str, passed: bool, log: Path) -> str:
    return f"`{check_command}` {'passed' if passed else 'failed'}, output in {log}"


def _summary_line(log: Path) -> str:
    """The last line of the log that holds more than blank space and `=`, such as the summary that
    pytest prints last, without the `=` around it."""
    lines = [line.strip(" =") for line in _plain_text(log).splitlines()]
    return next((line for line in reversed(lines) if line), "the command printed nothing")


def _changed_line_coverage(log: Path) -> float | None:
    """The changed-line coverage that diff-cover printed to the log, 100 when the diff changes no
    measured line, and None when the log holds neither, as it does after diff-cover failed to start."""
    printed = _plain_text(log)
    if match := _COVERAGE_LINE.search(printed):
        return float(match["percent"])
    if _NO_MEASURED_LINE in printed:
        return _FULL_COVERAGE
    return None


def _plain_text(log: Path) -> str:
    """The text of the log without its terminal control sequences."""
    return _CONTROL_SEQUENCE.sub("", log.read_text(encoding="utf-8"))
