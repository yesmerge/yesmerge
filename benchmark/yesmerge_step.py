"""The parts of the arm `yesmerge` that run apart from the arm's hand-over: the cap of a step, the
lookup of an item's issue on a resume, the tokens of a step's Codex and Gemini runs, and the
catches of the cycle over the trajectory. Each runs its commands in the primary checkout of the
trajectory's container."""

import json
import re
import shlex
from collections import Counter
from datetime import datetime

from pydantic import TypeAdapter

from benchmark import container
from benchmark.records import Cap
from benchmark.trajectory import RunError, Trajectory
from yesmerge.domain.backlog import parse_body
from yesmerge.domain.pricing import summed_usage
from yesmerge.models import FrozenModel
from yesmerge.models.deliveries import DeliveryStep
from yesmerge.models.usage import UsageByModel
from yesmerge.origins import claude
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
#: Prints the number and the state of each sub-issue of the issue `{issue}`, as a JSON list. `gh api`
#: fills `{{owner}}` and `{{repo}}` from the repository of the current folder.
SUB_ISSUES = "gh api 'repos/{{owner}}/{{repo}}/issues/{issue}/sub_issues?per_page=100' --jq '[.[] | {{number, state}}]'"
#: The most issues that one list of the repository reads.
ISSUE_LIST_LIMIT = 1000
_USAGE: TypeAdapter[UsageByModel] = TypeAdapter(UsageByModel)
#: The session and the tokens of each Codex and Gemini run that the cycle database holds with a time
#: at or after `{start}` and before `{end}`. The runs are the review runs of `review_runs` and the
#: runs of the direction check. `challenges` holds the runs of the direction check that answered, and
#: `failed_challenge_runs` holds those that failed. The time of a review run is its `recorded_at`, the
#: time of the write of its row. The time of a run of the direction check is its `ended_at`, because
#: the schema of `YESMERGE_VERSION` of `benchmark.arms`, at migration 0045, holds no `recorded_at` in
#: those two tables. The column `usage` holds the tokens of a run, and stays NULL for a Claude run.
#: `yesmerge sql` takes no parameters, and the text of `utc_text` holds no quote.
CODEX_AND_GEMINI_TOKENS_QUERY = (
    "SELECT session_id, usage FROM ("
    "SELECT reviewer_session_id AS session_id, usage, recorded_at AS at, 0 AS source, id FROM review_runs "
    "UNION ALL SELECT session_id, usage, ended_at, 1, id FROM challenges "
    "UNION ALL SELECT session_id, usage, ended_at, 2, id FROM failed_challenge_runs"
    ") WHERE at >= '{start}' AND at < '{end}' AND usage IS NOT NULL AND session_id IS NOT NULL "
    "ORDER BY at, source, id"
)
#: The column names that `yesmerge sql` prints first for `CODEX_AND_GEMINI_TOKENS_QUERY`.
CODEX_AND_GEMINI_TOKENS_HEADER = "session_id\tusage"
#: The count of each catch of the cycle in the container's cycle database, by the catch's label, but
#: for the findings of the review, which `FINDINGS_QUERY` reads. A catch is one of these events:
#: - `stage D, <the check>`: a row of `evidence_checks` that failed. A rerun at the same head
#:   replaces the row, so a failed row stands only when the head moved on or the trajectory ended.
#: - `stage G`: a delivery that merged, at step `{merged}` or later, and that `yesmerge resolve`
#:   closed for a reason other than `{cap}`, whatever its cause.
#: - `signal <the signal>, <the answer>`: a direction check of a PR or a file that answered, with
#:   any answer, such as `keep`.
#: `{cap}` holds its quotes doubled, as SQL writes them in a text.
CATCHES_QUERY = (
    "SELECT catch, count(*) FROM ("
    "SELECT 'stage D, ' || \"check\" AS catch FROM evidence_checks WHERE passed = 0 "
    "UNION ALL SELECT 'stage G' FROM deliveries JOIN work_items ON work_items.id = deliveries.work_item_id "
    "WHERE deliveries.stage >= {merged} AND work_items.outcome = 'resolved' AND deliveries.note <> '{cap}' "
    "UNION ALL SELECT 'signal ' || signal || ', ' || answer FROM challenges WHERE kind IN ('pr', 'file')"
    ") GROUP BY catch ORDER BY catch"
)
#: The column names that `yesmerge sql` prints first for `CATCHES_QUERY`.
CATCHES_HEADER = "catch\tcount(*)"
#: Each finding of the review: its work item, its artifact, its dedup key, and 1 when the triage
#: passed it and the worker fixed it. The schema of `YESMERGE_VERSION` of `benchmark.arms` holds no
#: `same_defect_as`, so the dedup key alone names the defect of a finding.
FINDINGS_QUERY = (
    "SELECT review_runs.work_item_id, review_findings.artifact, review_findings.dedup_key, "
    "review_findings.gate_failed = 'none' AND review_findings.fix_disposition IN ('as-proposed', 'adapted', 'replaced') "
    "AS fixed FROM review_findings JOIN review_runs ON review_runs.id = review_findings.run_id "
    "ORDER BY review_findings.id"
)
#: The label of a fixed defect of the review, by the artifact of its finding.
REVIEW_CATCHES = {"code": "stage E, code", "spec": "stage B, spec", "plan": "stage B, plan"}
#: The column names that `yesmerge sql` prints first for `FINDINGS_QUERY`.
FINDINGS_HEADER = "work_item_id\tartifact\tdedup_key\tfixed"


class _PullRequest(FrozenModel):
    number: int
    state: str


class _SubIssue(FrozenModel):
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
    """End the item of the backlog issue `issue` at the step cap. The item is the issue with each of
    its sub-issues at any depth, so that a split item ends whole. Turn the runner switch off, and stop
    the worker of each issue. End the delivery of the item's PRs that `_capped_delivery` picks, as
    `_end` does. When that delivery merged, close the issue of its PR. Close every other open PR of
    the item, and drop every other open issue, sub-issues before their parent. Turn the switch on
    again at the end, also after a failure."""
    name, checkout = trajectory.container, trajectory.checkout
    repository = container.checked_run(name, "gh repo view --json nameWithOwner --jq .nameWithOwner", checkout).strip()
    container.checked_run(name, f"yesmerge project set {repository} --runner off", checkout)
    try:
        return _end_item(trajectory, issue, _sub_issues(trajectory, issue))
    finally:
        container.checked_run(name, f"yesmerge project set {repository} --runner on", checkout)


def _end_item(trajectory: Trajectory, issue: int, sub_issues: list[_SubIssue]) -> Cap:
    """End the item of the issue `issue` and of its `sub_issues`, as `cap_item` says, while the
    runner switch is off. The PRs of a closed sub-issue count too, because a resume of the cap finds
    the sub-issue that an earlier run of the cap closed."""
    issues = [*(sub_issue.number for sub_issue in sub_issues if sub_issue.state == "open"), issue]
    for number in issues:
        _stop_worker(trajectory, WORKER_BRANCH.format(issue=number))
    pulls = _item_pulls(trajectory, [*(sub_issue.number for sub_issue in sub_issues), issue])
    delivery = _capped_delivery(trajectory, set(pulls))
    if delivery is not None:
        _end(trajectory, delivery)
    merged = delivery is not None and delivery.stage >= DeliveryStep.MERGED
    delivered = pulls[delivery.pr][0] if merged and delivery is not None else None
    for pull, (_, state) in pulls.items():
        if state == "OPEN":
            container.checked_run(trajectory.container, f"gh pr close {pull}", trajectory.checkout)
    for number in issues:
        if number == delivered:
            container.checked_run(trajectory.container, f"gh issue close {number}", trajectory.checkout)
        else:
            _drop(trajectory, number)
    return Cap(resolved_stage=None if delivery is None else delivery.stage)


def _item_pulls(trajectory: Trajectory, issues: list[int]) -> dict[int, tuple[int, str]]:
    """The issue and the state of each PR of the worker branches of `issues`, by the PR's number."""
    return {
        pull.number: (number, pull.state)
        for number in issues
        for pull in _read(
            _PullRequest,
            trajectory,
            f"gh pr list --head {WORKER_BRANCH.format(issue=number)} --state all --json number,state",
        )
    }


def _sub_issues(trajectory: Trajectory, issue: int) -> list[_SubIssue]:
    """Every sub-issue of the issue `issue` at any depth, open or closed, each after its own
    sub-issues. A closed sub-issue can hold an open one."""
    found: list[_SubIssue] = []
    for sub_issue in _read(_SubIssue, trajectory, SUB_ISSUES.format(issue=issue)):
        found.extend([*_sub_issues(trajectory, sub_issue.number), sub_issue])
    return found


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


def codex_and_gemini_tokens(trajectory: Trajectory, start: datetime, end: datetime) -> UsageByModel:
    """The tokens of the Codex and Gemini runs whose time lies from `start` up to `end`, the review
    runs and the runs of the direction check, answered or failed. `CODEX_AND_GEMINI_TOKENS_QUERY`
    gives the time of each run. `yesmerge sql` reads them from the container's cycle database. The
    window takes the runs of every issue that the step's worker filed too, as `step_tokens` of
    `benchmark.run` takes every Claude session of the window. The time of a run puts the run into one
    step only, and `_record` of `benchmark.run` starts each window at the end of the one before. A run
    of the direction check that ends before `end` and whose row YesMerge writes after this read counts
    in no step. The column `usage` of a run holds the tokens of its whole session, so
    each session counts once, with its newest run. A Claude run leaves the column empty, and the
    step's transcripts count its tokens."""
    query = CODEX_AND_GEMINI_TOKENS_QUERY.format(start=utc_text(start), end=utc_text(end))
    sessions = {row[0]: row[1] for row in _sql_rows(trajectory, query, CODEX_AND_GEMINI_TOKENS_HEADER)}
    return summed_usage(_USAGE.validate_json(usage) for usage in sessions.values())


def catches(trajectory: Trajectory) -> dict[str, int]:
    """The count of each catch of the cycle in the container's cycle database, by the catch's label:
    the catches of `CATCHES_QUERY`, and the defects of the review that `_fixed_defects` counts. The
    container holds the database of one trajectory only, so the read needs no window, and it sees the
    newest triage of each finding."""
    query = CATCHES_QUERY.format(merged=int(DeliveryStep.MERGED), cap=CAP_REASON.replace("'", "''"))
    counted = Counter({label: int(count) for label, count in _sql_rows(trajectory, query, CATCHES_HEADER)})
    counted.update(_fixed_defects(_sql_rows(trajectory, FINDINGS_QUERY, FINDINGS_HEADER)))
    return dict(sorted(counted.items()))


def _fixed_defects(findings: list[list[str]]) -> Counter[str]:
    """The count of fixed defects of the review, by the label of `REVIEW_CATCHES`, from the rows of
    `FINDINGS_QUERY`. A defect is one dedup key of one PR, and it counts once when one of its
    findings is fixed. The label is the artifact of the first fixed finding of the defect."""
    labels: dict[tuple[str, str], str] = {}
    for item, artifact, key, fixed in findings:
        if fixed == "1":
            labels.setdefault((item, key), REVIEW_CATCHES[artifact])
    return Counter(labels.values())


def _sql_rows(trajectory: Trajectory, query: str, header: str) -> list[list[str]]:
    """The columns of each row that `yesmerge sql --readonly` prints for `query` in the container.
    Refuse an output whose first line is not `header`, the names of the columns."""
    printed = container.checked_run(
        trajectory.container, f"yesmerge sql --readonly {shlex.quote(query)}", trajectory.checkout
    )
    first, *lines = printed.splitlines()
    if first != header:
        raise RunError(f"yesmerge sql printed the columns {first!r} in place of {header!r}")
    return [line.split("\t") for line in lines]


def _read[Model: FrozenModel](model: type[Model], trajectory: Trajectory, script: str) -> list[Model]:
    """The JSON list that `script` prints in the trajectory's checkout, each entry as `model`."""
    printed = container.checked_run(trajectory.container, script, trajectory.checkout)
    return [model.model_validate(entry) for entry in json.loads(printed)]
