"""`yesmerge health agent-cli-upgrades --since <time>` and `yesmerge health agent-cli-sign-ins --since
<time>`, the two `command` sources of yesmerge's own `[health]` section that check the agent CLIs once
a day. Fakes stand in for the CLIs, for `lsof`, for the PATH, and `conftest.py` fakes the page of the connection check."""

import json
import socket
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
from conftest import FakeProbe

from yesmerge.cli import agent_cli_source, main
from yesmerge.models import YesMergeError
from yesmerge.origins import agent_clis, processes
from yesmerge.origins.command import DETACHED_EXIT_LINE
from yesmerge.origins.log_sources import COMMAND_TIMEOUT_SECONDS
from yesmerge.store.logs import log_folder
from yesmerge.store.tool_runs import RunPurpose

#: What `claude -p` printed on its standard output on 2026-11-14, without a sign-in.
CLAUDE_WITHOUT_A_SIGN_IN = "Not logged in · Please run /login"
#: The longest headless prompt of 2026-11-14 in seconds, and how many times that time a step may take
#: on a loaded machine.
MEASURED_PROMPT_SECONDS = 10.0
LOAD_FACTOR = 3
#: The pid of each fake process that runs a CLI.
RUNNING_PIDS = {101, 102}
#: The reset of the usage limit in the answer of `AGY_AT_THE_USAGE_LIMIT`.
AGY_RESET = "Resets in 142h0m27s."
#: The standard output and the standard error of the prompt of `agy`, in the words of the answer of a
#: reviewer run on 2026-11-16, at the usage limit, which made `agy` exit 3.
AGY_AT_THE_USAGE_LIMIT = (
    '{"conversation_id":"48474014-b19b-4eb7-8ad1-6ffbbfc970b8","status":"ERROR","response":"",'
    f'"error":"Individual quota reached. Please upgrade your subscription. {AGY_RESET}",'
    '"usage":{"input_tokens":0,"output_tokens":0,"cache_read_tokens":0}}\n',
    f"error: Individual quota reached. Please upgrade your subscription. {AGY_RESET}\n"
    'AGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): Individual quota reached.","error_code":429}\n',
)
#: The standard output and the standard error of the prompt of `codex` at the usage limit on 2026-12-30,
#: without the lines of the header. Codex exited 1.
CODEX_AT_THE_USAGE_LIMIT = (
    "",
    "OpenAI Codex v0.180.0\n--------\nuser\nReply with exactly: OK\n"
    + (
        "ERROR: You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit "
        "https://chatgpt.com/settings/usage to purchase more credits or try again at 6:30 PM.\n"
    )
    * 2,
)
#: What the prompt of `codex` printed on its standard error on 2026-12-31, without a sign-in. Codex exited 1.
CODEX_WITHOUT_A_SIGN_IN = "Error: Not logged in. Run `codex login` or set CODEX_API_KEY.\n"
#: The answer of the prompt of `agy` that stopped with another error.
AGY_OTHER_ERROR = (
    '{"conversation_id":"","status":"ERROR","response":"","error":"The model is unavailable.",'
    '"usage":{"input_tokens":0,"output_tokens":0}}\n'
)
#: What each upgrade printed on 2026-12-28 when its connection timed out or was refused, or when its name
#: lookup failed. The first text comes from the daily check, and the others from runs without a network.
AGY_TIMEOUT = (
    "Error: failed to check for updates: failed to fetch manifest: Get "
    '"https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/darwin_arm64.json": '
    "context deadline exceeded (Client.Timeout exceeded while awaiting headers)\n"
)
AGY_REFUSED = (
    "Error: failed to check for updates: failed to fetch manifest: Get "
    '"https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/darwin_arm64.json": '
    "proxyconnect tcp: dial tcp 127.0.0.1:1: connect: connection refused\n"
)
CLAUDE_FAILURE = (
    "Error: Failed to install native update\nTelemetrySafeError: Failed to fetch version from "
    "https://downloads.claude.ai/claude-code-releases/latest after 3 attempt(s): {cause}\n"
    'Try running "claude doctor" for diagnostics\n'
)
CURL_TIMEOUT = "curl: (28) Connection timed out after 10002 milliseconds\n"
#: The text that curl prints for a connection that timed out, exit code 28, and for a refused one, exit
#: code 7.
CURL_NOT_CONNECTED = "Failed to connect to chatgpt.com port 443 after 75002 ms: Couldn't connect to server\n"
#: Lines of OpenAI's installer of Codex of 2026-12-28.
CODEX_NO_METADATA = (
    "Could not fetch GitHub release metadata for Codex latest. GitHub API may be unavailable or rate limited.\n"
)
CODEX_SECOND_SERVER = "WARNING: releases.openai.com is unavailable; falling back to GitHub Releases.\n"
CODEX_WRONG_CHECKSUM = "Downloaded Codex archive checksum did not match expected digest.\n"
#: The run of a fake upgrade that still runs at the step's timeout.
STILL_RUNS = "still runs"
#: The fake run of a command: its finished run, its failure, or `STILL_RUNS`.
type FakeRun = subprocess.CompletedProcess[str] | YesMergeError | str


@dataclass
class FakeClis:
    """The fake CLIs: the run of each command by its first two words, the commands that ran with their
    folders, None for an upgrade, and their timeouts, and the names of the files that a process
    holds open, such as the file of a CLI."""

    runs: Mapping[tuple[str, str], FakeRun]
    busy: set[str] = field(default_factory=set[str])
    ran: list[tuple[tuple[str, ...], Path | None, float]] = field(
        default_factory=list[tuple[tuple[str, ...], Path | None, float]]
    )
    environments: dict[tuple[str, ...], Mapping[str, str] | None] = field(
        default_factory=dict[tuple[str, ...], Mapping[str, str] | None]
    )

    def run_to_its_end(  # noqa: PLR0913 -- the fake takes the parameters of `run_to_its_end`
        self, command: Sequence[str], timeout: float, folder: Path, *, environment: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        assert folder.is_dir()
        self.ran.append((tuple(command), folder, timeout))
        self.environments[tuple(command)] = environment
        result = self.runs.get((command[0], command[1]), finished(0, ""))
        if isinstance(result, YesMergeError):
            raise result
        assert isinstance(result, subprocess.CompletedProcess)
        return result

    def start_detached(  # noqa: PLR0913 -- the fake takes the parameters of `start_detached`
        self, command: Sequence[str], folder: Path, output: Path, *, purpose: RunPurpose
    ) -> None:
        """Write the output of the command's run, and its exit line unless the run still runs."""
        assert folder.is_dir()
        assert purpose.name == f"the upgrade of {command[0] if command[0] != 'sh' else 'codex'}"
        self.ran.append((tuple(command), None, agent_clis.STEP_TIMEOUT_SECONDS))
        self.environments[tuple(command)] = None
        result = self.runs.get((command[0], command[1]), finished(0, ""))
        if isinstance(result, YesMergeError):
            raise result
        if isinstance(result, str):
            output.write_text("downloading\n", encoding="utf-8")
            return
        output.write_text(f"{result.stdout}{result.stderr}{DETACHED_EXIT_LINE} {result.returncode}\n", encoding="utf-8")

    def holders(self, file: Path, timeout: float) -> set[int]:
        return RUNNING_PIDS if file.name in self.busy else set()


def finished(status: int, stdout: str, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], status, stdout, stderr)


@pytest.fixture
def clis(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., FakeClis]:
    """Install fake CLIs whose programs lie in `tmp_path`, and return the maker of their runs."""

    def install(runs: Mapping[tuple[str, str], FakeRun], busy: set[str] | None = None) -> FakeClis:
        fake = FakeClis(runs, busy or set())
        monkeypatch.setattr(agent_clis, "run_to_its_end", fake.run_to_its_end)
        monkeypatch.setattr(agent_clis, "start_detached", fake.start_detached)
        monkeypatch.setattr(agent_clis, "_EXIT_CHECK_SECONDS", 0.01)
        monkeypatch.setattr(processes, "holders", fake.holders)
        monkeypatch.setattr(agent_clis, "program_on_path", partial(on_the_path, tmp_path))
        return fake

    return install


def on_the_path(folder: Path, name: str, path: str | None = None) -> str | None:
    """The program's file in `folder`, or None for the program `missing`."""
    return None if name == "missing" else str(folder / name)


def printed_lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, str]]:
    return [json.loads(text) for text in capsys.readouterr().out.splitlines()]


def a_day_ago() -> str:
    return (datetime.now(UTC) - timedelta(days=1, minutes=1)).isoformat()


def test_the_upgrades_upgrade_each_cli_and_wait_for_a_cli_whose_upgrade_replaces_the_file_that_a_process_runs(
    clis: Callable[..., FakeClis], capsys: pytest.CaptureFixture[str]
) -> None:
    fake = clis(
        {agent_clis.CODEX_UPGRADE[:2]: finished(1, "", "the release server answered 503\n")}, busy={"codex", "agy"}
    )
    assert main(["health", "agent-cli-upgrades", "--since", a_day_ago()]) == 0
    assert sorted(command for command, _folder, _timeout in fake.ran) == [
        ("claude", "update"),
        agent_clis.CODEX_UPGRADE,
    ]
    lines = printed_lines(capsys)
    assert [(line["level"], line["message"], line["service"]) for line in lines] == [
        ("ERROR", "the upgrade of codex failed", "agent-cli-upgrades"),
        ("WARNING", "the upgrade of agy waits for the next check, because 2 processes run it", "agent-cli-upgrades"),
        ("INFO", "the check ran on claude, codex, agy, and 2 of its steps did not pass", "agent-cli-upgrades"),
    ]
    assert lines[0]["text"] == (
        f"the upgrade of codex failed\n`{' '.join(agent_clis.CODEX_UPGRADE)}`\n"
        f"the release server answered 503\n{DETACHED_EXIT_LINE} 1"
    )
    assert list(log_folder().glob("agent-cli-upgrade-*")) == []


@pytest.mark.parametrize(
    "case",
    [
        ("agy", AGY_TIMEOUT, "WARNING"),
        ("agy", AGY_REFUSED, "ERROR"),
        ("agy", "", "ERROR"),
        ("claude", CLAUDE_FAILURE.format(cause="canceled"), "WARNING"),
        ("claude", CLAUDE_FAILURE.format(cause="getaddrinfo ENOTFOUND downloads.claude.ai"), "WARNING"),
        ("claude", CLAUDE_FAILURE.format(cause="connect ECONNREFUSED 127.0.0.1:1"), "ERROR"),
        ("claude", CLAUDE_FAILURE.format(cause="Request failed with status code 404"), "ERROR"),
        ("codex", "curl: (6) Could not resolve host: chatgpt.com\n", "WARNING"),
        ("codex", "curl: (18) transfer closed with 96 bytes remaining to read\n", "WARNING"),
        ("codex", f"curl: (28) {CURL_NOT_CONNECTED}", "WARNING"),
        ("codex", f"curl: (7) {CURL_NOT_CONNECTED}", "ERROR"),
        ("codex", CURL_TIMEOUT + CODEX_SECOND_SERVER + CURL_TIMEOUT + CODEX_NO_METADATA, "WARNING"),
        ("codex", CURL_TIMEOUT + CODEX_SECOND_SERVER + CODEX_WRONG_CHECKSUM, "ERROR"),
        ("codex", "curl: (22) The requested URL returned error: 403\n" + CODEX_NO_METADATA, "ERROR"),
    ],
)
def test_a_failed_upgrade_gets_warning_only_when_its_last_error_names_a_network_failure(
    clis: Callable[..., FakeClis], capsys: pytest.CaptureFixture[str], case: tuple[str, str, str]
) -> None:
    """An escape: a timeout of `agy update` on 2026-12-28 got ERROR and filed an issue, and the next
    update check of `agy` succeeded 6 minutes later."""
    cli, printed, level = case
    upgrade = next(agent.upgrade for agent in agent_clis.AGENT_CLIS if agent.name == cli)
    clis({upgrade[:2]: finished(1, "", printed)})
    assert main(["health", "agent-cli-upgrades", "--since", a_day_ago()]) == 0
    (line, _ran) = printed_lines(capsys)
    outcome = "failed on the network" if level == "WARNING" else "failed"
    assert (line["level"], line["message"]) == (level, f"the upgrade of {cli} {outcome}")
    assert printed.strip() in line["text"]


def test_an_upgrade_that_still_runs_at_the_step_s_timeout_runs_on_and_the_next_check_reports_its_failed_end(
    clis: Callable[..., FakeClis], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """On 2026-12-09, the check killed the downloads of Claude Code and Codex at
    the step's timeout, so each new version stayed for the next day's check, at the same download."""
    monkeypatch.setattr(agent_clis, "STEP_TIMEOUT_SECONDS", 0.05)
    clis({("claude", "update"): STILL_RUNS, agent_clis.CODEX_UPGRADE[:2]: STILL_RUNS})
    assert main(["health", "agent-cli-upgrades", "--since", a_day_ago()]) == 0
    assert [(line["level"], line["message"]) for line in printed_lines(capsys)[:-1]] == [
        ("WARNING", "the upgrade of claude still runs after 0 s, and the next check reads its end"),
        ("WARNING", "the upgrade of codex still runs after 0 s, and the next check reads its end"),
    ]
    codex_output = log_folder() / "agent-cli-upgrade-codex.log"
    assert codex_output.read_text() == "downloading\n"
    codex_output.write_text(f"downloading\nchecksum mismatch\n{DETACHED_EXIT_LINE} 1\n")
    (log_folder() / "agent-cli-upgrade-claude.log").write_text(f"downloading\n{DETACHED_EXIT_LINE} 0\n")
    fake = clis({})
    assert main(["health", "agent-cli-upgrades", "--since", a_day_ago()]) == 0
    assert [(line["level"], line["text"]) for line in printed_lines(capsys)[:-1]] == [
        (
            "ERROR",
            f"the upgrade of codex failed\n`{' '.join(agent_clis.CODEX_UPGRADE)}`\n"
            f"downloading\nchecksum mismatch\n{DETACHED_EXIT_LINE} 1",
        ),
    ]
    assert sorted(command for command, _folder, _timeout in fake.ran) == [("agy", "update"), ("claude", "update")]


def test_an_upgrade_of_an_earlier_check_that_still_runs_gets_error_and_no_second_upgrade(
    clis: Callable[..., FakeClis], capsys: pytest.CaptureFixture[str]
) -> None:
    output = log_folder() / "agent-cli-upgrade-codex.log"
    output.parent.mkdir(parents=True)
    output.write_text("downloading\n")
    fake = clis({}, busy={output.name})
    assert main(["health", "agent-cli-upgrades", "--since", a_day_ago()]) == 0
    assert sorted(command for command, _folder, _timeout in fake.ran) == [("agy", "update"), ("claude", "update")]
    (line, _ran) = printed_lines(capsys)
    assert (line["level"], line["text"]) == (
        "ERROR",
        f"the upgrade of codex of an earlier check still runs\na process of an earlier check still holds {output} open",
    )
    assert output.read_text() == "downloading\n"


def test_a_late_failure_that_removed_its_cli_names_its_own_cause_before_the_missing_program(
    clis: Callable[..., FakeClis], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, codex, agy = agent_clis.AGENT_CLIS
    missing = agy.model_copy(update={"name": "missing"})
    monkeypatch.setattr(agent_cli_source, "AGENT_CLIS", (claude, codex, missing))
    output = log_folder() / "agent-cli-upgrade-missing.log"
    output.parent.mkdir(parents=True)
    output.write_text(f"removed the old version\n{DETACHED_EXIT_LINE} 1\n")
    clis({})
    assert main(["health", "agent-cli-upgrades", "--since", a_day_ago()]) == 0
    (line, _ran) = printed_lines(capsys)
    assert (line["level"], line["message"]) == ("ERROR", "the upgrade of missing failed")
    assert "removed the old version" in line["text"]


def test_an_output_file_that_cannot_be_read_fails_its_step_alone(
    clis: Callable[..., FakeClis], capsys: pytest.CaptureFixture[str]
) -> None:
    """A file error that stays once crashed the whole check on every runner pass. On POSIX the read of
    the file fails, and on Windows, where a file of mode 0 is only read-only, its removal fails."""
    output = log_folder() / "agent-cli-upgrade-codex.log"
    output.parent.mkdir(parents=True)
    output.write_text("downloading\n", encoding="utf-8")
    output.chmod(0)
    fake = clis({})
    assert main(["health", "agent-cli-upgrades", "--since", a_day_ago()]) == 0
    (line, ran) = printed_lines(capsys)
    assert (line["level"], line["message"]) == ("ERROR", "the upgrade of codex could not run")
    assert output.name in line["text"]
    assert ran["level"] == "INFO"
    assert sorted(command for command, _folder, _timeout in fake.ran) == [("agy", "update"), ("claude", "update")]


def test_the_upgrade_of_codex_runs_the_standalone_installer_and_never_homebrew_which_quarantines_the_binary() -> None:
    codex = next(cli for cli in agent_clis.AGENT_CLIS if cli.name == "codex")
    assert codex.upgrade == agent_clis.CODEX_UPGRADE
    assert "https://chatgpt.com/codex/install.sh" in codex.upgrade[-1]
    assert not any("brew" in cli.upgrade for cli in agent_clis.AGENT_CLIS)


def test_the_sign_ins_run_one_prompt_per_cli_each_in_a_folder_of_its_own(
    clis: Callable[..., FakeClis], capsys: pytest.CaptureFixture[str]
) -> None:
    fake = clis(
        {
            ("claude", "-p"): finished(1, CLAUDE_WITHOUT_A_SIGN_IN),
            ("codex", "exec"): finished(0, "OK\n"),
            ("agy", "-p"): finished(0, "Hello! How can I help?"),
        }
    )
    assert main(["health", "agent-cli-sign-ins", "--since", a_day_ago()]) == 0
    folders = {folder for _command, folder, _timeout in fake.ran if folder is not None}
    assert len(folders) == len(agent_clis.AGENT_CLIS)
    assert not any(folder.exists() for folder in folders)
    lines = printed_lines(capsys)
    assert [(line["level"], line["message"]) for line in lines] == [
        ("CRITICAL", "the headless prompt of claude exited 1"),
        ("ERROR", "the headless prompt of agy replied without OK"),
        ("INFO", "the check ran on claude, codex, agy, and 2 of its steps did not pass"),
    ]
    assert lines[0]["text"].endswith(f"`claude -p {agent_clis.PROMPT}`\n{CLAUDE_WITHOUT_A_SIGN_IN}")
    assert {line["service"] for line in lines} == {"agent-cli-sign-ins"}


@pytest.mark.parametrize(
    "case",
    [
        ("claude", finished(0, "Hi"), "CRITICAL", "replied without OK"),
        ("codex", finished(0, "Hi"), "ERROR", "replied without OK"),
        ("agy", finished(0, "Hi"), "ERROR", "replied without OK"),
        ("claude", YesMergeError("`claude -p` did not finish within 100.0 s"), "ERROR", "could not run"),
        ("agy", finished(3, *AGY_AT_THE_USAGE_LIMIT), "WARNING", "stopped at the usage limit"),
        ("agy", finished(0, *AGY_AT_THE_USAGE_LIMIT), "WARNING", "stopped at the usage limit"),
        ("agy", finished(3, AGY_OTHER_ERROR), "ERROR", "exited 3"),
        ("codex", finished(1, *CODEX_AT_THE_USAGE_LIMIT), "WARNING", "stopped at the usage limit"),
        ("codex", finished(1, "", CODEX_WITHOUT_A_SIGN_IN), "ERROR", "exited 1"),
        ("codex", finished(1, *AGY_AT_THE_USAGE_LIMIT), "ERROR", "exited 1"),
    ],
)
def test_a_failed_prompt_gets_the_level_of_its_cli_unless_it_could_not_run(
    clis: Callable[..., FakeClis],
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, subprocess.CompletedProcess[str] | YesMergeError, str, str],
) -> None:
    cli, run, level, outcome = case
    prompt = next(agent.prompt for agent in agent_clis.AGENT_CLIS if agent.name == cli)
    clis({**{agent.prompt[:2]: finished(0, "OK") for agent in agent_clis.AGENT_CLIS}, prompt[:2]: run})
    assert main(["health", "agent-cli-sign-ins", "--since", a_day_ago()]) == 0
    lines = printed_lines(capsys)
    assert [(line["level"], line["message"]) for line in lines[:-1]] == [
        (level, f"the headless prompt of {cli} {outcome}")
    ]


def test_a_prompt_at_the_usage_limit_names_the_reset_in_its_text(
    clis: Callable[..., FakeClis], capsys: pytest.CaptureFixture[str]
) -> None:
    fake = clis({("agy", "-p"): finished(3, *AGY_AT_THE_USAGE_LIMIT), ("claude", "-p"): finished(0, "OK")})
    assert main(["health", "agent-cli-sign-ins", "--since", a_day_ago()]) == 0
    assert ("agy", "-p", agent_clis.PROMPT, "--output-format", "json") in [command for command, _, _ in fake.ran]
    (line,) = [line for line in printed_lines(capsys) if line["level"] == "WARNING"]
    assert line["text"].startswith("the headless prompt of agy stopped at the usage limit\n")
    assert AGY_RESET in line["text"]


def test_the_prompts_sign_in_with_the_environment_of_the_workers_and_the_upgrades_with_this_process_s_environment(
    clis: Callable[..., FakeClis], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An escape: the prompt of `claude` ran without the workers' token, so it tested the
    human's login of the Keychain, which no worker uses, and its expiry raised an issue every day.
    The prompt of every other CLI gets the workers' environment too, and `yesmerge.origins.command`
    drops the Claude token at its start."""
    (tmp_path / "worker.env").write_text("CLAUDE_CODE_OAUTH_TOKEN=the-workers-token\nWORKER_SETTING=on\n")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "claude-desktop")
    fake = clis({})
    assert main(["health", "agent-cli-sign-ins", "--since", a_day_ago()]) == 0
    assert main(["health", "agent-cli-upgrades", "--since", a_day_ago()]) == 0
    for cli in agent_clis.AGENT_CLIS:
        environment = fake.environments[cli.prompt]
        assert environment is not None
        assert environment["WORKER_SETTING"] == "on"
        assert environment.get("CLAUDE_CODE_OAUTH_TOKEN") == "the-workers-token"
        assert "CLAUDE_CODE_ENTRYPOINT" not in environment
        assert fake.environments[cli.upgrade] is None


def test_a_step_that_cannot_run_prints_its_cause(
    clis: Callable[..., FakeClis], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    not_started = YesMergeError("`claude update` could not start: [Errno 13] Permission denied")
    clis({("claude", "update"): not_started})
    claude, codex, agy = agent_clis.AGENT_CLIS
    monkeypatch.setattr(agent_cli_source, "AGENT_CLIS", (claude, agy.model_copy(update={"name": "missing"}), codex))
    assert main(["health", "agent-cli-upgrades", "--since", a_day_ago()]) == 0
    lines = printed_lines(capsys)
    assert [(line["level"], line["text"]) for line in lines[:2]] == [
        ("ERROR", f"the upgrade of claude could not run\n{not_started}"),
        ("ERROR", "the upgrade of missing could not run\nno program missing is on the PATH"),
    ]


@pytest.mark.parametrize("action", ["agent-cli-upgrades", "agent-cli-sign-ins"])
def test_within_a_day_of_the_last_line_the_check_runs_nothing_and_prints_nothing(
    clis: Callable[..., FakeClis], capsys: pytest.CaptureFixture[str], action: str
) -> None:
    fake = clis({})
    since = datetime.now(UTC) - timedelta(hours=23)
    assert main(["health", action, "--since", since.isoformat()]) == 0
    assert (fake.ran, capsys.readouterr().out) == ([], "")


@pytest.mark.parametrize("action", ["agent-cli-upgrades", "agent-cli-sign-ins"])
def test_without_the_internet_the_check_runs_nothing_and_prints_nothing_so_the_next_pass_tries_again(  # noqa: PLR0913 -- three fixtures and the parameter
    clis: Callable[..., FakeClis], capsys: pytest.CaptureFixture[str], probe: FakeProbe, action: str
) -> None:
    fake = clis({})
    probe.answer = socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided, or not known")
    assert main(["health", action, "--since", a_day_ago()]) == 0
    assert (fake.ran, capsys.readouterr().out) == ([], "")
    assert len(probe.requests) == 1


def test_a_step_may_take_three_times_the_longest_measured_prompt_within_the_source_s_timeout(
    clis: Callable[..., FakeClis],
) -> None:
    fake = clis({})
    assert main(["health", "agent-cli-sign-ins", "--since", a_day_ago()]) == 0
    timeouts = {timeout for _command, _folder, timeout in fake.ran}
    assert timeouts == {agent_clis.STEP_TIMEOUT_SECONDS}
    assert LOAD_FACTOR * MEASURED_PROMPT_SECONDS <= agent_clis.STEP_TIMEOUT_SECONDS < COMMAND_TIMEOUT_SECONDS
