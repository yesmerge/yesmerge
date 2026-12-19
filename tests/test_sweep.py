"""The sweep, the first step of `yesmerge runner pass`, when the sweep fails: the pass prints and
logs the failure and goes on. `runner_pass_scene` holds the scene."""

from pathlib import Path

import pytest
from conftest import MakeRepository, change_settings
from runner_error_lines import runner_error_fields, runner_errors
from runner_pass_scene import PASS_LINE, SCENE_FIXTURES, Scene, add_checkout

from yesmerge.cli import main

pytestmark = pytest.mark.usefixtures(*SCENE_FIXTURES)


def test_a_pass_that_cannot_reach_github_logs_one_fixed_line_with_the_command_and_its_error(  # noqa: PLR0913
    scene: Scene, tmp_path: Path, make_repository: MakeRepository, capsys: pytest.CaptureFixture[str]
) -> None:
    add_checkout(tmp_path, make_repository, "acme/second", "")
    change_settings("acme/second", {"runner_enabled": True})
    scene.github.unreachable |= {"acme/widget", "acme/second"}
    capsys.readouterr()
    main(["runner", "pass"])
    err = capsys.readouterr().err
    assert "yesmerge: acme/second: the sweep failed on acme/second: `gh api graphql` exited 1" in err
    assert not [line for line in err.splitlines() if line.startswith("the ")]
    assert runner_error_fields() == [
        {
            "project": None,
            "error": "GitHub cannot be reached",
            "level": "WARNING",
            "command": "gh api graphql",
            "command_error": "exited 1: error connecting to api.github.com",
        }
    ]


def test_a_sweep_whose_session_list_times_out_is_printed_and_logged_and_the_pass_goes_on(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    scene.lease("feature/1", "worker-1", "runner", ended=False)
    scene.claude.list_seconds = 60.0
    capsys.readouterr()
    assert main(["runner", "pass"]) == 1
    out, err = capsys.readouterr()
    session_list_timeout_error = "`claude agents --json` did not finish within 30.0 s"
    lines = [match[1] for line in out.splitlines() if (match := PASS_LINE.match(line))]
    assert lines[0] == f"the sweep: failed: {session_list_timeout_error}"
    assert "the pass: acme/widget" in lines
    assert not [line for line in err.splitlines() if not line.startswith("yesmerge: acme/widget: ")]
    assert f"yesmerge: acme/widget: {session_list_timeout_error}" in err
    assert runner_errors() == [(None, f"the sweep failed: {session_list_timeout_error}", "ERROR")]
    assert scene.leases() == [("feature/1", "worker-1", "runner", None)]
