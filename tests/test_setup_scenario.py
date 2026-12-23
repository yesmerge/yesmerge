"""The driver of the setup scenarios B and C, `scripts/setup_scenario.py`, without Claude: the scenario
files, the read of a session's turn, the scripted answers, the checks of the facts, and the facts of C's
`checks` on a reference setup of C's project."""

import json
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import setup_scenario
from conftest import git
from setup_scenario import FACT_CHECKS, Facts, Healthy, Run, Scenario

from yesmerge.domain.backlog import CHECKUP_TITLE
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


class FakeRun:
    """A stand-in for `run` that records each command and prints `output`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, output: str = "") -> None:
        self.commands: list[Sequence[str]] = []
        self.output = output
        monkeypatch.setattr(setup_scenario, "run", self)

    def __call__(self, command: Sequence[str], folder: Path) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        return subprocess.CompletedProcess(command, 0, self.output, "")


def test_the_reply_runs_the_command_of_the_human_with_the_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = FakeRun(monkeypatch).commands
    text = setup_scenario.reply(load("b-typescript.toml"), "Run `yesmerge project worktrees-entry`.", tmp_path)
    assert ran == [["yesmerge", "project", "worktrees-entry", str(tmp_path)]]
    assert "worktrees-entry" in text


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
        pytest.param({"kind": "finding", "dimension": "tests", "title": "refund"}, True, id="dimension and title"),
        pytest.param({"kind": "finding", "dimension": "tests", "title": "orders"}, False, id="another title"),
        pytest.param({"kind": "finding", "dimension": "toolchain"}, False, id="another dimension"),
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


def test_the_logged_findings_keep_the_newest_line_of_each_finding_of_the_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    lines = [
        {"issue": 7, "finding": "F1", "picked": False},
        {"issue": 8, "finding": "F1", "picked": False},
        {"issue": 7, "finding": "F1", "picked": True},
    ]
    (logs / "checkup-picks-2026-12.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )
    doctor = f"database {tmp_path / 'yesmerge.db'}, schema version 45, newest migration of this YesMerge 45\n"
    FakeRun(monkeypatch, doctor)
    assert setup_scenario.logged_findings(tmp_path, 7) == [{"issue": 7, "finding": "F1", "picked": True}]
    assert setup_scenario.logged_findings(tmp_path, None) == []


def test_the_checkup_types_the_pick_once_the_worker_asks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asks = {"tasks": [{"asks": [{"item": {"kind": "decision", "branch": "backlog/7"}}]}]}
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
