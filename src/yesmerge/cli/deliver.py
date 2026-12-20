"""`yesmerge deliver <pr>`: the delivery sequence, run in the primary checkout of the project whose
repository holds the current folder. The command leaves the PR to another session in a turn that
holds the PR's branch, after a short wait for that session to come to rest. It opens or resumes
the PR's delivery row, so that only one delivery of the project is open at a time. It runs the gate and the merge-result rerun, reads the approval again
right before the merge call, merges, files the sub-issues of each short manifest that the PR adds,
and keeps the issue of a `backlog/<n>` branch open. It then runs the `[deliver]` deploy, migrate and
verify commands, and closes that issue once the probes passed, unless the PR body's section "After the
merge" holds a command. A rerun resumes at the row's step. Each step prints its local time as it ends.
A deploy that moved the database's schema version hands the steps after it to the release that the
deploy installed, because this process's models may no longer fit the tables. A refusal by a stuck
delivery posts one comment on that delivery's PR."""

import os
import sys
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

from pydantic import ValidationError

from yesmerge.cli import gate
from yesmerge.cli.backlog import (
    MergedBranch,
    PlanFiling,
    close_the_delivered_issue,
    file_the_plans,
    reopen_an_issue_that_the_merge_closed,
)
from yesmerge.cli.blocking import tell_the_stuck_pr
from yesmerge.cli.lease import bind_a_late_worker
from yesmerge.cli.note import project_database, refuse_outside_primary_checkout
from yesmerge.cli.test_slots import DELIVERY_RERUN, test_slot
from yesmerge.cli.tier import tier_state_of
from yesmerge.cli.work_items import work_item_of_pr
from yesmerge.config import load_machine_config
from yesmerge.domain.after_the_merge import after_the_merge_commands, fenced
from yesmerge.domain.backlog import closes_at_the_merge
from yesmerge.domain.deliveries import migration_apply_problem, plan_opening
from yesmerge.domain.escapes import EscapeProblem, escape_line_of, escape_summary
from yesmerge.domain.gate import approval as approval_check
from yesmerge.domain.gate import refused_checks
from yesmerge.domain.kinds import backlog_issue
from yesmerge.domain.leases import CALLER_SESSION_VARIABLE, stale_lease_reason
from yesmerge.domain.tiers import documentation_only_detail, is_documentation_only
from yesmerge.domain.wedge import at_rest
from yesmerge.models import FrozenModel, Project, YesMergeError
from yesmerge.models.deliveries import (
    DEPLOYED_AT_VARIABLE,
    MERGE_SHA_VARIABLE,
    PREVIOUS_SHA_VARIABLE,
    Delivery,
    DeliveryClosing,
    DeliveryFacts,
    DeliveryRequest,
    DeliveryStep,
    JudgedDelivery,
    MigrationApplyFacts,
    OpeningRefusedError,
    Owner,
    Probe,
    StepWrite,
    Verification,
    ways_out,
)
from yesmerge.models.gate import CheckOutcome
from yesmerge.models.github import PullRequest
from yesmerge.models.work import BranchLease, WorkItem
from yesmerge.origins import claude, command, git, github, processes
from yesmerge.project import (
    DeliverCommand,
    ProjectConfig,
    Step,
    default_branch_of,
    load_project_config,
)
from yesmerge.project.commands import run_step
from yesmerge.store.connection import Connection
from yesmerge.store.deliveries import (
    close_delivery,
    hand_off_deployed,
    open_deliveries_of_project,
    open_delivery,
    write_deployed_at,
    write_migration_files,
    write_step,
)
from yesmerge.store.migrate import schema_version
from yesmerge.store.work import open_lease_of_branch

_CLOCK = "%H:%M:%S"
#: How long the command waits for another session in a turn on the PR's branch to come to rest. The
#: wait covers two workers. The first worker's Stop hook read the approval rows before
#: `yesmerge approve` recorded the human's yes, and the hook's run lasts at most 12 seconds. The
#: second worker's Stop hook refused its approval request for another reason, such as a dead link,
#: and the worker writes the request again. The rest of the 60 seconds is for that rewrite.
HOLDER_REST_WAIT_SECONDS = 60.0
#: How often the wait reads the holder again.
_HOLDER_POLL_SECONDS = 5.0
#: How long the run that merges the PR waits for GitHub to close an issue that the PR's body closes.
#: GitHub closes the issue 1 to 2 seconds after the merge. A later close is opened again at step 3.
MERGE_CLOSE_WAIT_SECONDS = 10.0
#: How often that wait reads the issue again.
_MERGE_CLOSE_POLL_SECONDS = 1.0


class _VerifyOutput(FrozenModel):
    """What the `[deliver] verify` command prints when its probes ran, green or red."""

    probes: tuple[Probe, ...]


def deliver(pr: int) -> int:
    """Carry the PR's delivery as far as it goes. Exit 0 once its probes passed, and 1 otherwise. After a
    deploy that moved the schema version, replace this process with the installed release, which runs
    the later steps."""
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (connection, project):
        refuse_outside_primary_checkout(project, "deliver", timeout)
        item = work_item_of_pr(connection, project, pr, timeout)
        if item.outcome is not None:
            raise YesMergeError(f"the work item of #{pr} closed as {item.outcome}; nothing is left to deliver")
        config = load_project_config(project.primary_checkout)
        _refuse_a_working_holder(connection, item, config.runner.job_command_markers)
        pull = github.pull_request(project.repo, pr, timeout)
        try:
            row = _opened(connection, project, item, pull, timeout)
        except OpeningRefusedError as refused:
            tell_the_stuck_pr(project, refused.row, item, config.deliver.time_limit(), timeout)
            raise
        code = _Sequence(connection, project, config, item, pr, timeout, row).carry_on(pull)
    if code is None:
        run_the_installed_release()
    return code


def run_the_installed_release() -> NoReturn:
    """Replace this process with the same command line run by the release installed now, as
    `command.replace_this_process` says. The new process resumes the delivery at its step."""
    command.replace_this_process(sys.executable, sys.orig_argv)


def _refuse_a_working_holder(connection: Connection, item: WorkItem, job_markers: Sequence[str]) -> None:
    """Refuse the delivery while another session in a turn holds the PR's branch, or while the worker
    of a runner's claim starts, so that the PR has one deliverer. A holder in a turn first gets
    `HOLDER_REST_WAIT_SECONDS` to come to rest, such as a worker that ends its turn at its approval
    request while the human's yes is recorded. A holder at rest leaves the delivery to this session.
    `job_markers` are the project's job command markers."""
    deadline = time.monotonic() + HOLDER_REST_WAIT_SECONDS
    while (working := _working_holder(connection, item, job_markers)) is not None:
        held, in_a_turn = working
        if not in_a_turn or time.monotonic() >= deadline:
            state = "which is in a turn on the branch" if in_a_turn else "whose worker starts"
            raise YesMergeError(f"{item.branch} is held by {held.held_by}, {state}; leave the delivery to that session")
        _say(f"{item.branch} is held by {held.held_by}, which is in a turn; waiting for it to come to rest")
        time.sleep(_HOLDER_POLL_SECONDS)


def _working_holder(
    connection: Connection, item: WorkItem, job_markers: Sequence[str]
) -> tuple[BranchLease, bool] | None:
    """The open lease of the PR's branch while another session in a turn holds it, or while the worker
    of a runner's claim starts, with whether a session in a turn holds it. None when no other live
    session holds the branch, or when its holder is at rest."""
    held = open_lease_of_branch(connection, item.project_id, item.branch)
    if held is None or held.session_id == os.environ.get(CALLER_SESSION_VARIABLE):
        return None
    machine = load_machine_config()
    timeout = machine.call_timeout_seconds
    sessions = claude.session_list(timeout)
    held = bind_a_late_worker(connection, held, sessions, machine)
    running = claude.running_session_ids(sessions)
    if stale_lease_reason(held, running, datetime.now(UTC), machine.lease_bind_timeout()) is not None:
        return None
    holder = next((session for session in sessions if session.session_id == held.session_id), None)
    if holder is not None and at_rest(holder, processes.process_table(timeout), job_markers):
        return None
    return held, holder is not None


def _opened(connection: Connection, project: Project, item: WorkItem, pull: PullRequest, timeout: float) -> Delivery:  # noqa: PLR0913
    """Open the delivery of the PR `pull` at its head, or resume its open row, so that only one
    delivery of the project is open at a time.
    The owners and the merges are judged outside any transaction, and `open_delivery` checks the
    judged rows again inside its own."""
    started = {row.pid: row.started_at for row in processes.process_table(timeout)}
    judged = [
        _judged(row, started, pull, project.repo, timeout) for row in open_deliveries_of_project(connection, project.id)
    ]
    pr = pull.number
    plan = plan_opening(item.id, pr, judged)
    own_pid = os.getpid()
    if own_pid not in started:
        raise YesMergeError(f"`ps` does not list this process {own_pid}, so the delivery can name no owner")
    owner = Owner(pid=own_pid, started_at=started[own_pid])
    request = DeliveryRequest(
        project_id=project.id, work_item_id=item.id, evaluated_head=pull.head_sha, owner=owner, at=datetime.now(UTC)
    )
    row = open_delivery(connection, request, plan)
    for closed in plan.closes:
        _say(f"closed delivery {closed.id} of #{closed.pr_number}: {plan.close_note}")
    if plan.resume is None:
        _say(f"opened delivery {row.id} of #{pr} at {row.evaluated_head[:8]}")
    else:
        _say(f"resumed delivery {row.id} of #{pr} at step {int(row.stage)}")
    return row


def _judged(  # noqa: PLR0913
    row: DeliveryFacts, started: Mapping[int, datetime], pull: PullRequest, repo: str, timeout: float
) -> JudgedDelivery:
    """The row with its owner judged by the process table, and, for a step-0 row whose owner is
    gone, whether its PR merged at the row's head, as GitHub says. `pull` is the delivered PR."""
    alive = row.owner_pid is not None and started.get(row.owner_pid) == row.owner_started_at
    merged_at_head = False
    if not alive and row.stage == DeliveryStep.PREPARED:
        answer = pull if row.pr_number == pull.number else github.pull_request(repo, row.pr_number, timeout)
        merged_at_head = answer.state == "MERGED" and answer.head_sha == row.evaluated_head
    return JudgedDelivery(row=row, owner_alive=alive, merged_at_head=merged_at_head)


@dataclass
class _Sequence:
    """The steps of one delivery after its opening. `row` is the delivery as its last write left
    it. A step that stops raises, and the row keeps the step it reached."""

    connection: Connection
    project: Project
    config: ProjectConfig
    item: WorkItem
    pr: int
    timeout: float
    row: Delivery

    @property
    def checkout(self) -> Path:
        return self.project.primary_checkout

    def carry_on(self, pull: PullRequest) -> int | None:
        """Run the steps from the row's step on. Returns the exit code, or `None` when the deploy
        handed the later steps to the installed release."""
        if self.row.stage == DeliveryStep.PREPARED:
            self._before_merge(pull)
        if self.row.stage == DeliveryStep.MERGED and not self._deploy():
            return None
        if self.row.stage == DeliveryStep.DEPLOYED:
            self._migrate()
        if self.row.stage == DeliveryStep.MIGRATED:
            # GitHub can close the issue later than the wait of step 0.
            self._keep_the_issue_open(pull)
            self._verify()
        if self.row.stage == DeliveryStep.VERIFIED:
            self._close_the_issue(pull)
            print(
                f"#{self.pr} is delivered and its probes passed; observe the change, then run "
                f'`yesmerge complete {self.pr} --observed "<what you saw>"`'
            )
            return 0
        print(f"the delivery of #{self.pr} keeps blocking the next merge; {ways_out(self.pr)}")
        return 1

    def _before_merge(self, pull: PullRequest) -> None:
        """Step 0: the gate, the merge-result rerun, the migration files, the second
        read of the approval, and the merge. For a PR that GitHub reports merged at the evaluated head,
        step 0 writes only the migration files, so that step 2 applies them. Step 0 then records the
        merge."""
        head = self.row.evaluated_head
        facts = gate.PullRequestFacts(gate.new_run(self.connection, self.project, cached=False), self.pr)
        if pull.state == "MERGED" and pull.head_sha == head:
            _say(f"#{self.pr} merged at {head[:8]} already, so no gate runs")
            self.row = write_migration_files(self.connection, self.row, facts.carried_migrations)
            self._record_merge(pull, facts)
            return
        result = gate.evaluate(facts)
        if not result.passed:
            print(gate.gate_table(result))
            self._close_before_merge(f"the gate refused #{self.pr}: {refused_checks(result)}")
        if result.head != head:
            self._close_before_merge(
                f"the head of #{self.pr} moved from {head[:8]} to {result.head[:8]}; `yesmerge deliver {self.pr}` "
                "delivers the new head"
            )
        _say(f"step 0: the gate passed at {head[:8]}, tier {result.tier}")
        self._rerun_merge_result(facts)
        self.row = write_migration_files(self.connection, self.row, facts.carried_migrations)
        self._read_the_approval_again(facts)
        self._merge(facts)

    def _rerun_merge_result(self, facts: gate.PullRequestFacts) -> None:
        """Run `[checks] precommit` and `[checks] tests` on the default branch merged with the head,
        in a scratch worktree that never touches the primary checkout's files. The two checks run at
        low OS priority. The `tests` step runs in the machine's test slot of `yesmerge.cli.test_slots`,
        ahead of each waiting evidence run. A failure closes the row.
        `_merge_result` says when the checks run."""
        try:
            _say(self._merge_result(facts))
        except YesMergeError as error:
            self._close_before_merge(f"the merge-result rerun refused #{self.pr}: {error}")

    def _merge_result(self, facts: gate.PullRequestFacts) -> str:
        """The two checks on the merge result. Returns the line that says whether the checks ran and
        passed. Decision D27 of the dated report `2026-10-30-project-review.md` in the maintainer's
        private repository: when the head already contains the default branch, the merge result has the
        head's tree, which `yesmerge evidence run` tested at the head, so the checks run only when the
        default branch moved past the head. A documentation-only PR runs no checks, as the gate's
        `evidence` check needs no test run of such a PR."""
        if is_documentation_only(facts.files, self.config.checks):
            return f"#{self.pr} is {documentation_only_detail(facts.files)}, so the merge result runs no checks"
        default_branch = facts.run.default_branch
        checks = self.config.checks
        if checks is None:
            raise YesMergeError(f"{self.checkout} has no [checks] in its yesmerge.toml")
        git.fetch(self.checkout, default_branch, self.timeout)
        current = git.commit_of(self.checkout, f"origin/{default_branch}", self.timeout)
        section = self.config.deliver.merge_result
        head = self.row.evaluated_head
        git.fetch_commit(self.checkout, head, self.timeout)
        if git.is_ancestor(self.checkout, current, head, self.timeout):
            return (
                f"{head[:8]} contains {default_branch} {current[:8]}, so the merge result is the head's tree, "
                "which the evidence run tested"
            )
        environment = _with_os(section.environment)
        with git.detached_worktree(self.checkout, f"origin/{default_branch}", self.timeout) as scratch:
            git.merge_without_commit(scratch, head, self.timeout)
            for step in self.config.merge_result_steps():
                run_step(step, scratch, pr=self.pr)
            precommit = Step(name="precommit", run=checks.precommit, timeout=section.timeout)
            run_step(precommit, scratch, environment=environment, pr=self.pr, low_priority=True)
            with test_slot(DELIVERY_RERUN, self.pr, scratch) as slot:
                tests = Step(name="tests", run=checks.tests, timeout=section.timeout)
                run_step(
                    tests,
                    scratch,
                    environment=environment,
                    pr=self.pr,
                    low_priority=True,
                    inherited_descriptors=(slot,),
                )
        return f"the merge result of {head[:8]} and {default_branch} {current[:8]} passed precommit and tests"

    def _read_the_approval_again(self, facts: gate.PullRequestFacts) -> None:
        """The gate's approval check, with the approval rows and the tier read again
        right before the merge call. A hold stops the merge at any tier, and a missing yes at tier human."""
        outcome = approval_check(tier_state_of(self.connection, self.item).tier, facts.approval_facts)
        if not outcome.passed:
            self._close_before_merge(
                f"the approval, read again right before the merge, refused #{self.pr}: {outcome.detail}"
            )
        _say(f"read the approval again right before the merge: {outcome.detail}")

    def _merge(self, facts: gate.PullRequestFacts) -> None:
        """Merge the evaluated head. A failed call closes the row only when GitHub says the PR did
        not merge. `facts` holds the PR as the gate evaluated it."""
        try:
            merge_sha = github.merge(self.project.repo, self.pr, self.row.evaluated_head, self.timeout)
        except YesMergeError as refused:
            try:
                pull = github.pull_request(self.project.repo, self.pr, self.timeout)
            except YesMergeError as unanswered:
                raise YesMergeError(
                    f"the merge call failed ({refused}), and GitHub could not say whether #{self.pr} merged "
                    f"({unanswered}); the delivery stays open, and `yesmerge deliver {self.pr}` asks again"
                ) from unanswered
            if pull.state != "MERGED":
                self._close_before_merge(f"GitHub refused the merge of #{self.pr}: {refused}")
            self._wait_for_the_close_by_the_merge(pull)
            self._record_merge(pull, facts)
            return
        merge = StepWrite(stage=DeliveryStep.MERGED, merge_sha=merge_sha, merged_at=datetime.now(UTC))
        self._wait_for_the_close_by_the_merge(facts.pull_request)
        self._write_merge(merge, facts.pull_request, facts)

    def _record_merge(self, pull: PullRequest, facts: gate.PullRequestFacts) -> None:
        """Record a merge that GitHub reports, only when it merged the evaluated head."""
        head = self.row.evaluated_head
        if pull.head_sha != head or pull.merge_sha is None or pull.merged_at is None:
            raise YesMergeError(
                f"#{self.pr} merged at {pull.head_sha[:8]}, not at the evaluated head {head[:8]}; the delivery stays open"
            )
        merge = StepWrite(stage=DeliveryStep.MERGED, merge_sha=pull.merge_sha, merged_at=pull.merged_at)
        self._write_merge(merge, pull, facts)

    def _write_merge(self, merge: StepWrite, pull: PullRequest, facts: gate.PullRequestFacts) -> None:
        """File the short manifests that the PR adds, keep the issue of the PR's backlog branch open, then
        write step 1, with the row of the escape line of the PR's body. The filing and the reopen of the issue come
        first, so that a run that stops before the write finds the PR merged on its rerun, and files
        the rest and keeps the issue open then. A failed filing stops the delivery at step 0. A line with a problem is printed and
        writes no row, because the merge happened already."""
        self._file_the_plans(pull, facts)
        self._keep_the_issue_open(pull)
        line = escape_line_of(pull.body, self.pr)
        merge = merge.model_copy(update={"escape": None if isinstance(line, EscapeProblem) else line})
        self.row = write_step(self.connection, self.row, merge)
        _say(f"step 1: merged #{self.pr} as {(merge.merge_sha or '')[:8]}")
        if isinstance(line, EscapeProblem):
            _say(f"recorded no escape of #{self.pr}: {line.words}")
        elif line is not None:
            _say(f"recorded the escape: {escape_summary(line)}")

    def _file_the_plans(self, pull: PullRequest, facts: gate.PullRequestFacts) -> None:
        """File the parent and the sub-issues of each short manifest that the merged PR `pull` adds,
        as `file_the_plans` does, and print one line per plan. A failure raises with the rerun line."""
        section = self.config.project
        if section.plans_dir is None:
            return
        try:
            filing = PlanFiling(
                repo=self.project.repo,
                timeout=self.timeout,
                checkout=self.checkout,
                plans_dir=section.plans_dir,
                specs_dir=section.specs_dir,
                pr=self.pr,
                head=self.row.evaluated_head,
                branch=pull.head_branch,
                files=tuple(facts.files),
            )
            for line in file_the_plans(filing):
                _say(line)
        except YesMergeError as error:
            raise YesMergeError(f"{error}\nrun `yesmerge deliver {self.pr}` again to file the rest") from error

    def _merged_branch(self, pull: PullRequest) -> MergedBranch:
        return MergedBranch(repo=self.project.repo, timeout=self.timeout, pr=self.pr, branch=pull.head_branch)

    def _wait_for_the_close_by_the_merge(self, pull: PullRequest) -> None:
        """Wait until GitHub closed issue n of the PR's `backlog/<n>` branch, when the PR's body closes it
        at the merge, so that `_keep_the_issue_open` finds the close. Only the run that merges the PR
        waits, and before the filing of the plans, which also opens a closed issue n again."""
        repo, number = self.project.repo, backlog_issue(pull.head_branch)
        if number is None or not closes_at_the_merge(pull.body, repo, number):
            return
        deadline = time.monotonic() + MERGE_CLOSE_WAIT_SECONDS
        with _noted(f"read {repo}#{number} after the merge of #{self.pr}", f"gh issue view {number} --repo {repo}"):
            while github.named_item_state(repo, number, self.timeout) == "open" and time.monotonic() < deadline:
                time.sleep(_MERGE_CLOSE_POLL_SECONDS)

    def _keep_the_issue_open(self, pull: PullRequest) -> None:
        """Open issue n of the PR's `backlog/<n>` branch again when the merge closed it, because the issue
        stays open until the delivery ends. Then post on an open issue n one comment that names the
        commands of the section "After the merge", when the PR's body holds such commands. A failed
        GitHub call prints a note and never stops the delivery, because the merge happened."""
        merged = self._merged_branch(pull)
        repo, number = merged.repo, merged.issue
        if number is None:
            return
        with _noted(
            f"keep {repo}#{number} open after the merge of #{self.pr}", f"gh issue reopen {number} --repo {repo}"
        ):
            found = reopen_an_issue_that_the_merge_closed(merged, number)
            if found == "reopened":
                _say(f"opened {repo}#{number} again, which the merge of #{self.pr} closed")
            commands = after_the_merge_commands(pull.body)
            if found != "left closed" and commands:
                self._name_the_commands(number, commands)

    def _name_the_commands(self, number: int, commands: Sequence[str]) -> None:
        """Post the comment on issue `number` that names the commands which keep the issue open, unless
        the issue holds the comment already."""
        repo, marker = self.project.repo, f"Merged in #{self.pr}."
        why = "Stays open until these commands run and the change is checked in production:"
        comment = "\n\n".join([f"{marker} {why}", *(fenced(command) for command in commands)])
        with _noted(
            f'name the commands of "After the merge" of #{self.pr} on {repo}#{number}',
            f'gh issue comment {number} --repo {repo} --body "{marker} Stays open until its commands run."',
        ):
            if not github.comments_by_marker(repo, number, marker, self.timeout):
                github.add_comment(repo, number, comment, self.timeout)

    def _close_the_issue(self, pull: PullRequest) -> None:
        """Close issue n of the PR's `backlog/<n>` branch as `close_the_delivered_issue` does, once the
        probes passed. `yesmerge complete` closes the issue of a PR whose body holds a command under
        "After the merge". A failed GitHub call prints a note and stops nothing, because
        `yesmerge complete` closes the issue then."""
        merged = self._merged_branch(pull)
        if after_the_merge_commands(pull.body):
            return
        with _noted(
            f"close {merged.repo}#{merged.issue} after the delivery of #{self.pr}",
            f"gh issue close {merged.issue} --repo {merged.repo} --reason completed",
        ):
            said = close_the_delivered_issue(merged, f"Closed: #{self.pr} merged, and its deploy and probes passed.")
            if said is not None:
                _say(said)

    def _deploy(self) -> bool:
        """Step 1: the deploy command, given the merge commit as `YESMERGE_MERGE_SHA`, then `HEAD` of the primary checkout must be the merge commit. Returns
        whether this process goes on. When the deploy moved the schema version, the step-2 write reads
        no row back, and the process stops so that the installed release runs the later steps."""
        self.row = write_deployed_at(self.connection, self.row, datetime.now(UTC))
        command = self.config.deliver.deploy
        version_before_deploy = schema_version(self.connection)
        if command is not None:
            merge_sha = self._merge_sha()
            self._run("deploy", command, _with_os({MERGE_SHA_VARIABLE: merge_sha}))
            head = git.head_commit(self.checkout, self.timeout)
            if head != merge_sha:
                raise YesMergeError(
                    f"after the deploy, HEAD of {self.checkout} is {head[:8]}, not the merge commit "
                    f"{merge_sha[:8]}; the delivery of #{self.pr} stays at step 1"
                )
        version_after_deploy = schema_version(self.connection)
        if version_after_deploy != version_before_deploy:
            hand_off_deployed(self.connection, self.row)
            _say(
                f"step 2: deployed; the database moved from version {version_before_deploy} to "
                f"{version_after_deploy}, so the installed release runs the rest"
            )
            return False
        self.row = write_step(self.connection, self.row, StepWrite(stage=DeliveryStep.DEPLOYED))
        _say("step 2: deployed" if command else "step 2: no deploy command")
        return True

    def _migrate(self) -> None:
        """Step 2: the migrate command, only for a delivery that carries migration files, and only
        under the delivery's authorisation of the apply."""
        files = self.row.migration_files or ()
        command = self.config.deliver.migrate
        if files and command is not None:
            problem = migration_apply_problem(self._migration_facts())
            if problem is not None:
                raise YesMergeError(
                    f"the delivery of #{self.pr} does not authorise the production apply: {problem}; it stays at "
                    f"step 2. Apply `{command.run}` by hand only on the human's approval. The guard warns on the "
                    "command, so confirm the warning only after that approval"
                )
            self._run("migrate", command)
        self.row = write_step(self.connection, self.row, StepWrite(stage=DeliveryStep.MIGRATED))
        _say(f"step 3: applied {', '.join(files)}" if files else "step 3: no migration")

    def _migration_approval(self) -> CheckOutcome:
        """The gate's check `approval` at the PR's current tier, which authorises the apply. Each call
        reads new facts of the PR, so that a delivery that resumes at step 2 reads them too."""
        facts = gate.PullRequestFacts(gate.new_run(self.connection, self.project, cached=False), self.pr)
        return approval_check(tier_state_of(self.connection, self.item).tier, facts.approval_facts)

    def _migration_facts(self) -> MigrationApplyFacts:
        default_branch = default_branch_of(self.config.project, self.checkout, self.timeout)
        git.fetch(self.checkout, default_branch, self.timeout)
        glob, files = self.config.deliver.migrations or "", self.row.migration_files or ()
        checkout = git.checkout_state(self.checkout, default_branch, glob, files, self.timeout)
        return MigrationApplyFacts(
            delivery=self.row,
            pr=self.pr,
            approval=self._migration_approval(),
            default_branch=default_branch,
            checkout=checkout,
            now=datetime.now(UTC),
        )

    def _verify(self) -> None:
        """Step 3: the verify command. Its probes all passing move the row to step 4. A red probe
        keeps step 3 with the result, and a command that could not run records nothing."""
        command = self.config.deliver.verify
        if command is None:
            self.row = write_step(self.connection, self.row, StepWrite(stage=DeliveryStep.VERIFIED))
            _say("step 4: no verify command")
            return
        try:
            printed = self._run("verify", command, _with_os(self._verify_environment()))
            probes = _VerifyOutput.model_validate_json(printed).probes
        except (YesMergeError, ValidationError) as error:
            raise YesMergeError(f"the verify command could not run: {error}") from error
        verification = Verification(measured_at=datetime.now(UTC), probes=probes)
        step = DeliveryStep.VERIFIED if verification.passed else DeliveryStep.MIGRATED
        self.row = write_step(self.connection, self.row, StepWrite(stage=step, verification=verification))
        red = len([probe for probe in probes if not probe.passed])
        _say("step 4: every probe passed" if verification.passed else f"step 3: {red} of {len(probes)} probes red")
        for probe in probes:
            print(f"  {'PASS' if probe.passed else 'FAIL'}  {probe.name}  {probe.detail}")

    def _verify_environment(self) -> dict[str, str]:
        """The verify contract: the merge commit, its first parent, and the start of the deploy in
        UTC, to the second."""
        merge_sha, deployed_at = self._merge_sha(), self.row.deployed_at
        if deployed_at is None:
            raise AssertionError(f"delivery {self.row.id} stands at step {self.row.stage} without a deploy")
        return {
            MERGE_SHA_VARIABLE: merge_sha,
            PREVIOUS_SHA_VARIABLE: git.commit_of(self.checkout, f"{merge_sha}^1", self.timeout),
            DEPLOYED_AT_VARIABLE: deployed_at.astimezone(UTC).replace(microsecond=0).isoformat(),
        }

    def _merge_sha(self) -> str:
        """The merge commit of a delivery at step 1 or later."""
        if self.row.merge_sha is None:
            raise AssertionError(f"delivery {self.row.id} stands at step {self.row.stage} without a merge")
        return self.row.merge_sha

    def _run(self, name: str, command: DeliverCommand, environment: Mapping[str, str] | None = None) -> str:
        """Run a `[deliver]` command in the primary checkout. A failure stops the delivery at its step."""
        try:
            return run_step(
                Step(name=name, run=command.run, timeout=command.timeout),
                self.checkout,
                environment=environment,
                pr=self.pr,
            )
        except YesMergeError as error:
            raise YesMergeError(
                f"{error}\nthe delivery of #{self.pr} stays at step {int(self.row.stage)}; run "
                f"`yesmerge deliver {self.pr}` again after the fix"
            ) from error

    def _close_before_merge(self, reason: str) -> NoReturn:
        """Close the row at step 0 with the reason, which nothing blocks, and stop."""
        close_delivery(self.connection, self.row, DeliveryClosing(note=reason, at=datetime.now(UTC)))
        raise YesMergeError(f"{reason}; the delivery closed at step 0")


@contextmanager
def _noted(step: str, command: str) -> Generator[None]:
    """Print a note in place of a failure of the block, with the command that takes the step by hand."""
    try:
        yield
    except YesMergeError as error:
        print(f"could not {step}: {error}; run `{command}`", file=sys.stderr)


def _with_os(extra: Mapping[str, str]) -> dict[str, str]:
    """This process's environment with `extra` added over it."""
    return {**os.environ, **extra}


def _say(text: str) -> None:
    print(f"{datetime.now().astimezone():{_CLOCK}}  {text}")
