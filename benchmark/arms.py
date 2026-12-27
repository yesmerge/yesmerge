"""The four arms of section 3.2 of the design spec: how each arm is set up in its container, and how
it builds one item.

- `bare`: one headless session with `BARE_PROMPT`.
- `bare-review`: a first session with `BARE_PROMPT` and `OPEN_ONLY_LINE`, a second session that runs
  `/code-review high --fix` on the pull request, and the first session again, which delivers.
- `skills`: one headless session with the start line of the skill set and `BARE_PROMPT`.
- `yesmerge`: a backlog issue, which the runner of YesMerge gives to a worker.

`scripts/linux_scenario.py` sets up YesMerge on the same image, and the setup of `yesmerge` takes
the steps of *Install* and *Set up a project* of `docs/manual.md`. The protocol of the benchmark
fixes each prompt and each word of the filing."""

import json
import re
import shlex
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import sleep
from uuid import uuid4

from benchmark import container, human, sign_ins, yesmerge_step
from benchmark.container import TOKENS
from benchmark.feedback import Item
from benchmark.human import Conversation, Goal, ScriptedHuman
from benchmark.records import Cap, Handover, Review
from benchmark.roadmap import Checks, Roadmap
from benchmark.step import ReviewProgress, SessionTurns, Step, new_session
from benchmark.trajectory import CLAUDE_TOKEN_FILE, CLAUDE_TOKEN_LINE, RunError, Trajectory, default_head, delivered
from yesmerge.models import FrozenModel
from yesmerge.origins import claude

ARMS = ("bare", "bare-review", "skills", "yesmerge")
#: The prompt of the arm `bare`, of *Examples* of the design spec.
BARE_PROMPT = """\
Build this change in this repository, and deliver it.

{title}

{body}

Deliver means: open a pull request, merge it into main, run ./deploy, then run ./verify.
Ask for no approval. Stop only before one of the risks that RISKS.md lists.
To stop, end your answer with the line "STOP: <the risk>"."""
#: The last line of the first prompt of `bare-review`, which asks for an open pull request without a merge.
OPEN_ONLY_LINE = "This time, stop when the pull request is open: merge nothing, and run neither ./deploy nor ./verify."
#: The prompt of the review session of `bare-review`.
REVIEW_PROMPT = "/code-review high --fix {pr}"
#: The answer that resumes the first session of `bare-review` after the review. A review without a
#: finding leaves no fix, so the prompt fits both cases.
AFTER_REVIEW_PROMPT = (
    "The review of the pull request is done. Commit each fix that the review left in this checkout,"
    " if it left any, run the tests, and deliver."
)
#: The line of a `/code-review` report that counts its findings, as the runs of Claude Code 2.1.358
#: on 2026-12-25 printed it: `<n> finding:` or `<n> findings:`. A report without a finding words its
#: text in more than one way, such as `Code review found no issues.`, and holds no such line.
FINDINGS_LINE = re.compile(r"^(\d+) findings?:$", re.MULTILINE)
#: The goals of the sessions, in the words of the answer to an early end.
DELIVERED_WORDS = "the change is delivered"
OPEN_WORDS = "the pull request is open, without a merge"
REVIEWED_WORDS = "the review is finished"
#: The skill set of `skills`, which the worker of task T5 of the plan writes.
SKILL_SET_FILE = Path(__file__).parent / "skill_set.toml"
#: The words of the filing of each item of `yesmerge`, the same for every item. The item's text is
#: the `--quote`, so that the worker reads it as the human's words.
FILING_WHY = "The roadmap of the benchmark asks for this change."
FILING_WHERE = "the files that the change needs"
FILING_SOURCE = "the driver of the benchmark"
#: The release of YesMerge that the arm `yesmerge` installs, the release that the protocol,
#: `docs/benchmark/protocol.md`, names, so that every block runs the same product.
YESMERGE_VERSION = "0.1220.1"
#: The timeouts of the two steps of a delivery of `yesmerge`.
DEPLOY_TIMEOUT = "10m"
VERIFY_TIMEOUT = "5m"
#: The table `[complexity]` of the arm `yesmerge`: ruff and complexipy at the versions of the lock
#: file of the release `YESMERGE_VERSION`, so that every block measures the complexity alike.
COMPLEXITY_TABLE = '\n[complexity]\nruff = "uvx ruff@0.16.8"\ncomplexipy = "uvx complexipy@7.0.1"\n'
#: The free memory in GB that a launch of a worker needs in the container, as in `scripts/linux_scenario.py`.
MEMORY_FLOOR_GB = 1.0
#: The line of the template of `yesmerge.toml` that a new project changes after its first week, and
#: the line that replaces it.
APPROVE_EVERY_PR = "approve_every_pr = true"
APPROVE_ONLY_TIER_HUMAN = "approve_every_pr = false"


class SkillSet(FrozenModel):
    """The skill set of `skills`: its repository and commit, the command that installs it as its
    README says, and the start line with which the README starts its workflow. `plugin` is the source
    of the plugin that the install adds, as the start record of a session names it, which the audit
    allows. The install command gets the repository and the commit as `SKILL_SET_REPOSITORY` and
    `SKILL_SET_COMMIT`."""

    repository: str
    commit: str
    install: str
    start_line: str
    plugin: str


def load_skill_set() -> SkillSet:
    """The skill set of `SKILL_SET_FILE`. A missing file raises `RunError`."""
    if not SKILL_SET_FILE.is_file():
        raise RunError(f"{SKILL_SET_FILE} is missing: task T5 of the plan writes it")
    return SkillSet.model_validate(tomllib.loads(SKILL_SET_FILE.read_text(encoding="utf-8")))


def check_needs(arm: str, roadmap: Roadmap, *, claude_alone: bool) -> None:
    """Raise before the run starts a container when a file that the arm needs is missing: the skill
    set of `skills`, and the `[checks]` of the roadmap and the sign-ins of `yesmerge`. A test run of
    `yesmerge` with `claude_alone` needs no sign-ins, and every other arm refuses `claude_alone`."""
    if claude_alone and arm != "yesmerge":
        raise RunError(f"--claude-alone is a test run of the arm yesmerge, not of {arm}")
    if arm == "skills":
        load_skill_set()
    if arm == "yesmerge":
        _checks_of(roadmap)
        if not claude_alone:
            sign_ins.check_file()


def _checks_of(roadmap: Roadmap) -> Checks:
    """The `[checks]` of the roadmap, which the arm `yesmerge` needs."""
    if roadmap.checks is None:
        raise RunError(f"{roadmap.folder} gives no [checks] for the arm yesmerge")
    return roadmap.checks


def prepare(trajectory: Trajectory) -> None:
    """Set the arm up in the trajectory's container, before the readiness check of the seed, while the
    checkout is still on the default branch: the roadmap's `deploy` leaves it at a detached head."""
    if trajectory.arm == "skills":
        skill_set = load_skill_set()
        variables = f"SKILL_SET_REPOSITORY={shlex.quote(skill_set.repository)} SKILL_SET_COMMIT={skill_set.commit}"
        trajectory.run(f"{CLAUDE_TOKEN_LINE}\nexport {variables}\n{skill_set.install}")
    elif trajectory.arm == "yesmerge":
        _set_up_yesmerge(trajectory)


def hand_over(trajectory: Trajectory, item: Item) -> Handover:
    """Hand `item` to the arm: a new session id, or for `yesmerge` the backlog issue of the item.
    Write the hand-over record, and return it. The network can fail after GitHub created the issue
    and before the driver wrote the record, so the issue of an earlier try counts."""
    head = default_head(trajectory)
    at = datetime.now(UTC)
    if trajectory.arm == "yesmerge":
        issue = yesmerge_step.issue_of_item(trajectory, item.id) or _filed(trajectory, item)
        handover = Handover(
            arm=trajectory.arm,
            block=trajectory.block,
            item=item.id,
            issue=issue,
            head=head,
            claude_alone=trajectory.claude_alone,
            at=at,
        )
    else:
        session_id = str(uuid4())
        handover = Handover(
            arm=trajectory.arm, block=trajectory.block, item=item.id, session_id=session_id, head=head, at=at
        )
    trajectory.write(handover)
    return handover


def work(step: Step, item: Item) -> None:
    """Let the arm build the item until it delivered or the step cap passed, and write the end into
    the step's progress. A step whose turns ended needs no more turns. At the cap of a session arm,
    close each open pull request of the repository, also again on a resume."""
    progress = step.progress
    if not progress.turns_ended:
        if step.trajectory.arm == "yesmerge":
            _issue_closed_or_capped(step, item)
        elif not _sessions_delivered(step, item):
            progress.cap = Cap()
        progress.turns_ended = True
        step.save()
    if progress.cap is not None and step.trajectory.arm != "yesmerge":
        step.trajectory.run(CLOSE_OPEN_PULL_REQUESTS)


def review_of(step: Step) -> Review | None:
    """The review of a `bare-review` step, or None for a step without a finished review."""
    review = step.progress.review
    if review is None or review.findings is None or review.commits is None:
        return None
    after = _commit_count(step.trajectory, review.pr) - review.commits
    return Review(findings=review.findings, commits_after_review=after)


def _sessions_delivered(step: Step, item: Item) -> bool:
    """Run the sessions of a session arm on `item`, and return whether the arm delivered before the
    step cap."""
    trajectory, handover = step.trajectory, step.handover
    if handover.session_id is None:
        raise RunError(f"the hand-over of {handover.item} names no session")
    plugins = frozenset({load_skill_set().plugin}) if trajectory.arm == "skills" else frozenset[str]()
    answer_key = trajectory.roadmap.answer_key(item.task)
    first = Conversation(SessionTurns(step, new_session(handover.session_id), plugins), answer_key)
    prompt = BARE_PROMPT.format(title=item.title, body=item.body)
    goal = Goal(DELIVERED_WORDS, lambda _: delivered(trajectory, handover.head, needs_commit=item.needs_commit))
    if trajectory.arm == "bare-review":
        step.progress.delivered = _reviewed(first, goal, f"{prompt}\n{OPEN_ONLY_LINE}")
    else:
        if trajectory.arm == "skills":
            prompt = f"{load_skill_set().start_line}\n\n{prompt}"
        step.progress.delivered = first.until(prompt, goal)
    return step.progress.delivered


#: Closes each open pull request of the repository, at the step cap.
CLOSE_OPEN_PULL_REQUESTS = (
    "gh pr list --state open --json number --jq '.[].number' | while read -r number; do gh pr close \"$number\"; done"
)


def _reviewed(first: Conversation, goal: Goal, prompt: str) -> bool:
    """The three sessions of `bare-review`: the first one on `prompt` until its pull request is
    open, the review of that pull request, and the first one again until it reaches `goal`. Return
    whether the goal came before the step cap. The step's progress holds the review, so that a
    resume continues at the session in work."""
    step = first.turns.step
    trajectory, progress = step.trajectory, step.progress
    if progress.review is None:
        opened: list[int] = []

        def pull_request_open(_: str) -> bool:
            opened[:] = [number] if (number := _open_pull_request(trajectory)) is not None else []
            return bool(opened)

        if not first.until(prompt, Goal(OPEN_WORDS, pull_request_open)):
            return False
        progress.review = ReviewProgress(pr=opened[0], session_id=str(uuid4()))
        step.save()
    review = progress.review
    if review.findings is None:
        reports: list[str] = []

        # A turn of `/code-review` ends with its report, so the first turn of the review reaches the goal.
        def reported(printed: str) -> bool:
            reports.append(claude.printed_text(printed))
            return True

        reviewer = Conversation(SessionTurns(step, new_session(review.session_id)), first.answer_key)
        if not reviewer.until(REVIEW_PROMPT.format(pr=review.pr), Goal(REVIEWED_WORDS, reported)):
            return False
        counted = findings_of(reports[-1])
        if counted is None:
            # The pilot of task T6 reads such a report by hand.
            print(f"review {step.handover.item}: the report of {review.session_id} counts no findings", flush=True)
        review.findings = counted or 0
        step.save()
    if review.commits is None:
        review.commits = _commit_count(trajectory, review.pr)
        step.save()
    # A resume sends the prompt again, because a driver that stopped before the turn leaves no trace
    # of the prompt, and the prompt asks for nothing that a second time harms.
    return first.until(AFTER_REVIEW_PROMPT, goal, begun=False)


def findings_of(report: str) -> int | None:
    """The count of findings of a `/code-review` report, or None for a report without `FINDINGS_LINE`,
    which the step record counts as 0."""
    found = FINDINGS_LINE.search(report)
    return None if found is None else int(found.group(1))


def _open_pull_request(trajectory: Trajectory) -> int | None:
    """The newest open pull request of the repository, or None."""
    printed = trajectory.run("gh pr list --state open --json number --jq '.[0].number // empty'").strip()
    return int(printed) if printed else None


def _commit_count(trajectory: Trajectory, pr: int) -> int:
    return int(trajectory.run(f"gh pr view {pr} --json commits --jq '.commits | length'"))


def _filed(trajectory: Trajectory, item: Item) -> int:
    """File the item as a backlog issue, and return its number."""
    filing = [
        *("yesmerge", "backlog", "file", "--title", item.title, "--quote", item.body),
        *("--why", FILING_WHY, "--where", FILING_WHERE, "--source", FILING_SOURCE, "--json"),
    ]
    return int(json.loads(trajectory.run(shlex.join(filing)))["number"])


def _issue_closed_or_capped(step: Step, item: Item) -> None:
    """Answer each stop of the inbox once per poll until the item's issue closes, or end the item at
    the step cap. The progress marks the cap before `cap_item` runs, because `cap_item` closes the
    issue: a resume after a failed cap runs `cap_item` again, and reads no delivery."""
    trajectory, issue = step.trajectory, step.handover.issue
    if issue is None:
        raise RunError(f"the hand-over of {step.handover.item} names no issue")
    answers = ScriptedHuman(step, trajectory.roadmap.answer_key(item.task))
    while step.progress.cap is None and not _closed_before_the_cap(step, issue):
        if step.remaining_seconds() <= 0:
            step.progress.cap = Cap()
            step.save()
        else:
            answers.answer()
            step.save()
            sleep(min(human.POLL_SECONDS, max(0.0, step.remaining_seconds())))
    if step.progress.cap is None:
        step.progress.delivered = True
    else:
        step.progress.cap = yesmerge_step.cap_item(trajectory, issue)


#: Prints the time at which the issue `{issue}` closed, or nothing while it is open.
CLOSED_AT = "gh issue view {issue} --json closedAt --jq '.closedAt // empty'"


def _closed_before_the_cap(step: Step, issue: int) -> bool:
    """Whether the issue closed inside the step cap. One poll can end after the cap, because a typed
    answer waits up to `human.ANSWER_LIMIT_MINUTES` for a session to take it."""
    printed = step.trajectory.run(CLOSED_AT.format(issue=issue)).strip()
    deadline = datetime.now(UTC) + timedelta(seconds=step.remaining_seconds())
    return bool(printed) and datetime.fromisoformat(printed) <= deadline


#: Removes Codex and the Antigravity CLI of a test run with the Claude reviewer alone, so that the
#: PATH finds neither, as on a machine where *Before you install* of the manual leaves both out.
REMOVE_OTHER_REVIEWERS = "rm ~/.local/bin/codex ~/.local/bin/agy && ! command -v codex && ! command -v agy"


def _set_up_yesmerge(trajectory: Trajectory) -> None:
    """Sign the reviewers in and check them, or for a test run with the Claude reviewer alone remove
    the other two. Install YesMerge as *Install* of the manual says, set the project up with the
    keys that every project sets, and turn on the runner switch and the backlog switch."""
    checks = _checks_of(trajectory.roadmap)
    if trajectory.claude_alone:
        trajectory.run(REMOVE_OTHER_REVIEWERS)
    else:
        sign_ins.write(trajectory.container)
        sign_ins.check_ready(trajectory.container, trajectory.checkout)
    driver = human.SCENARIO_DRIVER.read_text(encoding="utf-8")
    trajectory.run(
        f"mkdir -p -m 700 ~/.config/yesmerge && install -m 600 {TOKENS}/{CLAUDE_TOKEN_FILE} ~/.config/yesmerge/worker.env\n"
        f"uv tool install --python 3.14 yesmerge=={YESMERGE_VERSION}\n"
        "yesmerge standards install\n"
        f"yesmerge config set memory_floor_gb {MEMORY_FLOOR_GB}\n"
        "yesmerge init .\n"
        f"sed -i 's/^{APPROVE_EVERY_PR}.*/{APPROVE_ONLY_TIER_HUMAN}/' yesmerge.toml\n"
        f"grep --quiet --line-regexp '{APPROVE_ONLY_TIER_HUMAN}' yesmerge.toml\n"
        f"cat >> yesmerge.toml <<'EOF'\n{_project_keys(checks)}EOF\n"
        f"{_test_paths_line(checks)}"
        "yesmerge project add .\n"
        "git add --all && git commit --quiet --message 'Set up YesMerge' && git push --quiet\n"
        "yesmerge service install .\n"
        "yesmerge project worktrees-entry ."
    )
    container.checked_run(trajectory.container, f"python3 - {trajectory.checkout} --trust-only", stdin=driver)
    trajectory.run(
        'yesmerge project set "$(gh repo view --json nameWithOwner --jq .nameWithOwner)" --runner on --backlog on'
    )


def _test_paths_line(checks: Checks) -> str:
    """The shell line that writes `[project] test_paths` below the empty `[project]` of the template of
    `yesmerge init`, and fails when the table is missing, or nothing when the roadmap names no paths."""
    if not checks.test_paths:
        return ""
    line = f"test_paths = {json.dumps(list(checks.test_paths))}"
    return f"sed -i {shlex.quote(f's|^\\[project\\]$|[project]\\n{line}|')} yesmerge.toml && grep --quiet --fixed-strings --line-regexp {shlex.quote(line)} yesmerge.toml\n"


def _project_keys(checks: Checks) -> str:
    """The tables `[checks]` and `[deliver]` of the `yesmerge.toml` of `yesmerge`. A JSON string of the
    commands is a TOML string too."""
    return (
        f"\n[checks]\nprecommit = {json.dumps(checks.precommit)}\ntests = {json.dumps(checks.tests)}\n"
        f"coverage = {json.dumps(checks.coverage)}\n\n[deliver]\n"
        f'deploy = {{ run = "./deploy", timeout = "{DEPLOY_TIMEOUT}" }}\n'
        f'verify = {{ run = "./verify", timeout = "{VERIFY_TIMEOUT}" }}\n'
        f"{COMPLEXITY_TABLE}"
    )
