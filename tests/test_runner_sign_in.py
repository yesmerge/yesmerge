"""`yesmerge runner pass` with a runner's worker that failed on its sign-in token: the CRITICAL line of
the runner's error log, the launch block of the cause `sign_in`, the sign-in check of the later passes,
and the end of the block once a sign-in passes. `runner_pass_scene` holds the scene."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import MakeRepository, change_settings, write_transcript
from runner_error_lines import runner_error_fields
from runner_pass_scene import SCENE_FIXTURES, Scene, a_worker_resting_on_pr_9, add_checkout, passed

from yesmerge import workers
from yesmerge.cli import main, runner_pass
from yesmerge.cli.board_facts import SeenProcesses
from yesmerge.cli.gate import GateRun
from yesmerge.cli.runner import SIGN_IN_BLOCK
from yesmerge.domain.runner import WORKER_SIGNED_OUT
from yesmerge.models import YesMergeError
from yesmerge.models.board import BoardFacts
from yesmerge.origins import agent_clis
from yesmerge.origins.agent_clis import CLAUDE_CLI, AgentCli, StepLine
from yesmerge.origins.transcripts import SYNTHETIC_MODEL
from yesmerge.store.usage import open_launch_block

pytestmark = pytest.mark.usefixtures(*SCENE_FIXTURES)

#: When the block of the last test opened.
T0 = datetime(2026, 11, 21, 5, 0, tzinfo=UTC)

#: The text that Claude Code wrote on 2026-11-21 for a model call with a revoked token.
REVOKED_TOKEN = "Failed to authenticate. API Error: 401 OAuth access token is invalid."
#: The text that Claude Code wrote on 2026-11-14 for a model call that Cloudflare blocked.
CLOUDFLARE_BLOCKED = "Failed to authenticate. API Error: 403 Attention Required! | Cloudflare"
#: Under the idle stop, so that the pass keeps the worker of #9 and its open lease.
RESTED = timedelta(minutes=10)
PASSED_CHECK = (
    "the sign-in check of the workers passed, so the pass stopped the background host of the Claude CLI, "
    "and the launches go on"
)
FAILED_SIGN_IN = StepLine(level="ERROR", message="the headless prompt of claude exited 1", output=REVOKED_TOKEN)


def fail_the_call(scene: Scene, session: str, text: str) -> None:
    """The session's newest record: the record that the CLI writes for a model call that the API
    refused with `authentication_failed`, `RESTED` before now."""
    at = datetime.now(UTC) - RESTED
    message = {
        "id": f"m-{session}-failed",
        "model": SYNTHETIC_MODEL,
        "content": [{"type": "text", "text": text}],
        "usage": {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
    }
    record = {
        "type": "assistant",
        "uuid": f"u-{session}-failed",
        "timestamp": at.isoformat(),
        "message": message,
        "error": "authentication_failed",
        "isApiErrorMessage": True,
        "sessionId": session,
        "cwd": "/src/widget",
    }
    write_transcript(scene.claude_home, session, [json.dumps(record)])


class FakeSignIn:
    """The sign-in check, which fails until `passes`, and the environment and the settings of each
    call."""

    def __init__(self) -> None:
        self.passes = False
        self.environments: list[Mapping[str, str] | None] = []
        self.settings: list[dict[str, object]] = []

    def __call__(self, cli: AgentCli, environment: Mapping[str, str] | None = None) -> StepLine | None:
        *prompt, option, settings = cli.prompt
        assert (tuple(prompt), option) == (CLAUDE_CLI.prompt, "--settings")
        self.environments.append(environment)
        self.settings.append(json.loads(Path(settings).read_text(encoding="utf-8")))
        return None if self.passes else FAILED_SIGN_IN


@pytest.fixture
def sign_in(monkeypatch: pytest.MonkeyPatch) -> FakeSignIn:
    fake = FakeSignIn()
    monkeypatch.setattr(agent_clis, "sign_in", fake)
    return fake


def sign_in_blocks(scene: Scene) -> list[tuple[object, ...]]:
    return scene.database.execute(
        "SELECT reason, ended_at IS NULL FROM launch_blocks WHERE cause = 'sign_in' ORDER BY id"
    ).fetchall()


def critical_lines() -> list[dict[str, object]]:
    return [line for line in runner_error_fields() if line["level"] == "CRITICAL"]


def test_a_worker_that_failed_on_its_sign_in_token_holds_back_every_launch_until_a_sign_in_passes(
    scene: Scene, capsys: pytest.CaptureFixture[str], sign_in: FakeSignIn
) -> None:
    """Pass 1 finds the failed worker, logs the one CRITICAL line, and opens the block. Pass 2 runs the
    sign-in check, which fails, and keeps the block. Pass 3 runs the check, which passes, stops the
    background host of the Claude CLI, ends the block and launches. Pass 4 leaves the old failure alone,
    since it came before the end of the block."""
    (scene.checkout / "project.env").write_text("PROJECT_ONLY_VARIABLE=from-the-project-file\n")
    with (scene.checkout / "yesmerge.toml").open("a") as config:
        config.write('environment_file = "project.env"\n')
    a_worker_resting_on_pr_9(scene, RESTED)
    fail_the_call(scene, "worker-9", REVOKED_TOKEN)
    scene.open_pull_requests("feature")
    reason = f"the worker of hotfix failed on its sign-in token: {REVOKED_TOKEN}"

    lines = passed(capsys)
    assert f"hotfix: holds back every launch until a sign-in passes: {reason}" in lines
    assert any(line.startswith("feature: skipped: waits for a sign-in: ") for line in lines)
    assert critical_lines() == [
        {"level": "CRITICAL", "project": None, "error": WORKER_SIGNED_OUT, "branch": "hotfix", "session_id": "worker-9"}
    ]
    assert sign_in_blocks(scene) == [(reason, 1)]
    assert sign_in.environments == []

    lines = passed(capsys)
    assert (
        f"the pass: the sign-in check of the workers failed, so the pass launches nothing: {FAILED_SIGN_IN.message}"
        in lines
    )
    assert len(sign_in.environments) == 1
    assert sign_in.environments[0] is not None
    assert "PROJECT_ONLY_VARIABLE" not in sign_in.environments[0]
    (settings,) = sign_in.settings
    shipped = json.loads(workers.SETTINGS_FILE.read_text())
    assert settings == shipped | {"env": shipped["env"] | {"PROJECT_ONLY_VARIABLE": "from-the-project-file"}}
    assert scene.claude.started == []
    assert scene.claude.host_stops == 0
    assert sign_in_blocks(scene) == [(reason, 1)]

    sign_in.passes = True
    lines = passed(capsys)
    assert f"the pass: {PASSED_CHECK}" in lines
    assert any(line.startswith("feature: launched worker ") for line in lines)
    assert scene.claude.host_stops == 1
    assert sign_in_blocks(scene) == [(reason, 0)]

    passed(capsys)
    assert sign_in_blocks(scene) == [(reason, 0)]
    assert len(critical_lines()) == 1
    assert len(sign_in.environments) == 2
    assert scene.claude.host_stops == 1


def test_a_failed_stop_of_the_background_host_keeps_the_block_open(  # noqa: PLR0913 - pytest fixtures; one fixture that holds them is the rejected alternative, used by no other test
    scene: Scene,
    capsys: pytest.CaptureFixture[str],
    sign_in: FakeSignIn,
    tmp_path: Path,
    make_repository: MakeRepository,
) -> None:
    """A passed sign-in check whose host stop fails launches nothing, and the second project of the pass
    runs no second check, no second stop and logs no second line. The next pass stops the host."""
    open_launch_block(scene.database, SIGN_IN_BLOCK, "the worker of hotfix failed on its sign-in token", T0)
    add_checkout(tmp_path, make_repository, "acme/second", "")
    change_settings("acme/second", {"runner_enabled": True})
    scene.open_pull_requests("feature")
    sign_in.passes = True
    scene.claude.host_stop_fails = True
    stop_error = "`claude daemon stop --any --keep-workers` exited 1: control socket unreachable"

    lines = passed(capsys)
    assert f"the pass: the stop of the background host failed, so the pass launches nothing: {stop_error}" in lines
    assert any(line.startswith("feature: skipped: ") for line in lines)
    assert scene.claude.started == []
    assert (len(sign_in.environments), scene.claude.host_stops) == (1, 1)
    assert sign_in_blocks(scene) == [("the worker of hotfix failed on its sign-in token", 1)]
    assert [(line["project"], line["error"]) for line in runner_error_fields()] == [
        (None, f"the stop of the Claude CLI's background host failed: {stop_error}")
    ]

    scene.claude.host_stop_fails = False
    lines = passed(capsys)
    assert f"the pass: {PASSED_CHECK}" in lines
    assert any(line.startswith("feature: launched worker ") for line in lines)
    assert scene.claude.host_stops == 2


def test_a_worker_whose_call_cloudflare_blocked_holds_back_no_launch(
    scene: Scene, capsys: pytest.CaptureFixture[str], sign_in: FakeSignIn
) -> None:
    """The CLI gives a request that Cloudflare blocked the same kind of error as a failed sign-in."""
    a_worker_resting_on_pr_9(scene, RESTED)
    fail_the_call(scene, "worker-9", CLOUDFLARE_BLOCKED)
    scene.open_pull_requests("feature")

    lines = passed(capsys)
    assert any(line.startswith("feature: launched worker ") for line in lines)
    assert sign_in_blocks(scene) == []
    assert critical_lines() == []
    assert sign_in.environments == []


def test_a_pass_whose_project_fails_before_the_sign_in_check_keeps_the_block_open(
    scene: Scene, sign_in: FakeSignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a passed sign-in check ends the block, also when the board of every project cannot be read."""
    open_launch_block(scene.database, SIGN_IN_BLOCK, "the worker of hotfix failed on its sign-in token", T0)

    def unreadable_board(run: GateRun, seen: SeenProcesses) -> BoardFacts:
        raise YesMergeError("`gh pr list` exited 1: HTTP 502")

    monkeypatch.setattr(runner_pass, "board_facts", unreadable_board)
    assert main(["runner", "pass"]) == 1
    assert sign_in.environments == []
    assert sign_in_blocks(scene) == [("the worker of hotfix failed on its sign-in token", 1)]
