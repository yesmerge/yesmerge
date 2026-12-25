"""The three parts of a step of the arm `yesmerge` that run apart from the arm's hand-over: the cap
of the step, the lookup of an item's issue on a resume, and the tokens of the step's Codex and
Gemini reviews. Each runs its commands in the primary checkout of the trajectory's container."""

import json
import re
import shlex
from datetime import datetime
from pathlib import Path

from benchmark import container
from benchmark.records import Cap
from benchmark.trajectory import Trajectory
from yesmerge.domain.backlog import parse_body
from yesmerge.domain.pricing import summed_usage
from yesmerge.models import FrozenModel
from yesmerge.models.deliveries import DeliveryStep
from yesmerge.models.usage import UsageByModel
from yesmerge.origins import claude
from yesmerge.store.connection import DATABASE_PATH_VARIABLE, DEFAULT_DATABASE_PATH
from yesmerge.store.rows import utc_text

#: The reason of each `yesmerge resolve` and `yesmerge backlog drop` of the cap.
CAP_REASON = "the benchmark's step cap passed"
#: The branch of the worker of the backlog issue `issue`.
WORKER_BRANCH = "backlog/{issue}"
#: The label of the issues that `yesmerge resolve` files for the commands of the section "After the merge".
HUMAN_ACTION_LABEL = "human-action"
#: The Source line of an issue that `yesmerge resolve` files for a command of the PR `{pr}`.
FILED_COMMAND_SOURCE = r'command \d+ of the section "After the merge" of #{pr}'
#: Runs `{stop}` while the process `{pid}` of the container runs, then waits until the process ends,
#: and fails when it still runs after 60 seconds.
STOP_PROCESS = "kill -0 {pid} 2>/dev/null || exit 0\n{stop}\ntimeout 60 tail --pid={pid} -f /dev/null"
#: The most issues that one list of the repository reads.
ISSUE_LIST_LIMIT = 1000
#: The cycle database of the container, as `chosen_database_path` of `yesmerge.store.connection`
#: chooses it for the container's user.
CYCLE_DATABASE = f'"${{{DATABASE_PATH_VARIABLE}:-$HOME/{DEFAULT_DATABASE_PATH.relative_to(Path.home()).as_posix()}}}"'
#: The reviewer session and the tokens of each review run recorded at or after the first parameter
#: and before the second, whose column `usage` holds tokens. `yesmerge review record` writes the
#: column for a Codex or a Gemini run.
REVIEW_TOKENS_QUERY = (
    "SELECT reviewer_session_id AS session_id, usage FROM review_runs "
    "WHERE recorded_at >= ? AND recorded_at < ? AND usage IS NOT NULL ORDER BY recorded_at, id"
)
#: Prints as a JSON list the rows that the query of its second argument returns from the database
#: file of its first argument, with the later arguments as the query's parameters. It opens the file
#: read-only, so that the read changes nothing of the container's cycle. The image's Python runs it,
#: because the image has no `sqlite3` program.
PRINT_ROWS = """\
import json, sqlite3, sys
path, query, *parameters = sys.argv[1:]
connection = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
connection.row_factory = sqlite3.Row
rows = connection.execute(query, parameters).fetchall()
print(json.dumps([dict(row) | {"usage": json.loads(row["usage"])} for row in rows]))
"""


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


class _ReviewTokens(FrozenModel):
    session_id: str
    usage: UsageByModel


def cap_item(trajectory: Trajectory, issue: int) -> Cap:
    """End the item of the backlog issue `issue` at the step cap. Turn the
    runner switch off, and stop the worker. End the delivery of the item's PR that `_capped_delivery`
    picks, as `_end` does. An item whose PR did not merge, also one with a delivery before its merge,
    gets its open PR closed and its issue dropped. Turn the switch on again at the end, also after a
    failure."""
    name, checkout = trajectory.container, trajectory.checkout
    repository = container.checked_run(name, "gh repo view --json nameWithOwner --jq .nameWithOwner", checkout).strip()
    container.checked_run(name, f"yesmerge project set {repository} --runner off", checkout)
    try:
        branch = WORKER_BRANCH.format(issue=issue)
        _stop_worker(trajectory, branch)
        pulls = _read(_PullRequest, trajectory, f"gh pr list --head {branch} --state all --json number,state")
        numbers = {pull.number for pull in pulls}
        delivery = _capped_delivery(trajectory, numbers)
        if delivery is not None:
            _end(trajectory, delivery)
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
    """The delivery of the PRs `numbers` that the cap ends: the open delivery, else the newest
    delivery when its note is the cap's reason, or None. The newest delivery with the cap's reason is
    the delivery that an earlier run of the cap resolved before a later command failed."""
    printed = container.checked_run(trajectory.container, "yesmerge deliveries --json", trajectory.checkout)
    rows = [row for row in _Deliveries.model_validate_json(printed).deliveries if row.pr in numbers]
    delivery = next((row for row in rows if row.closed_at is None), None)
    if delivery is None and rows and rows[-1].note == CAP_REASON:
        return rows[-1]
    return delivery


def _stop_worker(trajectory: Trajectory, branch: str) -> None:
    """Stop each background session of the branch's worker with `claude stop`, and wait until its
    process ends. The runner starts the worker with `claude --bg --name <the branch>`. A row of the
    session list can keep the pid of a process that ended, and such a session needs no stop."""
    printed = container.checked_run(trajectory.container, shlex.join(claude.SESSION_LIST), trajectory.checkout)
    for session in claude.parse_session_list(printed):
        if session.name == branch and session.pid is not None and session.short_id is not None:
            stop = STOP_PROCESS.format(pid=session.pid, stop=f"claude stop {session.short_id}")
            container.checked_run(trajectory.container, stop, trajectory.checkout)


def _end(trajectory: Trajectory, delivery: _Delivery) -> None:
    """Resolve `delivery` while it is open, as `_resolve` does. Then drop each open human-action issue
    whose Source line names a command of the delivery's PR, the issues that `yesmerge resolve`
    filed. A resume drops the issues that an earlier run filed and left open."""
    if delivery.closed_at is None:
        _resolve(trajectory, delivery)
    listed = f"gh issue list --state open --label {HUMAN_ACTION_LABEL} --json number,body --limit {ISSUE_LIST_LIMIT}"
    filed = re.compile(FILED_COMMAND_SOURCE.format(pr=delivery.pr))
    for issue in _read(_Issue, trajectory, listed):
        if filed.fullmatch(parse_body(issue.body).source or ""):
            _drop(trajectory, issue.number)


def _resolve(trajectory: Trajectory, delivery: _Delivery) -> None:
    """Stop the process of `delivery` when it still runs, because `yesmerge resolve` refuses a
    delivery whose process lives. Then resolve the delivery."""
    if delivery.owner_alive and delivery.owner_pid is not None:
        stop = STOP_PROCESS.format(pid=delivery.owner_pid, stop=f"kill {delivery.owner_pid}")
        container.checked_run(trajectory.container, stop, trajectory.checkout)
    script = f"yesmerge resolve {delivery.pr} --reason {shlex.quote(CAP_REASON)}"
    container.checked_run(trajectory.container, script, trajectory.checkout)


def _drop(trajectory: Trajectory, issue: int) -> None:
    script = f"yesmerge backlog drop {issue} --reason {shlex.quote(CAP_REASON)}"
    container.checked_run(trajectory.container, script, trajectory.checkout)


def issue_of_item(trajectory: Trajectory, item: str) -> int | None:
    """The issue of the repository whose body holds the line of the item `item`, or None. The
    network can fail after GitHub created the issue and before the driver wrote its hand-over. The
    line can stand in the quote of the human's words, which starts each line with `> `."""
    listed = f"gh issue list --state all --json number,body --limit {ISSUE_LIST_LIMIT}"
    line = f"Item: {item}"
    issues = _read(_Issue, trajectory, listed)
    return next(
        (issue.number for issue in issues if line in (text.removeprefix("> ") for text in issue.body.splitlines())),
        None,
    )


def review_tokens(trajectory: Trajectory, start: datetime, end: datetime) -> UsageByModel:
    """The tokens of the Codex and Gemini review runs recorded from `start` up to `end`, from
    `review_runs` of the container's cycle database. The window takes the reviews of every issue
    that the step's worker filed too, as `step_tokens` of `benchmark.run` takes every Claude session
    of the window. The time of its record puts each run into one step only. The column `usage` of a
    run holds the tokens of its whole reviewer session, so each session counts once, with its newest
    run. A Claude reviewer leaves the column empty, and the step's transcripts count its tokens."""
    window = [utc_text(start), utc_text(end)]
    script = f"python3 -c {shlex.quote(PRINT_ROWS)} {CYCLE_DATABASE} {shlex.join([REVIEW_TOKENS_QUERY, *window])}"
    runs = _read(_ReviewTokens, trajectory, script)
    return summed_usage({run.session_id: run.usage for run in runs}.values())


def _read[Model: FrozenModel](model: type[Model], trajectory: Trajectory, script: str) -> list[Model]:
    """The JSON list that `script` prints in the trajectory's checkout, each entry as `model`."""
    printed = container.checked_run(trajectory.container, script, trajectory.checkout)
    return [model.model_validate(entry) for entry in json.loads(printed)]
