"""The tests of `yesmerge runner pass` while the connection check answers offline. They cover the
steps that the pass skips and runs, and the launch block of the cause `offline` until the first
online pass ends it. `runner_pass_scene` holds the scene."""

import json
import re
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import FakeDesktop, FakeProbe, MakeRepository, change_settings
from runner_error_lines import runner_errors
from runner_pass_scene import PASS_LINE, SCENE_FIXTURES, Scene, add_checkout, printed

from yesmerge.cli import main, runner_pass
from yesmerge.cli.error_log import GITHUB_SIGNED_OUT
from yesmerge.cli.service import RUNNER_LABEL
from yesmerge.cli.watchdog import HEARTBEAT_FILE_NAME
from yesmerge.config import MachineConfig
from yesmerge.domain.display import local_time
from yesmerge.models import YesMergeError
from yesmerge.models.github import OpenPullRequests
from yesmerge.origins import github
from yesmerge.origins.launchd import SERVICE_NAME_VARIABLE

pytestmark = pytest.mark.usefixtures(*SCENE_FIXTURES)

#: The DNS failure of a Mac without the internet, as macOS gives it.
NO_SUCH_HOST = socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided, or not known")
#: The line of each offline pass.
OFFLINE_LINE = "the pass: offline, network steps skipped"
#: The name of the step that printed a line of a pass.
STEP = re.compile(r"^\d\d:\d\d ([^:]+): ")


def no_job_check(now: datetime, timeout: float) -> str:
    """The job check of a pass of the runner job, which these tests leave out."""
    return ""


def write_a_fresh_rollout(sessions: Path, at: datetime) -> None:
    """A Codex rollout, modified now, whose one `token_count` line was written at `at`, with the
    `rate_limits` that Codex 0.146.0 writes."""
    five_hours = {"used_percent": 36.0, "window_minutes": 300, "resets_at": int((at + timedelta(hours=2)).timestamp())}
    week = {"used_percent": 92.0, "window_minutes": 10080, "resets_at": int((at + timedelta(days=3)).timestamp())}
    limits: dict[str, object] = {"limit_id": "codex", "primary": five_hours, "secondary": week}
    line = {"timestamp": at.isoformat(), "type": "event_msg", "payload": {"type": "token_count", "rate_limits": limits}}
    path = sessions / f"{at:%Y/%m/%d}" / f"rollout-{at:%Y-%m-%dT%H-%M-%S}-offline.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(line) + "\n")


def usage_rows(scene: Scene) -> list[tuple[object, ...]]:
    return scene.database.execute("SELECT vendor, at, failed, kind FROM usage_samples ORDER BY at, vendor").fetchall()


def offline_blocks(scene: Scene) -> list[tuple[object, ...]]:
    return scene.database.execute(
        "SELECT reason, started_at, ended_at IS NULL FROM launch_blocks WHERE cause = 'offline' ORDER BY id"
    ).fetchall()


def test_an_offline_pass_runs_only_its_local_steps_holds_the_offline_block_and_writes_the_heartbeat(  # noqa: PLR0913 -- six fixtures, which a model would only rename
    scene: Scene,
    probe: FakeProbe,
    codex_sessions_root: Path,
    temporary_state: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene.open_pull_requests("feature/1")
    monkeypatch.setenv(SERVICE_NAME_VARIABLE, RUNNER_LABEL)
    monkeypatch.setattr(runner_pass, "check_the_jobs", no_job_check)
    before = usage_rows(scene)
    probe.answer = NO_SUCH_HOST
    write_a_fresh_rollout(codex_sessions_root, datetime.now(UTC) - timedelta(minutes=1))
    started = datetime.now(UTC)
    lines = printed(capsys)
    assert [match[1] for line in lines if (match := PASS_LINE.match(line))][0] == OFFLINE_LINE
    assert list(dict.fromkeys(match[1] for line in lines if (match := STEP.match(line)))) == [
        "the pass",
        "the tailer",
        "the job check",
        "the footprint log",
        "the cache prune",
    ]
    assert scene.github.calls == []
    assert scene.claude.started == []
    rows = usage_rows(scene)
    assert [row for row in rows if row[0] != "codex"] == before
    assert [row for row in rows if row[0] == "codex"] == []
    [(reason, started_at, still_open)] = offline_blocks(scene)
    assert still_open
    assert started <= datetime.fromisoformat(str(started_at)) <= datetime.now(UTC)
    assert reason == (
        f"offline since {local_time(datetime.fromisoformat(str(started_at)))}, the pass skips its network steps"
    )
    assert runner_errors() == []
    ended, _took = (temporary_state.parent / HEARTBEAT_FILE_NAME).read_text().splitlines()
    assert started <= datetime.fromisoformat(ended) <= datetime.now(UTC)
    assert len(probe.requests) == 1

    printed(capsys)
    assert offline_blocks(scene) == [(reason, started_at, 1)]
    probe.answer = 204
    lines = [match[1] for line in printed(capsys) if (match := PASS_LINE.match(line))]
    assert OFFLINE_LINE not in lines
    assert "feature/1: launched worker 00000001 in lease 1" in lines
    [(_reason, _started, still_open)] = offline_blocks(scene)
    assert not still_open


def test_an_offline_pass_keeps_the_row_of_the_sign_out_notice_so_the_same_sign_out_sends_no_second_notice(  # noqa: PLR0913 -- five fixtures, which a model would only rename
    scene: Scene,
    probe: FakeProbe,
    tmp_path: Path,
    make_repository: MakeRepository,
    fake_desktop: FakeDesktop,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    add_checkout(tmp_path, make_repository, MachineConfig().supervisor.home_repository, "")
    change_settings(MachineConfig().supervisor.home_repository, {"runner_enabled": True})

    def signed_out(repo: str, timeout: float) -> OpenPullRequests:
        raise YesMergeError("`gh api graphql` exited 4: To get started with GitHub CLI, please run:  gh auth login")

    monkeypatch.setattr(github, "open_pull_requests", signed_out)
    main(["runner", "pass"])
    assert fake_desktop.banners == [GITHUB_SIGNED_OUT]
    probe.answer = NO_SUCH_HOST
    main(["runner", "pass"])
    probe.answer = 204
    main(["runner", "pass"])
    assert fake_desktop.banners == [GITHUB_SIGNED_OUT]


def test_an_offline_dry_run_prints_the_offline_line_passes_no_project_and_opens_no_block(
    scene: Scene, probe: FakeProbe, capsys: pytest.CaptureFixture[str]
) -> None:
    scene.open_pull_requests("feature/1")
    probe.answer = TimeoutError("timed out")
    lines = [match[1] for line in printed(capsys, "--dry-run") if (match := PASS_LINE.match(line))]
    assert lines == [OFFLINE_LINE]
    assert scene.github.calls == []
    assert offline_blocks(scene) == []
