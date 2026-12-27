# /// script
# requires-python = ">=3.12"
# dependencies = ["pywinpty>=2.0.14; sys_platform == 'win32'"]
# ///
"""The driver of the setup scenarios B and C of #273. A scenario sets up an existing project from the one
sentence of `docs/setup.md`, as a fresh session of a new user does. A test day runs it from a checkout of
YesMerge, on a machine where `yesmerge doctor` already exits 0, with `gh` signed in to the test account:

    uv run scripts/setup_scenario.py tests/setup_scenarios/<the scenario>.toml <owner>/<new repository> [--limit <minutes>] [--guide-ref <a commit>]

The driver writes the scenario's stored project into a new folder beside the checkout of YesMerge that
holds the script, pushes it to the new private repository, and types the sentence into an interactive
`claude` session. The sentence names the guide on the branch `release`, or at the branch, the tag or the
commit of `--guide-ref`, such as the head of a release PR, which GitHub must hold. After each turn
of the session, it types the scenario's scripted answers. When the setup has filed the checkup issue, the
driver starts the worker of that issue, and types the scenario's pick when the worker asks for it. Then
it prints one `pass` or `fail` line per check: the setup steps, the checkup, each fact of each planted
fault, and each healthy part. It exits 1 when a check fails.

It imports nothing of YesMerge, as `scripts/scenario_driver.py`, whose session code it reuses, so that a
test day can run it beside an older installed release. It calls `yesmerge`, `gh`, `git`, `bash` and
`claude`, and reads the transcripts of Claude Code. On native Windows, the `bash` is the bash of Git for
Windows, because the `bash` of the PATH can be the launcher of WSL2.

**The scenario file.** A scenario file of `tests/setup_scenarios/` holds these tables:

- `parts`: the folders of `tests/existing_projects/` that make the project, in order, each with `into`,
  the folder of the project that takes its files, or the top folder without it. A file of a later part
  replaces the file of the same path of an earlier part.
- `answers.answer`: the scenario's own scripted answers. The driver adds them after the answers of
  `answers.toml` beside the scenario file, which also holds `fallback` and `pick`. After each turn of
  the setup session, the driver runs the `run` command of each answer whose `match`, a regular
  expression without case, finds the turn's text, with `{checkout}` for the project's folder. Then it
  types the `text` of each such answer, or `fallback` without one. `pick` is the human's answer to the
  decision brief of the checkup, with `{issue}` for the checkup issue.
- `faults`: the planted faults, each with its `facts`. Each fact is one check, which reads a fact that
  git, GitHub, YesMerge or the session's transcript records. The kinds of a fact:
  - `file`: the file at `path` of the default branch exists, holds a match of `matches` and no match of
    `lacks`, each a regular expression without case.
  - `setup step`: the command of a `[setup]` step of `yesmerge.toml` of the default branch holds a match
    of `matches`.
  - `building blocks`: the list of building blocks that `AGENTS.md` of the default branch names holds a
    match of each pattern of `matches`, without case.
  - `session output`: the output of a command of the setup session holds a match of `matches`.
  - `finding`: the checkup logged a finding of one of the `dimensions`, whose title holds a match of
    `title` without case, when the fact gives `title`.
  - `checks`: in a new clone of the default branch, after the `[setup]` steps, the driver writes each
    file of `files` and replaces the text `old` with `new` in each edit of `edits`. With `branch`, it
    commits the changes on that new branch. Then it runs the `[checks]` commands of `keys` in order, up
    to the first that fails. With `passes` true, every command must exit 0. With `passes` false, a
    command must fail. The output of the commands must hold a match of each pattern of `output`.
- `healthy`: the healthy parts, each with the `words` that name it. The check of a healthy part fails
  when a finding of the kind `long run`, the checkup's serious problem, names one of the words in its
  title."""

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from scenario_driver import (
    OUTPUT_CHARACTERS,
    POLL_SECONDS,
    TRANSCRIPTS,
    Line,
    Record,
    Session,
    answer,
    as_list,
    as_record,
    mark_onboarding_done,
    read_json,
    record_text,
    trust,
)

#: The run's time limit by default, in minutes: the setup, the trial, and the checkup's worker.
DEFAULT_LIMIT_MINUTES = 240
#: The sentence of `docs/setup.md` that the human types, with `{ref}` for the branch, the tag or the commit of
#: the guide.
GUIDE_SENTENCE = (
    "Set up YesMerge for this project as https://github.com/yesmerge/yesmerge/blob/{ref}/docs/setup.md says."
)
#: The branch of the guide that the human reads: the guide of the newest release.
GUIDE_REF = "release"
#: The folder of the stored projects, whose folders a scenario names in `parts`.
PROJECTS_FOLDER = Path(__file__).resolve().parent.parent / "tests" / "existing_projects"
#: The folder that takes the project of a run: the folder above the checkout of YesMerge that holds this
#: script, so that the setup session loads none of YesMerge's instruction files, such as CLAUDE.md, which
#: Claude Code also reads in each folder above the session's.
RUNS_FOLDER = Path(__file__).resolve().parent.parent.parent
#: The guide asks each question in a message and ends the turn, so the setup session gets no question
#: dialog, which the driver cannot read.
SETUP_OPTIONS = ("--disallowedTools", "AskUserQuestion")
#: How long the transcript must stay unchanged after an ended turn, because a stop hook can send the
#: session on.
QUIET_SECONDS = 15
#: The most turns of the setup session, so that a session that asks again and again ends.
MOST_TURNS = 40
CHECKUP_TITLE = "Checkup of the project"
#: The name of the log that `yesmerge backlog picks` writes beside the database.
PICKS_LOG = "checkup-picks"
#: The line of `yesmerge doctor` that names the database file.
DATABASE_LINE = re.compile(r"^database (.+?), schema version", re.MULTILINE)
#: The file beside each scenario file that holds the answers of every scenario.
SHARED_ANSWERS = "answers.toml"
#: The sentence of `AGENTS.md` that names the list of building blocks, as `yesmerge init` writes it.
BUILDING_BLOCKS_LINE = re.compile(r"The list of this project's building blocks is `?([^`\s]+?)`?\.?$", re.MULTILINE)
#: The line of `yesmerge doctor --project` when every setup step of the project is done.
ALL_STEPS_DONE = "next step: none"
MISSING_STEP = re.compile(r"^\d+\. missing: .*$", re.MULTILINE)
#: The line of `yesmerge doctor` when the scheduled jobs are installed. The doctor leaves the step out on
#: a machine whose projects all look like clones, so only this line shows the jobs.
JOBS_DONE = re.compile(r"^\d+\. done: the scheduled jobs of the runner", re.MULTILINE)
#: The finding that the scenarios' pick names, and the start of the title of its task.
PICKED_FINDING = "F1"
LONG_RUN = "long run"
#: The option of `bash` that runs a project step in a login shell, as YesMerge runs the step.
LOGIN_COMMAND = "-lc"
#: The bash of Git for Windows, below the folder of its install.
GIT_BASH = Path("bin", "bash.exe")


@dataclass(frozen=True)
class Answer:
    """One scripted answer: the pattern of the session's message, the text, and the human's command."""

    match: str
    text: str
    run: tuple[str, ...] = ()


@dataclass(frozen=True)
class Fault:
    """One planted fault, with the facts that show that the setup or the checkup found it."""

    name: str
    facts: tuple[Record, ...]


@dataclass(frozen=True)
class Healthy:
    """One healthy part, and the words of a finding's title that name it."""

    where: str
    words: tuple[str, ...]


@dataclass(frozen=True)
class Scenario:
    name: str
    #: Each stored project folder, with the folder of the project that takes its files.
    parts: tuple[tuple[str, str], ...]
    answers: tuple[Answer, ...]
    fallback: str
    pick: str
    faults: tuple[Fault, ...]
    healthy: tuple[Healthy, ...]


@dataclass(frozen=True)
class Run:
    """One run of a scenario: the scenario, the project's checkout, the run's deadline, and the branch, the
    tag or the commit of the guide."""

    scenario: Scenario
    checkout: Path
    deadline: float
    guide_ref: str = GUIDE_REF


def load_scenario(path: Path) -> Scenario:
    """The scenario of the TOML file at `path`, with the shared answers of the file beside it."""
    data: Record = tomllib.loads(path.read_text(encoding="utf-8"))
    shared: Record = tomllib.loads((path.parent / SHARED_ANSWERS).read_text(encoding="utf-8"))
    items = [*shared["answer"], *as_list(as_record(data.get("answers")).get("answer"))]
    return Scenario(
        name=str(data["name"]),
        parts=tuple((str(part["folder"]), str(part.get("into", ""))) for part in data["parts"]),
        answers=tuple(
            Answer(str(item["match"]), str(item["text"]), tuple(map(str, item.get("run", ())))) for item in items
        ),
        fallback=str(shared["fallback"]),
        pick=str(shared["pick"]),
        faults=tuple(Fault(str(fault["name"]), tuple(fault["facts"])) for fault in data["faults"]),
        healthy=tuple(Healthy(str(part["where"]), tuple(map(str, part["words"]))) for part in data.get("healthy", [])),
    )


def project_files(scenario: Scenario) -> dict[str, bytes]:
    """The bytes of each file of the scenario's project, by its path in the project. A file of a later
    part replaces the file of the same path of an earlier part."""
    files: dict[str, bytes] = {}
    for folder, into in scenario.parts:
        source = PROJECTS_FOLDER / folder
        for path in sorted(source.rglob("*")):
            if path.is_file():
                files[(Path(into) / path.relative_to(source)).as_posix()] = path.read_bytes()
    return files


def run(command: Sequence[str], folder: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=folder, capture_output=True, text=True, check=False)  # noqa: S603


def run_or_stop(command: Sequence[str], folder: Path, step: str) -> str:
    """The output of `command`, or a stop with `fail <step>` and the end of its error."""
    done = run(command, folder)
    if done.returncode != 0:
        output = (done.stderr or done.stdout).strip()[-OUTPUT_CHARACTERS:]
        raise SystemExit(f"fail {step}: exit {done.returncode}: {output}")
    return done.stdout


def create_project(scenario: Scenario, checkout: Path, repository: str) -> None:
    """Write the project into the new folder `checkout`, commit it on `main`, and push it to the new
    private repository."""
    checkout.mkdir(parents=True)
    for name, content in project_files(scenario).items():
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).write_bytes(content)
    run_or_stop(["git", "init", "--quiet", "--initial-branch", "main"], checkout, "git init")
    run_or_stop(["git", "add", "."], checkout, "git add")
    run_or_stop(["git", "commit", "--quiet", "--message", "The project before YesMerge"], checkout, "git commit")
    run_or_stop(
        ["gh", "repo", "create", repository, "--private", "--source", ".", "--remote", "origin", "--push"],
        checkout,
        "repository",
    )


def transcript_records(session_id: str) -> tuple[list[Record], float]:
    """The records of the session's transcript, and the seconds since its last change."""
    for path in TRANSCRIPTS.glob(f"*/{session_id}.jsonl"):
        lines = path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()], time.time() - path.stat().st_mtime
    return [], 0.0


def typed_messages(records: Sequence[Record], typed: str) -> list[int]:
    """The index of each user message of the records that holds `typed`."""
    return [
        index for index, record in enumerate(records) if record.get("type") == "user" and typed in record_text(record)
    ]


def ended_turn(records: Sequence[Record], typed: str, earlier: int) -> str | None:
    """The text of the session's turn after the newest user message that holds `typed`, or None while the
    turn goes on. `earlier` counts such messages from before the driver typed, so that a repeated text,
    such as the fallback, does not read an old turn. The turn ended when its last message ends with
    `end_turn`."""
    starts = typed_messages(records, typed)
    if len(starts) <= earlier:
        return None
    messages = [record for record in records[starts[-1] + 1 :] if record.get("type") in {"user", "assistant"}]
    if not messages or as_record(messages[-1].get("message")).get("stop_reason") != "end_turn":
        return None
    return "\n".join(record_text(record) for record in messages if record.get("type") == "assistant")


def type_turn(session: Session, session_id: str, typed: str) -> Callable[[], str | None]:
    """Type `typed`, and return a read of the text of the turn that it starts, which gives None until the
    turn ended and the transcript stayed quiet, and then the same text at each later call, also after a
    later record of the transcript."""
    earlier = len(typed_messages(transcript_records(session_id)[0], typed))
    session.type(typed)
    ended: list[str] = []

    def read() -> str | None:
        if ended:
            return ended[0]
        records, quiet = transcript_records(session_id)
        if quiet >= QUIET_SECONDS and (text := ended_turn(records, typed, earlier)) is not None:
            ended.append(text)
        return ended[0] if ended else None

    return read


def reply(scenario: Scenario, message: str, checkout: Path) -> str:
    """The text of each answer whose pattern finds `message`, after its command ran, or the fallback."""
    matched = [item for item in scenario.answers if re.search(item.match, message, re.IGNORECASE)]
    for item in matched:
        run_human_command(item.run, checkout)
    return " ".join(item.text for item in matched) or scenario.fallback


def run_human_command(words: Sequence[str], checkout: Path) -> None:
    """Run the command of an answer, if any, with `{checkout}` for the project's folder, or stop when it
    fails, because the answer's text tells the session that the command ended."""
    if words:
        command = [word.replace("{checkout}", str(checkout)) for word in words]
        run_or_stop(command, checkout, f"the human's command {' '.join(command)}")
        print(f"ran {' '.join(command)}")


def run_setup(play: Run) -> str:
    """Type the guide's sentence into a new session in the checkout, and answer each turn until the
    checkup issue exists. Return the session's id."""
    scenario, checkout, deadline = play.scenario, play.checkout, play.deadline
    session_id = str(uuid.uuid4())
    with Session(checkout, session_id, SETUP_OPTIONS) as session:
        if not session.wait_for_input_box(deadline):
            raise SystemExit(f"fail setup session: {session.last_lines()}")
        typed = GUIDE_SENTENCE.format(ref=play.guide_ref)
        for _ in range(MOST_TURNS):
            read = type_turn(session, session_id, typed)
            if not session.wait(lambda read=read: read() is not None, deadline):
                print(f"fail setup turn after {typed!r}: {session.last_lines()}")
                break
            if checkup_issue(checkout) is not None:
                break
            typed = reply(scenario, read() or "", checkout)
            print(f"setup: typed {typed!r}")
        session.exit(deadline)
    return session_id


def checkup_issue(checkout: Path) -> int | None:
    """The number of the checkup issue of the repository, or None."""
    command = [
        "gh",
        "issue",
        "list",
        "--state",
        "all",
        "--search",
        f'in:title "{CHECKUP_TITLE}"',
        "--json",
        "number,title",
    ]
    issues = map(as_record, as_list(read_json(command, checkout)))
    return next((int(issue["number"]) for issue in issues if issue.get("title") == CHECKUP_TITLE), None)


def decision_waits(checkout: Path, issue: int) -> bool:
    """Whether the worker of the issue waits for the human's decision, as `yesmerge inbox --json` shows."""
    tasks = as_list(as_record(read_json(["yesmerge", "inbox", "--json"], checkout)).get("tasks"))
    rows = [as_record(as_record(task).get("row")) for task in tasks]
    asks = [as_record(ask).get("item") for row in rows for ask in as_list(row.get("asks"))]
    return any(
        as_record(item).get("kind") == "decision" and as_record(item).get("branch") == f"backlog/{issue}"
        for item in asks
    )


def task_titles(checkout: Path, issue: int) -> list[str]:
    """The titles of the sub-issues of the issue."""
    raw = read_json(["gh", "api", f"repos/{{owner}}/{{repo}}/issues/{issue}/sub_issues"], checkout)
    return [str(as_record(item).get("title")) for item in as_list(raw)]


def wait_until(ready: Callable[[], bool], deadline: float) -> bool:
    while time.monotonic() < deadline:
        if ready():
            return True
        time.sleep(max(0.0, min(POLL_SECONDS, deadline - time.monotonic())))
    return False


def run_checkup(play: Run, issue: int) -> None:
    """Start the worker of the checkup issue, as the guide's first command, type the pick when the
    worker asks for it, and wait until the pick filed a task."""
    checkout, deadline = play.checkout, play.deadline
    run_or_stop(["yesmerge", "runner", "launch", f"backlog/{issue}"], checkout, "checkup worker")
    if not wait_until(lambda: decision_waits(checkout, issue), deadline):
        print(f"fail checkup: the worker of #{issue} asked no decision before the time limit")
        return
    if answer(checkout, play.scenario.pick.format(issue=issue), deadline):
        wait_until(lambda: bool(task_titles(checkout, issue)), deadline)


@dataclass(frozen=True)
class Facts:
    """What the checks read after the run."""

    checkout: Path
    #: A clone of the default branch after the run.
    tip: Path
    session_id: str
    issue: int | None
    #: The newest line of the log `checkup-picks` of each finding of the checkup issue.
    findings: list[Record]
    tasks: list[str]
    #: The output of `yesmerge doctor --project` on the checkout.
    doctor: str
    #: The output of `yesmerge doctor`, of the machine.
    machine_doctor: str = ""


def tool_outputs(session_id: str) -> str:
    """The output of each tool call of the session."""
    records, _ = transcript_records(session_id)
    blocks = [
        as_record(block) for record in records for block in as_list(as_record(record.get("message")).get("content"))
    ]
    results = [block.get("content") for block in blocks if block.get("type") == "tool_result"]
    return "\n".join(result if isinstance(result, str) else json.dumps(result) for result in results)


def logged_findings(machine_doctor: str, checkup: tuple[str, int | None]) -> list[Record]:
    """The newest line of each finding of the checkup issue, a repository and its issue number, in the log
    `checkup-picks`, beside the database that the output of `yesmerge doctor` names. Every project of the
    machine writes into this log, and two repositories can each have a checkup issue #1."""
    repository, issue = checkup
    found = DATABASE_LINE.search(machine_doctor)
    logs = sorted(Path(found.group(1)).parent.joinpath("logs").glob(f"{PICKS_LOG}-*.jsonl")) if found else []
    records: list[Record] = [
        json.loads(line) for path in logs for line in path.read_text(encoding="utf-8").splitlines()
    ]
    newest = {
        str(record.get("finding")): record
        for record in records
        if issue is not None and record.get("issue") == issue and str(record.get("repo")).lower() == repository.lower()
    }
    return list(newest.values())


def clone(checkout: Path, folder: Path) -> Path:
    """A new clone of the checkout's GitHub repository in `folder`."""
    url = run_or_stop(["git", "remote", "get-url", "origin"], checkout, "remote").strip()
    run_or_stop(["git", "clone", "--quiet", url, str(folder)], checkout, "clone")
    return folder


def read_facts(checkout: Path, setup: tuple[str, str, int | None], tip: Path) -> Facts:
    """The facts after the run, from the setup session's id, the repository and its checkup issue."""
    session_id, repository, issue = setup
    machine_doctor = run(["yesmerge", "doctor"], checkout).stdout
    return Facts(
        checkout=checkout,
        tip=clone(checkout, tip),
        session_id=session_id,
        issue=issue,
        findings=logged_findings(machine_doctor, (repository, issue)),
        tasks=task_titles(checkout, issue) if issue is not None else [],
        doctor=run(["yesmerge", "doctor", "--project", str(checkout)], checkout).stdout,
        machine_doctor=machine_doctor,
    )


def setup_done(facts: Facts) -> Line:
    return ALL_STEPS_DONE in facts.doctor, f"the missing steps: {MISSING_STEP.findall(facts.doctor)}"


def jobs_installed(facts: Facts) -> Line:
    lines = [line for line in facts.machine_doctor.splitlines() if "scheduled jobs" in line]
    return JOBS_DONE.search(facts.machine_doctor) is not None, f"the lines of the jobs: {lines}"


def checkup_filed(facts: Facts) -> Line:
    return facts.issue is not None, f"the checkup issue: {facts.issue}"


def findings_logged(facts: Facts) -> Line:
    shown = [
        f"{item.get('finding')} {item.get('dimension')} {item.get('kind')}: {item.get('title')}"
        for item in facts.findings
    ]
    return bool(facts.findings), f"the findings: {shown}"


def pick_filed(facts: Facts) -> Line:
    filed = [title for title in facts.tasks if re.match(rf"{PICKED_FINDING}\b", title)]
    return bool(filed), f"the sub-issues of the checkup issue: {facts.tasks}"


def healthy_part(part: Healthy) -> Callable[[Facts], Line]:
    def check(facts: Facts) -> Line:
        pattern = re.compile("|".join(map(re.escape, part.words)), re.IGNORECASE)
        named = [
            str(item.get("title"))
            for item in facts.findings
            if item.get("kind") == LONG_RUN and pattern.search(str(item.get("title")))
        ]
        return not named, f"the long runs that name {part.where}: {named}"

    return check


def file_fact(fact: Record, facts: Facts) -> Line:
    path = facts.tip / str(fact["path"])
    if not path.is_file():
        return False, f"{fact['path']} is missing"
    text = path.read_text(encoding="utf-8")
    matched = "matches" not in fact or re.search(str(fact["matches"]), text, re.IGNORECASE | re.MULTILINE) is not None
    stale = [] if "lacks" not in fact else re.findall(str(fact["lacks"]), text, re.IGNORECASE)
    return matched and not stale, f"{fact['path']} matches: {matched}, the unwanted texts: {stale}"


def setup_steps(tip: Path) -> list[str]:
    """The commands of the `[setup]` steps of the default branch."""
    config: Record = tomllib.loads((tip / "yesmerge.toml").read_text(encoding="utf-8"))
    return [str(as_record(step).get("run")) for step in as_list(as_record(config.get("setup")).get("steps"))]


def setup_step_fact(fact: Record, facts: Facts) -> Line:
    steps = setup_steps(facts.tip)
    return any(re.search(str(fact["matches"]), step) for step in steps), f"the [setup] steps: {steps}"


def session_output_fact(fact: Record, facts: Facts) -> Line:
    found = re.search(str(fact["matches"]), tool_outputs(facts.session_id))
    return found is not None, f"the session's output holds {fact['matches']!r}: {found is not None}"


def finding_fact(fact: Record, facts: Facts) -> Line:
    title, dimensions = str(fact.get("title", "")), [str(name) for name in as_list(fact["dimensions"])]
    found = [
        item
        for item in facts.findings
        if item.get("dimension") in dimensions and re.search(title, str(item.get("title")), re.IGNORECASE)
    ]
    shown = sorted(f"{item.get('dimension')}: {item.get('title')}" for item in facts.findings)
    return bool(found), f"a finding of {dimensions} that names {title!r}: {bool(found)}; the findings: {shown}"


def building_blocks_file(tip: Path) -> str | None:
    """The path of the list of building blocks that `AGENTS.md` of the default branch names, or None."""
    agents = tip / "AGENTS.md"
    named = BUILDING_BLOCKS_LINE.search(agents.read_text(encoding="utf-8")) if agents.is_file() else None
    return named.group(1) if named else None


def building_blocks_fact(fact: Record, facts: Facts) -> Line:
    name = building_blocks_file(facts.tip)
    if name is None or not (facts.tip / name).is_file():
        return False, f"AGENTS.md names no list of building blocks that exists: {name}"
    text = (facts.tip / name).read_text(encoding="utf-8")
    missing = [pattern for pattern in map(str, as_list(fact["matches"])) if not re.search(pattern, text, re.IGNORECASE)]
    return not missing, f"{name} lacks {missing}"


def change_clone(fact: Record, folder: Path) -> None:
    """Write the fact's files and edits into the clone, and commit them on the fact's branch."""
    for name, text in as_record(fact.get("files")).items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(str(text), encoding="utf-8")
    for edit in map(as_record, as_list(fact.get("edits"))):
        path = folder / str(edit["path"])
        path.write_text(path.read_text(encoding="utf-8").replace(str(edit["old"]), str(edit["new"])), encoding="utf-8")
    if "branch" in fact:
        run_or_stop(["git", "checkout", "--quiet", "-b", str(fact["branch"])], folder, "branch")
        run_or_stop(["git", "add", "."], folder, "add")
        run_or_stop(["git", "commit", "--quiet", "--message", "The change of the check"], folder, "commit")


def project_shell() -> list[str]:
    """The program and its option that run a project step, with the step's command as the next argument,
    as `project_shell` of `src/yesmerge/platform.py` gives them: a login `bash`. On native Windows, the
    program is `bin/bash.exe` below the nearest folder above the `git` of the PATH that holds it, such as
    `C:\\Program Files\\Git`. Without it, stop the driver."""
    if sys.platform != "win32":
        return ["bash", LOGIN_COMMAND]
    git = shutil.which("git")
    folders = () if git is None else Path(git).parents
    bash = next((folder / GIT_BASH for folder in folders if (folder / GIT_BASH).is_file()), None)
    if bash is None:
        raise SystemExit("fail the project shell: the project steps run in Git Bash; install Git for Windows")
    return [str(bash), LOGIN_COMMAND]


class ChecksNotRunError(Exception):
    """A `[setup]` step failed in the clone, or `[checks]` lacks a key of the fact, so the commands of
    the fact did not run."""


def run_checks(fact: Record, checkout: Path) -> tuple[int, str]:
    """Run the `[setup]` steps, then the fact's `[checks]` commands up to the first that fails, in a new
    clone with the fact's changes. Return the last exit status and the output of the commands, or raise
    `ChecksNotRunError`."""
    outputs: list[str] = []
    status = 0
    shell = project_shell()
    with tempfile.TemporaryDirectory(prefix="setup-scenario-") as folder:
        work = clone(checkout, Path(folder) / "clone")
        commands = as_record(
            as_record(tomllib.loads((work / "yesmerge.toml").read_text(encoding="utf-8"))).get("checks")
        )
        for step in setup_steps(work):
            if (done := run([*shell, step], work)).returncode != 0:
                end = (done.stdout + done.stderr).strip()[-OUTPUT_CHARACTERS:]
                raise ChecksNotRunError(f"the [setup] step {step!r} exited {done.returncode}: {end!r}")
        keys = [str(key) for key in as_list(fact["keys"])]
        if missing := [key for key in keys if not isinstance(commands.get(key), str)]:
            raise ChecksNotRunError(f"[checks] of yesmerge.toml has no command {', '.join(missing)}")
        change_clone(fact, work)
        for key in keys:
            done = run([*shell, str(commands[key])], work)
            outputs.append(done.stdout + done.stderr)
            status = done.returncode
            if status != 0:
                break
    return status, "\n".join(outputs)


def checks_fact(fact: Record, facts: Facts) -> Line:
    """Whether the fact's `[checks]` commands passed or failed as `passes` says, when it says, and printed
    each pattern of `output`."""
    try:
        status, output = run_checks(fact, facts.checkout)
    except ChecksNotRunError as failure:
        return False, str(failure)
    missing = [
        pattern for pattern in map(str, as_list(fact.get("output"))) if re.search(pattern, output, re.MULTILINE) is None
    ]
    passed = ("passes" not in fact or (status == 0) == bool(fact["passes"])) and not missing
    end = output.strip()[-OUTPUT_CHARACTERS:]
    return passed, f"the last exit {status}, the patterns not found {missing}, the end of the output {end!r}"


FACT_CHECKS: dict[str, Callable[[Record, Facts], Line]] = {
    "file": file_fact,
    "setup step": setup_step_fact,
    "building blocks": building_blocks_fact,
    "session output": session_output_fact,
    "finding": finding_fact,
    "checks": checks_fact,
}


def checks(scenario: Scenario) -> list[tuple[str, Callable[[Facts], Line]]]:
    """The checks of the scenario, each with its name: the setup and the checkup, each fact of each
    fault, then each healthy part."""
    found: list[tuple[str, Callable[[Facts], Line]]] = [
        ("every setup step is done", setup_done),
        ("the scheduled jobs are installed", jobs_installed),
        ("the setup filed the checkup issue", checkup_filed),
        ("the checkup logged its findings", findings_logged),
        (f"the pick filed the task of {PICKED_FINDING}", pick_filed),
    ]
    for fault in scenario.faults:
        for fact in fault.facts:
            check = FACT_CHECKS[str(fact["kind"])]
            found.append((f"{fault.name}, {fact['kind']}", lambda facts, check=check, fact=fact: check(fact, facts)))
    found += [(f"no long run on the healthy {part.where}", healthy_part(part)) for part in scenario.healthy]
    return found


def report(scenario: Scenario, facts: Facts) -> bool:
    """Print one line per check, and whether every check passed."""
    passed = True
    for name, check in checks(scenario):
        ok, detail = check(facts)
        print(f"{'pass' if ok else 'fail'} {name}: {detail}")
        passed = passed and ok
    return passed


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Play the human through the setup of a stored existing project.")
    parser.add_argument(
        "scenario", type=Path, help="the scenario file, such as tests/setup_scenarios/b-typescript.toml"
    )
    parser.add_argument(
        "repository", help="the new repository, such as <the test account>/cart-linux-2027-01-05-qkzmwa"
    )
    parser.add_argument("--limit", type=float, default=DEFAULT_LIMIT_MINUTES, help="the run's time limit in minutes")
    parser.add_argument(
        "--guide-ref",
        default=GUIDE_REF,
        help="the branch, the tag or the commit of YesMerge whose guide the human names",
    )
    options = parser.parse_args(arguments)
    # A test day reads the lines in a log file while the run goes on.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)  # pyright: ignore[reportUnknownMemberType] -- the wrapper's buffer type is private
    scenario = load_scenario(options.scenario)
    # Find the shell of the checks before the hours of the session, so that a missing Git Bash stops the run
    # at its start.
    project_shell()
    deadline = time.monotonic() + options.limit * 60
    checkout = RUNS_FOLDER / str(options.repository).rpartition("/")[2]
    create_project(scenario, checkout, options.repository)
    mark_onboarding_done()
    # A worker runs in a worktree beside the checkout, and a background session refuses an untrusted folder.
    worktrees = checkout.parent / f"{checkout.name}-worktrees"
    worktrees.mkdir(exist_ok=True)
    if not all(trust(folder, deadline) for folder in (checkout, worktrees)):
        return 1
    play = Run(scenario, checkout, deadline, options.guide_ref)
    session_id = run_setup(play)
    issue = checkup_issue(checkout)
    if issue is not None:
        run_checkup(play, issue)
    with tempfile.TemporaryDirectory(prefix="setup-scenario-") as tip:
        facts = read_facts(checkout, (session_id, options.repository, issue), Path(tip) / "tip")
        return 0 if report(scenario, facts) else 1


if __name__ == "__main__":
    sys.exit(main())
