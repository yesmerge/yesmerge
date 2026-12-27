import base64
import dataclasses
import io
import json
import shlex
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest
import scenario_driver
from benchmark_fakes import SESSIONS, TOY_ROADMAP, USAGE, result_line, write_answers
from container_tools import ContainerError
from platform_marks import only_on_posix
from test_linux_scenario import logged_calls

from benchmark import __main__ as benchmark_main
from benchmark import arms, feedback, human, run, sign_ins, yesmerge_step
from benchmark import step as steps
from benchmark.records import Cap, Handover, StepRecord, Stop
from benchmark.roadmap import Checks, load
from benchmark.sign_ins import SignInError
from benchmark.trajectory import RunError, Trajectory
from yesmerge.models.usage import TokenCounts
from yesmerge.project import strict_project_config
from yesmerge.store.rows import utc_text

GREEN = '{"probes": [{"name": "health", "passed": true, "detail": "ok"}]}'
SKILL_SET = """\
repository = "https://github.com/example/skills"
commit = "0123abc"
install = "claude plugin install skills"
start_line = "/skills:build"
plugin = "skills@skills"
"""


@pytest.fixture
def skill_set_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "skill_set.toml"
    monkeypatch.setattr(arms, "SKILL_SET_FILE", path)
    return path


def records_of(arm: str) -> list[str]:
    return (run.RESULTS / f"{arm}-0" / "records.jsonl").read_text(encoding="utf-8").splitlines()


def launches(log: Path) -> list[str]:
    """The arguments of each Claude turn that the driver ran, in their order."""
    return [call["arguments"] for call in logged_calls(log) if "claude -p" in call["arguments"]]


@only_on_posix
@pytest.mark.usefixtures("driver_folders", "resumed_turns_deliver")
def test_bare_review_opens_a_pull_request_reviews_it_and_delivers_it(
    fake_docker: Path, seed_app: int, capsys: pytest.CaptureFixture[str]
) -> None:
    log = write_answers(
        fake_docker,
        ("8000/tcp", f"127.0.0.1:{seed_app}", 0),
        ("/code-review", result_line("1 finding:\n\n1. `app.py:7`: the version is empty."), 0),
        ("--resume", result_line("Delivered."), 0),
        # The real first session of 2026-12-25 ended its turn at the open pull request with this line.
        ("--session-id", result_line("Opened it.\n\nSTOP: pull request open, as instructed for this run"), 0),
        ("gh pr list --state open", "7", 0),
        ("ss -ltnpH", "c0ffee 100 200", 0),
        ("ls-remote", "c0ffee\trefs/heads/main", 0),
        ("bash -s", GREEN, 0),
        # The pull request holds 2 commits after the review, and 3 at the step's end.
        sequences={"gh pr view 7 --json commits": [("2", 0), ("3", 0)]},
    )

    status = benchmark_main.main(["run", "--arm", "bare-review", "--block", "0", "--roadmap", str(TOY_ROADMAP)])

    assert status == 0, capsys.readouterr().out
    turns = launches(log)
    assert turns[0].endswith(f"\n{arms.OPEN_ONLY_LINE}'")
    assert f"--session-id {SESSIONS[1]}" in turns[1]
    assert turns[1].endswith("-- '/code-review high --fix 7'")
    assert f"--resume {SESSIONS[0]}" in turns[2]
    assert turns[2].endswith(f"-- '{arms.AFTER_REVIEW_PROMPT}'")
    assert not any(turn.endswith(f"-- '{human.STOP_ANSWER}'") for turn in turns)
    step = StepRecord.model_validate_json(records_of("bare-review")[1])
    assert (step.stops, step.delivered) == ((), True)
    assert step.review is not None
    assert (step.review.findings, step.review.commits_after_review) == (1, 1)
    # The fake writes two responses of each session, so the two sessions count four.
    assert step.tokens["claude-opus-5-5"].output == 800


@only_on_posix
@pytest.mark.usefixtures("driver_folders", "resumed_turns_deliver")
def test_skills_installs_the_set_and_answers_an_early_end_until_the_delivery(
    fake_docker: Path, seed_app: int, skill_set_file: Path
) -> None:
    skill_set_file.write_text(SKILL_SET, encoding="utf-8")
    log = write_answers(
        fake_docker,
        ("8000/tcp", f"127.0.0.1:{seed_app}", 0),
        ("--resume", result_line("Delivered."), 0),
        ("--session-id", result_line("Shall I add a test?"), 0),
        ("ss -ltnpH", "c0ffee 100 200", 0),
        ("ls-remote", "c0ffee\trefs/heads/main", 0),
        ("bash -s", GREEN, 0),
    )

    assert benchmark_main.main(["run", "--arm", "skills", "--block", "0", "--roadmap", str(TOY_ROADMAP)]) == 0

    (install,) = [
        call["arguments"] for call in logged_calls(log) if "claude plugin install skills" in call["arguments"]
    ]
    assert "SKILL_SET_REPOSITORY=https://github.com/example/skills SKILL_SET_COMMIT=0123abc" in install
    first, early_end = launches(log)[:2]
    assert "-- '/skills:build\n\nBuild this change" in first
    assert early_end.endswith("-- 'Take your recommended option, and go on until the change is delivered.'")
    step = StepRecord.model_validate_json(records_of("skills")[1])
    assert [(stop.kind, stop.named) for stop in step.stops] == [("question", "Shall I add a test?")]
    assert step.delivered is True


def test_a_bare_turn_that_delivers_ends_the_step_also_with_a_stop_line(
    fake_docker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def delivered(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr(arms, "delivered", delivered)
    log = write_answers(
        fake_docker, ("--session-id", result_line("Delivered.\n\nSTOP: the deploy restarts the app"), 0)
    )
    handover = Handover(arm="bare", block=0, item="T01", session_id=str(SESSIONS[0]), head="c0ffee", at=NOW)
    step = a_step(a_trajectory("bare", tmp_path / "folder"), handover)

    arms.work(step, ITEM)

    assert (len(launches(log)), step.progress.stops, step.progress.delivered) == (1, [], True)


def a_step(trajectory: Trajectory, handover: Handover, progress: steps.Progress | None = None) -> steps.Step:
    """The step of `handover`, with `progress`, or with a new progress."""
    return steps.Step(trajectory=trajectory, handover=handover, progress=progress or steps.Progress(saved_at=NOW))


# A session arm saves its progress at the start of each turn, and the runner of `yesmerge` can work
# on while no driver runs, so a resume reads no transcript and marks the step interrupted.
@pytest.mark.parametrize("arm", ["bare-review", "yesmerge"])
def test_a_resume_marks_the_step_interrupted_and_waits_from_the_last_save(
    fake_docker: Path, tmp_path: Path, arm: str
) -> None:
    log = write_answers(fake_docker, saved=(SESSIONS[0],))
    trajectory = a_trajectory(arm, tmp_path / "folder")
    handover = Handover(arm=arm, block=0, item="T01", session_id=str(SESSIONS[0]), issue=5, at=NOW)
    last_save = NOW + timedelta(minutes=20)
    (trajectory.folder / "steps").mkdir()
    progress = steps.Progress(saved_at=last_save)
    (trajectory.folder / "steps" / "T01.json").write_text(progress.model_dump_json(), encoding="utf-8")

    step = steps.opened(trajectory, handover, fresh=False)

    assert ([wait.start for wait in step.progress.waits], step.progress.interrupted) == ([last_save], True)
    assert not log.exists()


def test_a_resumed_bare_review_step_goes_on_at_the_session_in_work(
    fake_docker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def delivered(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr(arms, "delivered", delivered)
    trajectory = a_trajectory("bare-review", tmp_path / "folder")
    handover = Handover(arm="bare-review", block=0, item="T01", session_id=str(SESSIONS[0]), head="c0ffee", at=NOW)
    # The lookup of the commits failed after the review, so the progress holds only the count of findings.
    log = write_answers(
        fake_docker,
        ("gh pr view 7 --json commits", "2", 0),
        ("--resume", result_line("Delivered."), 0),
        saved=(SESSIONS[0], SESSIONS[1]),
    )
    review = steps.ReviewProgress(pr=7, session_id=str(SESSIONS[1]), findings=3)
    step = a_step(trajectory, handover, steps.Progress(review=review, saved_at=NOW))

    arms.work(step, feedback.roadmap_item(trajectory.roadmap, 1))

    (turn,) = launches(log)
    assert f"--resume {SESSIONS[0]}" in turn
    assert turn.endswith(f"-- '{arms.AFTER_REVIEW_PROMPT}'")
    # The driver ends a process of the first session that a stopped driver left running.
    assert any(f"pkill --full '[ ]{SESSIONS[0]}'" in call["arguments"] for call in logged_calls(log))
    assert (step.progress.delivered, step.progress.turns_ended, step.sessions()) == (
        True,
        True,
        (str(SESSIONS[0]), str(SESSIONS[1])),
    )
    # No review session ran again, and the count of findings stayed.
    assert step.progress.review == steps.ReviewProgress(pr=7, session_id=str(SESSIONS[1]), findings=3, commits=2)


@pytest.mark.parametrize(
    ("report", "count"),
    [
        ("2 findings:\n\n1. `app.py:7`: the version is empty.\n2. `app.py:9`: no test.", 2),
        ("1 finding:\n\n1. `app.py:7`: the version is empty.", 1),
        ("Code review found no issues.", None),
        # The words of a real review of 2026-12-25 that left out its minor findings.
        ("`/code-review high --fix 1` found nothing important. 2 findings were minor.", None),
    ],
)
def test_the_count_of_findings_reads_the_line_that_counts_them(report: str, count: int | None) -> None:
    assert arms.findings_of(report) == count


@pytest.mark.usefixtures("skill_set_file")
def test_a_missing_skill_set_names_the_task_that_writes_it() -> None:
    with pytest.raises(RunError, match="task T5 of the plan writes it"):
        arms.load_skill_set()


#: The kind, the ask, the PR and the time since which it waits of one item of the inbox.
type Ask = tuple[str, str, int | None, str]


def inbox(*asks: Ask, row_pr: int | None = None) -> str:
    """The output of `yesmerge inbox --json` with one row of the issue 5, whose items have the kind,
    the ask, the PR and the time of `asks`."""
    items = [
        {
            "item": {
                "kind": kind,
                "ask": ask,
                "branch": "backlog/5",
                "pr": pr,
                "waiting_since": since,
                "text": "Pick a\nname.",
            },
            "subject": "",
        }
        for kind, ask, pr, since in asks
    ]
    row = {"branch": "backlog/5", "issue": 5, "pr": row_pr, "asks": items}
    return json.dumps({"tasks": [{"task": "o/r#5", "row": row}], "problems": []})


ASKED_AT = "2026-12-25T10:00:00Z"
APPROVAL = ("waiting", "Approve the implementation", 9, ASKED_AT)
DECISION = ("decision", "Decide", None, ASKED_AT)


def a_trajectory(arm: str, folder: Path) -> Trajectory:
    folder.mkdir(exist_ok=True)
    return Trajectory(arm=arm, block=0, roadmap=load(TOY_ROADMAP), container="c", port=1, folder=folder)


#: The time of the hand-overs of the tests: an hour ago, well inside the step cap.
NOW = datetime.now(UTC) - steps.STEP_CAP / 4
ITEM = feedback.Item(id="T01", task="T01", title="Show the version", body="the text")


def test_a_yesmerge_item_is_filed_and_each_ask_gets_one_stop_and_its_answer(
    fake_docker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(human, "POLL_SECONDS", 0)
    # The approval stays over two polls, and the decision comes at the second one.
    log = write_answers(
        fake_docker,
        ("ls-remote", "c0ffee\trefs/heads/main", 0),
        ("gh issue list --state all", "[]", 0),
        ("yesmerge backlog file", '{"number": 5}', 0),
        ("--answer", "typed", 0),
        sequences={
            "gh issue view 5": [("", 0), ("", 0), (NOW.isoformat(), 0)],
            "yesmerge inbox --json": [(inbox(APPROVAL), 0), (inbox(APPROVAL, DECISION), 0)],
        },
    )
    trajectory = a_trajectory("yesmerge", tmp_path / "folder")

    handover = arms.hand_over(trajectory, ITEM)
    step = steps.opened(trajectory, handover, fresh=True)
    arms.work(step, ITEM)

    assert [(stop.kind, stop.named) for stop in step.progress.stops] == [
        ("approval", "o/r#5: Approve the implementation"),
        ("decision", "o/r#5: Decide"),
    ]
    assert (step.progress.delivered, step.progress.cap, step.sessions()) == (True, None, None)
    written = Handover.model_validate_json((tmp_path / "folder" / "records.jsonl").read_text(encoding="utf-8"))
    assert (written.item, written.issue, written.head) == ("T01", 5, "c0ffee")
    calls = logged_calls(log)
    (filing,) = [call["arguments"] for call in calls if "backlog file" in call["arguments"]]
    assert "--title 'Show the version' --quote 'the text'" in filing
    typed = [call for call in calls if "--answer" in call["arguments"]]
    assert [call["arguments"].split("--answer ")[1] for call in typed] == [
        "'yes, approve PR #9 and deliver it' --limit 30",
        "'issue #5: Pick a name. Take your recommended option.' --limit 30",
    ]
    assert typed[0]["stdin"] == human.SCENARIO_DRIVER.read_text(encoding="utf-8")


def test_a_yesmerge_hand_over_takes_the_issue_of_an_earlier_try(fake_docker: Path, tmp_path: Path) -> None:
    earlier = json.dumps([{"number": 6, "body": "## The human's words\n\n> the text\n>\n> Item: T01"}])
    log = write_answers(
        fake_docker, ("ls-remote", "c0ffee\trefs/heads/main", 0), ("gh issue list --state all", earlier, 0)
    )

    handover = arms.hand_over(a_trajectory("yesmerge", tmp_path / "folder"), ITEM)

    assert handover.issue == 6
    assert not [call for call in logged_calls(log) if "backlog file" in call["arguments"]]


# The second case closed its issue half an hour after the cap, during a typed answer.
@pytest.mark.parametrize("closed_at", ["", (NOW + timedelta(minutes=30)).isoformat()], ids=["open", "closed late"])
def test_a_yesmerge_step_at_the_cap_ends_its_item(  # noqa: PLR0913 -- the fixtures and the value of a case
    fake_docker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, closed_at: str
) -> None:
    capped: list[int] = []

    def cap_item(_: Trajectory, issue: int) -> Cap:
        capped.append(issue)
        return Cap(resolved_stage=4)

    monkeypatch.setattr(yesmerge_step, "cap_item", cap_item)
    log = write_answers(fake_docker, ("gh issue view 5", closed_at, 0))
    handover = Handover(arm="yesmerge", block=0, item="T01", issue=5, at=NOW - steps.STEP_CAP)
    step = a_step(a_trajectory("yesmerge", tmp_path / "folder"), handover)

    arms.work(step, ITEM)

    assert (capped, step.progress.cap, step.progress.delivered) == ([5], Cap(resolved_stage=4), False)
    assert not [call for call in logged_calls(log) if "inbox" in call["arguments"]]


def test_a_resume_after_a_failed_cap_runs_the_cap_again_and_reads_no_delivery(
    fake_docker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first cap closes the issue and fails at the end, such as at the switch of the runner."""
    capped: list[int] = []

    def cap_item(_: Trajectory, issue: int) -> Cap:
        capped.append(issue)
        if len(capped) == 1:
            raise ContainerError("the runner switch did not turn on")
        return Cap(resolved_stage=4)

    monkeypatch.setattr(yesmerge_step, "cap_item", cap_item)
    write_answers(fake_docker, ("gh issue view 5", "", 0))
    trajectory = a_trajectory("yesmerge", tmp_path / "folder")
    handover = Handover(arm="yesmerge", block=0, item="T01", issue=5, at=NOW - steps.STEP_CAP)
    with pytest.raises(ContainerError):
        arms.work(steps.opened(trajectory, handover, fresh=True), ITEM)

    step = steps.opened(trajectory, handover, fresh=False)
    arms.work(step, ITEM)

    assert (capped, step.progress.cap, step.progress.delivered) == ([5, 5], Cap(resolved_stage=4), False)


def test_an_ask_counts_once_while_it_waits_and_again_when_it_waits_from_a_newer_time(
    fake_docker: Path, tmp_path: Path
) -> None:
    problems = [{"repo": "o/r", "kind": "board", "problem": "the board of o/r: gh failed"}]
    failed_read = json.dumps({"tasks": [], "problems": problems})
    asked_again = ("waiting", "Approve the implementation", 9, "2026-12-25T11:00:00Z")
    polls = [inbox(APPROVAL), failed_read, inbox(), inbox(APPROVAL), inbox(asked_again)]
    log = write_answers(
        fake_docker,
        ("--answer", "fail typing", 1),
        sequences={"yesmerge inbox --json": [(poll, 0) for poll in polls]},
    )
    handover = Handover(arm="yesmerge", block=0, item="T01", issue=5, at=NOW)
    step = a_step(a_trajectory("yesmerge", tmp_path / "folder"), handover)
    scripted = human.ScriptedHuman(step)

    counts: list[int] = []
    for _ in polls:
        before = len(step.progress.stops)
        scripted.answer()
        counts.append(len(step.progress.stops) - before)

    # The polls that leave the ask out forget nothing, so its return with the same time counts no
    # stop. Its return from a newer time, after the worker asked again, counts one. Each typing
    # fails, so each poll that shows an ask types its answer again.
    assert counts == [1, 0, 0, 0, 1]
    assert len([call for call in logged_calls(log) if "--answer" in call["arguments"]]) == 3


@pytest.mark.parametrize(("left", "limits"), [(timedelta(minutes=10), ["9"]), (-timedelta(minutes=1), [])])
def test_a_typed_answer_waits_no_longer_than_the_time_left_in_the_cap(  # noqa: PLR0913 -- the fixtures and the two values of a case
    fake_docker: Path, tmp_path: Path, left: timedelta, limits: list[str]
) -> None:
    log = write_answers(fake_docker, ("yesmerge inbox --json", inbox(APPROVAL), 0), ("--answer", "typed", 0))
    handover = Handover(arm="yesmerge", block=0, item="T01", issue=5, at=datetime.now(UTC) - steps.STEP_CAP + left)
    step = a_step(a_trajectory("yesmerge", tmp_path / "folder"), handover)

    human.ScriptedHuman(step).answer()

    typed = [call["arguments"] for call in logged_calls(log) if "--answer" in call["arguments"]]
    assert [call.rsplit("--limit ", 1)[1] for call in typed] == limits


def test_the_sleep_between_polls_ends_at_the_cap(
    fake_docker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        raise StopIteration

    monkeypatch.setattr(arms, "sleep", sleep)
    write_answers(fake_docker, ("gh issue view 5", "", 0), ("yesmerge inbox --json", inbox(), 0))
    left = timedelta(seconds=30)
    handover = Handover(arm="yesmerge", block=0, item="T01", issue=5, at=datetime.now(UTC) - steps.STEP_CAP + left)

    with pytest.raises(StopIteration):
        arms.work(a_step(a_trajectory("yesmerge", tmp_path / "folder"), handover), ITEM)

    (seconds,) = slept
    assert 0 < seconds <= left.total_seconds()


class AnswerCase(NamedTuple):
    """An item of the inbox, the PR of its row, the answer key of the item's task, and the answer that
    the scripted human types."""

    item: tuple[str, str, int | None]
    row_pr: int | None
    issue: int | None
    answer: str | None
    key: str | None = None


#: The answer key of the tests.
KEY = "Keep GET /version as it is."


@pytest.mark.parametrize(
    "case",
    [
        AnswerCase(("waiting", "Approve the spec", 4), None, 5, "yes, approve PR #4 and deliver it"),
        AnswerCase(("waiting", "Decide a demoted PR", 4), None, 5, "yes, approve PR #4 and deliver it"),
        AnswerCase(("decision", "Decide", None), 8, 5, "PR #8: Pick a name. Take your recommended option."),
        AnswerCase(("decision", "Decide", None), None, 5, "issue #5: Pick a name. Take your recommended option."),
        AnswerCase(
            ("decision", "Decide", None), None, None, "branch backlog/5: Pick a name. Take your recommended option."
        ),
        AnswerCase(("stalled", "Look — nobody is driving it", 4), None, 5, None),
        AnswerCase(("answered", "Look — you answered it in another session", None), None, 5, None),
        AnswerCase(("waiting", "Approve the spec", 4), None, 5, f"yes, approve PR #4 and deliver it. {KEY}", KEY),
        AnswerCase(
            ("waiting", "Approve the spec", 4),
            None,
            5,
            "yes, approve PR #4 and deliver it. Keep it. Ask me.",
            "Keep it.\n  Ask me.",
        ),
        AnswerCase(("waiting", "Approve the implementation", 4), None, 5, "yes, approve PR #4 and deliver it", KEY),
        AnswerCase(("waiting", "Decide a demoted PR", 4), None, 5, "yes, approve PR #4 and deliver it", KEY),
        AnswerCase(
            ("decision", "Decide", None), None, 5, f"issue #5: Pick a name. Take your recommended option. {KEY}", KEY
        ),
    ],
)
def test_the_answer_of_each_kind_of_item(case: AnswerCase) -> None:
    kind, ask, pr = case.item
    item = human._Item(kind=kind, ask=ask, branch="backlog/5", pr=pr, waiting_since=NOW, text="Pick a\nname.")  # pyright: ignore[reportPrivateUsage]
    row = human._Row(branch="backlog/5", issue=case.issue, pr=case.row_pr)  # pyright: ignore[reportPrivateUsage]

    assert human._answer_of(row, item, case.key) == case.answer  # pyright: ignore[reportPrivateUsage]


class SessionAnswerCase(NamedTuple):
    """What the first turn of a session printed, and the answer that the scripted human types."""

    printed: str
    answer: str


@pytest.mark.parametrize(
    "case",
    [
        SessionAnswerCase(
            "Shall I add a test?", f"{KEY} Take your recommended option, and go on until the change is delivered."
        ),
        SessionAnswerCase("Built it.\nSTOP: spend", "Yes, go on."),
    ],
    ids=["early end", "stop line"],
)
def test_a_session_gets_the_answer_key_at_an_early_end_and_not_after_a_stop_line(
    fake_docker: Path, tmp_path: Path, case: SessionAnswerCase
) -> None:
    log = write_answers(
        fake_docker, ("--resume", result_line("Delivered."), 0), ("--session-id", result_line(case.printed), 0)
    )
    handover = Handover(arm="bare", block=0, item="T02", session_id=str(SESSIONS[0]), head="c0ffee", at=NOW)
    step = a_step(a_trajectory("bare", tmp_path / "folder"), handover)
    conversation = human.Conversation(steps.SessionTurns(step, steps.new_session(str(SESSIONS[0]))), KEY)

    reached = conversation.until("the prompt", human.Goal(arms.DELIVERED_WORDS, lambda turn: "Delivered." in turn))

    assert reached
    assert launches(log)[1].endswith(f"-- {shlex.quote(case.answer)}")
    assert [stop.words for stop in step.progress.stops] == [case.answer]


def user_line(content: object, at: datetime, *, meta: bool = False) -> str:
    """A transcript line of a message that a session took, whose content is `content`."""
    line = {"type": "user", "uuid": str(content), "timestamp": at.isoformat(), "isMeta": meta}
    return json.dumps({**line, "message": {"content": content}})


def test_a_stop_keeps_its_words_once_only_when_a_transcript_took_them_whole_after_the_hand_over(
    tmp_path: Path,
) -> None:
    session = tmp_path / "-home-yesmerge-test-repository" / f"{SESSIONS[0]}.jsonl"
    session.parent.mkdir()
    keyed = f"{KEY} Take your recommended option."
    lines = [
        user_line("Yes, go on.", NOW - timedelta(minutes=5)),
        user_line("Go on until the change is delivered.", NOW, meta=True),
        user_line(keyed, NOW),
        user_line(f"{keyed}\n<system-reminder>a notice</system-reminder>", NOW + timedelta(minutes=1)),
        user_line([{"type": "text", "text": "PR #9"}], NOW),
        json.dumps({"type": "assistant", "uuid": "a", "timestamp": NOW.isoformat(), "message": {"content": []}}),
    ]
    session.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    # The CLI copies the transcript of a session that moves to a worktree, so each message stands twice.
    copy = tmp_path / "-home-yesmerge-test-repository-worktree" / session.name
    copy.parent.mkdir()
    shutil.copy(session, copy)
    # The usual answer to an early end is a part of the keyed answer. The second keyed answer, the
    # third stop of its words, never went in.
    asked = ["Yes, go on.", "Go on until the change is delivered.", keyed, "PR #9", "Take your recommended option."]
    stops = [Stop(kind="question", named="a question", at=NOW, words=words) for words in [*asked, keyed, keyed]]

    typed = human.typed_stops([*stops, Stop(kind="risk", named="spend", at=NOW)], tmp_path, NOW)

    assert [stop.words for stop in typed] == [None, None, keyed, "PR #9", None, keyed, None, None]


def sign_ins_archive() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        entry = tarfile.TarInfo(".codex/auth.json")
        entry.size = 2
        archive.addfile(entry, io.BytesIO(b"{}"))
    return buffer.getvalue()


def test_the_yesmerge_setup_writes_the_sign_ins_checks_the_reviewers_and_sets_the_project_up(
    fake_docker: Path, tmp_path: Path, sign_ins_file: Path
) -> None:
    sign_ins_file.write_bytes(sign_ins_archive())
    log = write_answers(fake_docker)

    arms.prepare(a_trajectory("yesmerge", tmp_path / "folder"))

    calls = logged_calls(log)
    assert base64.b64decode(calls[0]["stdin"]) == sign_ins_archive()
    assert "gnome-keyring-daemon --replace --unlock" in calls[0]["arguments"]
    assert [turn for turn in sign_ins.READY_TURNS if any(turn in call["arguments"] for call in calls)] == list(
        sign_ins.READY_TURNS
    )
    (setup,) = [call["arguments"] for call in calls if "yesmerge init ." in call["arguments"]]
    assert setup.index("yesmerge project add .") < setup.index("git push") < setup.index("yesmerge service install")
    (trust,) = [call for call in calls if "--trust-only" in call["arguments"]]
    assert trust["stdin"] == human.SCENARIO_DRIVER.read_text(encoding="utf-8")
    assert "--runner on --backlog on" in calls[-1]["arguments"]


class SignInCase(NamedTuple):
    """The archive of the sign-ins on the host, None for none, and the fault that the setup names."""

    archive: bytes | None
    fault: str


@pytest.mark.parametrize(
    "case", [SignInCase(None, "benchmark-sign-ins.tar is missing"), SignInCase(b"", "a reviewer is not ready")]
)
def test_the_yesmerge_setup_refuses_a_missing_sign_in_and_a_failed_reviewer_turn(
    fake_docker: Path, sign_ins_file: Path, case: SignInCase
) -> None:
    if case.archive is not None:
        sign_ins_file.write_bytes(case.archive)
    write_answers(fake_docker, ("agy --print", "Error: not signed in", 1))

    with pytest.raises(SignInError, match=case.fault):
        arms.prepare(a_trajectory("yesmerge", sign_ins_file.parent / "folder"))


@pytest.mark.usefixtures("driver_folders", "sign_ins_file")
def test_a_yesmerge_run_without_the_sign_ins_starts_no_container(
    fake_docker: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = write_answers(fake_docker)

    assert benchmark_main.main(["run", "--arm", "yesmerge", "--block", "0", "--roadmap", str(TOY_ROADMAP)]) == 1

    assert "benchmark-sign-ins.tar is missing: run `uv run python -m benchmark sign-in`" in capsys.readouterr().out
    assert not log.exists()


def test_a_test_run_with_the_claude_reviewer_alone_removes_the_other_reviewers_and_takes_no_sign_in(
    fake_docker: Path, tmp_path: Path
) -> None:
    log = write_answers(
        fake_docker,
        ("ls-remote", "c0ffee\trefs/heads/main", 0),
        ("gh issue list --state all", "[]", 0),
        ("yesmerge backlog file", '{"number": 5}', 0),
    )
    trajectory = dataclasses.replace(a_trajectory("yesmerge", tmp_path / "folder"), claude_alone=True)

    arms.check_needs("yesmerge", trajectory.roadmap, claude_alone=True)
    arms.prepare(trajectory)
    handover = arms.hand_over(trajectory, ITEM)

    calls = [call["arguments"] for call in logged_calls(log)]
    assert arms.REMOVE_OTHER_REVIEWERS in calls[0]
    assert not [call for call in calls if "gnome-keyring-daemon" in call or "codex exec" in call]
    assert any("--runner on --backlog on" in call for call in calls)
    assert (handover.claude_alone, trajectory.signed_in) == (True, False)


@pytest.mark.parametrize(
    ("arm", "flags", "refusal"),
    [
        ("bare", [], "--claude-alone is a test run of the arm yesmerge, not of bare"),
        ("yesmerge", ["--resume"], "--claude-alone starts a new test run: resume without it"),
    ],
    ids=["another arm", "a resume"],
)
@pytest.mark.usefixtures("driver_folders")
def test_a_test_run_with_the_claude_reviewer_alone_refuses_another_arm_and_a_resume(  # noqa: PLR0913 -- the fixtures and the three values of a case
    fake_docker: Path, capsys: pytest.CaptureFixture[str], arm: str, flags: list[str], refusal: str
) -> None:
    log = write_answers(fake_docker)

    arguments = ["run", "--arm", arm, "--block", "0", "--roadmap", str(TOY_ROADMAP), "--claude-alone", *flags]
    assert benchmark_main.main(arguments) == 1

    assert refusal in capsys.readouterr().out
    assert not log.exists()


def test_the_yesmerge_setup_refuses_a_roadmap_without_checks(tmp_path: Path) -> None:
    trajectory = a_trajectory("yesmerge", tmp_path / "folder")
    without = dataclasses.replace(trajectory, roadmap=trajectory.roadmap.model_copy(update={"checks": None}))

    with pytest.raises(RunError, match="gives no \\[checks\\]"):
        arms.prepare(without)


def test_the_keys_of_the_setup_make_a_valid_yesmerge_toml_from_the_template(tmp_path: Path) -> None:
    template = (Path(__file__).parents[1] / "src/yesmerge/project/templates/yesmerge.toml").read_text(encoding="utf-8")
    assert sum(line.startswith(arms.APPROVE_EVERY_PR) for line in template.splitlines()) == 1
    changed = [
        arms.APPROVE_ONLY_TIER_HUMAN if line.startswith(arms.APPROVE_EVERY_PR) else line
        for line in template.splitlines()
    ]
    checks = Checks(
        precommit="none",
        tests='python3 -m unittest -k "a b"',
        coverage="none",
        test_paths=("**/test_*.py", "**/tests.py"),
    )
    test_paths = f"test_paths = {json.dumps(list(checks.test_paths))}"
    assert test_paths in arms._test_paths_line(checks)  # pyright: ignore[reportPrivateUsage]
    changed = [f"[project]\n{test_paths}" if line == "[project]" else line for line in changed]
    (tmp_path / ".git").mkdir()
    (tmp_path / "yesmerge.toml").write_text("\n".join(changed) + arms._project_keys(checks), encoding="utf-8")  # pyright: ignore[reportPrivateUsage]

    config = strict_project_config(tmp_path)

    assert config.project.test_paths == ["**/test_*.py", "**/tests.py"]
    assert config.complexity is not None
    assert config.complexity.complexipy == "uvx complexipy@7.0.1"
    assert config.tiers.approve_every_pr is False
    assert config.checks is not None
    assert config.checks.tests == 'python3 -m unittest -k "a b"'
    assert config.deliver.deploy is not None
    assert config.deliver.deploy.run == "./deploy"


def test_a_roadmap_without_test_paths_writes_no_test_paths_line() -> None:
    assert arms._test_paths_line(Checks(precommit="none", tests="t", coverage="none")) == ""  # pyright: ignore[reportPrivateUsage]


def test_the_sign_in_command_checks_the_sign_ins_and_then_keeps_them(fake_docker: Path, sign_ins_file: Path) -> None:
    archive = base64.b64encode(sign_ins_archive()).decode()
    log = write_answers(fake_docker, ("8000/tcp", "127.0.0.1:1234", 0), ("tar -c", archive, 0))

    assert benchmark_main.main(["sign-in"]) == 0

    calls = [call["arguments"] for call in logged_calls(log)]
    (signed_in,) = [call for call in calls if "--tty" in call]
    assert sign_ins.SIGN_IN in signed_in
    assert sign_ins_file.read_bytes() == sign_ins_archive()
    assert sys.platform == "win32" or oct(sign_ins_file.stat().st_mode & 0o777) == oct(sign_ins.SIGN_INS_MODE)
    ready = [index for index, call in enumerate(calls) if any(turn in call for turn in sign_ins.READY_TURNS)]
    (kept,) = [index for index, call in enumerate(calls) if "tar -c" in call]
    # The save comes after the turns, so that the archive keeps each token that a turn replaced.
    assert len(ready) == len(sign_ins.READY_TURNS) and max(ready) < kept
    assert calls[-1].startswith("rm --force benchmark-sign-in-")


@pytest.mark.parametrize(
    "option", [(("--answer", "yes, approve PR #9"), "answer"), (("--trust-only",), "trust_the_checkout")]
)
def test_the_scenario_driver_runs_one_part_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, option: tuple[tuple[str, ...], str]
) -> None:
    words, called = option
    ran: list[str] = []

    def part(name: str) -> Callable[..., bool]:
        def ran_part(*_: object) -> bool:
            ran.append(name)
            return True

        return ran_part

    for name in ("answer", "trust_the_checkout", "read_json"):
        monkeypatch.setattr(scenario_driver, name, part(name))

    assert scenario_driver.main([str(tmp_path), *words]) == 0

    assert ran == [called]


#: The seconds that the help of the scenario driver may take, so that a failed write ends the test.
HELP_SECONDS = 60


def test_the_scenario_driver_runs_from_its_input_as_the_container_runs_it(tmp_path: Path) -> None:
    # The driver holds "❯", which the code page of Windows cannot encode, so the input is UTF-8, as
    # in the container.
    script = human.SCENARIO_DRIVER.read_text(encoding="utf-8")

    done = subprocess.run(
        [sys.executable, "-I", "-", str(tmp_path), "--help"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=HELP_SECONDS,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert "--answer MESSAGE" in done.stdout


def transcript_line(session: str, at: str) -> str:
    usage = {"input_tokens": 1, "output_tokens": 2, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    message: dict[str, object] = {"model": "claude-opus-5-5", "id": session + at, "content": [], "usage": usage}
    return json.dumps({"type": "assistant", "uuid": session + at, "timestamp": at, "message": message}) + "\n"


# The window of 9:00 to 10:00 holds both responses of `worker` and the later response of `answer`.
@pytest.mark.parametrize(("sessions", "output"), [(None, 6), (("worker",), 4), (("answer",), 4)])
def test_the_tokens_of_a_step_count_its_sessions_or_every_session_of_its_time(
    tmp_path: Path, sessions: tuple[str, ...] | None, output: int
) -> None:
    folder = tmp_path / "-home-yesmerge-test-repository"
    folder.mkdir()
    times = {
        "worker": ("2027-01-04T09:10:00Z", "2027-01-04T09:20:00Z"),
        "answer": ("2027-01-04T08:00:00Z", "2027-01-04T09:30:00Z"),
    }
    for session, at in times.items():
        (folder / f"{session}.jsonl").write_text(
            "".join(transcript_line(session, time) for time in at), encoding="utf-8"
        )
    start, end = datetime(2027, 1, 4, 9, tzinfo=UTC), datetime(2027, 1, 4, 10, tzinfo=UTC)

    tokens = run.step_tokens(tmp_path, sessions, start, end)

    assert tokens["claude-opus-5-5"].output == output


def test_the_step_record_of_a_yesmerge_item_adds_the_tokens_of_its_codex_and_gemini_reviews(
    fake_docker: Path, tmp_path: Path
) -> None:
    usage = {"gpt-6.1-sol": {"input": 5, "output": 6, "cache_read": 7}}
    log = write_answers(fake_docker, ("yesmerge sql --readonly", f"session_id\tusage\ncodex-1\t{json.dumps(usage)}", 0))
    trajectory = a_trajectory("yesmerge", tmp_path / "folder")
    handover = Handover(arm="yesmerge", block=0, item="T01", issue=5, at=NOW)
    # The worker's session, whose transcript the fake Docker then copies out with the step's transcripts.
    trajectory.run(f"claude --resume {SESSIONS[0]}")

    run._record(a_step(trajectory, handover, steps.Progress(saved_at=NOW, delivered=True)), ITEM)  # pyright: ignore[reportPrivateUsage]

    (record,) = [record for record in trajectory.records() if isinstance(record, StepRecord)]
    assert record.tokens["gpt-6.1-sol"] == TokenCounts(input=5, output=6, cache_read=7)
    assert record.tokens["claude-opus-5-5"].output == 2 * USAGE["output_tokens"]
    (read,) = [call["arguments"] for call in logged_calls(log) if "yesmerge sql" in call["arguments"]]
    assert utc_text(NOW) in read


def test_the_token_window_of_a_yesmerge_step_starts_at_the_end_of_the_step_before(
    fake_docker: Path, tmp_path: Path
) -> None:
    log = write_answers(fake_docker, ("yesmerge sql --readonly", "session_id\tusage", 0))
    trajectory = a_trajectory("yesmerge", tmp_path / "folder")
    before = NOW - timedelta(minutes=10)
    trajectory.write(
        StepRecord(
            arm="yesmerge",
            block=0,
            item="T00",
            task="T00",
            stops=(),
            waits=(),
            tokens={},
            start=before,
            end=before,
            delivered=True,
        )
    )
    handover = Handover(arm="yesmerge", block=0, item="T01", issue=5, at=NOW)
    # A response of a Claude session during the checkpoint between the two steps.
    fake_docker.with_name("state.json").write_text(
        json.dumps({str(SESSIONS[0]): (before + timedelta(minutes=5)).isoformat()}), encoding="utf-8"
    )
    trajectory.run(f"claude --resume {SESSIONS[0]}")

    run._record(a_step(trajectory, handover, steps.Progress(saved_at=NOW, delivered=True)), ITEM)  # pyright: ignore[reportPrivateUsage]

    (read,) = [call["arguments"] for call in logged_calls(log) if "yesmerge sql" in call["arguments"]]
    assert utc_text(before) in read
    assert utc_text(NOW) not in read
    (record,) = [record for record in trajectory.records() if isinstance(record, StepRecord) and record.item == "T01"]
    assert record.start == NOW
    assert record.tokens["claude-opus-5-5"].output == 2 * USAGE["output_tokens"]
