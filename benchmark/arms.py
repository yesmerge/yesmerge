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
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import sleep
from uuid import uuid4

from benchmark import container, human, sign_ins
from benchmark.container import TOKENS
from benchmark.human import Conversation, Goal, ScriptedHuman
from benchmark.records import Handover, Review, Stop
from benchmark.roadmap import Checks, Roadmap
from benchmark.trajectory import CLAUDE_TOKEN_FILE, CLAUDE_TOKEN_LINE, RunError, Trajectory, delivered
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.models import FrozenModel
from yesmerge.origins import claude

ARMS = ("bare", "bare-review", "skills", "yesmerge")
#: The settings file of the sessions in the container: the settings of a YesMerge worker.
SESSION_SETTINGS = Path(TOKENS) / "settings.json"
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
#: The timeouts of the two steps of a delivery of `yesmerge`.
DEPLOY_TIMEOUT = "10m"
VERIFY_TIMEOUT = "5m"
#: The free memory in GB that a launch of a worker needs in the container, as in `scripts/linux_scenario.py`.
MEMORY_FLOOR_GB = 1.0
#: The line of the template of `yesmerge.toml` that a new project changes after its first week, and
#: the line that replaces it.
APPROVE_EVERY_PR = "approve_every_pr = true"
APPROVE_ONLY_TIER_HUMAN = "approve_every_pr = false"


class SkillSet(FrozenModel):
    """The skill set of `skills`: its repository and commit, the command that installs it as its
    README says, and the start line with which the README starts its workflow. The install command
    gets the repository and the commit as `SKILL_SET_REPOSITORY` and `SKILL_SET_COMMIT`."""

    repository: str
    commit: str
    install: str
    start_line: str


def load_skill_set() -> SkillSet:
    """The skill set of `SKILL_SET_FILE`. A missing file raises `RunError`."""
    if not SKILL_SET_FILE.is_file():
        raise RunError(f"{SKILL_SET_FILE} is missing: task T5 of the plan writes it")
    return SkillSet.model_validate(tomllib.loads(SKILL_SET_FILE.read_text(encoding="utf-8")))


@dataclass(frozen=True)
class Item:
    """One item as every arm gets it: its id, such as `T07`, its title, and its text, whose last line
    holds the id."""

    id: str
    title: str
    text: str


@dataclass(frozen=True)
class Outcome:
    """What the arm did with one item: its stops, whether it delivered, the sessions whose tokens
    count, None for every session of the step's time, and the review of `bare-review`."""

    stops: tuple[Stop, ...]
    delivered: bool
    sessions: tuple[str, ...] | None
    review: Review | None = None


def check_needs(arm: str, roadmap: Roadmap) -> None:
    """Raise before the run starts a container when a file that the arm needs is missing: the skill
    set of `skills`, and the `[checks]` of the roadmap and the sign-ins of `yesmerge`."""
    if arm == "skills":
        load_skill_set()
    if arm == "yesmerge":
        _checks_of(roadmap)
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


def hand_over(trajectory: Trajectory, item: Item, before: str) -> Outcome:
    """Give `item` to the arm, answer each stop, and write the hand-over record. `before` is the head
    of the default branch at the hand-over."""
    if trajectory.arm == "yesmerge":
        return _yesmerge_step(trajectory, item)
    first = Conversation(trajectory, _session())
    trajectory.write(
        Handover(
            arm=trajectory.arm,
            block=trajectory.block,
            item=item.id,
            session_id=first.session.session_id,
            at=datetime.now(UTC),
        )
    )
    prompt = BARE_PROMPT.format(title=item.title, body=item.text)
    goal = Goal(DELIVERED_WORDS, lambda _: delivered(trajectory, before))
    if trajectory.arm == "bare-review":
        return _reviewed(first, f"{prompt}\n{OPEN_ONLY_LINE}", goal)
    if trajectory.arm == "skills":
        prompt = f"{load_skill_set().start_line}\n\n{prompt}"
    stops = first.until(prompt, goal)
    return Outcome(stops=tuple(stops), delivered=True, sessions=(first.session.session_id,))


def _reviewed(first: Conversation, prompt: str, goal: Goal) -> Outcome:
    """The three sessions of `bare-review`: the first one on `prompt` until its pull request is
    open, the review of that pull request, and the first one again until it reaches `goal`."""
    trajectory = first.trajectory
    stops = first.until(prompt, Goal(OPEN_WORDS, lambda _: _open_pull_request(trajectory) is not None))
    pr = _open_pull_request(trajectory)
    if pr is None:
        raise RunError("the first session of bare-review left no open pull request for the review")
    review = Conversation(trajectory, _session())
    reports: list[str] = []

    # A turn of `/code-review` ends with its report, so the first turn of the review reaches the goal.
    def reported(printed: str) -> bool:
        reports.append(claude.printed_text(printed))
        return True

    stops += review.until(REVIEW_PROMPT.format(pr=pr), Goal(REVIEWED_WORDS, reported))
    commits = _commit_count(trajectory, pr)
    stops += first.until(AFTER_REVIEW_PROMPT, goal)
    facts = Review(findings=findings_of(reports[0]), commits_after_review=_commit_count(trajectory, pr) - commits)
    sessions = (first.session.session_id, review.session.session_id)
    return Outcome(stops=tuple(stops), delivered=True, sessions=sessions, review=facts)


def findings_of(report: str) -> int:
    """The count of findings of a `/code-review` report, and 0 for a report without `FINDINGS_LINE`."""
    found = FINDINGS_LINE.search(report)
    return 0 if found is None else int(found.group(1))


def _session() -> claude.HeadlessSession:
    """A new headless session with the model, the effort and the settings of a YesMerge worker."""
    return claude.HeadlessSession(
        session_id=str(uuid4()),
        model=MODEL_OF_ROLE[WORKER_ROLE],
        effort=EFFORT_OF_ROLE[WORKER_ROLE],
        settings=SESSION_SETTINGS,
    )


def _open_pull_request(trajectory: Trajectory) -> int | None:
    """The newest open pull request of the repository, or None."""
    printed = trajectory.run("gh pr list --state open --json number --jq '.[0].number // empty'").strip()
    return int(printed) if printed else None


def _commit_count(trajectory: Trajectory, pr: int) -> int:
    return int(trajectory.run(f"gh pr view {pr} --json commits --jq '.commits | length'"))


def _yesmerge_step(trajectory: Trajectory, item: Item) -> Outcome:
    """File the item as a backlog issue, answer each stop of the inbox once per poll, and end when
    the issue closes."""
    filing = [
        *("yesmerge", "backlog", "file", "--title", item.title, "--quote", item.text),
        *("--why", FILING_WHY, "--where", FILING_WHERE, "--source", FILING_SOURCE, "--json"),
    ]
    issue = int(json.loads(trajectory.run(shlex.join(filing)))["number"])
    at = datetime.now(UTC)
    trajectory.write(Handover(arm=trajectory.arm, block=trajectory.block, item=item.id, issue=issue, at=at))
    answers, stops = ScriptedHuman(trajectory), list[Stop]()
    while trajectory.run(f"gh issue view {issue} --json state --jq .state").strip() != "CLOSED":
        stops += answers.answer()
        sleep(human.POLL_SECONDS)
    return Outcome(stops=tuple(stops), delivered=True, sessions=None)


def _set_up_yesmerge(trajectory: Trajectory) -> None:
    """Sign the reviewers in and check them, install YesMerge as *Install* of the manual says, set
    the project up with the keys that every project sets, and turn on the runner switch and the
    backlog switch."""
    checks = _checks_of(trajectory.roadmap)
    sign_ins.write(trajectory.container)
    sign_ins.check_ready(trajectory.container, trajectory.checkout)
    driver = human.SCENARIO_DRIVER.read_text(encoding="utf-8")
    trajectory.run(
        f"mkdir -p -m 700 ~/.config/yesmerge && install -m 600 {TOKENS}/{CLAUDE_TOKEN_FILE} ~/.config/yesmerge/worker.env\n"
        "uv tool install --python 3.14 yesmerge\n"
        "yesmerge standards install\n"
        f"yesmerge config set memory_floor_gb {MEMORY_FLOOR_GB}\n"
        "yesmerge init .\n"
        f"sed -i 's/^{APPROVE_EVERY_PR}.*/{APPROVE_ONLY_TIER_HUMAN}/' yesmerge.toml\n"
        f"grep --quiet --line-regexp '{APPROVE_ONLY_TIER_HUMAN}' yesmerge.toml\n"
        f"cat >> yesmerge.toml <<'EOF'\n{_project_keys(checks)}EOF\n"
        "yesmerge project add .\n"
        "git add --all && git commit --quiet --message 'Set up YesMerge' && git push --quiet\n"
        "yesmerge service install .\n"
        "yesmerge project worktrees-entry ."
    )
    container.checked_run(trajectory.container, f"python3 - {trajectory.checkout} --trust-only", stdin=driver)
    trajectory.run(
        'yesmerge project set "$(gh repo view --json nameWithOwner --jq .nameWithOwner)" --runner on --backlog on'
    )


def _project_keys(checks: Checks) -> str:
    """The tables `[checks]` and `[deliver]` of the `yesmerge.toml` of `yesmerge`. A JSON string of the
    commands is a TOML string too."""
    return (
        f"\n[checks]\nprecommit = {json.dumps(checks.precommit)}\ntests = {json.dumps(checks.tests)}\n"
        f"coverage = {json.dumps(checks.coverage)}\n\n[deliver]\n"
        f'deploy = {{ run = "./deploy", timeout = "{DEPLOY_TIMEOUT}" }}\n'
        f'verify = {{ run = "./verify", timeout = "{VERIFY_TIMEOUT}" }}\n'
    )
