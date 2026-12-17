"""`yesmerge challenge rule`: the document without the rules, the answer lines of the judge and of the
screen's judge, and the command over pairs of sessions, over the screen, and the judges. A fake stands
in for each session and for each judge."""

import hashlib
import json
import random
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Literal

import pytest
from conftest import RegisteredCheckout, git

from yesmerge.cli import challenge_rule as challenge_rule_module
from yesmerge.cli import headless_runs, main
from yesmerge.domain.direction import ReportRefusedError
from yesmerge.domain.model_roles import EFFORT_OF_ROLE
from yesmerge.domain.pacing import PacingRefusal, PacingResult
from yesmerge.domain.rule_test import (
    BlindPair,
    Effect,
    PairAnswer,
    ScreenAnswer,
    base_line,
    blind_pairs,
    effect,
    is_regression,
    read_answers,
    read_screen_answers,
    result_line,
    screen_line,
    without_rule,
    without_rules,
)
from yesmerge.models import YesMergeError
from yesmerge.origins import command
from yesmerge.origins.claude import MAX_OUTPUT_TOKENS_VARIABLE, NO_TOOLS_LINE
from yesmerge.store import slot_locks
from yesmerge.store.connection import take_lock
from yesmerge.store.logs import log_folder
from yesmerge.store.tool_runs import RunPurpose

pytestmark = pytest.mark.usefixtures("claude_home", "codex_home")

RULE = "End every answer with the word PINEAPPLE."
SECOND_RULE = "Write short answers."
DOCUMENT = f"# Rules\n\n- {SECOND_RULE}\n- {RULE}\n- Greet the reader. {RULE.lower()}\n"


@pytest.mark.parametrize(
    ("document", "rule", "left"),
    [
        ("- One.\n- Two rule.\n- Three.\n", "Two rule.", "- One.\n- Three.\n"),
        ("- One. Two rule. Three.\n", "Two rule.", "- One. Three.\n"),
        ("- One. Two\n  rule wrapped.\n- Three.\n", "Two rule wrapped.", "- One. \n- Three.\n"),
        ("- Two rule\n  wrapped.\n- Three.\n", "Two rule wrapped.", "- Three.\n"),
        ("1. Two rule.\n2. Three.", "Two rule.", "2. Three."),
        ("Text. Two rule.", "Two rule.", "Text. "),
        ("- Two rule.\n- Three.\n", "Two rule", "- Three.\n"),
        ("| Row | two rule |\n", "two rule", "| Row | |\n"),
        ("| Row | - One.<br>- Two rule.<br>- Three. |\n", "Two rule", "| Row | - One.<br>- <br>- Three. |\n"),
    ],
)
def test_the_document_loses_the_rule_and_a_list_item_that_only_the_rule_filled(
    document: str, rule: str, left: str
) -> None:
    assert without_rule(document, rule) == left


@pytest.mark.parametrize(
    ("document", "count"), [("- One.\n", 0), ("- Two rule.\n- Two rule.\n", 2), ("- Two rules apply.\n", 0)]
)
def test_a_rule_that_the_document_holds_never_or_twice_is_refused(document: str, count: int) -> None:
    with pytest.raises(YesMergeError, match=f"holds the rule {count} times"):
        without_rule(document, "Two rule.")


def test_the_document_loses_each_of_several_rules() -> None:
    assert without_rules("- One.\n- Two.\n- Three.\n", ["Two.", "One."]) == "- Three.\n"


def test_a_rule_of_several_that_the_document_misses_is_named() -> None:
    with pytest.raises(YesMergeError, match="holds the rule 0 times; name a sentence that it holds once: Four."):
        without_rules("- One.\n- Two.\n", ["One.", "Four."])


def test_the_judge_answers_each_pair_once_in_the_order_of_the_pairs() -> None:
    report = "Pair 2 shows it.\n\nPAIR 2: SAME — both end with the word.\nPAIR 1: A — only A ends with it.\n"
    answers = read_answers(report, [1, 2])
    assert answers == [
        PairAnswer(number=1, follows_more="A", reason="only A ends with it."),
        PairAnswer(number=2, follows_more=None, reason="both end with the word."),
    ]


@pytest.mark.parametrize(
    ("follows_more", "rule_in_a", "expected"),
    [("A", True, "better"), ("B", True, "worse"), ("A", False, "worse"), ("B", False, "better"), (None, True, "same")],
)
def test_the_effect_reads_the_judge_s_output_against_the_blind_order(
    follows_more: Literal["A", "B"] | None, rule_in_a: bool, expected: str
) -> None:
    answer = PairAnswer(number=1, follows_more=follows_more, reason="why")
    assert effect(answer, BlindPair(number=1, rule_in_a=rule_in_a)) == expected


@pytest.mark.parametrize(("rules", "followed"), [(1, "the rule followed it"), (2, "the rules followed them")])
def test_the_result_line_counts_the_changed_pairs_and_their_direction(rules: int, followed: str) -> None:
    assert result_line(["better", "worse", "same", "better"], rules) == (
        f"changed the output in 3 of 4 pairs: the session with {followed} better in 2 and worse in 1"
    )


def test_the_base_line_counts_the_pairs_that_the_document_as_it_stands_changed() -> None:
    assert base_line(["better", "worse", "same", "worse"], "abc123") == (
        "changed the output in 3 of 4 pairs: the session with the document as it stands followed the rules "
        "better than at abc123 in 1 and worse in 2"
    )


@pytest.mark.parametrize(
    ("effects", "regression"),
    [(["worse", "same"], True), (["worse", "better"], False), (["same", "same"], False), ([], False)],
)
def test_a_regression_is_more_worse_pairs_than_better(effects: list[Effect], regression: bool) -> None:  # noqa: FBT001
    assert is_regression(effects) is regression


@pytest.mark.parametrize(
    "report",
    ["PAIR 1: SAME — one.\n", "PAIR 1: SAME — one.\nPAIR 1: SAME — again.\n", "PAIR 1: SAME — a.\nPAIR 3: SAME — b.\n"],
)
def test_a_report_that_misses_a_pair_or_answers_one_twice_is_refused(report: str) -> None:
    with pytest.raises(ReportRefusedError, match=re.escape("not each of the pairs [1, 2] once")):
        read_answers(report, [1, 2])


def test_the_judge_of_a_third_pair_answers_that_pair_alone() -> None:
    assert read_answers("PAIR 3: B — only B ends with it.", [3]) == [
        PairAnswer(number=3, follows_more="B", reason="only B ends with it.")
    ]
    with pytest.raises(ReportRefusedError, match=re.escape("answers the pairs [1]")):
        read_answers("PAIR 1: B — only B ends with it.", [3])


def test_the_screen_s_judge_answers_each_output_on_each_rule_ordered_by_rule() -> None:
    report = (
        "Evidence.\n\nOUTPUT 2 RULE 1: BREAKS — it ends with hello.\nOUTPUT 1 RULE 2: FOLLOWS — short.\n"
        "OUTPUT 1 RULE 1: FOLLOWS — it ends with the word.\nOUTPUT 2 RULE 2: FOLLOWS — short.\n"
    )
    answers = read_screen_answers(report, 2, 2)
    assert [(answer.rule, answer.output, answer.follows) for answer in answers] == [
        (1, 1, True),
        (1, 2, False),
        (2, 1, True),
        (2, 2, True),
    ]
    assert answers[1].reason == "it ends with hello."


@pytest.mark.parametrize(
    "report",
    [
        "OUTPUT 1 RULE 1: FOLLOWS — a.\n",
        "OUTPUT 1 RULE 1: FOLLOWS — a.\nOUTPUT 1 RULE 1: BREAKS — b.\n",
        "OUTPUT 1 RULE 1: FOLLOWS — a.\nOUTPUT 3 RULE 1: FOLLOWS — b.\n",
    ],
)
def test_a_screen_report_that_misses_or_repeats_a_line_is_refused(report: str) -> None:
    with pytest.raises(ReportRefusedError, match="not one line for each of the outputs 1 to 2 and each of the rules 1"):
        read_screen_answers(report, 2, 1)


def test_the_screen_line_counts_the_outputs_that_broke_the_rule() -> None:
    answers = [
        ScreenAnswer(output=number, rule=1, follows=follows, reason="why")
        for number, follows in enumerate([True, False, False], start=1)
    ]
    assert screen_line(answers) == "broken by plain Claude Code in 2 of 3"


def test_the_blind_order_numbers_every_pair() -> None:
    pairs = blind_pairs(range(1, 21), random.Random(1))
    assert [pair.number for pair in pairs] == list(range(1, 21))
    assert {pair.rule_in_a for pair in pairs} == {True, False}


#: What a session prints on its standard error, which no judge reads.
CLI_WARNING = "warning: a warning of the CLI"


class FakeSessions:
    """The sessions and the judges as `run_to_log` would start them. A session prints `WITH` when the
    output style of its folder holds the rule, `WITHOUT` when the style misses the rule, and `PLAIN`
    when its folder holds no style, as the result of `turns` turns. The judge names on each pair the
    output that printed `WITH`, or answers SAME on every pair when `same` holds. The screen's judge
    answers that output 1 breaks each rule and every other output follows it. The first `failing`
    sessions fail."""

    def __init__(self, failing: int = 0, *, same: bool = False, turns: int = 1) -> None:
        self.failing = failing
        self.same = same
        self.turns = turns
        self.judge_prompts: list[str] = []
        self.styles: list[str | None] = []
        self.folders: set[Path] = set()
        self.session_commands: list[Sequence[str]] = []
        self.session_environments: list[Mapping[str, str]] = []

    def __call__(  # noqa: PLR0913 -- the signature of `run_to_log`
        self,
        started: Sequence[str],
        folder: Path,
        environment: Mapping[str, str],
        log: Path,
        *,
        purpose: RunPurpose,
        time_limit: float | None = None,
        first_output_limit: float | None = None,
        inherited_descriptors: Sequence[int] = (),
        error_log: Path | None = None,
    ) -> int:
        if "--setting-sources" not in started:
            self.judge_prompts.append(started[-1])
            log.write_text(self._judge_report(started[-1]), encoding="utf-8")
            return 0
        self.session_commands.append(started)
        self.session_environments.append(environment)
        if self.failing:
            self.failing -= 1
            log.write_text("", encoding="utf-8")
            return 1
        self.folders.add(folder)
        style_file = folder / ".claude" / "output-styles" / "rule-test.md"
        style = style_file.read_text() if style_file.is_file() else None
        self.styles.append(style)
        answer = "PLAIN" if style is None else "WITH" if RULE in style else "WITHOUT"
        log.write_text(
            stream_of(json.dumps({"type": "result", "result": answer, "num_turns": self.turns, "is_error": False})),
            encoding="utf-8",
        )
        assert error_log is not None, "a session writes its standard error beside its log"
        error_log.write_text(CLI_WARNING)
        return 0

    def _judge_report(self, prompt: str) -> str:
        outputs = re.findall(r"### Output (\d+)\n", prompt)
        if outputs:
            rules = re.findall(r"^RULE (\d+): ", prompt, re.MULTILINE)
            return "\n".join(
                f"OUTPUT {output} RULE {rule}: {'BREAKS' if output == '1' else 'FOLLOWS'} — the output {output}."
                for output in outputs
                for rule in rules
            )
        shown = re.findall(r"### Pair (\d+)\n\n<output_A>\n(\w+)\n", prompt)
        return "\n".join(
            f"PAIR {number}: SAME — both do it."
            if self.same
            else f"PAIR {number}: {'A' if text == 'WITH' else 'B'} — it follows the rule."
            for number, text in shown
        )


@pytest.fixture
def checkout(registered_checkout: RegisteredCheckout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The registered repository `acme/widget` as the current folder, as `prepared_checkout` says."""
    return prepared_checkout(registered_checkout, monkeypatch, tmp_path)


def prepared_checkout(registered_checkout: RegisteredCheckout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The folder of `registered_checkout`, with the document and the task, and the slots under `tmp_path`."""
    folder = registered_checkout.folder
    (folder / "yesmerge.toml").write_text('[project]\ndefault_branch = "main"\n')
    (folder / "rules.md").write_text(DOCUMENT)
    (folder / "task.md").write_text("Say hello.")
    monkeypatch.setattr(headless_runs, "MATERIAL_ROOT", tmp_path)
    return folder


def challenge_rule(
    monkeypatch: pytest.MonkeyPatch, sessions: FakeSessions, *extra: str, pairs: Sequence[str] = ("--pairs", "2")
) -> int:
    """Run the command on `RULE` and the arguments `extra`, with the arguments `pairs`."""
    monkeypatch.setattr(command, "run_to_log", sessions)
    return main(["challenge", "rule", "--file", "rules.md", "--rule", RULE, "--task", "task.md", *pairs, *extra])


def test_each_pair_runs_with_and_without_the_rule_and_the_judge_reads_both_blind(  # noqa: PLR0913
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    sessions = FakeSessions()
    assert challenge_rule(monkeypatch, sessions) == 0
    styles = [style for style in sessions.styles if style is not None]
    assert sorted(RULE in style for style in styles) == [False, False, True, True]
    slots = tmp_path / challenge_rule_module.SLOTS_FOLDER_NAME
    assert {folder.parent for folder in sessions.folders} == {slots}
    assert all(style.count("Greet the reader.") == 1 for style in styles)
    assert all(command[-2:] == ["--", NO_TOOLS_LINE + "Say hello."] for command in sessions.session_commands)
    cap = str(challenge_rule_module.SESSION_MAX_OUTPUT_TOKENS)
    assert all(environment[MAX_OUTPUT_TOKENS_VARIABLE] == cap for environment in sessions.session_environments)
    effort = EFFORT_OF_ROLE[challenge_rule_module.SESSION_ROLE]
    assert all(command[command.index("--effort") + 1] == effort for command in sessions.session_commands)
    (prompt,) = sessions.judge_prompts
    assert prompt.count("WITH\n") == 2
    assert prompt.count("WITHOUT\n") == 2
    assert "the other session read the document without the rules." in prompt
    assert "comes from the session that read the rules." in prompt
    assert CLI_WARNING not in prompt
    printed = capsys.readouterr().out
    assert printed.startswith(
        "changed the output in 2 of 2 pairs: the session with the rule followed it better in 2 and worse in 0\n"
    )
    assert ": better — it follows the rule." in printed
    assert "sessions started: 5\n" in printed
    assert not list(tmp_path.glob("yesmerge-challenge-rule-*"))


def test_two_pairs_that_differ_need_no_third_pair(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sessions = FakeSessions()
    assert challenge_rule(monkeypatch, sessions, "--rule", SECOND_RULE) == 0
    assert len(sessions.session_commands) == 4
    assert all(SECOND_RULE in style for style in sessions.styles if style is not None and RULE in style)
    assert all(SECOND_RULE not in style for style in sessions.styles if style is not None and RULE not in style)
    (prompt,) = sessions.judge_prompts
    assert f"RULE 1: {RULE}\nRULE 2: {SECOND_RULE}" in prompt
    printed = capsys.readouterr().out
    assert "the session with the rules followed them better in 2 and worse in 0" in printed


def test_two_same_pairs_run_a_third_pair_that_its_own_judge_reads(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sessions = FakeSessions(same=True)
    assert challenge_rule(monkeypatch, sessions, pairs=()) == 0
    assert len(sessions.session_commands) == 6
    first, third = sessions.judge_prompts
    assert re.findall(r"### Pair (\d+)", first) == ["1", "2"]
    assert re.findall(r"### Pair (\d+)", third) == ["3"]
    printed = capsys.readouterr().out
    assert printed.startswith("changed the output in 0 of 3 pairs")
    assert "- pair 3, the rule in output" in printed
    assert "sessions started: 8\n" in printed


def test_the_screen_runs_sessions_without_the_document_and_counts_each_rule_s_breaks(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sessions = FakeSessions()
    assert challenge_rule(monkeypatch, sessions, "--rule", SECOND_RULE, "--plain", pairs=()) == 0
    assert sessions.styles == [None, None, None]
    (prompt,) = sessions.judge_prompts
    assert prompt.count("<output>\nPLAIN\n</output>") == 3
    printed = capsys.readouterr().out
    assert f"rule 1, broken by plain Claude Code in 1 of 3: {RULE}\n" in printed
    assert f"rule 2, broken by plain Claude Code in 1 of 3: {SECOND_RULE}\n" in printed
    assert "- output 1: breaks — the output 1." in printed
    assert "sessions started: 4\n" in printed


def test_the_screen_takes_no_number_of_pairs(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit):
        challenge_rule(monkeypatch, FakeSessions(), "--plain")


def test_the_pacing_rule_of_the_runner_stops_the_sessions_before_they_start(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    refused = PacingResult(
        model="claude-opus-5-5",
        sample=None,
        allowance=None,
        refusal=PacingRefusal(check="pace", reason="pace: the week holds 60%, over the pace line of 50%"),
    )

    def refusing(*arguments: object) -> PacingResult:
        return refused

    monkeypatch.setattr("yesmerge.cli.challenge_rule.pacing_now", refusing)
    sessions = FakeSessions()
    assert challenge_rule(monkeypatch, sessions) == 1
    assert sessions.session_commands == []
    printed = capsys.readouterr().out
    assert "the pacing rule of the runner refuses the sessions: pace: the week holds 60%" in printed
    assert "sessions started: 0\n" in printed


def test_the_pacing_rule_of_the_runner_stops_a_judge_after_its_sessions_ran(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checks = [False, True]
    monkeypatch.setattr("yesmerge.cli.challenge_rule._refused_by_pacing", lambda: checks.pop(0))
    sessions = FakeSessions()
    assert challenge_rule(monkeypatch, sessions) == 1
    assert len(sessions.session_commands) == 4
    assert sessions.judge_prompts == []
    assert "sessions started: 4\n" in capsys.readouterr().out


FROZEN_SECOND = datetime(2026, 10, 27, 22, 1, 7, tzinfo=UTC)


class FrozenClock(datetime):
    """A `datetime` whose `now` is always `FROZEN_SECOND`."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:
        return FROZEN_SECOND.astimezone(tz)


def test_two_runs_in_one_second_write_their_logs_to_two_folders(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("yesmerge.cli.challenge_rule.datetime", FrozenClock)
    folders: list[str] = []
    for _ in range(2):
        assert challenge_rule(monkeypatch, FakeSessions()) == 0
        (folder,) = re.findall(r"the logs of the sessions and of the judge: (\S+)", capsys.readouterr().out)
        folders.append(folder)
    assert folders[0] != folders[1]
    assert all(Path(folder).name.startswith(f"rule-{FROZEN_SECOND:%Y%m%dT%H%M%S}-") for folder in folders)


def test_a_session_that_fails_twice_stops_the_command_before_the_judge(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sessions = FakeSessions(failing=4)
    monkeypatch.setattr("yesmerge.cli.challenge_rule.PARALLEL_SESSIONS", 1)
    assert challenge_rule(monkeypatch, sessions) == 1
    assert sessions.judge_prompts == []
    assert "a session failed, and the judge does not run" in capsys.readouterr().out


def test_a_session_whose_answer_claude_code_resumed_after_the_cap_stops_the_command_before_the_judge(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sessions = FakeSessions(turns=2)
    assert challenge_rule(monkeypatch, sessions) == 1
    assert sessions.judge_prompts == []
    assert "Claude Code resumed it over 2 turns, so the report holds only its last turn" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("report", "failure"),
    [
        ("", "holds no JSON result"),
        ("WITH", "holds no JSON result"),
        ('{"result": "WITH", "num_turns": 1}', "holds no JSON result"),
        ('{"type": "result", "result": "  ", "num_turns": 1}', "the report is empty"),
        ('{"type": "result", "result": "the end", "num_turns": 4}', "resumed it over 4 turns"),
    ],
    ids=["empty", "plain-text", "no-result-line", "empty-answer", "resumed"],
)
def test_a_session_report_without_one_whole_answer_is_refused(report: str, failure: str) -> None:
    with pytest.raises(ReportRefusedError, match=failure):
        challenge_rule_module.session_answer(report)


def test_the_answer_of_a_session_is_the_result_of_its_one_turn() -> None:
    result = '{"type": "result", "result": "WITH", "num_turns": 1, "cost": 2}'
    assert challenge_rule_module.session_answer(stream_of(result)) == "WITH"


def stream_of(result: str) -> str:
    """What a session with `claude.STREAM_OPTIONS` prints: a first line, then the result line `result`."""
    return f'{{"type": "system", "subtype": "init"}}\n{result}\n'


def test_a_third_pair_that_the_pacing_rule_refuses_keeps_the_result_of_the_first_two(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checks = [False, False, True]
    monkeypatch.setattr("yesmerge.cli.challenge_rule._refused_by_pacing", lambda: checks.pop(0))
    assert challenge_rule(monkeypatch, FakeSessions(same=True), pairs=()) == 1
    printed = capsys.readouterr().out
    assert printed.startswith("changed the output in 0 of 2 pairs")
    assert "sessions started: 5\n" in printed


def test_the_sessions_of_two_runs_share_the_fixed_slots_and_each_finds_its_slot_emptied(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sessions = FakeSessions(same=True)
    assert challenge_rule(monkeypatch, sessions, pairs=()) == 0
    assert challenge_rule(monkeypatch, sessions, "--plain", pairs=()) == 0
    plain_screen_styles = sessions.styles[-3:]
    # The pairs left a style in the slots, so a None here shows that each screen session found its slot emptied.
    assert plain_screen_styles == [None, None, None]
    slots = tmp_path / challenge_rule_module.SLOTS_FOLDER_NAME
    folders = {path.name for path in slots.iterdir() if path.is_dir()}
    assert folders <= {f"slot-{number}" for number in range(1, challenge_rule_module.SLOTS + 1)}


def test_a_held_slot_is_passed_over(tmp_path: Path) -> None:
    with (
        challenge_rule_module.held_slot(tmp_path) as first,
        challenge_rule_module.held_slot(tmp_path) as second,
    ):
        assert (first.name, second.name) == ("slot-1", "slot-2")


def test_a_session_waits_while_every_slot_is_held(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with challenge_rule_module.held_slot(tmp_path) as earlier:
        (earlier / "left.txt").write_text("left")
    monkeypatch.setattr(challenge_rule_module, "SLOTS", 1)
    with (tmp_path / "slot-1.lock").open("a") as other_batch:
        take_lock(other_batch, 0)
        waits: list[float] = []

        def other_batch_ends(seconds: float) -> None:
            waits.append(seconds)
            other_batch.close()

        monkeypatch.setattr(slot_locks, "sleep", other_batch_ends)
        with challenge_rule_module.held_slot(tmp_path) as folder:
            assert folder.name == "slot-1"
            assert list(folder.iterdir()) == []
    assert waits == [challenge_rule_module.SLOT_WAIT_SECONDS]


def _rule_test_lines() -> list[dict[str, object]]:
    """Each line of the log `rule-tests`, in every month."""
    return [
        json.loads(text)
        for path in sorted(log_folder().glob("rule-tests-*.jsonl"))
        for text in path.read_text().splitlines()
    ]


@pytest.mark.parametrize(
    ("same", "arguments", "checks", "exit_status", "result"),
    [
        (False, ("--pairs", "2"), [False, False], 0, {"rules": [RULE], "effects": ["better", "better"], "broken": []}),
        (
            False,
            ("--rule", SECOND_RULE, "--plain"),
            [False, False],
            0,
            {"rules": [RULE, SECOND_RULE], "effects": [], "broken": [1, 1]},
        ),
        (True, (), [False, False, True], 1, {"rules": [RULE], "effects": ["same", "same"], "broken": []}),
    ],
    ids=["pairs", "screen", "third-pair-refused"],
)
def test_a_call_with_a_result_appends_one_line_to_the_rule_tests_log(  # noqa: PLR0913 -- the fixtures and the case
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    same: bool,  # noqa: FBT001 -- a parameter of the case
    arguments: tuple[str, ...],
    checks: list[bool],
    exit_status: int,
    result: dict[str, object],
) -> None:
    monkeypatch.setattr("yesmerge.cli.challenge_rule._refused_by_pacing", lambda: checks.pop(0))
    assert challenge_rule(monkeypatch, FakeSessions(same=same), *arguments, pairs=()) == exit_status
    (line,) = _rule_test_lines()
    assert {key: line[key] for key in result} == result
    assert line["level"] == "INFO"
    assert line["document"] == str(checkout / "rules.md")
    assert line["task_sha256"] == hashlib.sha256(b"Say hello.").hexdigest()
    assert Path(str(line["logs"])).name.startswith("rule-")


def test_a_call_without_a_result_appends_no_line(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("yesmerge.cli.challenge_rule._refused_by_pacing", lambda: True)
    assert challenge_rule(monkeypatch, FakeSessions()) == 1
    assert _rule_test_lines() == []


#: The document at the base commit of the tests of `--base`: the document without `RULE`.
BASE_DOCUMENT = f"# Rules\n\n- {SECOND_RULE}\n- Greet the reader.\n"


def commit_document(folder: Path, document: str) -> None:
    """Commit `document` as `rules.md` of the repository at `folder`."""
    (folder / "rules.md").write_text(document)
    git(folder, "add", "rules.md")
    git(folder, "commit", "--quiet", "--message", "the rules")


def test_with_a_base_each_pair_runs_with_the_document_as_it_stands_and_at_the_base(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_document(checkout, BASE_DOCUMENT)
    (checkout / "rules.md").write_text(DOCUMENT)
    commit = git(checkout, "rev-parse", "HEAD")
    sessions = FakeSessions()
    assert challenge_rule(monkeypatch, sessions, "--base", "HEAD") == 0
    styles = [style for style in sessions.styles if style is not None]
    assert sum(style.endswith(DOCUMENT) for style in styles) == 2
    assert sum(style.endswith(BASE_DOCUMENT.strip()) for style in styles) == 2
    (prompt,) = sessions.judge_prompts
    assert "the other session read the document at an earlier commit" in prompt
    assert "comes from the session that read the document as it stands." in prompt
    printed = capsys.readouterr().out
    assert printed.startswith(
        "changed the output in 2 of 2 pairs: the session with the document as it stands followed the rules "
        f"better than at {commit} in 2 and worse in 0\n"
    )
    assert "- pair 1, the document as it stands in output " in printed
    (line,) = _rule_test_lines()
    assert line["base"] == commit


def test_with_a_base_whose_document_is_the_same_no_session_starts(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_document(checkout, DOCUMENT)
    sessions = FakeSessions()
    assert challenge_rule(monkeypatch, sessions, "--base", "HEAD") == 0
    assert sessions.session_commands == []
    commit = git(checkout, "rev-parse", "HEAD")
    assert capsys.readouterr().out == f"the document is the same at {commit}, so no session starts\n"
    assert _rule_test_lines() == []


def test_the_screen_takes_no_base(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sessions = FakeSessions()
    assert challenge_rule(monkeypatch, sessions, "--plain", "--base", "HEAD", pairs=()) == 1
    assert sessions.session_commands == []
    assert "--plain runs sessions without the document, so it takes no --base" in capsys.readouterr().err
