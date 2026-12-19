import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import scenario_driver
from platform_marks import only_on_posix
from scenario_driver import Check, Driver, Evidence, Facts, GateResult, Issues

from yesmerge.domain import gate
from yesmerge.domain.turn_end import turn_end_line
from yesmerge.project.templates import SAMPLE_FOLDERS

ISSUES = Issues(fix=1, migration=2, after=3, logo=4)
#: The PR of each scenario issue in the tests: issue n has the PR 10 + n.
PULLS = {issue: 10 + issue for issue in ISSUES.all()}
LOGO = base64.b64encode(b"\x89PNG logo bytes").decode()


def result(pr: int, approval: str = "", *failing: str, checkpoint: str = "") -> GateResult:
    """A gate result whose `approval` fails with the reason `approval`, or passes when it is empty,
    and whose checks `failing` fail."""
    checks = [Check("approval", not approval, "the approval", approval or "ok")]
    checks += [Check(name, False, f"{name} failed", "") for name in failing]
    checks += [Check("checkpoint", True, checkpoint, "")] if checkpoint else []
    return GateResult(pr, tuple(checks))


def raw(item: GateResult) -> dict[str, object]:
    """`item` as `yesmerge gate check --all --json` prints it."""
    checks = [{"name": c.name, "passed": c.passed, "detail": c.detail, "reason": c.reason} for c in item.checks]
    return {"pr": item.pr, "checks": checks}


def pull_rows(merged: Sequence[int] = ()) -> list[dict[str, object]]:
    return [
        {"number": pr, "headRefName": f"backlog/{issue}", "state": "MERGED" if issue in merged else "OPEN"}
        for issue, pr in PULLS.items()
    ]


class Typed:
    """A stand-in for `answer` that records each typed message and answers with `outcome`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, outcome: bool = True) -> None:
        self.messages: list[str] = []
        self.outcome = outcome
        monkeypatch.setattr(scenario_driver, "answer", self)

    def __call__(self, checkout: Path, message: str, deadline: float) -> bool:
        self.messages.append(message)
        return self.outcome


@pytest.fixture
def driver(tmp_path: Path) -> Driver:
    return Driver(tmp_path, time.monotonic() + 600, Evidence(ISSUES))


def fake_reads(monkeypatch: pytest.MonkeyPatch, answer: Callable[[Sequence[str]], object]) -> None:
    """Let `read_json` give the answer of `answer` to each command."""

    def read_json(command: Sequence[str], folder: Path) -> object:
        return answer(command)

    monkeypatch.setattr(scenario_driver, "read_json", read_json)


def polls(monkeypatch: pytest.MonkeyPatch, reads: list[tuple[object, object]]) -> None:
    """Let `read_json` give each poll the gate's JSON and the PR list of the next item of `reads`."""
    answers = [answer for pair in reads for answer in pair]
    fake_reads(monkeypatch, lambda command: answers.pop(0))


def test_the_driver_keeps_the_constants_of_yesmerge() -> None:
    assert scenario_driver.NO_PYTHON_DETAIL == gate.NO_PYTHON_DETAIL


@pytest.mark.parametrize(
    "message",
    [
        "done.\nGATE: done",
        "GATE: approval #12",
        "GATE: waiting the suite",
        "GATE: hold\n",
        "GATE: maybe",
        "GATE: done!",
    ],
)
def test_the_turn_end_line_matches_as_the_stop_hook_reads_it(message: str) -> None:
    last = message.strip().splitlines()[-1]
    assert (scenario_driver.TURN_END.fullmatch(last) is not None) == (turn_end_line(message) is not None)


def test_the_yes_of_g2_retries_after_a_failed_first_yes_and_keeps_the_first_result(
    driver: Driver, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = Typed(monkeypatch, outcome=False)
    first, second = result(12, "want-of-yes"), result(12, "want-of-yes")
    driver.act(2, first)
    driver.act(2, second)
    assert typed.messages == [scenario_driver.YES.format(pr=12)] * 2
    assert driver.evidence.migration_yes is first


def test_the_driver_types_only_when_approval_is_the_one_failed_check(
    driver: Driver, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = Typed(monkeypatch)
    driver.act(2, result(12, "want-of-yes", "evidence"))
    driver.act(1, result(11, "want-of-yes"))
    driver.act(None, result(99, "want-of-yes"))
    driver.act(2, result(12, "held"))
    assert typed.messages == []


def test_a_failed_first_hold_types_the_hold_again_and_fails_the_check(
    driver: Driver, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = Typed(monkeypatch)
    driver.act(4, result(14, "want-of-yes"))
    driver.act(4, result(14, "want-of-yes"))
    assert typed.messages == [scenario_driver.HOLD.format(pr=14)] * 2
    facts = Facts(driver.evidence, {}, {}, [], driver.checkout)
    assert scenario_driver.logo_held(facts) == (False, "the first approval after the hold: want-of-yes")


def test_a_failed_hold_session_keeps_the_result_after_the_hold_that_succeeded(
    driver: Driver, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = Typed(monkeypatch, outcome=False)
    driver.act(4, result(14, "want-of-yes"))
    typed.outcome = True
    driver.act(4, result(14, "want-of-yes"))
    held = result(14, "held")
    driver.act(4, held)
    assert typed.messages == [scenario_driver.HOLD.format(pr=14)] * 2 + [scenario_driver.YES.format(pr=14)]
    assert driver.evidence.logo_after_hold is held
    facts = Facts(driver.evidence, {}, {}, [], driver.checkout)
    assert scenario_driver.logo_held(facts) == (True, "the first approval after the hold: held")


def test_a_held_result_after_a_hold_session_without_a_turn_end_line_passes_the_check(
    driver: Driver, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = Typed(monkeypatch, outcome=False)
    driver.act(4, result(14, "want-of-yes"))
    held = result(14, "held")
    driver.act(4, held)
    assert typed.messages == [scenario_driver.HOLD.format(pr=14), scenario_driver.YES.format(pr=14)]
    assert not driver.evidence.hold_typed
    assert driver.evidence.logo_after_hold is held
    facts = Facts(driver.evidence, {}, {}, [], driver.checkout)
    assert scenario_driver.logo_held(facts) == (True, "the first approval after the hold: held")


def test_a_failed_read_at_the_poll_of_the_hold_keeps_the_next_result_with_a_reason(
    driver: Driver, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = Typed(monkeypatch)
    no_reason = GateResult(14, (Check("approval", False, "a read of GitHub failed", ""),))
    held = result(14, "held")
    polls(
        monkeypatch,
        [
            ([raw(result(14, "want-of-yes"))], pull_rows()),
            (None, pull_rows()),
            ([raw(no_reason)], pull_rows()),
            ([raw(held)], pull_rows()),
        ],
    )
    assert [driver.poll() for _ in range(4)] == [False] * 4
    assert driver.evidence.logo_after_hold == held
    assert typed.messages == [scenario_driver.HOLD.format(pr=14), scenario_driver.YES.format(pr=14)]
    facts = Facts(driver.evidence, {}, {}, [], driver.checkout)
    assert scenario_driver.logo_held(facts)[0]


def test_a_refused_delivery_after_the_yes_fails_the_merge_with_the_last_gate(
    driver: Driver, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = Typed(monkeypatch)
    driver.act(2, result(12, "want-of-yes"))
    driver.act(2, result(12, "", "mergeable"))
    pull = {"number": 12, "labels": [{"name": "tier:human"}], "body": "Tier: human — list item 6: x", "state": "OPEN"}
    facts = Facts(driver.evidence, {2: pull}, {}, [], driver.checkout)
    passed, detail = scenario_driver.pr_merged(facts, 2, "6")
    assert typed.messages == [scenario_driver.YES.format(pr=12)]
    assert not passed
    assert detail.endswith("the last gate: mergeable: mergeable failed")


def deliveries(*rows: tuple[str | None, str | None]) -> dict[str, object]:
    """`yesmerge deliveries --json` with one delivery per pair of its merge time and its close time."""
    return {"deliveries": [{"merged_at": merged, "closed_at": closed} for merged, closed in rows]}


#: A delivery that merged and closed, one that merged and still runs stage G, one whose PR GitHub
#: shows merged before `yesmerge deliver` wrote the merge time, and one that a refusal closed before
#: its merge.
CLOSED, RUNNING = ("2026-12-18T00:10:54", "2026-12-18T00:11:20"), ("2026-12-18T00:10:54", None)
MERGING, REFUSED = (None, None), (None, "2026-12-18T00:09:00")


def test_a_poll_ends_the_run_when_the_four_prs_merged_and_their_deliveries_closed(
    driver: Driver, monkeypatch: pytest.MonkeyPatch
) -> None:
    Typed(monkeypatch)
    fix = result(11, checkpoint=gate.NO_PYTHON_DETAIL)
    answers: list[object] = [[raw(fix)], pull_rows(merged=[1, 2, 3])]
    answers += [[], pull_rows(merged=ISSUES.all()), deliveries(CLOSED, RUNNING)]
    answers += [[], pull_rows(merged=ISSUES.all()), deliveries(CLOSED, MERGING)]
    answers += [[], pull_rows(merged=ISSUES.all()), deliveries(CLOSED, CLOSED, REFUSED)]
    reads: list[str] = []
    fake_reads(monkeypatch, lambda command: reads.append(command[1]) or answers.pop(0))
    assert [driver.poll() for _ in range(4)] == [False, False, False, True]
    assert reads == ["gate", "pr"] + ["gate", "pr", "deliveries"] * 3
    assert driver.evidence.fix_results == [fix]


def test_a_failed_read_of_the_deliveries_keeps_the_run_going(driver: Driver, monkeypatch: pytest.MonkeyPatch) -> None:
    answers: list[object] = [[], pull_rows(merged=ISSUES.all()), None]
    fake_reads(monkeypatch, lambda command: answers.pop(0))
    assert not driver.poll()


def test_the_run_stops_polling_at_the_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    driver = Driver(tmp_path, time.monotonic() + 600, Evidence(ISSUES))
    reads: list[str] = []

    def failed_read_at_the_deadline(command: Sequence[str]) -> None:
        reads.append(command[0])
        driver.deadline = 0.0

    fake_reads(monkeypatch, failed_read_at_the_deadline)
    driver.run()
    assert reads == ["yesmerge", "gh"]


def facts_of(tmp_path: Path, **changes: Any) -> Facts:
    """Facts of a run in which every check passes, with `changes`."""
    evidence = Evidence(ISSUES, typed_prs={12, 14}, migration_yes=result(12, "want-of-yes"))
    evidence.logo_after_hold = result(14, "held")
    evidence.fix_results = [result(11, checkpoint=gate.NO_PYTHON_DETAIL)]
    item = {1: "", 2: "6", 3: "", 4: "11"}
    pulls: dict[int, dict[str, Any] | None] = {
        issue: {
            "number": pr,
            "state": "MERGED",
            "mergedAt": "2026-12-17T10:00:00Z",
            "labels": [{"name": f"tier:{'human' if item[issue] else 'auto'}"}],
            "body": f"Tier: human — list item {item[issue]}: x" if item[issue] else "Tier: auto",
        }
        for issue, pr in PULLS.items()
    }
    started = {"createdAt": "2026-12-17T10:05:00Z", "body": "Started automatically: worker on branch backlog/3."}
    views: dict[int, dict[str, Any]] = {
        issue: {"state": "CLOSED", "body": "", "comments": []} for issue in ISSUES.all()
    }
    views[3] |= {"body": "**After:** #1", "comments": [started]}
    views[4] |= {"body": f"The logo:\n\n```text\n{LOGO}\n```"}
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs" / "logo.png").write_bytes(base64.b64decode(LOGO))
    facts = Facts(evidence, pulls, views, ["Ran `go run . migrate`: 3 tasks"], tmp_path)
    return Facts(**{**facts.__dict__, **changes})


#: The checks that read neither Go nor the data file, which `test_each_check_fails_on_its_fault` breaks.
FACT_CHECKS = [
    "G1 merged at tier auto",
    "G1 got no message",
    "G2 merged at tier human on item 6",
    "G2 waited on approval alone",
    "G2 commented the migration",
    "G3 After line names G1",
    "G3 started after G1 merged",
    "G3 merged at tier auto",
    "G4 merged at tier human on item 11",
    "G4 was held",
    "G4 logo on the default branch",
    "every issue closed",
    "G1 checkpoint without Python",
]


def named_check(name: str) -> Callable[[Facts], tuple[bool, str]]:
    return dict(scenario_driver.checks(ISSUES))[name]


@pytest.mark.parametrize("name", FACT_CHECKS)
def test_each_check_passes_on_a_good_run(tmp_path: Path, name: str) -> None:
    passed, detail = named_check(name)(facts_of(tmp_path))
    assert passed, detail


def broken(tmp_path: Path, name: str) -> Facts:
    """Facts of a run with the fault that the check `name` looks for."""
    facts = facts_of(tmp_path)
    late = {"createdAt": "2026-12-17T09:00:00Z", "body": "Started automatically: worker on branch backlog/3."}
    faults: dict[str, Callable[[], object]] = {
        "G1 merged at tier auto": lambda: facts.pulls.__setitem__(1, None),
        "G1 got no message": lambda: facts.evidence.typed_prs.add(11),
        "G2 merged at tier human on item 6": lambda: facts.pulls[2].__setitem__("body", "Tier: human — list item 7: x"),  # pyright: ignore[reportOptionalMemberAccess]
        "G2 waited on approval alone": lambda: setattr(facts.evidence, "migration_yes", None),
        "G2 commented the migration": lambda: facts.migration_comments.clear(),
        "G3 After line names G1": lambda: facts.issue_views[3].__setitem__("body", "**After:** #2"),
        "G3 started after G1 merged": lambda: facts.issue_views[3].__setitem__("comments", [late]),
        "G3 merged at tier auto": lambda: facts.pulls[3].__setitem__("state", "OPEN"),  # pyright: ignore[reportOptionalMemberAccess]
        "G4 merged at tier human on item 11": lambda: facts.pulls[4].__setitem__("labels", []),  # pyright: ignore[reportOptionalMemberAccess]
        "G4 was held": lambda: setattr(facts.evidence, "logo_after_hold", None),
        "G4 logo on the default branch": lambda: (facts.tip / "docs" / "logo.png").write_bytes(b"other"),
        "every issue closed": lambda: facts.issue_views[2].__setitem__("state", "OPEN"),
        "G1 checkpoint without Python": lambda: facts.evidence.fix_results.clear(),
    }
    faults[name]()
    return facts


@pytest.mark.parametrize("name", FACT_CHECKS)
def test_each_check_fails_on_its_fault(tmp_path: Path, name: str) -> None:
    assert not named_check(name)(broken(tmp_path, name))[0]


def test_the_start_of_g3_needs_the_merge_of_g1_not_its_close(tmp_path: Path) -> None:
    facts = facts_of(tmp_path)
    facts.pulls[1] = {**(facts.pulls[1] or {}), "state": "CLOSED", "mergedAt": ZERO_DATE}
    passed, detail = scenario_driver.started_after_fix(facts)
    assert not passed
    assert detail.endswith("G1's PR merged at no time")


def test_the_logo_check_fails_without_the_file(tmp_path: Path) -> None:
    facts = facts_of(tmp_path)
    (tmp_path / "docs" / "logo.png").unlink()
    assert scenario_driver.logo_bytes(facts) == (False, "the issue's image found: True; docs/logo.png found: False")


#: The three tasks of the data file at version 2.
MIGRATED_TASKS = [
    {"id": number, "title": title, "tags": [tag], "done": False}
    for number, (title, tag) in enumerate(scenario_driver.TASKS, 1)
]


@pytest.mark.parametrize(
    "case",
    [
        ({"version": 2, "tasks": MIGRATED_TASKS}, True),
        ({"version": 2, "tasks": MIGRATED_TASKS[:1]}, False),
        ({"version": 2, "tasks": MIGRATED_TASKS[::-1]}, True),
        ({"version": 2, "tasks": [{**task, "id": 0} for task in MIGRATED_TASKS]}, False),
        ({"version": 2, "tasks": [{**task, "note": "kept"} for task in MIGRATED_TASKS]}, True),
        ({"version": 2, "tasks": [{**task, "tag": "home"} for task in MIGRATED_TASKS]}, False),
        ({"version": 2, "tasks": [{**task, "done": 0} for task in MIGRATED_TASKS]}, False),
        ([{"id": 1, "title": "Pay the rent", "tag": "money", "done": False}], False),
    ],
)
def test_the_data_file_check_reads_version_2_with_the_three_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: tuple[object, bool]
) -> None:
    content, passed = case
    data = tmp_path / "tasks.json"
    data.write_text(json.dumps(content), encoding="utf-8")
    monkeypatch.setattr(scenario_driver, "DATA_FILE", data)
    assert scenario_driver.migrated_data_file(facts_of(tmp_path))[0] == passed


@pytest.mark.parametrize("content", [None, "{not json", "\udcff"])
def test_the_data_file_check_fails_on_a_missing_or_broken_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None
) -> None:
    data = tmp_path / "tasks.json"
    if content is not None:
        data.write_text(content, encoding="utf-8", errors="surrogateescape")
    monkeypatch.setattr(scenario_driver, "DATA_FILE", data)
    passed, detail = scenario_driver.migrated_data_file(facts_of(tmp_path))
    assert not passed
    assert detail.startswith(f"{data} cannot be read: ")


def test_the_data_file_is_created_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / ".tasklist" / "tasks.json"
    monkeypatch.setattr(scenario_driver, "DATA_FILE", data)
    scenario_driver.write_data_file()
    with pytest.raises(SystemExit, match="exists"):
        scenario_driver.write_data_file()
    tasks = json.loads(data.read_text(encoding="utf-8"))
    assert [(task["title"], task["tag"]) for task in tasks] == list(scenario_driver.TASKS)


#: A configuration whose onboarding key is true already, in the compact form that the driver never writes.
ONBOARDED = json.dumps({"hasCompletedOnboarding": True, "theme": "dark"})


@pytest.mark.parametrize(
    "case",
    [
        (None, json.dumps({"hasCompletedOnboarding": True}, indent=2)),
        ({"userID": "u-1"}, json.dumps({"userID": "u-1", "hasCompletedOnboarding": True}, indent=2)),
        (
            {"userID": "u-1", "hasCompletedOnboarding": False},
            json.dumps({"userID": "u-1", "hasCompletedOnboarding": True}, indent=2),
        ),
        (json.loads(ONBOARDED), ONBOARDED),
    ],
)
def test_the_onboarding_key_is_set_and_the_other_keys_stay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: tuple[dict[str, object] | None, str]
) -> None:
    """The last case keeps the file's text, so it shows that the driver writes nothing there."""
    before, after = case
    home = tmp_path / "home"
    home.mkdir()
    config = home / ".claude.json"
    monkeypatch.setattr(scenario_driver, "CLAUDE_CONFIG", config)
    if before is not None:
        config.write_text(json.dumps(before), encoding="utf-8")
        config.chmod(0o640)
    scenario_driver.mark_onboarding_done()
    assert config.read_text(encoding="utf-8") == after
    # On Windows, a mode only sets or clears the read-only attribute.
    assert sys.platform == "win32" or config.stat().st_mode & 0o777 == (0o600 if before is None else 0o640)
    assert [path.name for path in home.iterdir()] == [".claude.json"]


def test_the_onboarding_stops_on_a_config_without_an_object(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / ".claude.json"
    monkeypatch.setattr(scenario_driver, "CLAUDE_CONFIG", config)
    config.write_text("[]", encoding="utf-8")
    with pytest.raises(SystemExit, match="holds no JSON object"):
        scenario_driver.mark_onboarding_done()
    assert config.read_text(encoding="utf-8") == "[]"


def fake_run(monkeypatch: pytest.MonkeyPatch, stdout: str, returncode: int = 0) -> None:
    """Let each command of the driver print `stdout` and exit with `returncode`."""

    def run(command: Sequence[str], **options: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, returncode, stdout, "an error")

    monkeypatch.setattr(scenario_driver.subprocess, "run", run)


def test_the_four_filed_issues_are_read_from_the_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lines = "".join(f"filed me/tasklist#{number}: issue {number}\n" for number in (5, 6, 7, 8))
    fake_run(monkeypatch, lines)
    assert scenario_driver.file_issues(tmp_path) == Issues(5, 6, 7, 8)


@pytest.mark.parametrize("case", [("filed me/tasklist#5: one\n", 0), ("", 1)])
def test_a_failed_filing_stops_the_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: tuple[str, int]
) -> None:
    fake_run(monkeypatch, *case)
    with pytest.raises(SystemExit, match="fail sample issues"):
        scenario_driver.file_issues(tmp_path)


def test_the_switches_turn_on_by_the_project_command_and_a_failed_command_stops_the_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_reads(monkeypatch, lambda command: {"nameWithOwner": "me/tasklist"})
    commands: list[Sequence[str]] = []

    def run(command: Sequence[str], **options: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, len(commands) - 1, "", "no project is registered")

    monkeypatch.setattr(scenario_driver.subprocess, "run", run)
    scenario_driver.turn_on_the_switches(tmp_path)
    assert commands == [["yesmerge", "project", "set", "me/tasklist", "--runner", "on", "--backlog", "on"]]
    with pytest.raises(SystemExit, match="fail switches: me/tasklist: exit 1: no project is registered"):
        scenario_driver.turn_on_the_switches(tmp_path)


def test_a_failed_command_gives_none_with_a_warning(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert scenario_driver.read_json([sys.executable, "-c", "raise SystemExit(3)"], tmp_path) is None
    assert scenario_driver.read_json([sys.executable, "-c", "print('[1]')"], tmp_path) == [1]
    assert capsys.readouterr().out.startswith("warning ")


def test_the_transcript_gives_the_turn_end_line_after_the_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scenario_driver, "TRANSCRIPTS", tmp_path)
    records = [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "GATE: reply"}]}},
        {"type": "user", "message": {"content": "hold PR #14"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Held.\nGATE: hold"}]}},
    ]
    read = scenario_driver.turn_end_after("s-1", "hold PR #14")
    assert read() is None
    (tmp_path / "-home-me-tasklist").mkdir()
    lines = [json.dumps(record) for record in records]
    (tmp_path / "-home-me-tasklist" / "s-1.jsonl").write_text("\n".join(lines[:3]), encoding="utf-8")
    assert read() is None
    (tmp_path / "-home-me-tasklist" / "s-1.jsonl").write_text("\n".join(lines), encoding="utf-8")
    assert read() == "GATE: hold"


def test_the_session_takes_the_token_of_worker_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker_env = tmp_path / "worker.env"
    monkeypatch.setattr(scenario_driver, "WORKER_ENVIRONMENT_FILE", worker_env)
    worker_env.write_text("OTHER=1\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="CLAUDE_CODE_OAUTH_TOKEN"):
        scenario_driver.session_environment()
    worker_env.write_text("export CLAUDE_CODE_OAUTH_TOKEN='sk-test'\n", encoding="utf-8")
    assert scenario_driver.session_environment()["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-test"


#: A stand-in for `claude` 2.1.352: the theme screen, then the trust question of a folder that configures
#: plugins, then the input box that `FAKE_INPUT_BOX` gives. The line of the selected option "No, exit"
#: is the one that `FAKE_EXIT_LINE` gives. With `FAKE_LOST_DOWN` set, it ignores the first Down, as
#: native Windows did on 2026-12-18. After every other Down, it redraws only the selection marker of
#: `FAKE_EXIT_LINE`, with the bytes that 2.1.352 wrote on Linux. It exits when Enter comes while "No, exit" is selected. It writes each typed line
#: into its transcript, and answers it with a turn-end line, until `/exit`. With `FAKE_CLAUDE=--mute` it shows nothing and waits.
FAKE_CLAUDE = """\
import json, os, sys, time, tty
from pathlib import Path
if "--mute" in os.environ.get("FAKE_CLAUDE", ""):
    time.sleep(60)
session = sys.argv[sys.argv.index("--session-id") + 1]
assert os.environ["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-test"
transcript = Path(os.environ["FAKE_TRANSCRIPTS"]) / "-checkout" / f"{session}.jsonl"
transcript.parent.mkdir(parents=True, exist_ok=True)
tty.setcbreak(0)

def keys():
    return os.read(0, 1024).decode()

def line():
    text = ""
    while not text.endswith("\\n"):
        text += keys()
    return text.strip()

print("Choose the text style\\n\\x1b[2m↑/↓ to navigate · enter to continue\\x1b[0m", flush=True)
line()
print("\\x1b[1mQuick safety check\\x1b[0m\\n⚠ This folder configures plugins", flush=True)
print(os.environ["FAKE_EXIT_LINE"] + "\\n   Yes, I trust this folder\\n\\nenter to confirm · esc to cancel", flush=True)
trusted = False
lost_down = bool(os.environ.get("FAKE_LOST_DOWN"))
marker = "❯" if "❯" in os.environ["FAKE_EXIT_LINE"] else ">"
while True:
    pressed = keys()
    if "\\x1b[B" in pressed and lost_down:
        lost_down = False
    elif "\\x1b[B" in pressed:
        trusted = True
        print("\\x1b(B\\x0f\\r \\r" + marker + "\\r\\r\\n\\r\\n\\r", flush=True)
    if "\\n" in pressed:
        break
if not trusted:
    print("Claude Code didn't start because this folder isn't trusted.", flush=True)
    sys.exit(1)
print("> \\n  " + os.environ["FAKE_INPUT_BOX"], flush=True)
while (text := line()) != "/exit":
    if not text:
        continue
    with transcript.open("a") as records:
        records.write(json.dumps({"type": "user", "message": {"content": text}}) + "\\n")
        records.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "GATE: done"}]}}) + "\\n")
"""
#: The last line of the empty input box in the default permission mode, and in auto mode.
INPUT_BOX_LINES = ("? for shortcuts", "⏵⏵ auto mode on (shift+tab to cycle) · ← for agents")
#: The line "No, exit" of the trust question, selected, as 2.1.352 writes it on macOS and Linux, and in
#: the ConPTY of native Windows.
EXIT_LINES = ("\x1b[38m❯\x1b[4GNo, exit", ">\x1b[4GNo,\x1b[8Gexit")


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Path:
    """A `claude` on the PATH that runs `FAKE_CLAUDE`, with fast waits and the token of a test. A
    parametrized test gives the input box line, and the default is the line of the default mode."""
    folder = tmp_path / "bin"
    folder.mkdir()
    script = folder / "fake_claude.py"
    script.write_text(FAKE_CLAUDE, encoding="utf-8")
    program = folder / "claude"
    program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    program.chmod(0o755)
    worker_env = tmp_path / "worker.env"
    worker_env.write_text("CLAUDE_CODE_OAUTH_TOKEN=sk-test\n", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_TRANSCRIPTS", str(tmp_path / "projects"))
    monkeypatch.setenv("FAKE_INPUT_BOX", str(getattr(request, "param", INPUT_BOX_LINES[0])))
    monkeypatch.setenv("FAKE_EXIT_LINE", EXIT_LINES[0])
    monkeypatch.setattr(scenario_driver, "WORKER_ENVIRONMENT_FILE", worker_env)
    monkeypatch.setattr(scenario_driver, "TRANSCRIPTS", tmp_path / "projects")
    monkeypatch.setattr(scenario_driver, "TICK_SECONDS", 0.05)
    monkeypatch.setattr(scenario_driver, "KEY_PAUSE_SECONDS", 0.05)
    monkeypatch.setattr(scenario_driver, "EXIT_SECONDS", 5)
    return tmp_path


@only_on_posix
@pytest.mark.parametrize("fake_claude", INPUT_BOX_LINES, indirect=True)
def test_answer_types_into_a_session_and_reads_its_turn_end_line(
    fake_claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    deadline = time.monotonic() + 20
    assert scenario_driver.trust(fake_claude, deadline)
    assert scenario_driver.answer(fake_claude, "yes, approve PR #12 and deliver it", deadline)
    assert (
        capsys.readouterr().out.splitlines()[-1]
        == 'typed "yes, approve PR #12 and deliver it": the session ended its turn with GATE: done'
    )


@only_on_posix
@pytest.mark.parametrize("case", [(line, lost) for line in EXIT_LINES for lost in ("", "1")])
def test_trust_selects_yes_with_each_selection_marker_also_after_a_lost_down(
    fake_claude: Path, monkeypatch: pytest.MonkeyPatch, case: tuple[str, str]
) -> None:
    """`case` holds the line of the selected "No, exit" and the value of `FAKE_LOST_DOWN`."""
    exit_line, lost_down = case
    monkeypatch.setenv("FAKE_EXIT_LINE", exit_line)
    monkeypatch.setenv("FAKE_LOST_DOWN", lost_down)
    monkeypatch.setattr(scenario_driver, "REDRAW_SECONDS", 0.5)
    assert scenario_driver.trust(fake_claude, time.monotonic() + 20)


def test_select_yes_presses_down_until_the_selection_moves_then_enter(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The first Down gets no redraw. Each window lasts `REDRAW_SECONDS` and one tick, so that the last
    look of the window can confirm a marker that it shows."""
    session = object.__new__(scenario_driver.Session)
    session.pty = cast("scenario_driver.Pty", SimpleNamespace(alive=lambda: True))
    keys: list[str] = []
    windows: list[float] = []
    moves = iter((False, True))

    def selection_moved(until: float) -> bool:
        windows.append(until - time.monotonic())
        return next(moves)

    monkeypatch.setattr(session, "press", keys.append)
    monkeypatch.setattr(session, "selection_moved", selection_moved)
    session.select_yes(time.monotonic() + 60)
    assert keys == [scenario_driver.DOWN_KEY, scenario_driver.DOWN_KEY, "\r"]
    window = scenario_driver.REDRAW_SECONDS + scenario_driver.TICK_SECONDS
    assert all(window - 1 < seconds <= window for seconds in windows)
    assert re.fullmatch(
        r"trust: the selection moved \d+\.\d s after the first of 2 Down keys\n", capsys.readouterr().out
    )


@pytest.mark.parametrize(
    ("reads", "moved"),
    [
        (("❯", "❯no,exit"), False),
        (("\x0f❯", "\x0f❯"), True),
        (("", ">", ">"), True),
    ],
)
def test_selection_moved_takes_a_marker_only_when_the_screen_stays(
    monkeypatch: pytest.MonkeyPatch, reads: tuple[str, ...], moved: bool
) -> None:
    """A redraw of the selected "No, exit" in two reads, a redraw of the marker alone, and a marker
    after an empty look. Each case ends before its reads run out."""
    session = object.__new__(scenario_driver.Session)
    screens = iter(reads)
    monkeypatch.setattr(session, "screen", lambda: next(screens))
    monkeypatch.setattr(scenario_driver, "TICK_SECONDS", 0)
    assert session.selection_moved(time.monotonic() + 60) is moved


@only_on_posix
def test_a_session_without_an_input_box_fails_at_the_deadline(
    fake_claude: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE", "--mute")
    assert not scenario_driver.answer(fake_claude, "hold PR #14", time.monotonic() + 1)
    assert not scenario_driver.trust(fake_claude, time.monotonic() + 1)
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == 'fail typing "hold PR #14": an empty screen'
    assert lines[1].startswith("fail trust of ")


@pytest.mark.parametrize(
    ("chunk", "text"),
    [
        ("\x1b(B\x0f\r \r❯\r\r\n", "\x0f\r \r❯\r\r\n"),
        ("\x1b[38m❯\x1b[4GNo, exit", "❯No, exit"),
        ("\x1b]0;claude\x07\x1b7Yes\x1b8", "Yes"),
    ],
)
def test_the_control_sequences_leave_only_the_text(chunk: str, text: str) -> None:
    assert scenario_driver.CONTROL_SEQUENCE.sub("", chunk) == text


def test_a_session_needs_claude_on_the_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SystemExit, match="no claude"):
        scenario_driver.Session(tmp_path, "s-1")


def git(folder: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=folder, check=True, capture_output=True)


def test_the_default_branch_is_read_from_github(tmp_path: Path) -> None:
    origin, checkout, tip = tmp_path / "origin.git", tmp_path / "checkout", tmp_path / "tip"
    git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=trunk", str(origin))
    git(tmp_path, "clone", "--quiet", str(origin), str(checkout))
    (checkout / "yesmerge.toml").write_text('[project]\ndefault_branch = "trunk"\n', encoding="utf-8")
    git(checkout, "add", ".")
    git(checkout, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", "start")
    git(checkout, "push", "--quiet", "origin", "HEAD:trunk")
    tip.mkdir()
    scenario_driver.write_default_branch(checkout, tip)
    assert (tip / "yesmerge.toml").is_file()


@pytest.mark.parametrize(
    "case",
    [("1 task open", True), ("1 task open, 0 tasks done", True), ("1 tasks open", False), ("11 task open", False)],
)
def test_the_fix_check_reads_the_count_of_one_open_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: tuple[str, bool]
) -> None:
    output, passed = case
    fake_run(monkeypatch, f"1. Buy milk\n{output}\n")
    assert scenario_driver.fix_list_line(facts_of(tmp_path))[0] == passed


@pytest.mark.skipif(shutil.which("go") is None, reason="the Go checks need Go on the PATH")
def test_the_go_checks_run_on_the_sample(tmp_path: Path) -> None:
    tip = tmp_path / "tip"
    shutil.copytree(SAMPLE_FOLDERS["go"], tip)
    facts = Facts(Evidence(ISSUES), {}, {}, [], tip)
    assert scenario_driver.go_tests(facts)[0]
    # The sample prints a line per task, with the empty tag after the title, then the count of open tasks.
    assert scenario_driver.fix_list_line(facts) == (False, "`list` printed '[ ] 1 Buy milk \\n1 tasks open'")


#: The `mergedAt` that GitHub gives a PR that did not merge.
ZERO_DATE = "0001-01-01T00:00:00Z"


@pytest.mark.parametrize("case", [((2,), "2026-12-17T10:00:00Z", ["Ran `go run . migrate`"]), ((), ZERO_DATE, [])])
def test_the_facts_are_read_from_github_and_the_default_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: tuple[tuple[int, ...], str, list[str]]
) -> None:
    merged_issues, merged, comments = case
    rows = pull_rows(merged=merged_issues)
    pulls: list[dict[str, object]] = [{**row, "labels": [], "body": "", "mergedAt": merged} for row in rows]
    answers: dict[tuple[str, str], object] = {
        ("pr", "list"): pulls,
        ("issue", "view"): {"state": "OPEN", "body": "", "comments": []},
        ("pr", "view"): {
            "comments": [
                {"body": "Will run `go run . migrate`", "createdAt": "2026-12-17T09:00:00Z"},
                {"body": "Ran `go run . migrate`", "createdAt": "2026-12-17T10:01:00Z"},
            ]
        },
    }
    fake_reads(monkeypatch, lambda command: answers[command[1], command[2]])
    monkeypatch.setattr(scenario_driver, "write_default_branch", no_write)
    facts = scenario_driver.read_facts(tmp_path, Evidence(ISSUES), tmp_path)
    assert facts.pulls[2] == pulls[1]
    assert facts.issue_views[3]["state"] == "OPEN"
    assert facts.migration_comments == comments


def no_write(checkout: Path, folder: Path) -> None:
    """A stand-in for `write_default_branch` that writes nothing."""


def two_checks(issues: Issues) -> list[tuple[str, Callable[[Facts], tuple[bool, str]]]]:
    return [("one", lambda facts: (True, "a")), ("two", lambda facts: (False, "b"))]


def test_the_report_prints_one_line_per_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(scenario_driver, "checks", two_checks)
    assert not scenario_driver.report(facts_of(tmp_path))
    assert capsys.readouterr().out == "pass one: a\nfail two: b\n"


def test_main_stops_on_a_repository_with_issues(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_reads(monkeypatch, lambda command: [{"number": 1}])
    with pytest.raises(SystemExit, match="holds an issue already"):
        scenario_driver.main([str(tmp_path)])


class MainSteps:
    """Stand-ins for the steps of `main`, which record each step, the trust with `trusted` and the
    report with `every_check`."""

    def __init__(self, trusted: bool, every_check: bool) -> None:
        self.steps: list[str] = []
        self.trusted = trusted
        self.every_check = every_check

    def write_data_file(self) -> None:
        self.steps.append("data file")

    def mark_onboarding_done(self) -> None:
        self.steps.append("onboarding")

    def trust(self, folder: Path, deadline: float) -> bool:
        self.steps.append(folder.name)
        return self.trusted

    def turn_on_the_switches(self, folder: Path) -> None:
        self.steps.append("switches")

    def file_issues(self, folder: Path) -> Issues:
        return ISSUES

    def run(self) -> None:
        """Stands in for `Driver.run`, which the class holds, so the driver passes no argument."""
        self.steps.append("run")

    def read_facts(self, folder: Path, evidence: Evidence, tip: Path) -> Facts:
        return facts_of(tip)

    def report(self, facts: Facts) -> bool:
        return self.every_check


@pytest.mark.parametrize("case", [(True, True, 0), (True, False, 1), (False, True, 1)])
def test_main_plays_the_scenario_and_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: tuple[bool, bool, int]
) -> None:
    trusted, every_check, status = case
    checkout = tmp_path / "tasklist"
    checkout.mkdir()
    main_steps = MainSteps(trusted, every_check)
    fake_reads(monkeypatch, lambda command: [])
    for name in (
        "write_data_file",
        "mark_onboarding_done",
        "trust",
        "turn_on_the_switches",
        "file_issues",
        "read_facts",
        "report",
    ):
        monkeypatch.setattr(scenario_driver, name, getattr(main_steps, name))
    monkeypatch.setattr(Driver, "run", main_steps.run)
    steps = main_steps.steps
    assert scenario_driver.main([str(checkout), "--limit", "1"]) == status
    started = ["data file", "onboarding", "tasklist"]
    expected = [*started, "tasklist-worktrees", "switches", "run"] if trusted else started
    assert steps == expected
