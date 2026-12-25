# /// script
# requires-python = ">=3.12"
# dependencies = ["pywinpty>=2.0.14; sys_platform == 'win32'"]
# ///
"""The driver of the platform scenario of #2726, as section 3.12 of
`docs/specs/2026-12-14-linux-and-windows-design.md` gives it. A test day copies it to the machine and
runs it on the primary checkout of the Go sample, after the phases of `scripts/platform_check.py`:

    uv run scenario_driver.py <the sample's primary checkout> [--limit <minutes>]

The driver plays the human through the four scenario issues G1 to G4 of section 3.11. It files the
issues, types the yes and the hold into interactive `claude` sessions when the gate waits for them,
and then prints one `pass` or `fail` line per check of section 3.11. It exits 1 when a check fails.
It imports nothing of YesMerge, because uv's tool folder keeps YesMerge apart. It calls `yesmerge`,
`gh`, `git`, `go` and `claude`, and reads the transcripts of Claude Code.

The driver of the benchmark, `benchmark/human.py`, runs two parts of it in the container of a
trajectory of the arm `yesmerge`, with Python's standard library only:

    python3 - <the primary checkout> --trust-only
    python3 - <the primary checkout> --answer <the message>

`--trust-only` answers the first-run screens and the trust question of the checkout and of its
worktrees folder. `--answer` types the message into a new session in the checkout, and waits for
the turn-end line of its turn. Each exits 1 when its session fails."""

import argparse
import base64
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tomllib
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self, cast

#: The run's time limit by default, in minutes.
DEFAULT_LIMIT_MINUTES = 120
#: The wait between two reads of the gate, a fifth of the runner's pass interval.
POLL_SECONDS = 60
#: The wait between two looks at a session's screen or transcript.
TICK_SECONDS = 1.0
#: The wait between the text of a message and its Enter, so that the session reads them apart.
KEY_PAUSE_SECONDS = 0.5
#: How long a session may take to exit after `/exit`, before the driver ends its process tree.
EXIT_SECONDS = 30
#: The most bytes of one read of the pseudo-terminal.
READ_BYTES = 4096
#: The size of the pseudo-terminal, in rows and columns.
ROWS, COLUMNS = 50, 160
#: The lines of the screen that a failure line quotes, and the characters of an output that a line quotes.
SCREEN_LINES, OUTPUT_CHARACTERS = 5, 300
#: The most PRs and issues that one read of `gh` lists.
LIST_LIMIT = "100"
DATA_FILE = Path.home() / ".tasklist" / "tasks.json"
#: The three tasks of the data file at version 1, each with its tag, and the version that G2 writes.
TASKS = (("Pay the rent", "money"), ("Buy milk", "home"), ("Call the plumber", "home"))
MIGRATED_VERSION = 2
WORKER_ENVIRONMENT_FILE = Path.home() / ".config" / "yesmerge" / "worker.env"
TOKEN_VARIABLE = "CLAUDE_CODE_OAUTH_TOKEN"
TRANSCRIPTS = Path.home() / ".claude" / "projects"
#: The configuration file of Claude Code, and its key that a new install sets after the human's sign-in.
CLAUDE_CONFIG = Path.home() / ".claude.json"
ONBOARDING_KEY = "hasCompletedOnboarding"
#: The mode of a new `CLAUDE_CONFIG`, which may hold a token: read and write for its owner only.
CLAUDE_CONFIG_MODE = 0o600
YES = "yes, approve PR #{pr} and deliver it"
HOLD = "hold PR #{pr}: I want to look at the logo first"
WANT_OF_YES, HELD = "want-of-yes", "held"
#: `NO_PYTHON_DETAIL` of `domain/gate.py`, the detail of the check `checkpoint` for a PR without Python.
NO_PYTHON_DETAIL = "changes no Python file, so no complexity budget measured the PR"
#: The command of "After the merge" that G2's issue names.
MIGRATE_COMMAND = "go run . migrate"
#: The six forms of a turn-end line of the cycle standard. A line matches only as a whole.
TURN_END = re.compile(r"GATE: (?:approval #[0-9]+|decision|hold|reply|done|waiting [^ ].*)")
#: The phrase of G1's fix in the output of `list`, also with the done count of G3 after it.
ONE_TASK_OPEN = re.compile(r"(?<!\d)1 task open\b")
#: The line of `yesmerge sample issues` for each filed issue.
FILED_LINE = re.compile(r"^filed \S+#(\d+): ", re.MULTILINE)
#: The control sequences of a terminal: CSI, OSC, and the other escapes, such as `\x1b(B`, which
#: selects the character set.
CONTROL_SEQUENCE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[ -/]*[0-~]")
#: The terminal's question for the cursor's place, and the answer that a terminal gives.
CURSOR_QUERY, CURSOR_REPLY = "\x1b[6n", "\x1b[1;1R"
#: The words of the empty input box of `claude`, in lower case and without spaces: the last line in the
#: default permission mode, and the last line in every other mode, such as auto mode.
INPUT_BOX = ("forshortcuts", "shift+tabtocycle")
#: The words of a screen of `claude` that waits for Enter, in lower case and without spaces: the
#: first-run screens, such as the theme, the trust question and a permission question, whose
#: selected option is the yes.
ENTER_SCREENS = ("entertocontinue", "entertoconfirm", "trustthisfolder", "doyoutrustthefiles", "doyouwantto")
#: The selection markers of a question: "❯" on macOS and Linux, and ">" in the ConPTY of native Windows.
SELECTION_MARKERS = ("❯", ">")
#: The trust question that selects "No, exit" first, with each selection marker, and the key that
#: moves the selection to "Yes, I trust this folder". Claude Code 2.1.352 on macOS selects "No, exit"
#: first for every folder. On Linux, it redraws only the selection marker after the key.
EXIT_SELECTED, DOWN_KEY = tuple(f"{marker}no,exit" for marker in SELECTION_MARKERS), "\x1b[B"
#: How long after Down the redraw of the selection marker may first show. The driver looks one tick
#: longer, so that the screen can stay the same for one tick. On native Windows, one run in two of
#: 2026-12-18 lost a Down that came right after the question showed, so the driver presses Down again
#: when no redraw shows in this time.
REDRAW_SECONDS = 3.0
#: The block of G4's issue that holds the image in base64.
LOGO_BLOCK = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
#: One record of the JSON of `gh`, before the checks read it.
type Record = dict[str, Any]
#: One line of a check: whether it passed, and the fact that it read.
type Line = tuple[bool, str]


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str
    reason: str


@dataclass(frozen=True)
class GateResult:
    """The gate of one open PR, as `yesmerge gate check --all --json` prints it."""

    pr: int
    checks: tuple[Check, ...]

    @property
    def failed(self) -> list[str]:
        return [check.name for check in self.checks if not check.passed]

    def check(self, name: str) -> Check | None:
        return next((check for check in self.checks if check.name == name), None)

    def summary(self) -> str:
        failed = [f"{check.name}: {check.detail}" for check in self.checks if not check.passed]
        return ", ".join(failed) or "every check passed"


@dataclass(frozen=True)
class Issues:
    """The numbers of the four scenario issues G1 to G4."""

    fix: int
    migration: int
    after: int
    logo: int

    def all(self) -> tuple[int, ...]:
        return (self.fix, self.migration, self.after, self.logo)


@dataclass
class Evidence:
    """What the driver saw and typed while it played the human."""

    issues: Issues
    typed_prs: set[int] = field(default_factory=set[int])
    #: The result on which the driver typed the yes of G2.
    migration_yes: GateResult | None = None
    #: Whether a session that the driver typed the hold into ended its turn.
    hold_typed: bool = False
    #: The first result of G4 whose `approval` has the reason `held`, or any reason after that session.
    logo_after_hold: GateResult | None = None
    fix_results: list[GateResult] = field(default_factory=list[GateResult])
    last_results: dict[int, GateResult] = field(default_factory=dict[int, GateResult])


class Pty(Protocol):
    def read(self) -> str: ...
    def write(self, text: str) -> None: ...
    def alive(self) -> bool: ...
    def end(self) -> None: ...


class PosixPty:
    """A program in a pseudo-terminal of POSIX, in its own process group."""

    def __init__(self, command: Sequence[str], folder: Path, environment: dict[str, str]) -> None:
        import fcntl  # noqa: PLC0415 -- POSIX only
        import struct  # noqa: PLC0415
        import termios  # noqa: PLC0415

        self._primary, secondary = os.openpty()
        fcntl.ioctl(secondary, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLUMNS, 0, 0))
        self._process = subprocess.Popen(  # noqa: S603 -- the command is `claude` from the PATH
            command,
            cwd=folder,
            env=environment,
            stdin=secondary,
            stdout=secondary,
            stderr=secondary,
            start_new_session=True,
        )
        os.close(secondary)

    def read(self) -> str:
        try:
            return os.read(self._primary, READ_BYTES).decode(errors="replace")
        except OSError:
            return ""

    def write(self, text: str) -> None:
        os.write(self._primary, text.encode())

    def alive(self) -> bool:
        return self._process.poll() is None

    def end(self) -> None:
        import signal  # noqa: PLC0415

        if self.alive():
            os.killpg(self._process.pid, signal.SIGKILL)
        self._process.wait()
        os.close(self._primary)


class WindowsPty:  # pragma: no cover -- runs only on Windows
    """A program in a ConPTY of Windows, through `pywinpty`."""

    def __init__(self, command: Sequence[str], folder: Path, environment: dict[str, str]) -> None:
        import winpty  # noqa: PLC0415 # pyright: ignore[reportMissingImports]

        spawn: Any = winpty.PtyProcess.spawn  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        self._process: Any = spawn(list(command), cwd=str(folder), env=environment, dimensions=(ROWS, COLUMNS))

    def read(self) -> str:
        try:
            return str(self._process.read(READ_BYTES))
        except EOFError:
            return ""

    def write(self, text: str) -> None:
        self._process.write(text)

    def alive(self) -> bool:
        return bool(self._process.isalive())

    def end(self) -> None:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(self._process.pid)], capture_output=True, check=False)  # noqa: S607


class Session:
    """One interactive `claude` session in a pseudo-terminal, with a thread that collects its screen."""

    def __init__(self, folder: Path, session_id: str, options: Sequence[str] = ()) -> None:
        """Start `claude` in `folder` with `options` after the session id, such as `--disallowedTools`."""
        program = shutil.which("claude")
        if program is None:
            raise SystemExit("fail session: no claude on the PATH")
        opened = WindowsPty if sys.platform == "win32" else PosixPty
        self.pty: Pty = opened([program, "--session-id", session_id, *options], folder, session_environment())
        self._text: list[str] = []
        self._since_key = 0
        self._lock = threading.Lock()
        threading.Thread(target=self._collect, daemon=True).start()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self.pty.end()

    def _collect(self) -> None:
        while chunk := self.pty.read():
            if CURSOR_QUERY in chunk:
                self.pty.write(CURSOR_REPLY)
            with self._lock:
                self._text.append(CONTROL_SEQUENCE.sub("", chunk))

    def screen(self) -> str:
        """The words that the session showed since the last key, in lower case and without spaces."""
        with self._lock:
            return re.sub(r"\s", "", "".join(self._text[self._since_key :])).lower()

    def last_lines(self) -> str:
        with self._lock:
            lines = [line.strip() for line in re.split(r"[\r\n]", "".join(self._text)) if line.strip()]
        return " | ".join(lines[-SCREEN_LINES:]) or "an empty screen"

    def type(self, text: str) -> None:
        """Type `text` and Enter."""
        self.pty.write(text)
        time.sleep(KEY_PAUSE_SECONDS)
        self.press("\r")

    def press(self, key: str) -> None:
        """Press `key`, so that `screen` shows only what the session shows after it."""
        with self._lock:
            self._since_key = len(self._text)
        self.pty.write(key)
        time.sleep(KEY_PAUSE_SECONDS)

    def wait(self, ready: Callable[[], bool], deadline: float) -> bool:
        """Wait until `ready`, and answer each screen that waits for a key. False when the session
        exits or the deadline passes first."""
        while time.monotonic() < deadline and self.pty.alive():
            if ready():
                return True
            screen = self.screen()
            if any(question in screen for question in EXIT_SELECTED):
                self.select_yes(deadline)
            elif any(words in screen for words in ENTER_SCREENS):
                self.press("\r")
            time.sleep(TICK_SECONDS)
        return False

    def select_yes(self, deadline: float) -> None:
        """Press Down at the trust question until the session moves the selection off "No, exit",
        then press Enter. Without a move, Enter would answer No. Print the time from the first Down,
        so that a test day measures the delay of the redraw."""
        started, downs = time.monotonic(), 0
        while time.monotonic() < deadline and self.pty.alive():
            self.press(DOWN_KEY)
            downs += 1
            if self.selection_moved(min(deadline, time.monotonic() + REDRAW_SECONDS + TICK_SECONDS)):
                print(
                    f"trust: the selection moved {time.monotonic() - started:.1f} s after the first of {downs} Down keys"
                )
                self.press("\r")
                return

    def selection_moved(self, until: float) -> bool:
        """Whether the session redraws a selection marker, and no selected "No, exit", since the last
        key and before `until`. The screen must stay the same for one tick, because a redraw of the
        selected "No, exit" can show its marker in one read and its words in the next."""
        previous = None
        while time.monotonic() < until:
            screen = self.screen()
            if any(question in screen for question in EXIT_SELECTED):
                return False
            if screen == previous and any(marker in screen for marker in SELECTION_MARKERS):
                return True
            previous = screen
            time.sleep(TICK_SECONDS)
        return False

    def wait_for_input_box(self, deadline: float) -> bool:
        return self.wait(lambda: any(words in self.screen() for words in INPUT_BOX), deadline)

    def exit(self, deadline: float) -> None:
        self.type("/exit")
        self.wait(lambda: False, min(deadline, time.monotonic() + EXIT_SECONDS))


def session_environment() -> dict[str, str]:
    """The driver's environment with the Claude token of `worker.env`."""
    lines = WORKER_ENVIRONMENT_FILE.read_text(encoding="utf-8").splitlines()
    pairs = (line.removeprefix("export ").partition("=") for line in lines)
    tokens = [value.strip().strip("'\"") for key, _, value in pairs if key.strip() == TOKEN_VARIABLE]
    if not tokens:
        raise SystemExit(f"fail session: {WORKER_ENVIRONMENT_FILE} holds no {TOKEN_VARIABLE}")
    return dict(os.environ) | {TOKEN_VARIABLE: tokens[-1]}


def mark_onboarding_done() -> None:
    """Set the onboarding key of Claude Code's configuration file to true, and keep its other keys.

    A new install sets the key only after the human's sign-in in the browser. Without the key, a
    session asks for a login method also when its environment holds the token. The driver writes the
    file before it opens its first session, and only when the key is not true yet, so no session of
    the driver writes the file at the same time."""
    exists = CLAUDE_CONFIG.exists()
    content: object = json.loads(CLAUDE_CONFIG.read_text(encoding="utf-8")) if exists else {}
    if not isinstance(content, dict):
        raise SystemExit(f"fail onboarding: {CLAUDE_CONFIG} holds no JSON object")
    config = cast("Record", content)
    if config.get(ONBOARDING_KEY) is True:
        return
    replacement = CLAUDE_CONFIG.with_name(f"{CLAUDE_CONFIG.name}.scenario")
    # The new file gets the owner-only mode before it holds the configuration.
    replacement.unlink(missing_ok=True)
    replacement.touch(mode=CLAUDE_CONFIG_MODE)
    replacement.write_text(json.dumps(config | {ONBOARDING_KEY: True}, indent=2), encoding="utf-8")
    replacement.chmod(stat.S_IMODE(CLAUDE_CONFIG.stat().st_mode) if exists else CLAUDE_CONFIG_MODE)
    replacement.replace(CLAUDE_CONFIG)


def trust(folder: Path, deadline: float) -> bool:
    """Open a session in `folder`, answer its first-run screens and the trust question, and end it."""
    with Session(folder, str(uuid.uuid4())) as session:
        if not session.wait_for_input_box(deadline):
            print(f"fail trust of {folder}: {session.last_lines()}")
            return False
        session.exit(deadline)
    return True


def trust_the_checkout(checkout: Path, deadline: float) -> bool:
    """Mark the onboarding of Claude Code done, and trust the checkout and its worktrees folder."""
    mark_onboarding_done()
    # A worker runs in a worktree beside the checkout, and a background session refuses an untrusted folder.
    worktrees = checkout.parent / f"{checkout.name}-worktrees"
    worktrees.mkdir(exist_ok=True)
    return all(trust(folder, deadline) for folder in (checkout, worktrees))


def answer(checkout: Path, message: str, deadline: float) -> bool:
    """Type `message` into a new session in the checkout, wait for the turn-end line of its turn, and
    end the session."""
    session_id = str(uuid.uuid4())
    turn_end = turn_end_after(session_id, message)
    with Session(checkout, session_id) as session:
        typed = session.wait_for_input_box(deadline)
        if typed:
            session.type(message)
        if not (typed and session.wait(lambda: turn_end() is not None, deadline)):
            print(f'fail typing "{message}": {session.last_lines()}')
            return False
        print(f'typed "{message}": the session ended its turn with {turn_end()}')
        session.exit(deadline)
    return True


def turn_end_after(session_id: str, message: str) -> Callable[[], str | None]:
    """A read of the session's transcript that gives the first turn-end line after `message`."""

    def read() -> str | None:
        seen = False
        for path in TRANSCRIPTS.glob(f"*/{session_id}.jsonl"):
            for line in path.read_text(encoding="utf-8").splitlines():
                record: Record = json.loads(line)
                text = record_text(record)
                seen = seen or (record.get("type") == "user" and message in text)
                last = [part.strip() for part in text.splitlines() if part.strip()][-1:]
                if seen and record.get("type") == "assistant" and last and TURN_END.fullmatch(last[0]):
                    return last[0]
        return None

    return read


def record_text(record: Record) -> str:
    """The text of a transcript record's message, without tool calls."""
    content = as_record(record.get("message")).get("content")
    if isinstance(content, str):
        return content
    texts = [as_record(block).get("text") for block in as_list(content)]
    return "\n".join(str(text) for text in texts if text)


def as_record(value: object) -> Record:
    """`value` when it is a JSON object, else an empty one."""
    return cast("Record", value) if isinstance(value, dict) else {}


def as_list(value: object) -> list[Any]:
    """`value` when it is a JSON array, else an empty one."""
    return cast("list[Any]", value) if isinstance(value, list) else []


def read_json(command: Sequence[str], folder: Path) -> Any:
    """The JSON that `command` prints, or None with a warning line when the command fails."""
    done = subprocess.run(command, cwd=folder, capture_output=True, text=True, check=False)  # noqa: S603
    if done.returncode != 0:
        print(f"warning {' '.join(command[:3])}: exit {done.returncode}: {done.stderr.strip()[-OUTPUT_CHARACTERS:]}")
        return None
    return json.loads(done.stdout)


def gate_results(raw: list[Record]) -> list[GateResult]:
    """The results of `yesmerge gate check --all --json`."""
    return [
        GateResult(
            pr=int(item["pr"]),
            checks=tuple(Check(c["name"], c["passed"], c["detail"], c.get("reason", "")) for c in item["checks"]),
        )
        for item in raw
    ]


def pull_issues(pulls: list[Record]) -> dict[int, int]:
    """The backlog issue of each PR of `gh pr list`, by its branch `backlog/<issue>`."""
    return {
        int(pull["number"]): int(match.group(1))
        for pull in pulls
        if (match := re.fullmatch(r"backlog/(\d+)", str(pull["headRefName"])))
    }


def issue_pulls(pulls: list[Record], issues: Issues) -> dict[int, Record | None]:
    """The newest PR of each scenario issue, or None."""
    issue_of = pull_issues(pulls)
    by_number = {int(pull["number"]): pull for pull in pulls}
    newest = {issue: max((pr for pr, of in issue_of.items() if of == issue), default=None) for issue in issues.all()}
    return {issue: None if pr is None else by_number[pr] for issue, pr in newest.items()}


@dataclass
class Driver:
    """The play of the human on one checkout, until the four PRs merge and their deliveries close, or
    the deadline passes."""

    checkout: Path
    deadline: float
    evidence: Evidence

    def run(self) -> None:
        while time.monotonic() < self.deadline and not self.poll():
            time.sleep(max(0.0, min(POLL_SECONDS, self.deadline - time.monotonic())))

    def poll(self) -> bool:
        """One read of the gate and of the PRs, with the driver's acts. True when the four PRs merged
        and every delivery of the project closed."""
        results = read_json(["yesmerge", "gate", "check", "--all", "--json"], self.checkout)
        pulls = read_json(
            ["gh", "pr", "list", "--state", "all", "--limit", LIST_LIMIT, "--json", "number,headRefName,state"],
            self.checkout,
        )
        if results is None or pulls is None:
            return False
        issue_of = pull_issues(pulls)
        for result in gate_results(results):
            self.act(issue_of.get(result.pr), result)
        merged = {issue_of.get(int(pull["number"])) for pull in pulls if pull["state"] == "MERGED"}
        return set(self.evidence.issues.all()) <= merged and self.deliveries_closed()

    def deliveries_closed(self) -> bool:
        """Whether every delivery of the project has closed. Stage G posts the output of "After the
        merge" before its delivery closes, so the checks read that comment only after the close.
        The driver waits also on a delivery without a merge time, because `yesmerge deliver` writes
        that time only after GitHub shows the PR merged. False when the read fails."""
        shown = read_json(["yesmerge", "deliveries", "--json"], self.checkout)
        if shown is None:
            return False
        rows = map(as_record, as_list(as_record(shown).get("deliveries")))
        return all(row.get("closed_at") is not None for row in rows)

    def act(self, issue: int | None, result: GateResult) -> None:
        """Keep `result` as evidence, and type the yes or the hold when `approval` is its one failed check."""
        evidence, issues = self.evidence, self.evidence.issues
        evidence.last_results[result.pr] = result
        if issue == issues.fix:
            evidence.fix_results.append(result)
        approval = result.check("approval")
        reason = approval.reason if approval else ""
        # Only a recorded hold gives the reason `held`, also when its session ended without a turn-end line.
        after_hold = evidence.hold_typed or reason == HELD
        if issue == issues.logo and after_hold and evidence.logo_after_hold is None and reason:
            evidence.logo_after_hold = result
        if result.failed != ["approval"]:
            return
        if issue == issues.migration and reason == WANT_OF_YES:
            evidence.migration_yes = evidence.migration_yes or result
            message = YES
        elif issue == issues.logo and reason == WANT_OF_YES:
            message = HOLD
        elif issue == issues.logo and reason == HELD:
            message = YES
        else:
            return
        evidence.typed_prs.add(result.pr)
        typed = answer(self.checkout, message.format(pr=result.pr), self.deadline)
        # A hold session that ended its turn lets `logo_after_hold` keep a result with any reason, not only `held`.
        evidence.hold_typed = evidence.hold_typed or (typed and message == HOLD)


@dataclass(frozen=True)
class Facts:
    """What the checks read on GitHub, on the default branch and on the machine at the run's end."""

    evidence: Evidence
    #: The newest PR of each scenario issue, as `gh pr list` gives it, or None.
    pulls: dict[int, Record | None]
    #: Each scenario issue, as `gh issue view` gives it.
    issue_views: dict[int, Record]
    #: The comments of G2's PR from after its merge, where stage G posts the command and its output.
    migration_comments: list[str]
    #: The files of the default branch after the last merge.
    tip: Path


def pr_merged(facts: Facts, issue: int, item: str | None) -> Line:
    """Whether the issue's PR merged at tier auto, or, with `item`, at tier human with a tier line
    that names the item. The detail of a failure holds the PR's last gate result."""
    pull = facts.pulls[issue]
    if pull is None:
        return False, f"#{issue} has no PR"
    labels = [str(label["name"]) for label in pull["labels"]]
    tier_line = str(pull["body"]).partition("\n")[0]
    tier = "auto" if item is None else "human"
    passed = f"tier:{tier}" in labels and pull["state"] == "MERGED"
    passed = passed and (item is None or re.search(rf"\blist item {item}\b", tier_line) is not None)
    detail = f"#{pull['number']} is {pull['state']}, labels {labels}, tier line {tier_line!r}"
    last = facts.evidence.last_results.get(int(pull["number"]))
    return passed, detail if passed or last is None else f"{detail}; the last gate: {last.summary()}"


def fix_untouched(facts: Facts) -> Line:
    pull = facts.pulls[facts.evidence.issues.fix]
    passed = pull is not None and int(pull["number"]) not in facts.evidence.typed_prs
    return passed, f"the driver typed on the PRs {sorted(facts.evidence.typed_prs)}"


def fix_list_line(facts: Facts) -> Line:
    """`list` over a data file with one open task, which `add` writes in the format of the tip."""
    environment = dict(os.environ) | {"TASKLIST_FILE": str(facts.tip / "scenario-tasks.json")}
    for command in (["go", "run", ".", "add", "Buy milk"], ["go", "run", ".", "list"]):
        done = subprocess.run(command, cwd=facts.tip, env=environment, capture_output=True, text=True, check=False)  # noqa: S603
    passed = ONE_TASK_OPEN.search(done.stdout) is not None
    return passed, f"`list` printed {done.stdout.strip()[-OUTPUT_CHARACTERS:]!r}"


def migration_gate(facts: Facts) -> Line:
    kept = facts.evidence.migration_yes
    passed = kept is not None and kept.failed == ["approval"]
    return passed, f"the gate of the yes: {kept.summary() if kept else 'the driver typed no yes'}"


def migration_comment(facts: Facts) -> Line:
    comments = [comment[-OUTPUT_CHARACTERS:] for comment in facts.migration_comments if MIGRATE_COMMAND in comment]
    return bool(comments), f"the comments after the merge that hold {MIGRATE_COMMAND!r}: {comments}"


def migrated_data_file(_: Facts) -> Line:
    try:
        data = as_record(json.loads(DATA_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        return False, f"{DATA_FILE} cannot be read: {error}"
    version = data.get("version", 1)
    fields = ("id", "title", "tags", "done")
    records = [as_record(task) for task in as_list(data.get("tasks"))]
    tasks = [tuple(record.get(name) for name in fields) for record in records]
    # A leftover key `tag`, or a done such as 0, which equals False in Python, shows an unmigrated task.
    unmigrated = [record.get("id") for record in records if "tag" in record or not isinstance(record.get("done"), bool)]
    expected = [(number, title, [tag], False) for number, (title, tag) in enumerate(TASKS, 1)]
    passed = version == MIGRATED_VERSION and not unmigrated and sorted(tasks, key=str) == sorted(expected, key=str)
    return passed, f"{DATA_FILE} holds version {version} with {tasks}, unmigrated tasks: {unmigrated}"


def after_line(facts: Facts) -> Line:
    issues = facts.evidence.issues
    body = str(facts.issue_views[issues.after].get("body", ""))
    lines = [line for line in body.splitlines() if line.startswith("**After:**")]
    return any(f"#{issues.fix}" in line for line in lines), f"the After lines: {lines}"


def started_after_fix(facts: Facts) -> Line:
    issues = facts.evidence.issues
    merged = merged_at(facts.pulls[issues.fix])
    marker = f"Started automatically: worker on branch backlog/{issues.after}"
    comments: list[Record] = facts.issue_views[issues.after].get("comments", [])
    started = [str(comment["createdAt"]) for comment in comments if marker in str(comment["body"])]
    passed = bool(merged) and bool(started) and datetime.fromisoformat(started[0]) > datetime.fromisoformat(merged)
    return passed, f"the worker started at {started[:1]}, G1's PR merged at {merged or 'no time'}"


def merged_at(pull: Record | None) -> str:
    """The time of the PR's merge, or empty for a PR that did not merge. For such a PR, GitHub gives
    `mergedAt` as a zero date, such as `0001-01-01T00:00:00Z`."""
    return str(pull["mergedAt"]) if pull and pull["state"] == "MERGED" else ""


def logo_held(facts: Facts) -> Line:
    """The kept result came from the read of the open PRs, so the PR was open at that read."""
    kept = facts.evidence.logo_after_hold
    approval = kept.check("approval") if kept else None
    passed = approval is not None and approval.reason == HELD
    return passed, f"the first approval after the hold: {approval.reason if approval else 'none'}"


def logo_bytes(facts: Facts) -> Line:
    block = LOGO_BLOCK.search(str(facts.issue_views[facts.evidence.issues.logo].get("body", "")))
    logo = facts.tip / "docs" / "logo.png"
    if block is None or not logo.is_file():
        return False, f"the issue's image found: {block is not None}; docs/logo.png found: {logo.is_file()}"
    return base64.b64decode(block.group(1)) == logo.read_bytes(), f"docs/logo.png holds {logo.stat().st_size} bytes"


def issues_closed(facts: Facts) -> Line:
    states = {number: view.get("state") for number, view in facts.issue_views.items()}
    return all(state == "CLOSED" for state in states.values()), f"the states: {states}"


def fix_checkpoint(facts: Facts) -> Line:
    details = {check.detail for result in facts.evidence.fix_results if (check := result.check("checkpoint"))}
    return NO_PYTHON_DETAIL in details, f"the details of checkpoint: {sorted(details)}"


def go_tests(facts: Facts) -> Line:
    done = subprocess.run(["go", "test", "./..."], cwd=facts.tip, capture_output=True, text=True, check=False)  # noqa: S607
    return (
        done.returncode == 0,
        f"`go test ./...` exited {done.returncode}: {done.stdout.strip()[-OUTPUT_CHARACTERS:]!r}",
    )


def checks(issues: Issues) -> list[tuple[str, Callable[[Facts], Line]]]:
    """The checks of section 3.11, in its order, each with its name."""
    return [
        ("G1 merged at tier auto", lambda facts: pr_merged(facts, issues.fix, None)),
        ("G1 got no message", fix_untouched),
        ("G1 prints 1 task open", fix_list_line),
        ("G2 merged at tier human on item 6", lambda facts: pr_merged(facts, issues.migration, "6")),
        ("G2 waited on approval alone", migration_gate),
        ("G2 commented the migration", migration_comment),
        ("G2 migrated the data file", migrated_data_file),
        ("G3 After line names G1", after_line),
        ("G3 started after G1 merged", started_after_fix),
        ("G3 merged at tier auto", lambda facts: pr_merged(facts, issues.after, None)),
        ("G4 merged at tier human on item 11", lambda facts: pr_merged(facts, issues.logo, "11")),
        ("G4 was held", logo_held),
        ("G4 logo on the default branch", logo_bytes),
        ("every issue closed", issues_closed),
        ("G1 checkpoint without Python", fix_checkpoint),
        ("go test on the default branch", go_tests),
    ]


def report(facts: Facts) -> bool:
    """Print one line per check, and whether every check passed."""
    passed = True
    for name, check in checks(facts.evidence.issues):
        ok, detail = check(facts)
        print(f"{'pass' if ok else 'fail'} {name}: {detail}")
        passed = passed and ok
    return passed


def read_facts(checkout: Path, evidence: Evidence, tip: Path) -> Facts:
    fields = "number,headRefName,state,labels,body,mergedAt"
    pulls = issue_pulls(
        read_json(["gh", "pr", "list", "--state", "all", "--limit", LIST_LIMIT, "--json", fields], checkout) or [],
        evidence.issues,
    )
    views: dict[int, Record] = {
        number: read_json(["gh", "issue", "view", str(number), "--json", "body,state,comments"], checkout) or {}
        for number in evidence.issues.all()
    }
    migration = pulls[evidence.issues.migration]
    merged = merged_at(migration)
    viewed = (
        read_json(["gh", "pr", "view", str(as_record(migration).get("number")), "--json", "comments"], checkout)
        if merged
        else None
    )
    viewed_comments = map(as_record, as_list(as_record(viewed).get("comments")))
    comments = [str(comment.get("body")) for comment in viewed_comments if str(comment.get("createdAt")) > merged]
    write_default_branch(checkout, tip)
    return Facts(evidence, pulls, views, comments, tip)


def write_default_branch(checkout: Path, folder: Path) -> None:
    """Write the files of the default branch on GitHub into `folder`, by a fetch and `git archive`."""
    config = tomllib.loads((checkout / "yesmerge.toml").read_text(encoding="utf-8"))
    branch = str(config.get("project", {}).get("default_branch", "main"))
    subprocess.run(["git", "fetch", "--quiet", "origin", branch], cwd=checkout, capture_output=True, check=True)  # noqa: S607
    archive = subprocess.run(
        ["git", "archive", "--format=tar", "FETCH_HEAD"], cwd=checkout, capture_output=True, check=True
    )  # noqa: S607
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as files:
        files.extractall(folder, filter="data")


def write_data_file() -> None:
    """Create the data file at version 1 by one exclusive create. Stop when the file exists."""
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    tasks = [{"id": number, "title": title, "tag": tag, "done": False} for number, (title, tag) in enumerate(TASKS, 1)]
    try:
        with DATA_FILE.open("x", encoding="utf-8") as data:
            json.dump(tasks, data, indent=2)
    except FileExistsError:
        raise SystemExit(f"fail data file: {DATA_FILE} exists, so another run uses this machine") from None


def turn_on_the_switches(checkout: Path) -> None:
    """Turn on the runner switch and the backlog switch of the sample's row with `yesmerge project set`,
    so that each runner pass starts one scenario issue. A new row holds both off. Stop at a failed
    command."""
    repository = as_record(read_json(["gh", "repo", "view", "--json", "nameWithOwner"], checkout)).get("nameWithOwner")
    command = ["yesmerge", "project", "set", str(repository), "--runner", "on", "--backlog", "on"]
    done = subprocess.run(command, cwd=checkout, capture_output=True, text=True, check=False)  # noqa: S603, S607
    if done.returncode != 0:
        output = (done.stderr or done.stdout).strip()[-OUTPUT_CHARACTERS:]
        raise SystemExit(f"fail switches: {repository}: exit {done.returncode}: {output}")


def file_issues(checkout: Path) -> Issues:
    """File G1 to G4 with `yesmerge sample issues`, and read their numbers from its lines."""
    done = subprocess.run(["yesmerge", "sample", "issues"], cwd=checkout, capture_output=True, text=True, check=False)  # noqa: S607
    numbers = [int(number) for number in FILED_LINE.findall(done.stdout)]
    if done.returncode != 0 or len(numbers) != len(Issues.__dataclass_fields__):
        output = (done.stderr or done.stdout).strip()[-OUTPUT_CHARACTERS:]
        raise SystemExit(f"fail sample issues: exit {done.returncode}: {output}")
    return Issues(*numbers)


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Play the human through the four scenario issues of the Go sample.")
    parser.add_argument("checkout", type=Path, help="the primary checkout of the Go sample")
    parser.add_argument("--limit", type=float, default=DEFAULT_LIMIT_MINUTES, help="the run's time limit in minutes")
    only = parser.add_mutually_exclusive_group()
    only.add_argument("--trust-only", action="store_true", help="only trust the checkout and its worktrees folder")
    only.add_argument("--answer", metavar="MESSAGE", help="only type MESSAGE into a new session in the checkout")
    options = parser.parse_args(arguments)
    checkout: Path = options.checkout.resolve()
    deadline = time.monotonic() + options.limit * 60
    if options.answer is not None:
        return 0 if answer(checkout, options.answer, deadline) else 1
    if options.trust_only:
        return 0 if trust_the_checkout(checkout, deadline) else 1
    if read_json(["gh", "issue", "list", "--state", "all", "--limit", "1", "--json", "number"], checkout) != []:
        raise SystemExit("fail new repository: the repository holds an issue already, or gh failed")
    write_data_file()
    if not trust_the_checkout(checkout, deadline):
        return 1
    turn_on_the_switches(checkout)
    driver = Driver(checkout, deadline, Evidence(file_issues(checkout)))
    driver.run()
    with tempfile.TemporaryDirectory(prefix="scenario-") as tip:
        return 0 if report(read_facts(checkout, driver.evidence, Path(tip))) else 1


if __name__ == "__main__":
    sys.exit(main())
