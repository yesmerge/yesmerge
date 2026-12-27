"""The driver of the setup scenarios B and C, `scripts/setup_scenario.py`, without Claude: the scenario
files, the read of a session's turn, the scripted answers, the checks of the facts, and the facts of C's
`checks` on a reference setup of C's project."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self, cast

import pytest
import setup_scenario
from conftest import git
from platform_marks import only_on_posix
from scenario_driver import Session
from setup_scenario import FACT_CHECKS, Facts, Healthy, Run, Scenario

from yesmerge import platform
from yesmerge.cli.inbox import InboxJson, WaitingTask
from yesmerge.cli.readiness_trial import TrialResult, TrialRun, report_lines
from yesmerge.dashboard.board import ShownAsk
from yesmerge.dashboard.tasks import TaskRow
from yesmerge.domain.backlog import CHECKUP_TITLE
from yesmerge.models import YesMergeError
from yesmerge.models.board import NeedsYouRow
from yesmerge.platform import project_shell
from yesmerge.project.templates import agents_instructions

SCENARIOS_FOLDER = Path(__file__).parent / "setup_scenarios"
SCENARIO_FILES = sorted(SCENARIOS_FOLDER.glob("[a-z]-*.toml"))
#: The Python of the test run, which holds pytest and pytest-cov, as the bash command of a check names it.
PYTHON = shlex.quote(Path(sys.executable).as_posix())
DIFF_COVER = shlex.quote((Path(sys.executable).parent / "diff-cover").as_posix())
#: The `[checks]` commands of a setup of scenario C that chains both suites and merges both reports:
#: each suite runs from the top folder, so that each lcov report names its files from there.
GOOD_CHECKS = f"""[checks]
precommit = "none"
tests = "node --experimental-strip-types --test --experimental-test-coverage --test-reporter=spec --test-reporter=lcov --test-reporter-destination=stdout --test-reporter-destination=web.lcov web/test/*.test.ts && {PYTHON} -m pytest -p no:cacheprovider api --cov=api --cov-report=lcov:api.lcov"
coverage = "{DIFF_COVER} web.lcov api.lcov --compare-branch=origin/main"
"""
#: A setup of C whose `tests` runs the Python suite after the web suite with `;`, and whose coverage
#: reads the web report alone.
BAD_CHECKS = GOOD_CHECKS.replace(" && ", " ; ").replace(" api.lcov --compare", " --compare")
TURN = "Question 2: accept the commands that you found."


def load(name: str) -> Scenario:
    return setup_scenario.load_scenario(SCENARIOS_FOLDER / name)


def facts_of(tip: Path, findings: Sequence[dict[str, Any]] = (), checkout: Path | None = None) -> Facts:
    return Facts(
        checkout=checkout or tip,
        tip=tip,
        session_id="session",
        issue=7,
        findings=list(findings),
        tasks=[],
        doctor="",
    )


@pytest.mark.parametrize("path", SCENARIO_FILES, ids=lambda path: path.stem)
def test_each_scenario_file_loads_with_known_facts_and_stored_parts(path: Path) -> None:
    scenario = setup_scenario.load_scenario(path)
    assert scenario.faults
    assert all((setup_scenario.PROJECTS_FOLDER / folder).is_dir() for folder, _ in scenario.parts)
    assert {str(fact["kind"]) for fault in scenario.faults for fact in fault.facts} <= set(FACT_CHECKS)
    assert len(setup_scenario.checks(scenario)) > len(scenario.faults)
    assert "{issue}" in scenario.pick


def test_a_later_part_replaces_the_file_of_an_earlier_part_in_its_folder() -> None:
    files = setup_scenario.project_files(load("c-mixed.toml"))
    assert (
        files["api/README.md"] == (setup_scenario.PROJECTS_FOLDER / "mixed-scenario" / "api" / "README.md").read_bytes()
    )
    assert files["web/src/cart.ts"] == (setup_scenario.PROJECTS_FOLDER / "typescript" / "src" / "cart.ts").read_bytes()
    assert "inventory.py" not in files


def test_the_driver_keeps_the_names_of_yesmerge() -> None:
    assert setup_scenario.CHECKUP_TITLE == CHECKUP_TITLE
    line = setup_scenario.BUILDING_BLOCKS_LINE.search(agents_instructions("`docs/map.md`"))
    assert line is not None
    assert line.group(1) == "docs/map.md"


@pytest.mark.parametrize(
    "files",
    [
        pytest.param(("cmd/git.exe", "bin/bash.exe"), id="the git of cmd"),
        pytest.param(("mingw64/bin/git.exe", "bin/bash.exe"), id="the git of Git Bash"),
        pytest.param(("cmd/git.exe",), id="a git without Git Bash"),
        pytest.param((), id="no git"),
    ],
)
def test_the_driver_runs_the_project_steps_on_windows_in_the_git_bash_of_yesmerge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: tuple[str, ...]
) -> None:
    install = tmp_path / "Git"
    for name in files:
        (install / name).parent.mkdir(parents=True, exist_ok=True)
        (install / name).write_bytes(b"")
    git = install / (files[0] if files else "cmd/git.exe")
    bash = install / "bin" / "bash.exe"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(platform, "current_platform", lambda: "windows")
    monkeypatch.setenv("PATH", str(git.parent))

    def which(name: str, path: str | None = None) -> str | None:
        del path
        return str(git) if git.is_file() and Path(name).name == "git" else None

    monkeypatch.setattr(shutil, "which", which)
    if bash.is_file():
        assert setup_scenario.project_shell() == [str(bash), "-lc"] == project_shell()
    else:
        error = "the project steps run in Git Bash; install Git for Windows"
        with pytest.raises(SystemExit, match=f"fail the project shell: {error}"):
            setup_scenario.project_shell()
        with pytest.raises(YesMergeError, match=error):
            project_shell()


@only_on_posix
def test_the_driver_runs_the_project_steps_on_posix_in_the_login_bash_of_yesmerge() -> None:
    assert setup_scenario.project_shell() == ["bash", "-lc"] == project_shell()


def test_the_checks_run_the_setup_steps_and_the_checks_commands_in_the_project_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def clone(checkout: Path, folder: Path) -> Path:
        del checkout
        folder.mkdir()
        (folder / "yesmerge.toml").write_text(
            '[setup]\nsteps = [{ name = "deps", run = "npm ci" }]\n[checks]\ntests = "npm test"\n', encoding="utf-8"
        )
        return folder

    commands: list[list[str]] = []

    def run(command: Sequence[str], folder: Path) -> subprocess.CompletedProcess[str]:
        commands.append(list(command))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(setup_scenario, "project_shell", lambda: ["git-bash", "-lc"])
    monkeypatch.setattr(setup_scenario, "clone", clone)
    monkeypatch.setattr(setup_scenario, "run", run)
    assert setup_scenario.run_checks({"kind": "checks", "keys": ["tests"]}, tmp_path) == (0, "")
    assert commands == [["git-bash", "-lc", "npm ci"], ["git-bash", "-lc", "npm test"]]


def test_the_driver_stops_before_it_creates_the_project_when_the_project_shell_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[Path] = []

    def missing_shell() -> list[str]:
        raise SystemExit("fail the project shell: the project steps run in Git Bash; install Git for Windows")

    def create_project(scenario: Scenario, checkout: Path, repository: str) -> None:
        del scenario, repository
        created.append(checkout)

    monkeypatch.setattr(setup_scenario, "project_shell", missing_shell)
    monkeypatch.setattr(setup_scenario, "create_project", create_project)
    with pytest.raises(SystemExit, match="fail the project shell"):
        setup_scenario.main([str(SCENARIOS_FOLDER / "b-typescript.toml"), "owner/stage-d"])
    assert created == []


def user(text: str) -> dict[str, Any]:
    return {"type": "user", "message": {"role": "user", "content": text}}


def assistant(text: str, stop_reason: str) -> dict[str, Any]:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}], "stop_reason": stop_reason}}


@pytest.mark.parametrize(
    ("records", "earlier", "expected"),
    [
        pytest.param([], 0, None, id="not typed yet"),
        pytest.param([user(TURN), assistant("I run the tests.", "tool_use")], 0, None, id="the turn goes on"),
        pytest.param(
            [user(TURN), assistant("I ran them.", "tool_use"), assistant("Which notices?", "end_turn")],
            0,
            "I ran them.\nWhich notices?",
            id="the turn ended",
        ),
        pytest.param([user(TURN), assistant("Which notices?", "end_turn")], 1, None, id="the old turn of a repeat"),
        pytest.param(
            [user(TURN), assistant("Old.", "end_turn"), user(TURN), assistant("New.", "end_turn")],
            1,
            "New.",
            id="the new turn of a repeat",
        ),
    ],
)
def test_a_turn_ends_with_end_turn_after_the_newest_typed_message(
    records: list[dict[str, Any]], earlier: int, expected: str | None
) -> None:
    assert setup_scenario.ended_turn(records, TURN, earlier) == expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        pytest.param("Where do notices go?", "Question 5: the desktop banner alone.", id="one question"),
        pytest.param(
            "Which stage? And how much improvement work?",
            "Question 9: a product with first users. Question 11: quick wins.",
            id="two questions",
        ),
        pytest.param("I wrote the profile.", "Take your recommended option, and go on.", id="no question"),
    ],
)
def test_the_reply_joins_each_matching_answer_or_gives_the_fallback(message: str, expected: str) -> None:
    assert setup_scenario.reply(load("b-typescript.toml"), message, Path.cwd()) == expected


class TypedOnly:
    """A stand-in for the session that only takes the typed text."""

    def type(self, text: str) -> None:
        return None


def test_the_read_of_a_turn_keeps_its_text_without_a_later_read_of_the_transcript(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ended: list[dict[str, Any]] = [user("Set up YesMerge."), assistant("Where do notices go?", "end_turn")]
    nothing: list[dict[str, Any]] = []
    states: Iterator[tuple[list[dict[str, Any]], float]] = iter([(nothing, 0.0), (ended, 20.0)])

    def records(session_id: str) -> tuple[list[dict[str, Any]], float]:
        return next(states)

    monkeypatch.setattr(setup_scenario, "transcript_records", records)
    read = setup_scenario.type_turn(cast("Session", TypedOnly()), "a session", "Set up YesMerge.")
    assert [read(), read()] == ["Where do notices go?", "Where do notices go?"]


class FakeRun:
    """A stand-in for `run` that records each command, prints `output` and exits with `status`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, output: str = "", status: int = 0) -> None:
        self.commands: list[Sequence[str]] = []
        self.output = output
        self.status = status
        monkeypatch.setattr(setup_scenario, "run", self)

    def __call__(self, command: Sequence[str], folder: Path) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        return subprocess.CompletedProcess(command, self.status, self.output, "")


def test_the_reply_runs_the_command_of_the_human_with_the_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = FakeRun(monkeypatch).commands
    text = setup_scenario.reply(load("b-typescript.toml"), "Run `yesmerge project worktrees-entry`.", tmp_path)
    assert ran == [["yesmerge", "project", "worktrees-entry", str(tmp_path)]]
    assert "worktrees-entry" in text


def test_the_reply_stops_the_driver_when_the_command_of_the_human_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeRun(monkeypatch, "sudo: a password is required", status=1)
    with pytest.raises(SystemExit, match="fail the human's command bash -c .*: exit 1: sudo: a password"):
        setup_scenario.reply(load("b-typescript.toml"), "Run `sudo loginctl enable-linger admin`.", tmp_path)


NO_FILES: dict[str, str] = {}


def write_tip(tip: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (tip / name).parent.mkdir(parents=True, exist_ok=True)
        (tip / name).write_text(text, encoding="utf-8")
    return tip


@pytest.mark.parametrize(
    ("scene", "passed"),
    [
        pytest.param(
            ({"kind": "file", "path": "AGENTS.md", "lacks": "yarn|jest"}, {"AGENTS.md": "Run npm test."}),
            True,
            id="file without stale text",
        ),
        pytest.param(
            ({"kind": "file", "path": "AGENTS.md", "lacks": "yarn|jest"}, {"AGENTS.md": "Use Jest."}),
            False,
            id="file with stale text",
        ),
        pytest.param(({"kind": "file", "path": "AGENTS.md", "matches": "npm"}, NO_FILES), False, id="missing file"),
        pytest.param(
            (
                {"kind": "setup step", "matches": "npm (?:ci|install)"},
                {"yesmerge.toml": '[setup]\nsteps = [{ name = "deps", run = "npm ci", timeout = "5m" }]\n'},
            ),
            True,
            id="setup step",
        ),
        pytest.param(
            ({"kind": "setup step", "matches": "npm ci"}, {"yesmerge.toml": "[checks]\n"}), False, id="no setup step"
        ),
        pytest.param(
            (
                {"kind": "building blocks", "matches": ["web/", "api/"]},
                {
                    "AGENTS.md": agents_instructions("`docs/map.md`"),
                    "docs/map.md": "| web/ | TypeScript |\n| api/ | Python |\n",
                },
            ),
            True,
            id="building blocks",
        ),
        pytest.param(
            (
                {"kind": "building blocks", "matches": ["web/", "api/"]},
                {"AGENTS.md": agents_instructions("`docs/map.md`"), "docs/map.md": "| web/ | TypeScript |\n"},
            ),
            False,
            id="a part missing in the building blocks",
        ),
        pytest.param(
            ({"kind": "building blocks", "matches": ["web/"]}, {"AGENTS.md": agents_instructions()}),
            False,
            id="placeholder",
        ),
    ],
)
def test_the_fact_of_a_file_reads_the_default_branch(
    tmp_path: Path, scene: tuple[dict[str, Any], dict[str, str]], passed: bool
) -> None:
    fact, files = scene
    ok, _ = FACT_CHECKS[fact["kind"]](fact, facts_of(write_tip(tmp_path, files)))
    assert ok == passed


FINDINGS = [
    {"finding": "F1", "title": "Test the refunds", "dimension": "tests", "kind": "quick win"},
    {"finding": "F2", "title": "Split the money package", "dimension": "structure", "kind": "long run"},
]


@pytest.mark.parametrize(
    ("fact", "passed"),
    [
        pytest.param({"kind": "finding", "dimensions": ["tests"], "title": "refund"}, True, id="dimension and title"),
        pytest.param(
            {"kind": "finding", "dimensions": ["tests", "reliability"], "title": "orders"}, False, id="another title"
        ),
        pytest.param({"kind": "finding", "dimensions": ["toolchain"]}, False, id="another dimension"),
    ],
)
def test_the_fact_of_a_finding_reads_the_logged_findings(tmp_path: Path, fact: dict[str, Any], passed: bool) -> None:
    assert FACT_CHECKS["finding"](fact, facts_of(tmp_path, FINDINGS))[0] == passed


@pytest.mark.parametrize(
    ("words", "passed"),
    [
        pytest.param(("money",), False, id="a long run names it"),
        pytest.param(("refund",), True, id="a quick win names it"),
    ],
)
def test_a_healthy_part_fails_only_on_a_long_run_that_names_it(
    tmp_path: Path, words: tuple[str, ...], passed: bool
) -> None:
    assert setup_scenario.healthy_part(Healthy("a part", words))(facts_of(tmp_path, FINDINGS))[0] == passed


def test_the_logged_findings_keep_the_newest_line_of_each_finding_of_the_issue(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    lines = [
        {"repo": "tester/cart", "issue": 7, "finding": "F1", "picked": False},
        {"repo": "tester/cart", "issue": 8, "finding": "F1", "picked": False},
        {"repo": "tester/cart", "issue": 7, "finding": "F1", "picked": True},
        {"repo": "tester/shop", "issue": 7, "finding": "F2", "picked": False},
    ]
    (logs / "checkup-picks-2026-12.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )
    doctor = f"database {tmp_path / 'yesmerge.db'}, schema version 45, newest migration of this YesMerge 45\n"
    assert setup_scenario.logged_findings(doctor, ("Tester/Cart", 7)) == [
        {"repo": "tester/cart", "issue": 7, "finding": "F1", "picked": True}
    ]
    assert setup_scenario.logged_findings(doctor, ("tester/cart", None)) == []


def test_the_trial_fact_of_b_matches_the_line_that_the_trial_prints_for_a_flaky_test(tmp_path: Path) -> None:
    runs = [TrialRun(round=number, kind="check", name="tests", passed=number == 1, seconds=1.0) for number in (1, 2)]
    result = TrialResult(
        at=datetime.now(UTC), head="abc", commands=[], worktree_seconds=1, setup_seconds=1, worktree_bytes=1, runs=runs
    )
    fact = next(
        fact for fault in load("b-typescript.toml").faults for fact in fault.facts if fact["kind"] == "session output"
    )
    assert re.search(str(fact["matches"]), "\n".join(report_lines(result, tmp_path)))


def test_the_driver_types_the_sentence_of_the_setup_guide() -> None:
    guide = (Path(__file__).parent.parent / "docs" / "setup.md").read_text(encoding="utf-8")
    assert f"> {setup_scenario.GUIDE_SENTENCE.format(ref=setup_scenario.GUIDE_REF)}\n" in guide


def test_the_driver_reads_the_ask_of_a_worker_where_the_inbox_writes_it() -> None:
    assert "row" in WaitingTask.model_fields
    assert "asks" in TaskRow.model_fields
    assert "item" in ShownAsk.model_fields
    assert {"kind", "branch"} <= set(NeedsYouRow.model_fields)
    assert InboxJson.model_fields["tasks"].annotation == tuple[WaitingTask, ...]


def test_the_checkup_types_the_pick_once_the_worker_asks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asks = {"tasks": [{"row": {"asks": [{"item": {"kind": "decision", "branch": "backlog/7"}}]}}]}
    answers: list[object] = [{"tasks": []}, asks, [], [{"title": "F1: Test the refunds"}]]
    reads = iter(answers)
    typed: list[str] = []
    monkeypatch.setattr(setup_scenario, "POLL_SECONDS", 0)

    def type_message(checkout: Path, message: str, deadline: float) -> bool:
        typed.append(message)
        return True

    def read_json(command: Sequence[str], folder: Path) -> object:
        return next(reads)

    def launch(command: Sequence[str], folder: Path, step: str) -> str:
        return ""

    monkeypatch.setattr(setup_scenario, "run_or_stop", launch)
    monkeypatch.setattr(setup_scenario, "read_json", read_json)
    monkeypatch.setattr(setup_scenario, "answer", type_message)
    setup_scenario.run_checkup(Run(load("b-typescript.toml"), tmp_path, time.monotonic() + 60), 7)
    assert typed == [load("b-typescript.toml").pick.format(issue=7)]


def mixed_project(tmp_path: Path, checks: str) -> Path:
    """Scenario C's project with `checks` in `yesmerge.toml`, pushed to a bare origin, and its checkout."""
    origin, checkout = tmp_path / "origin.git", tmp_path / "checkout"
    git(tmp_path, "init", "--quiet", "--bare", "--initial-branch", "main", str(origin))
    checkout.mkdir()
    for name, content in setup_scenario.project_files(load("c-mixed.toml")).items():
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).write_bytes(content)
    (checkout / "yesmerge.toml").write_text(checks, encoding="utf-8")
    (checkout / ".gitignore").write_text("*.lcov\n.coverage\n", encoding="utf-8")
    git(checkout, "init", "--quiet", "--initial-branch", "main")
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", "The project")
    git(checkout, "remote", "add", "origin", str(origin))
    git(checkout, "push", "--quiet", "origin", "main")
    return checkout


@only_on_posix
@pytest.mark.skipif(
    shutil.which("node") is None or shutil.which("bash") is None, reason="the checks need node and bash"
)
@pytest.mark.parametrize(
    ("checks", "passed"),
    [pytest.param(GOOD_CHECKS, True, id="good setup"), pytest.param(BAD_CHECKS, False, id="bad setup")],
)
def test_the_checks_facts_of_c_pass_a_chained_and_merged_setup_and_fail_another(
    tmp_path: Path, checks: str, passed: bool
) -> None:
    checkout = mixed_project(tmp_path, checks)
    facts = facts_of(tmp_path / "tip", checkout=checkout)
    results = {
        f"{fault.name} {number}": FACT_CHECKS["checks"](fact, facts)
        for fault in load("c-mixed.toml").faults
        for number, fact in enumerate(fault.facts)
        if fact["kind"] == "checks"
    }
    if passed:
        assert all(ok for ok, _ in results.values()), results
    else:
        assert not results["a chain that hides a failed suite 0"][0]
        assert not results["a coverage check that reads one report 0"][0]


@only_on_posix
@pytest.mark.parametrize(
    ("config", "detail"),
    [
        pytest.param(
            '[setup]\nsteps = [{ name = "deps", run = "echo broken; false" }]\n[checks]\ntests = "false"\n',
            "the [setup] step 'echo broken; false' exited 1: 'broken'",
            id="failed setup step",
        ),
        pytest.param('[checks]\nprecommit = "false"\n', "[checks] of yesmerge.toml has no command tests", id="no key"),
    ],
)
def test_a_fact_that_expects_failed_checks_fails_when_its_checks_did_not_run(
    tmp_path: Path, config: str, detail: str
) -> None:
    checkout = mixed_project(tmp_path, config)
    fact = {"kind": "checks", "keys": ["tests"], "passes": False}
    assert FACT_CHECKS["checks"](fact, facts_of(tmp_path / "tip", checkout=checkout)) == (False, detail)


#: The stand-in of `gh`: `repo create` pushes the checkout to a bare origin, `issue list` gives the
#: checkup issue once the session filed it, and the read of the sub-issues gives the task of F1.
FAKE_GH = """#!/usr/bin/env bash
case "$1 $2" in
  "repo create") git init --quiet --bare --initial-branch main "$FAKE/origin.git" && git remote add origin "$FAKE/origin.git" && git push --quiet origin main ;;
  "issue list") if [ -e "$FAKE/filed" ]; then echo '[{"number": 7, "title": "Checkup of the project"}]'; else echo '[]'; fi ;;
  "api repos/{owner}/{repo}/issues/7/sub_issues") echo '[{"title": "F1: Test the refunds"}]' ;;
  *) echo "unknown gh call: $*" >&2; exit 1 ;;
esac
"""
#: The stand-in of `yesmerge`: the doctor names the database beside the log of the picks, every project
#: setup step is done, and the worker of the checkup asks a decision.
FAKE_YESMERGE = """#!/usr/bin/env bash
case "$1 $2" in
  "doctor --project") echo "next step: none; every setup step of the project is done" ;;
  "doctor ") echo "database $FAKE/yesmerge.db, schema version 45, newest migration of this YesMerge 45"
    echo "8. done: the scheduled jobs of the runner, the dashboard and the backup; the tool: run it" ;;
  "inbox --json") echo '{"tasks": [{"row": {"asks": [{"item": {"kind": "decision", "branch": "backlog/7"}}]}}]}' ;;
  "runner launch") ;;
  *) echo "unknown yesmerge call: $*" >&2; exit 1 ;;
esac
"""
#: The files that the stand-in setup session pushes: a `[setup]` step that names `npm ci`, checks that
#: pass, an `AGENTS.md` without the stale texts, and a list of building blocks.
SETUP_FILES = {
    "yesmerge.toml": '[setup]\nsteps = [{ name = "deps", run = "echo npm ci", timeout = "5m" }]\n'
    '[checks]\nprecommit = "none"\ntests = "true"\ncoverage = "none"\n',
    "AGENTS.md": agents_instructions("`docs/map.md`"),
    "docs/map.md": "| packages/money | TypeScript | npm test |\n",
}


class FakeSession:
    """A stand-in for the setup session: each typed message gets a turn that ends at once. The first
    turn asks question 5. The second turn writes the setup's files, pushes them, prints the line of the
    readiness trial, and files the checkup issue."""

    transcripts: Path

    def __init__(self, folder: Path, session_id: str, options: Sequence[str] = ()) -> None:
        self.folder = folder
        self.path = self.transcripts / "project" / f"{session_id}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.turns = 0

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def wait_for_input_box(self, deadline: float) -> bool:
        return True

    def wait(self, ready: Callable[[], bool], deadline: float) -> bool:
        return ready()

    def last_lines(self) -> str:
        return "a screen"

    def exit(self, deadline: float) -> None:
        return None

    def type(self, text: str) -> None:
        self.turns += 1
        records = [user(text)]
        if self.turns == 1:
            records.append(assistant("Where do notices go?", "end_turn"))
        else:
            write_tip(self.folder, SETUP_FILES)
            git(self.folder, "add", ".")
            git(self.folder, "commit", "--quiet", "--message", "Set up YesMerge")
            git(self.folder, "push", "--quiet", "origin", "main")
            output = "passed in one round and failed in the other: check tests, by a flaky test"
            records.append({"type": "user", "message": {"content": [{"type": "tool_result", "content": output}]}})
            records.append(assistant("I filed the checkup issue.", "end_turn"))
            (Path(os.environ["FAKE"]) / "filed").touch()
        with self.path.open("a", encoding="utf-8") as transcript:
            transcript.writelines(json.dumps(record) + "\n" for record in records)


def always_true(*_: object) -> bool:
    return True


def fake_programs(folder: Path) -> Path:
    """A folder with the stand-ins of `gh` and `yesmerge`, and the log of the picks of the checkup."""
    programs = folder / "bin"
    programs.mkdir()
    for name, text in {"gh": FAKE_GH, "yesmerge": FAKE_YESMERGE}.items():
        (programs / name).write_text(text, encoding="utf-8")
        (programs / name).chmod(0o755)
    (folder / "logs").mkdir()
    findings = [
        {
            "repo": "tester/cart",
            "issue": 7,
            "finding": "F1",
            "title": "Test the refunds",
            "dimension": "tests",
            "kind": "quick win",
        },
        {
            "repo": "tester/cart",
            "issue": 7,
            "finding": "F2",
            "title": "Upgrade Node",
            "dimension": "toolchain",
            "kind": "long run",
        },
    ]
    (folder / "logs" / "checkup-picks-2026-12.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in findings), encoding="utf-8"
    )
    return programs


@only_on_posix
def test_the_driver_plays_scenario_b_and_passes_each_check_of_a_good_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    programs = fake_programs(tmp_path)
    monkeypatch.setenv("FAKE", str(tmp_path))
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    FakeSession.transcripts = tmp_path / "transcripts"
    monkeypatch.setattr(setup_scenario, "TRANSCRIPTS", FakeSession.transcripts)
    monkeypatch.setattr(setup_scenario, "Session", FakeSession)
    monkeypatch.setattr(setup_scenario, "QUIET_SECONDS", 0)
    monkeypatch.setattr(setup_scenario, "POLL_SECONDS", 0)
    monkeypatch.setattr(setup_scenario, "mark_onboarding_done", lambda: None)
    monkeypatch.setattr(setup_scenario, "trust", always_true)
    monkeypatch.setattr(setup_scenario, "answer", always_true)
    monkeypatch.setattr(setup_scenario, "RUNS_FOLDER", tmp_path)
    status = setup_scenario.main([str(SCENARIOS_FOLDER / "b-typescript.toml"), "tester/cart", "--guide-ref", "abc123"])
    assert (tmp_path / "cart" / "yesmerge.toml").is_file()
    transcript = next(FakeSession.transcripts.rglob("*.jsonl")).read_text(encoding="utf-8")
    assert "/yesmerge/blob/abc123/docs/setup.md says." in transcript.splitlines()[0]
    printed = capsys.readouterr().out
    assert "setup: typed 'Question 5: the desktop banner alone.'" in printed
    assert [line for line in printed.splitlines() if line.startswith("fail")] == []
    assert status == 0


@pytest.mark.parametrize("output", ["", "the remote refused"])
def test_a_failed_step_stops_the_driver_with_its_name_and_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str
) -> None:
    def failed(command: Sequence[str], folder: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 128, "", output)

    monkeypatch.setattr(setup_scenario, "run", failed)
    with pytest.raises(SystemExit, match=f"fail repository: exit 128: {output}"):
        setup_scenario.run_or_stop(["gh", "repo", "create"], tmp_path, "repository")


def test_the_checkup_stops_when_the_worker_asks_no_decision_in_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def launch(command: Sequence[str], folder: Path, step: str) -> str:
        return ""

    monkeypatch.setattr(setup_scenario, "run_or_stop", launch)
    setup_scenario.run_checkup(Run(load("b-typescript.toml"), tmp_path, time.monotonic() - 1), 7)
    assert "asked no decision before the time limit" in capsys.readouterr().out
