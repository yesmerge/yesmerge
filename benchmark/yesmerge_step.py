"""The two parts of a step of the arm `yesmerge` that run apart from the arm's hand-over: the cap of
the step, and the lookup of an item's issue on a resume. Each runs its commands in the primary
checkout of the trajectory's container."""

import json
import shlex

from benchmark import container
from benchmark.records import Cap
from benchmark.run import Trajectory
from yesmerge.models import FrozenModel

#: The reason of each `yesmerge resolve` and `yesmerge backlog drop` of the cap.
CAP_REASON = "the benchmark's step cap passed"
#: The branch of the worker of the backlog issue `issue`.
WORKER_BRANCH = "backlog/{issue}"
#: The label of the issues that `yesmerge resolve` files for the commands of the section "After the merge".
HUMAN_ACTION_LABEL = "human-action"
#: The most issues that one list of the repository reads.
ISSUE_LIST_LIMIT = 1000


class _PullRequest(FrozenModel):
    number: int
    state: str


class _Delivery(FrozenModel):
    pr: int
    stage: int
    closed_at: str | None


class _Deliveries(FrozenModel):
    deliveries: tuple[_Delivery, ...]


class _Issue(FrozenModel):
    number: int
    body: str = ""


def cap_item(trajectory: Trajectory, issue: int) -> Cap:
    """End the item of the backlog issue `issue` at the step cap. Turn the
    runner switch off, and stop the worker. End an open delivery of the item's PR with `yesmerge
    resolve`, and drop each issue that the command filed. Otherwise close the item's open PR, and
    drop the issue. Turn the switch on again at the end, also after a failure."""
    name, checkout = trajectory.container, trajectory.checkout
    repository = container.checked_run(name, "gh repo view --json nameWithOwner --jq .nameWithOwner", checkout).strip()
    container.checked_run(name, f"yesmerge project set {repository} --runner off", checkout)
    try:
        container.run(name, f"pkill --full '[b]acklog/{issue}([^0-9]|$)' || true", checkout)
        branch = WORKER_BRANCH.format(issue=issue)
        pulls = _read(_PullRequest, trajectory, f"gh pr list --head {branch} --state all --json number,state")
        numbers = {pull.number for pull in pulls}
        deliveries = _Deliveries.model_validate_json(
            container.checked_run(name, "yesmerge deliveries --json", checkout)
        )
        delivery = next((row for row in deliveries.deliveries if row.pr in numbers and row.closed_at is None), None)
        if delivery is not None:
            _resolve(trajectory, delivery.pr)
            container.checked_run(name, f"gh issue close {issue}", checkout)
            return Cap(resolved_stage=delivery.stage)
        for pull in pulls:
            if pull.state == "OPEN":
                container.checked_run(name, f"gh pr close {pull.number}", checkout)
        _drop(trajectory, issue)
        return Cap()
    finally:
        container.checked_run(name, f"yesmerge project set {repository} --runner on", checkout)


def _resolve(trajectory: Trajectory, pr: int) -> None:
    """Resolve the delivery of `pr`, and drop each human-action issue that the command filed."""
    listed = f"gh issue list --state open --label {HUMAN_ACTION_LABEL} --json number --limit {ISSUE_LIST_LIMIT}"
    before = {issue.number for issue in _read(_Issue, trajectory, listed)}
    script = f"yesmerge resolve {pr} --reason {shlex.quote(CAP_REASON)}"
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
