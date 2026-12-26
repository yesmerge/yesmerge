"""The rules of the direction check: the answer lines of a challenger's report, the events of signals
1, 2 and 4 to 6, and the steps of `yesmerge challenge pr` that decide without a run."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args

import pytest
from conftest import CALL_TIMEOUT, FakeGithub

from yesmerge.cli import standards
from yesmerge.cli.direction_events import forecast_of_branch
from yesmerge.domain.backlog import ItemText, item_body
from yesmerge.domain.complexity import Ladder, ladders_at_each_checkpoint
from yesmerge.domain.direction import (
    ANY_SIZE_ITEM,
    PROTECTED_CHANGE,
    SIGNALS_WITHOUT_EVENT,
    FilePaths,
    FindingPlace,
    HunkLines,
    InstalledCause,
    ProtectedMeasure,
    ReportAnswer,
    ReportRefusedError,
    SecondReviewFindings,
    SignalOptions,
    answer_words,
    challenge_command,
    challenged_signal,
    changed_lines,
    complexity_events,
    defect_roots,
    escalation_events,
    event_name,
    first_round_head,
    forecast_events,
    hunks_by_file,
    installed_cause,
    is_answered,
    lands_on_fix,
    lets_merge,
    newest_cycle,
    protected_change_events,
    read_answer,
    review_fix_events,
    run_name,
    same_cause_firing,
    second_review_events,
    second_review_findings,
    stored_answer,
    stored_list_item,
    verdict_text,
)
from yesmerge.models import YesMergeError
from yesmerge.models.challenges import Answer, Challenge, FileSignal, PullRequestSignal, Signal
from yesmerge.models.complexity import AlarmNumbers, CheckpointKind, ComplexityCheckpoint, FileChange, FileTotals
from yesmerge.models.github import Issue
from yesmerge.models.reviews import FixDisposition, ReviewFinding, ReviewRun, RunStatus
from yesmerge.models.tier_changes import Tier
from yesmerge.origins import github

#: A checkout that holds no file, for a report whose `OUTSIDE:` line names no installed file.
NO_CHECKOUT = Path("/nonexistent-checkout")


#: The `CAUSE:` line that `report` adds when its lines name no cause.
DEFAULT_CAUSE_LINE = "CAUSE: code"


def report(*lines: str) -> str:
    cause_lines = () if any("CAUSE:" in line for line in lines) else (DEFAULT_CAUSE_LINE,)
    return "\n".join(("## Verdict", "Keep, likely.", "", *lines, *cause_lines))


@pytest.mark.parametrize(
    ("signal", "line", "answer"),
    [
        ("failed-fixes", "ANSWER: keep", "keep"),
        ("escalation", "ANSWER: keep, apply the fix", "keep-fix"),
        ("escalation", "ANSWER: Keep, leave the fix out", "keep-without-fix"),
        ("escalation", "ANSWER: change", "change"),
        ("second-review", "ANSWER: change, rewrite", "change-rewrite"),
        ("second-review", "ANSWER: keep", "keep"),
        ("contradiction", "ANSWER: Keep this choice", "keep"),
        ("contradiction", "ANSWER: take the other choice", "change-rewrite"),
        ("contradiction", "- `ANSWER: ask the human`", "change"),
    ],
)
def test_each_answer_is_read_to_its_answer(signal: PullRequestSignal, line: str, answer: Answer) -> None:
    read = read_answer(report(line, "OUTSIDE: none"), signal, NO_CHECKOUT)
    assert read == ReportAnswer(answer=answer, outside_path=None, cause="code")


@pytest.mark.parametrize(
    ("lines", "cause"),
    [
        (("ANSWER: change", "CAUSE: Requirement"), "requirement"),
        (("ANSWER: change", "- `CAUSE: design`"), "design"),
        (("ANSWER: keep, apply the fix", "CAUSE: code"), "code"),
        (("ANSWER: keep, leave the fix out", "CAUSE: none"), None),
    ],
    ids=["requirement", "design in a list item", "code beside a keep", "none beside a keep"],
)
def test_the_cause_line_names_the_cause_of_the_answer(lines: tuple[str, ...], cause: str | None) -> None:
    assert read_answer(report(*lines, "OUTSIDE: none"), "escalation", NO_CHECKOUT).cause == cause


def test_the_cause_line_at_protected_change_is_not_read() -> None:
    read = read_answer(report("ANSWER: not small", "ITEM: none", "CAUSE: design"), "protected-change", NO_CHECKOUT)
    assert read.cause is None


@pytest.mark.parametrize(
    ("lines", "answer", "item"),
    [
        (("ANSWER: not small", "ITEM: 8"), "change", ANY_SIZE_ITEM),
        (("ANSWER: Not small", "- `ITEM: none`"), "change", None),
        (("ANSWER: small", "ITEM: None"), "keep", None),
        (("ANSWER: small", "OUTSIDE: the standards", "ITEM: none"), "keep", None),
    ],
    ids=["not small on the item", "not small on the limits", "small", "an outside line is not read"],
)
def test_the_small_change_check_stores_small_as_keep_and_not_small_as_change_with_its_item(
    lines: tuple[str, ...], answer: Answer, item: int | None
) -> None:
    read = read_answer(report(*lines), "protected-change", NO_CHECKOUT)
    assert read == ReportAnswer(answer=answer, outside_path=None, list_item=item)


@pytest.mark.parametrize(
    ("signal", "answer", "words", "name"),
    [
        ("protected-change", "keep", "small", "the small-change check"),
        ("protected-change", "change", "not small", "the small-change check"),
        ("escalation", "keep-fix", "keep, apply the fix", "the challenger"),
        ("second-review", "change-rewrite", "change, rewrite", "the challenger"),
        ("complexity", "change", "change", "the challenger"),
        (None, "keep", "keep", "the challenger"),
        ("contradiction", "keep", "keep this choice", "the challenger"),
        ("contradiction", "change-rewrite", "take the other choice", "the challenger"),
        ("contradiction", "change", "ask the human", "the challenger"),
    ],
    ids=[
        "small",
        "not small",
        "apply the fix",
        "rewrite",
        "change",
        "a run on a file",
        "keep this choice",
        "take the other choice",
        "ask the human",
    ],
)
def test_the_words_of_a_stored_answer_and_the_name_of_the_run_follow_the_signal(  # noqa: PLR0913 -- the four values of a case
    signal: Signal | None, answer: Answer, words: str, name: str
) -> None:
    assert (answer_words(signal, answer), run_name(signal)) == (words, name)


@pytest.mark.parametrize(
    ("lines", "item"),
    [(("ITEM: 8",), ANY_SIZE_ITEM), (("- `ITEM: none`",), None), ((), None)],
    ids=["item 8", "no item", "a report from before the ITEM: line"],
)
def test_the_stored_report_of_the_small_change_check_names_its_item(lines: tuple[str, ...], item: int | None) -> None:
    assert stored_list_item(report("ANSWER: not small", *lines)) == item


def test_the_item_line_at_another_signal_is_not_read() -> None:
    read = read_answer(report("ANSWER: change", "OUTSIDE: none", "ITEM: 8"), "complexity", NO_CHECKOUT)
    assert read.list_item is None


def test_the_lines_may_sit_in_list_items_and_backticks_and_the_last_line_of_a_key_counts() -> None:
    lines = ("ANSWER: keep", "- `ANSWER: change`", "`OUTSIDE: src/yesmerge/domain/guard/shell.py`")
    assert read_answer(report(*lines), "failed-fixes", NO_CHECKOUT) == ReportAnswer(
        answer="change", outside_path="src/yesmerge/domain/guard/shell.py", cause="code"
    )


def test_a_value_in_backticks_is_read_without_them() -> None:
    lines = ("ANSWER: `keep`", "OUTSIDE: `none`", "CAUSE: `none`")
    assert read_answer(report(*lines), "failed-fixes", NO_CHECKOUT) == ReportAnswer(answer="keep", outside_path=None)


@pytest.mark.parametrize(
    ("named", "source"),
    [
        ("~/.local/share/yesmerge/cycle-standards.md", "src/yesmerge/standards/cycle-standards.md"),
        ("`~/.local/share/yesmerge/skills/direction-check/SKILL.md`", "plugin/skills/direction-check/SKILL.md"),
    ],
)
def test_an_installed_outside_path_maps_to_its_source_in_the_checkout(tmp_path: Path, named: str, source: str) -> None:
    (tmp_path / source).parent.mkdir(parents=True)
    (tmp_path / source).write_text("text")
    lines = ("ANSWER: change", f"OUTSIDE: {named}")
    assert read_answer(report(*lines), "complexity", tmp_path).outside_path == source


def test_an_installed_outside_path_without_its_source_stays_as_named(tmp_path: Path) -> None:
    home = tmp_path / "home"
    installed = home / ".local/share/yesmerge/cycle-standards.md"
    installed.parent.mkdir(parents=True)
    installed.write_text("text", encoding="utf-8")
    lines = ("ANSWER: change", "OUTSIDE: ~/.local/share/yesmerge/cycle-standards.md")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HOME", str(home))
        # `Path.expanduser` reads `USERPROFILE` on Windows, not `HOME`.
        patch.setenv("USERPROFILE", str(home))
        read = read_answer(report(*lines), "complexity", tmp_path / "checkout")
    assert read.outside_path == "~/.local/share/yesmerge/cycle-standards.md"


def test_an_installed_path_that_the_install_never_writes_maps_to_no_source(tmp_path: Path) -> None:
    source = tmp_path / "src/yesmerge/domain/direction.py"
    source.parent.mkdir(parents=True)
    source.write_text("text")
    lines = ("ANSWER: change", "OUTSIDE: ~/.local/share/yesmerge/domain/direction.py")
    with pytest.raises(ReportRefusedError, match="which is no file path"):
        read_answer(report(*lines), "complexity", tmp_path)


def test_each_file_that_the_install_writes_for_the_skills_maps_to_its_source(tmp_path: Path) -> None:
    """The mapping follows the folder that `yesmerge standards install` writes into."""
    repository = Path(__file__).parent.parent
    for installed, content in standards.skill_files(tmp_path).items():
        lines = ("ANSWER: change", f"OUTSIDE: ~/{installed.relative_to(tmp_path).as_posix()}")
        source = read_answer(report(*lines), "complexity", repository).outside_path
        assert (repository / str(source)).read_bytes() == content


@pytest.mark.parametrize(
    ("named", "cause"),
    [
        ("~/.local/share/yesmerge/cycle-standards.md", "src/yesmerge/standards/cycle-standards.md"),
        ("src/yesmerge/standards/cycle-standards.md", "src/yesmerge/standards/cycle-standards.md"),
        ("~/.local/share/yesmerge/skills/direction-check/SKILL.md", "plugin/skills/direction-check/SKILL.md"),
        ("plugin/skills/direction-check/SKILL.md", "plugin/skills/direction-check/SKILL.md"),
        ("~/.local/share/yesmerge/hooks/message_display_hook.sh", "plugin/hooks/message_display_hook.sh"),
        ("plugin/hooks/message_display_hook.sh", "plugin/hooks/message_display_hook.sh"),
        ("src/yesmerge/hooks/guard.py", None),
        ("~/.local/share/yesmerge/hooks/guard.py", None),
        ("src/yesmerge/domain/direction.py", None),
        ("src/yesmerge/standards/old/cycle-standards.md", None),
        ("~/.local/share/yesmerge/domain/direction.py", None),
        ("Makefile", None),
    ],
)
def test_an_installed_file_is_one_cause_by_its_installed_path_and_by_its_source(named: str, cause: str | None) -> None:
    """The signal same-cause counts both paths of an installed file for its source."""
    expected = None
    if cause is not None:
        below = cause.removeprefix("plugin/").removeprefix("src/yesmerge/standards/")
        expected = InstalledCause(source=cause, installed=f"~/.local/share/yesmerge/{below}")
    assert installed_cause(named) == expected


def test_same_cause_counts_the_installed_path_and_the_source_of_an_installed_file() -> None:
    """An answer on the installed path and an answer on the source count for the source."""
    source = "src/yesmerge/standards/cycle-standards.md"
    outside_paths = (source, "~/.local/share/yesmerge/cycle-standards.md", "src/yesmerge/cli/x.py", None)
    now = datetime.now(UTC)
    rows = [
        Challenge(
            id=identifier,
            project_id=identifier,
            kind="pr",
            work_item_id=1,
            signal="failed-fixes",
            path=None,
            issue=None,
            model="claude-opus-5-5",
            session_id=None,
            answer="change",
            cause=None,
            outside_path=outside_path,
            report="",
            started_at=now,
            ended_at=now,
            recorded_at=now,
        )
        for identifier, outside_path in enumerate(outside_paths, start=1)
    ]
    firing = same_cause_firing(source, rows, now - timedelta(days=1), 2)
    assert firing is not None
    assert firing.line.endswith("answers 1, 2")
    assert same_cause_firing(source, rows, now - timedelta(days=1), 3) is None


def test_an_outside_file_that_no_where_line_reads_stays_as_named(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text("all:")
    lines = ("ANSWER: change", "OUTSIDE: Makefile")
    assert read_answer(report(*lines), "complexity", tmp_path).outside_path == "Makefile"


@pytest.mark.parametrize(
    ("signal", "lines", "refusal"),
    [
        ("escalation", ("OUTSIDE: none",), "no ANSWER: line"),
        ("escalation", ("ANSWER: perhaps", "OUTSIDE: none"), "'perhaps', which is no answer"),
        ("escalation", ("ANSWER: change",), "no OUTSIDE: line"),
        ("escalation", ("ANSWER: keep", "OUTSIDE: none"), "does not fit the signal escalation"),
        ("failed-fixes", ("ANSWER: keep, apply the fix", "OUTSIDE: none"), "does not fit"),
        ("complexity", ("ANSWER: change, rewrite", "OUTSIDE: none"), "does not fit"),
        ("escalation", ("The answer: ANSWER: change", "OUTSIDE: none"), "no ANSWER: line"),
        (
            "complexity",
            ("ANSWER: change", "OUTSIDE: the standards"),
            "'the standards', which is no file",
        ),
        (
            "complexity",
            ("ANSWER: change", "OUTSIDE: ~/.local/share/yesmerge/no-such.md"),
            "which is no file",
        ),
        ("complexity", ("ANSWER: change", "OUTSIDE: ~no-such-user-1113"), "home folder is unknown"),
        ("protected-change", ("ANSWER: not small",), "no ITEM: line"),
        ("protected-change", ("ANSWER: not small", "ITEM: 3"), "'3', which is neither 8 nor none"),
        ("protected-change", ("ANSWER: small", "ITEM: 8"), "item 8 beside the answer keep"),
        ("protected-change", ("ANSWER: keep", "ITEM: none"), "'keep', which is none of small, not small"),
        ("protected-change", ("ANSWER: change", "ITEM: none"), "'change', which is none of small, not small"),
        (
            "contradiction",
            ("ANSWER: change", "OUTSIDE: none"),
            "'change', which is none of keep this choice, take the other choice, ask the human",
        ),
        (
            "contradiction",
            ("ANSWER: take the other choice", "OUTSIDE: none", "CAUSE: none"),
            "the answer change-rewrite names no cause",
        ),
        ("complexity", ("ANSWER: change", "OUTSIDE: none", "CAUSE: the tests"), "'the tests', which is no cause"),
        ("escalation", ("ANSWER: change", "OUTSIDE: none", "CAUSE: none"), "the answer change names no cause"),
    ],
    ids=[
        "no-answer",
        "unknown-answer",
        "no-outside",
        "plain-keep-at-escalation",
        "apply-the-fix-at-failed-fixes",
        "rewrite-outside-signal-4",
        "answer-inside-a-sentence",
        "outside-without-a-path",
        "installed-path-without-a-file",
        "outside-of-an-unknown-user",
        "no-item-at-protected-change",
        "an-item-other-than-the-process-documents",
        "the-item-beside-a-small",
        "keep-at-protected-change",
        "change-at-protected-change",
        "change-at-contradiction",
        "no-cause-beside-take-the-other-choice",
        "an-unknown-cause",
        "no-cause-beside-a-change",
    ],
)
def test_a_report_without_its_lines_or_with_an_answer_that_does_not_fit_is_refused(
    signal: PullRequestSignal, lines: tuple[str, ...], refusal: str
) -> None:
    with pytest.raises(ReportRefusedError, match=refusal):
        read_answer(report(*lines), signal, NO_CHECKOUT)


def test_a_report_without_a_cause_line_is_refused() -> None:
    with pytest.raises(ReportRefusedError, match="no CAUSE: line"):
        read_answer("## Verdict\nKeep, likely.\nANSWER: keep\nOUTSIDE: none", "complexity", NO_CHECKOUT)


@pytest.mark.parametrize(
    ("signal", "answer", "score", "stored"),
    [
        ("failed-fixes", "keep", None, "change"),
        ("failed-fixes", "change", None, "change"),
        ("complexity", "keep", None, "keep"),
        ("contradiction", "keep", None, "keep"),
        ("contradiction", "change-rewrite", None, "change-rewrite"),
        ("escalation", "keep-fix", 10, "keep-fix"),
        ("escalation", "keep-without-fix", 8, "keep-without-fix"),
        ("escalation", "keep-without-fix", 9, "change"),
        ("escalation", "keep-without-fix", 10, "change"),
        ("escalation", "change", 7, "change"),
    ],
)
def test_the_record_keeps_change_at_failed_fixes_and_where_a_high_score_stays_unfixed(  # noqa: PLR0913 -- the four values of a case, which a model of the case would only rename
    signal: PullRequestSignal, answer: Answer, score: int | None, stored: Answer
) -> None:
    assert stored_answer(signal, answer, score) == stored


#: The refusal of a `--reason` that does not fit the signal.
REASON_REFUSAL = "--reason .* at the signal failed-fixes, and the decision and the two choices at the signal contradiction, and only there"
#: The refusal of an `--other` that does not fit the signal.
OTHER_REFUSAL = "--other <pr> names the pull request of another session .* at the signal contradiction, and only there"


@pytest.mark.parametrize(
    ("signal", "options", "refusal"),
    [
        ("sequence", SignalOptions(finding=None, reason=None, other=None), "sequence is a signal on a file"),
        ("forecast", SignalOptions(finding=4, reason=None, other=None), "--finding <id> names the escalated finding"),
        ("escalation", SignalOptions(finding=None, reason=None, other=None), "--finding <id> names the escalated"),
        ("failed-fixes", SignalOptions(finding=4, reason="the failure", other=None), "--finding <id> names the"),
        ("failed-fixes", SignalOptions(finding=None, reason=None, other=None), REASON_REFUSAL),
        ("forecast", SignalOptions(finding=None, reason="the counts", other=None), "at every other signal the command"),
        ("contradiction", SignalOptions(finding=None, reason="the choices", other=None), OTHER_REFUSAL),
        ("contradiction", SignalOptions(finding=None, reason=None, other=94), REASON_REFUSAL),
        ("failed-fixes", SignalOptions(finding=None, reason="the failure", other=94), OTHER_REFUSAL),
        ("second-review", SignalOptions(finding=None, reason=None, other=94), OTHER_REFUSAL),
    ],
    ids=[
        "a-signal-on-a-file",
        "a-finding-at-forecast",
        "no-finding-at-escalation",
        "a-finding-at-failed-fixes",
        "no-reason-at-failed-fixes",
        "a-reason-at-forecast",
        "no-other-at-contradiction",
        "no-reason-at-contradiction",
        "an-other-at-failed-fixes",
        "an-other-at-second-review",
    ],
)
def test_the_command_refuses_a_signal_on_a_file_and_an_option_that_does_not_fit(
    signal: Signal, options: SignalOptions, refusal: str
) -> None:
    with pytest.raises(YesMergeError, match=refusal):
        challenged_signal(signal, options)


@pytest.mark.parametrize("signal", get_args(PullRequestSignal))
def test_the_command_takes_every_signal_on_a_pull_request(signal: PullRequestSignal) -> None:
    options = SignalOptions(
        finding=4 if signal == "escalation" else None,
        reason="the failure" if signal in SIGNALS_WITHOUT_EVENT else None,
        other=94 if signal == "contradiction" else None,
    )
    assert challenged_signal(signal, options) == signal


def finding(identifier: int, disposition: FixDisposition, score: int = 8) -> ReviewFinding:
    return ReviewFinding(
        id=identifier,
        run_id=1,
        artifact="code",
        dedup_key=f"7-code-{identifier:02d}",
        comment_url=f"https://github.com/acme/widget/pull/7#discussion_r{identifier}",
        severity_claimed="must-fix",
        gate_failed="none",
        score=score,
        fix_disposition=disposition,
        note="the fix splits the parser",
    )


def test_the_events_of_escalation_are_the_escalated_findings_each_with_its_line() -> None:
    events = escalation_events([finding(1, "as-proposed"), finding(2, "escalated", 9), finding(3, "escalated")])
    assert [(event.finding_id, event.score) for event in events] == [(2, 9), (3, 8)]
    assert events[0].line == (
        "finding 2, 7-code-02, scores 9 and is escalated; its comment is "
        "https://github.com/acme/widget/pull/7#discussion_r2; the implementer's note: the fix splits the parser"
    )


def test_the_escalated_findings_of_one_dedup_key_make_one_event() -> None:
    """Two reviewers that report one defect start one challenger, not two."""
    same_defect = {"dedup_key": "7-code-02"}
    events = escalation_events(
        [
            finding(2, "escalated", 7),
            finding(3, "escalated").model_copy(update={"dedup_key": "7-code-05"}),
            finding(4, "escalated").model_copy(update=same_defect),
            finding(5, "as-proposed", 10).model_copy(update=same_defect),
            finding(6, "escalated", 9).model_copy(update=same_defect),
            finding(7, "escalated", 10).model_copy(update=same_defect),
        ]
    )
    assert [(event.key, event.score) for event in events] == [("finding:6", 9), ("finding:3", 8)]
    assert events[0].line.startswith(
        "finding 6, 7-code-02, scores 9 and is escalated; the other findings of the defect: "
        "2 at https://github.com/acme/widget/pull/7#discussion_r2, 4 at https://github.com/acme/widget/pull/7#discussion_r4, "
        "7 at https://github.com/acme/widget/pull/7#discussion_r7; its comment is "
    )
    without_comment = finding(4, "escalated").model_copy(update=same_defect | {"comment_url": None})
    assert escalation_events([finding(2, "escalated", 7), without_comment])[0].line.startswith(
        "finding 2, 7-code-02, scores 7 and is escalated; the other findings of the defect: 4; its comment is "
    )


def test_the_escalated_findings_of_one_run_on_one_defect_make_one_event_through_same_defect_as() -> None:
    """Three findings of one run on one defect start one challenger, whose answer serves all three."""
    later = {"same_defect_as": "7-code-02"}
    events = escalation_events(
        [
            finding(2, "escalated"),
            finding(3, "escalated").model_copy(update=later),
            finding(4, "escalated", 9).model_copy(update=later),
            finding(5, "escalated"),
        ]
    )
    assert [event.key for event in events] == ["finding:4", "finding:5"]
    assert "the other findings of the defect: 2 at " in events[0].line
    assert is_answered(events[0], [answer_row("escalation", "finding:4", "keep-fix")]) is True


def test_a_finding_of_another_run_on_a_key_of_the_defect_joins_the_defect() -> None:
    """A second run that gives its finding the key of a later finding of the defect starts no second challenger."""
    first_run = [finding(2, "escalated"), finding(3, "escalated").model_copy(update={"same_defect_as": "7-code-02"})]
    other_run = finding(9, "escalated").model_copy(update={"run_id": 2, "dedup_key": "7-code-03"})
    assert [event.key for event in escalation_events([*first_run, other_run])] == ["finding:2"]


@pytest.mark.parametrize(
    ("links", "roots"),
    [
        (
            [("7-code-02", "7-code-01"), ("7-code-03", "7-code-02")],
            {"7-code-01": "7-code-01", "7-code-02": "7-code-01", "7-code-03": "7-code-01"},
        ),
        (
            [("7-code-04", "7-code-05"), ("7-code-05", "7-code-04")],
            {"7-code-04": "7-code-04", "7-code-05": "7-code-04"},
        ),
        (
            [("7-code-02", "7-code-01"), ("7-code-02", "7-code-03")],
            {"7-code-01": "7-code-01", "7-code-02": "7-code-01", "7-code-03": "7-code-01"},
        ),
        (
            [("7-code-02", "7-code-01"), ("7-code-04", "7-code-03")],
            {"7-code-01": "7-code-01", "7-code-02": "7-code-01", "7-code-03": "7-code-03", "7-code-04": "7-code-03"},
        ),
    ],
    ids=["chain-of-two", "loop", "one-key-with-two-firsts", "two-defects"],
)
def test_the_roots_of_the_defects_join_the_linked_keys(links: list[tuple[str, str]], roots: dict[str, str]) -> None:
    assert defect_roots(links) == roots


#: The source totals at the merge base of every row of `checkpoint`.
BASE_TOTALS = FileTotals(cognitive=0, lines=100, code_lines=100)


def checkpoint(  # noqa: PLR0913
    identifier: int, kind: CheckpointKind, cognitive: int, *, lines: int = 100, label: str = ""
) -> ComplexityCheckpoint:
    """A row whose one source file carries the change from `BASE_TOTALS` to `cognitive` and `lines`,
    each of them a code line."""
    head = FileTotals(cognitive=cognitive, lines=lines, code_lines=lines)
    per_file = {"src/app.py": FileChange(base=BASE_TOTALS, head=head)}
    return ComplexityCheckpoint(
        id=identifier,
        work_item_id=1,
        kind=kind,
        label=label,
        base_sha="b1",
        head_sha=f"{identifier:08d}",
        recorded_at=datetime(2026, 10, 6, tzinfo=UTC) + timedelta(minutes=identifier),
        cognitive_src=cognitive,
        cognitive_tests=0,
        cyclomatic_src=cognitive,
        source_lines=lines,
        source_functions=0,
        source_classes=0,
        source_parameters=0,
        per_file=per_file,
    )


def ladders(rows: list[ComplexityCheckpoint]) -> list[Ladder]:
    return ladders_at_each_checkpoint(rows, ["**/tests/**"])


def test_forecast_fires_once_at_the_first_checkpoint_that_reaches_the_multiple_of_the_forecast() -> None:
    rows = [
        checkpoint(2, "feature", 5, lines=150),
        checkpoint(3, "feature", 5, lines=160),
        checkpoint(4, "review_round", 5, lines=200, label="round1"),
    ]
    (event,) = forecast_events(ladders(rows), 30, 2)
    assert (event.signal, event.checkpoint_id, event.finding_id) == ("forecast", 3, None)
    assert event.line == "checkpoint 3, feature at 00000003: forecast 30 code lines, built +60 (2.00x) — at or above 2x"
    assert forecast_events(ladders(rows[:2]), 31, 2) == []


@pytest.mark.parametrize(
    ("tier", "second_feature", "fired"),
    [("auto", 21, [3]), ("auto", 20, [4]), ("human", 21, [])],
    ids=["second-feature-over", "later-round-over", "tier-human"],
)
def test_complexity_fires_at_tier_auto_from_the_second_feature_checkpoint_over_the_budget(
    tier: Tier, second_feature: int, fired: list[int]
) -> None:
    rows = [
        checkpoint(2, "feature", 30),
        checkpoint(3, "feature", second_feature),
        checkpoint(4, "review_round", 25, label="round1"),
        checkpoint(5, "review_round", 26, label="round2"),
    ]
    events = complexity_events(ladders(rows), tier, 20)
    assert [event.checkpoint_id for event in events] == fired


def test_review_fixes_fires_at_a_simplified_round_where_the_review_fix_alarm_still_fires() -> None:
    rows = [
        checkpoint(2, "feature", 10),
        checkpoint(3, "review_round", 30, label="round1"),
        checkpoint(4, "review_round", 30, label="round1-simplified"),
        checkpoint(5, "review_round", 31, label="round2-simplified"),
    ]
    (event,) = review_fix_events(ladders(rows), AlarmNumbers())
    assert (event.signal, event.checkpoint_id) == ("review-fixes", 4)
    assert event.line.endswith("past 20% at round1-simplified")
    calm = [*rows[:2], checkpoint(6, "review_round", 11, label="round1-simplified")]
    assert review_fix_events(ladders(calm), AlarmNumbers()) == []


MEASURE = ProtectedMeasure(line="protected paths need tier human: process/rules.md", fingerprint="f1")


@pytest.mark.parametrize(
    ("tier", "measure", "fires"),
    [("auto", MEASURE, True), ("auto", None, False), ("human", MEASURE, False)],
    ids=["over-the-limits", "small", "tier-human"],
)
def test_the_signal_protected_change_fires_at_tier_auto_on_a_protected_change_over_the_limits(
    tier: Tier, measure: ProtectedMeasure | None, fires: bool
) -> None:
    events = protected_change_events(tier, measure)
    assert [(event.signal, event.line, event.key) for event in events] == (
        [("protected-change", MEASURE.line, "protected:f1")] if fires else []
    )


def test_an_answer_of_the_signal_protected_change_answers_only_the_texts_it_read() -> None:
    (event,) = protected_change_events("auto", MEASURE)
    assert event_name(event) == "the protected change"
    assert is_answered(event, [answer_row("protected-change", "protected:f1", "change")]) is True
    assert lets_merge(event, [answer_row("protected-change", "protected:f1", "change")]) is False
    assert lets_merge(event, [answer_row("protected-change", "protected:f1")]) is True
    assert is_answered(event, [answer_row("protected-change", "protected:f0")]) is False


def run(identifier: int, review_number: int, head: str, status: RunStatus = "ok", *, page: bool = False) -> ReviewRun:  # noqa: PLR0913
    return ReviewRun(
        id=identifier,
        work_item_id=1,
        head_sha=head,
        review_number=review_number,
        vendor="codex",
        model="gpt-5.6-sol",
        implementer_model="claude-opus-5-5",
        role="scheduled",
        status=status,
        independence="clean",
        independence_note=None,
        started_at=datetime(2026, 10, 6, identifier, tzinfo=UTC),
        duration_s=None,
        recorded_at=datetime(2026, 10, 6, identifier, tzinfo=UTC),
        reviewer_session_id=None,
        page=page,
    )


def test_second_review_reads_the_serious_accepted_findings_of_a_finished_round_2_that_are_not_escalated() -> None:
    runs = [run(1, 1, "r1"), run(2, 2, "r2"), run(3, 2, "r2", "error")]
    kept = finding(1, "as-proposed").model_copy(update={"run_id": 2})
    others = [
        finding(2, "as-proposed").model_copy(update={"run_id": 1}),
        finding(3, "escalated").model_copy(update={"run_id": 2}),
        finding(4, "adapted", score=6).model_copy(update={"run_id": 2}),
        finding(5, "none").model_copy(update={"run_id": 2, "gate_failed": "2"}),
        finding(6, "as-proposed").model_copy(update={"run_id": 3}),
    ]
    assert second_review_findings(runs, [kept, *others]) == SecondReviewFindings(serious=[kept])
    assert (first_round_head(runs), first_round_head(runs[1:])) == ("r1", None)


def test_second_review_reads_each_finding_of_the_cycle_that_carries_a_smell_once_round_2_finished() -> None:
    """A smell of round 1 raises the signal after round 2, whatever its score, and also on an escalated finding."""
    runs = [run(1, 1, "r1"), run(2, 2, "r2")]
    breadth = finding(1, "as-proposed", score=5).model_copy(
        update={"run_id": 1, "smells": ["breadth", "concentration"]}
    )
    repeat = finding(2, "escalated").model_copy(update={"run_id": 2, "smells": ["repeat"]})
    plain = finding(3, "as-proposed", score=5).model_copy(update={"run_id": 1})
    assert second_review_findings(runs, [breadth, repeat, plain]) == SecondReviewFindings(smelled=[breadth, repeat])
    assert second_review_findings(runs[:1], [breadth]) == SecondReviewFindings()
    assert second_review_findings([*runs[:1], run(2, 2, "r2", "error")], [breadth]) == SecondReviewFindings()


def test_the_newest_cycle_holds_each_reviewer_run_of_its_round_1() -> None:
    """A smell that the first of two round-1 runs recorded joins the signal after round 2."""
    runs = [run(1, 1, "a1"), run(2, 1, "b1"), run(3, 1, "b1"), run(4, 2, "b2")]
    assert [cycle_run.id for cycle_run in newest_cycle(runs)] == [2, 3, 4]
    smelled = finding(1, "as-proposed", score=5).model_copy(update={"run_id": 2, "smells": ["breadth"]})
    assert second_review_findings(newest_cycle(runs), [smelled]).smelled == [smelled]


def test_the_newest_cycle_starts_at_the_newest_finished_round_1_and_holds_no_round_2_of_an_earlier_cycle() -> None:
    runs = [run(1, 1, "a1"), run(2, 2, "a2"), run(3, 1, "b1"), run(4, 1, "c1", "error"), run(5, 2, "b2")]
    earlier = finding(1, "as-proposed").model_copy(update={"run_id": 2})
    newest = finding(2, "as-proposed").model_copy(update={"run_id": 5})
    assert [cycle_run.id for cycle_run in newest_cycle(runs)] == [3, 4, 5]
    assert second_review_findings(newest_cycle(runs), [earlier, newest]) == SecondReviewFindings(serious=[newest])
    assert (first_round_head(runs), newest_cycle(runs[1:2])) == ("b1", [])


def test_the_base_of_second_review_is_the_head_of_round_1_after_a_page_review_at_an_early_head() -> None:
    readings = [run(1, 1, "page-1", page=True), run(2, 2, "page-2", page=True)]
    assert (first_round_head([*readings, run(3, 1, "r1")]), first_round_head(readings)) == ("r1", None)


def test_the_base_of_second_review_is_the_head_of_an_arm_of_round_1_and_not_of_the_reuse_reviewer() -> None:
    reuse = run(2, 1, "later").model_copy(update={"role": "reuse"})
    assert first_round_head([run(1, 1, "r1"), reuse]) == "r1"


DIFF = """diff --git a/src/a.py b/src/a.py
--- a/src/a.py
+++ b/src/a.py
@@ -9,4 +9,5 @@ def parse():
 context 9
-old 10
+new 10
+new 11
 context 12
 context 13
@@ -40 +42 @@ def other():
-old 40
++++ new 42, a line that starts with ++
\\ No newline at end of file
diff --git a/src/gone.py b/src/gone.py
--- a/src/gone.py
+++ /dev/null
@@ -1,2 +0,0 @@
-gone 1
-gone 2
"""


def test_the_changed_lines_are_the_new_lines_of_each_hunk() -> None:
    assert changed_lines(DIFF) == {"src/a.py": {10, 11, 42}, "/dev/null": set()}


def test_the_hunks_of_a_file_hold_its_removed_old_lines_and_its_added_new_lines() -> None:
    assert hunks_by_file(DIFF) == {
        FilePaths(old="src/a.py", new="src/a.py"): HunkLines(removed={10, 40}, added={10, 11, 42}),
        FilePaths(old="src/gone.py", new="/dev/null"): HunkLines(removed={1, 2}, added=set()),
    }


def test_a_diff_that_ends_inside_a_hunk_raises() -> None:
    cut = "--- a/src/a.py\n+++ b/src/a.py\n@@ -1,3 +1,4 @@\n one\n+two\n three\n"
    with pytest.raises(YesMergeError, match="the diff ends inside the hunk @@ -1,3 \\+1,4 @@"):
        changed_lines(cut)


@pytest.mark.parametrize(
    ("path", "line", "lands"),
    [("src/a.py", 11, True), ("src/a.py", 12, False), ("src/a.py", None, False), (None, None, False)],
    ids=["changed-line", "unchanged-line-of-a-changed-file", "no-line", "conversation"],
)
def test_a_finding_lands_on_a_fix_only_on_a_changed_line(path: str | None, line: int | None, lands: bool) -> None:
    place = FindingPlace(finding=finding(1, "as-proposed"), head_sha="r2", path=path, line=line)
    assert lands_on_fix(place, changed_lines(DIFF)) == lands


def test_the_event_of_second_review_is_round_2_with_the_findings_that_land() -> None:
    places = [
        FindingPlace(finding=finding(1, "as-proposed", score=7), head_sha="r2", path="src/a.py", line=10),
        FindingPlace(finding=finding(2, "adapted", score=8), head_sha="r2", path="src/a.py", line=42),
        FindingPlace(finding=finding(3, "adapted", score=10), head_sha="r2", path="src/a.py", line=99),
    ]
    (event,) = second_review_events(places, [], {"r2": changed_lines(DIFF)}, "r1")
    assert (event.signal, event.score, event.finding_id, event.checkpoint_id) == ("second-review", None, None, None)
    assert event.key == "round:2:r1"
    assert event_name(event) == "round 2"
    assert event.line == (
        "review round 2 found 2 findings on lines that a fix of round 1 changed: "
        "finding 1, on `src/a.py:10`, with the score 7 of 10; finding 2, on `src/a.py:42`, with the score 8 of 10"
    )
    assert second_review_events(places[2:], [], {"r2": changed_lines(DIFF)}, "r1") == []


def test_a_finding_with_a_smell_raises_second_review_off_every_fix_of_round_1() -> None:
    """A smell finding joins the smell sentence alone, also when its line changed since round 1."""
    concentration = finding(4, "adapted", score=5).model_copy(update={"smells": ["breadth", "concentration"]})
    places = [FindingPlace(finding=finding(1, "as-proposed", score=7), head_sha="r2", path="src/a.py", line=10)]
    (event,) = second_review_events(places, [concentration], {"r2": changed_lines(DIFF)}, "r1")
    assert event.key == "round:2:r1"
    smell_sentence = (
        "The triage of stage E recorded a smell on a finding: finding 4, the smells breadth, concentration, "
        "with the score 5 of 10"
    )
    assert event.line == (
        "review round 2 found a finding on a line that a fix of round 1 changed: "
        f"finding 1, on `src/a.py:10`, with the score 7 of 10. {smell_sentence}"
    )
    (alone,) = second_review_events([], [concentration], {}, "r1")
    assert alone.line == smell_sentence


def answer_row(signal: PullRequestSignal, event_key: str | None, answer: Answer = "keep") -> Challenge:
    return Challenge(
        id=1,
        project_id=1,
        kind="pr",
        work_item_id=1,
        signal=signal,
        path=None,
        issue=None,
        model="claude-opus-5-5",
        session_id=None,
        answer=answer,
        cause=None,
        outside_path=None,
        report="a report",
        started_at=datetime(2026, 10, 6, tzinfo=UTC),
        ended_at=datetime(2026, 10, 6, tzinfo=UTC),
        recorded_at=datetime(2026, 10, 6, tzinfo=UTC),
        event_key=event_key,
    )


def test_an_answer_names_its_event_by_signal_and_key() -> None:
    (forecast,) = forecast_events(ladders([checkpoint(2, "feature", 0, lines=200)]), 10, 2)
    escalated = escalation_events([finding(5, "escalated")])[0]
    answers = [answer_row("forecast", "checkpoint:2"), answer_row("escalation", "finding:4")]
    assert (is_answered(forecast, answers), is_answered(escalated, answers)) == (True, False)
    assert is_answered(forecast, [answer_row("complexity", "checkpoint:2")]) is False
    assert challenge_command(7, escalated.signal, escalated.finding_id) == (
        "yesmerge challenge pr 7 --signal escalation --finding 5"
    )
    assert challenge_command(7, forecast.signal, forecast.finding_id) == "yesmerge challenge pr 7 --signal forecast"


def test_the_verdict_text_is_the_section_under_the_last_verdict_heading_without_the_answer_lines() -> None:
    text = "## Verdict draft\nold\n## 11. Verdict\nRewrite, likely.\nSubject: the parser.\nANSWER: change, rewrite\n`OUTSIDE: none`"
    assert verdict_text(text) == "Rewrite, likely.\nSubject: the parser."
    assert verdict_text("no heading\nANSWER: keep") is None


@pytest.mark.parametrize(
    ("branch", "forecast"),
    [
        pytest.param("backlog/7", 30, id="issue-with-a-forecast-line"),
        pytest.param("backlog/8", None, id="issue-without-a-forecast-line"),
        pytest.param("widget/T1", None, id="no-backlog-branch"),
    ],
)
def test_the_forecast_of_a_backlog_branch_comes_from_its_issue_and_any_other_branch_has_none(
    fake_github: FakeGithub, branch: str, forecast: int | None
) -> None:
    fake_github.issues |= {
        7: ("T2", item_body(ItemText(why="why", where="a.py", source="task T2", forecast=30))),
        8: ("a cleanup", item_body(ItemText(why="why", where="a.py", source="a review"))),
    }
    assert forecast_of_branch(branch, _live_issue) == forecast


def test_a_failed_read_of_the_issue_prints_the_error_and_gives_no_forecast(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.unknown.add(9)
    assert forecast_of_branch("backlog/9", _live_issue) is None
    assert capsys.readouterr().err.startswith("no forecast: reading issue #9 failed: ")


def _live_issue(number: int) -> Issue:
    return github.issue("acme/widget", number, CALL_TIMEOUT)


DIRECTION_SKILL = Path(__file__).parent.parent / "src" / "yesmerge" / "skills" / "direction-check" / "SKILL.md"


def test_the_skill_names_each_signal_in_its_part_and_in_order() -> None:
    """The table *The signals* of the skill holds one row of each signal of `PullRequestSignal` but
    `protected-change`, whose rule the paragraph **The small-change check.** of the cycle standard holds. The
    opening of the part of a file holds one bullet of each signal of `FileSignal`. Each comes in order,
    so that a new signal fails here until the skill names it."""
    on_a_pull_request, on_a_file = DIRECTION_SKILL.read_text().split("\n# The direction check of a file\n", 1)
    table = on_a_pull_request.split("\n## The signals\n", 1)[1].split("\n## ", 1)[0]
    opening_of_a_file = on_a_file.split("\n## ", 1)[0]
    signals = [signal for signal in get_args(PullRequestSignal) if signal != PROTECTED_CHANGE]
    assert re.findall(r"^\| `([a-z-]+)` \|", table, re.MULTILINE) == signals
    assert re.findall(r"^- `([a-z-]+)`: ", opening_of_a_file, re.MULTILINE) == list(get_args(FileSignal))
