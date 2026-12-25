"""The two parts of a step of the arm `yesmerge` that run apart from the arm's hand-over: the cap of
the step, and the lookup of an item's issue on a resume. Each runs its commands in the primary
checkout of the trajectory's container."""

import json
import shlex

from benchmark import container
from benchmark.records import Cap
from benchmark.run import Trajectory
from yesmerge.models import FrozenModel
from yesmerge.models.deliveries import DeliveryStep
from yesmerge.origins import claude

#: The reason of each `yesmerge resolve` and `yesmerge backlog drop` of the cap.
CAP_REASON = "the benchmark's step cap passed"
#: The branch of the worker of the backlog issue `issue`.
WORKER_BRANCH = "backlog/{issue}"
#: The label of the issues that `yesmerge resolve` files for the commands of the section "After the merge".
HUMAN_ACTION_LABEL = "human-action"
#: Runs `{stop}` while the process `{pid}` of the container runs, then waits until the process ends,
#: and fails when it still runs after 60 seconds.
STOP_PROCESS = "kill -0 {pid} 2>/dev/null || exit 0\n{stop}\ntimeout 60 tail --pid={pid} -f /dev/null"
#: The most issues that one list of the repository reads.
ISSUE_LIST_LIMIT = 1000


class _PullRequest(FrozenModel):
    number: int
    state: str


class _Delivery(FrozenModel):
    pr: int
    stage: int
    closed_at: str | None
    note: str | None = None
    owner_pid: int | None = None
    owner_alive: bool = False


class _Deliveries(FrozenModel):
    deliveries: tuple[_Delivery, ...]


class _Issue(FrozenModel):
    number: int
    body: str = ""


def cap_item(trajectory: Trajectory, issue: int) -> Cap:
    """End the item of the backlog issue `issue` at the step cap. Turn the
    runner switch off, and stop the worker. End an open delivery of the item's PR with `yesmerge
    resolve`, and drop each issue that the command filed. On a resume, the delivery that an earlier run
    of the cap resolved stands in for the open delivery, as `_capped_delivery` says. An item whose PR
    did not merge, also one with a delivery before its merge, gets its open PR closed and its issue
    dropped. Turn the switch on again at the end, also after a failure."""
    name, checkout = trajectory.container, trajectory.checkout
    repository = container.checked_run(name, "gh repo view --json nameWithOwner --jq .nameWithOwner", checkout).strip()
    container.checked_run(name, f"yesmerge project set {repository} --runner off", checkout)
    try:
        branch = WORKER_BRANCH.format(issue=issue)
        _stop_worker(trajectory, branch)
        pulls = _read(_PullRequest, trajectory, f"gh pr list --head {branch} --state all --json number,state")
        numbers = {pull.number for pull in pulls}
        delivery = _capped_delivery(trajectory, numbers)
        if delivery is not None and delivery.stage >= DeliveryStep.MERGED:
            container.checked_run(name, f"gh issue close {issue}", checkout)
            return Cap(resolved_stage=delivery.stage)
        for pull in pulls:
            if pull.state == "OPEN":
                container.checked_run(name, f"gh pr close {pull.number}", checkout)
        _drop(trajectory, issue)
        return Cap(resolved_stage=None if delivery is None else delivery.stage)
    finally:
        container.checked_run(name, f"yesmerge project set {repository} --runner on", checkout)


def _capped_delivery(trajectory: Trajectory, numbers: set[int]) -> _Delivery | None:
    """The delivery of the PRs `numbers` that the cap resolves, or None when the item has none. An
    open delivery is resolved now. Without one, the newest closed delivery whose note is the cap's
    reason is the delivery that an earlier run of the cap resolved before a later command failed."""
    printed = container.checked_run(trajectory.container, "yesmerge deliveries --json", trajectory.checkout)
    rows = [row for row in _Deliveries.model_validate_json(printed).deliveries if row.pr in numbers]
    delivery = next((row for row in rows if row.closed_at is None), None)
    if delivery is not None:
        _resolve(trajectory, delivery)
        return delivery
    return next((row for row in reversed(rows) if row.note == CAP_REASON), None)


def _stop_worker(trajectory: Trajectory, branch: str) -> None:
    """Stop each background session of the branch's worker with `claude stop`, and wait until its
    process ends. The runner starts the worker with `claude --bg --name <the branch>`. A row of the
    session list can keep the pid of a process that ended, and such a session needs no stop."""
    printed = container.checked_run(trajectory.container, shlex.join(claude.SESSION_LIST), trajectory.checkout)
    for session in claude.parse_session_list(printed):
        if session.name == branch and session.pid is not None and session.short_id is not None:
            stop = STOP_PROCESS.format(pid=session.pid, stop=f"claude stop {session.short_id}")
            container.checked_run(trajectory.container, stop, trajectory.checkout)


def _resolve(trajectory: Trajectory, delivery: _Delivery) -> None:
    """Stop the process of `delivery` when it still runs, because `yesmerge resolve` refuses a
    delivery whose process lives. Then resolve the delivery, and drop each human-action issue that
    the command filed."""
    if delivery.owner_alive and delivery.owner_pid is not None:
        stop = STOP_PROCESS.format(pid=delivery.owner_pid, stop=f"kill {delivery.owner_pid}")
        container.checked_run(trajectory.container, stop, trajectory.checkout)
    listed = f"gh issue list --state open --label {HUMAN_ACTION_LABEL} --json number --limit {ISSUE_LIST_LIMIT}"
    before = {issue.number for issue in _read(_Issue, trajectory, listed)}
    script = f"yesmerge resolve {delivery.pr} --reason {shlex.quote(CAP_REASON)}"
    container.checked_run(trajectory.container, script, trajectory.checkout)
    for issue in _read(_Issue, trajectory, listed):
        if issue.number not in before:
            _drop(trajectory, issue.number)


def _drop(trajectory: Trajectory, issue: int) -> None:
    script = f"yesmerge backlog drop {issue} --reason {shlex.quote(CAP_REASON)}"
    container.checked_run(trajectory.container, script, trajectory.checkout)


def issue_of_item(trajectory: Trajectory, item: str) -> int | None:
    """The issue of the repository whose body holds the line of the item `item`, or None. The
    network can fail after GitHub created the issue and before the driver wrote its hand-over."""
    listed = f"gh issue list --state all --json number,body --limit {ISSUE_LIST_LIMIT}"
    line = f"Item: {item}"
    issues = _read(_Issue, trajectory, listed)
    return next((issue.number for issue in issues if line in issue.body.splitlines()), None)


def _read[Model: FrozenModel](model: type[Model], trajectory: Trajectory, script: str) -> list[Model]:
    """The JSON list that `script` prints in the trajectory's checkout, each entry as `model`."""
    printed = container.checked_run(trajectory.container, script, trajectory.checkout)
    return [model.model_validate(entry) for entry in json.loads(printed)]
