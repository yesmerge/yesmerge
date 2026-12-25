import json
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import container_tools
import linux_scenario
import pytest
from linux_scenario import Step

CLAUDE_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN=claude-secret"
GITHUB_TOKEN = "GH_TOKEN=github-secret"
#: A Docker program for the tests. It logs each call with its input, then answers with the output and
#: the exit status of the first answer whose text its arguments hold, or with nothing and 0. It reads
#: its input as UTF-8, as the container does, with each line end of Windows read as `\n`, the line end
#: that the driver wrote. A call with `--tty` takes its input from the human's
#: terminal, so the program reads none: on Windows the inherited input of a test process stays open,
#: and a read would wait forever.
FAKE_DOCKER = """\
import json, os, sys
config = json.load(open(os.environ["FAKE_DOCKER"], encoding="utf-8"))
arguments = " ".join(sys.argv[1:])
sys.stdin.reconfigure(encoding="utf-8", newline=None)
stdin = sys.stdin.read() if "--interactive" in sys.argv and "--tty" not in sys.argv else ""
with open(config["log"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"arguments": arguments, "stdin": stdin}) + "\\n")
for text, output, status in config["answers"]:
    if text in arguments:
        print(output)
        sys.exit(status)
"""


@pytest.fixture
def token_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A config folder with both token files, which the script reads in place of the Mac's own."""
    folder = tmp_path / "config"
    folder.mkdir()
    (folder / "test-account.env").write_text(f"{GITHUB_TOKEN}\n", encoding="utf-8")
    (folder / "worker.env").write_text(f"GH_TOKEN=agents-secret\n{CLAUDE_TOKEN}\n", encoding="utf-8")
    monkeypatch.setattr(container_tools, "TEST_ACCOUNT_FILE", folder / "test-account.env")
    monkeypatch.setattr(container_tools, "WORKER_FILE", folder / "worker.env")
    return folder


def use_fake_docker(program_text: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point `container_tools` at a fake Docker program of `program_text`, and return the file of its
    answers, which a test writes."""
    program = tmp_path / "docker.py"
    program.write_text(program_text, encoding="utf-8")
    monkeypatch.setattr(container_tools, "DOCKER", (sys.executable, str(program)))
    answers = tmp_path / "answers.json"
    monkeypatch.setenv("FAKE_DOCKER", str(answers))
    return answers


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the script at the fake Docker program and at a new git repository, and return the file of
    the answers, which a test writes."""
    answers = use_fake_docker(FAKE_DOCKER, tmp_path, monkeypatch)
    repository = tmp_path / "repository"
    repository.mkdir()
    for command in (["init", "--quiet"], ["commit", "--quiet", "--allow-empty", "--message", "first"]):
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *command], cwd=repository, check=True
        )
    monkeypatch.setattr(linux_scenario, "REPOSITORY", repository)
    return answers


def write_answers(answers: Path, *replies: tuple[str, str, int]) -> Path:
    """Write the fake Docker's answers, and return the file of its call log."""
    log = answers.with_name("calls.jsonl")
    booted = ("is-system-running", "running", 0)
    answers.write_text(json.dumps({"log": str(log), "answers": [*replies, booted]}), encoding="utf-8")
    return log


def logged_calls(log: Path) -> list[dict[str, str]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_scenario_steps_run_the_test_day_in_order_on_the_sample() -> None:
    steps = linux_scenario.scenario_steps("tasklist-go-linux-2026-12-27-abcdef", None)

    names = [step.name for step in steps]
    assert names == [
        "prerequisites",
        "clone",
        "before",
        "sample",
        "install",
        "hooks",
        "first runner pass",
        "jobs",
        "driver",
        "uninstall",
        "delete repositories",
    ]
    assert "after-restart" not in " ".join(line for step in steps for line in step.lines)
    driver = steps[names.index("driver")]
    assert driver.lines[-1].endswith("scenario_driver.py ~/tasklist-go-linux-2026-12-27-abcdef")
    deletion = " ".join(steps[-1].lines)
    assert 'startswith("tasklist-go-linux-")' in deletion
    assert '.name == "tasklist-go-linux-2026-12-27-abcdef"' in deletion
    assert '-d "-24 hours"' in deletion
    assert "nodesource" not in " ".join(steps[0].lines)


def test_scenario_steps_run_scenario_b_after_the_driver_of_a() -> None:
    steps = linux_scenario.scenario_steps("tasklist-go-linux-2026-12-27-abcdef", "cart-linux-2026-12-27-ghijkl")

    names = [step.name for step in steps]
    assert names[names.index("driver") :] == ["driver", "scenario B", "uninstall", "delete repositories"]
    assert "setup_22.x" in " ".join(steps[0].lines)
    (line,) = steps[names.index("scenario B")].lines
    assert "scripts/setup_scenario.py ~/yesmerge/tests/setup_scenarios/b-typescript.toml" in line
    assert '"$(gh api user --jq .login)/cart-linux-2026-12-27-ghijkl"' in line
    assert line.endswith('--guide-ref "$(git -C ~/yesmerge rev-parse HEAD)"')
    deletion = " ".join(steps[-1].lines)
    assert 'select(.name | startswith("tasklist-go-linux-") or startswith("cart-linux-"))' in deletion
    assert '.name == "tasklist-go-linux-2026-12-27-abcdef" or .name == "cart-linux-2026-12-27-ghijkl"' in deletion


def test_each_setup_path_exists() -> None:
    root = Path(__file__).resolve().parents[1]

    assert [path for path in linux_scenario.SETUP_PATHS if not (root / path).exists()] == []


def git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *arguments], cwd=repository, check=True
    )


class SinceCase(NamedTuple):
    """A file that a commit after the tag `v1` changes, the tag that the script gets, and its first line."""

    changed: str
    tag: str
    line: str


@pytest.mark.usefixtures("token_folder")
@pytest.mark.parametrize(
    "case",
    [
        SinceCase("docs/setup.md", "v1", "scenario B runs: the guide, the setup code or the checkup changed since v1"),
        SinceCase("src/yesmerge/prompts/init/agents_instructions.md", "v1", "scenario B runs: "),
        SinceCase("docs/manual.md", "v1", "scenario B skipped: the guide, the setup code and the checkup are as at v1"),
        SinceCase("docs/setup.md", "v9", "fail since v9: git diff exit 128: "),
    ],
)
def test_main_runs_scenario_b_after_a_change_of_the_setup(
    fake_docker: Path, capsys: pytest.CaptureFixture[str], case: SinceCase
) -> None:
    repository = linux_scenario.REPOSITORY
    git(repository, "tag", "v1")
    (repository / case.changed).parent.mkdir(parents=True, exist_ok=True)
    (repository / case.changed).write_text("changed", encoding="utf-8")
    git(repository, "add", ".")
    git(repository, "commit", "--quiet", "--message", "change")
    log = write_answers(fake_docker)

    status = linux_scenario.main(["--since", case.tag])

    assert capsys.readouterr().out.splitlines()[0].startswith(case.line)
    # A failed `git diff` stops the run before its first call of Docker, which writes the log.
    calls = log.read_text(encoding="utf-8") if log.exists() else ""
    assert ("setup_scenario.py" in calls) == case.line.startswith("scenario B runs")
    assert status == (1 if case.line.startswith("fail") else 0)


class StepCase(NamedTuple):
    """A step, the output and the exit status of its shell, the failed cases that `run_step` counts,
    and the lines that it prints."""

    step: Step
    output: str
    status: int
    failed: int
    printed: list[str]


@pytest.mark.parametrize(
    "case",
    [
        StepCase(Step("before", ["check"], printed=True), "pass places: none found", 0, 0, ["pass places: none found"]),
        StepCase(
            Step("hooks", ["check"], printed=True),
            "pass a: ok\nfail b: no\nfail c: no",
            1,
            2,
            ["pass a: ok", "fail b: no", "fail c: no"],
        ),
        StepCase(Step("clone", ["clone"], printed=False), "cloned", 0, 0, []),
        StepCase(
            Step("clone", ["clone"], printed=False),
            "one\ntwo\nthree\nfour",
            128,
            1,
            ["fail clone: exit 128: two | three | four"],
        ),
        StepCase(
            Step("driver", ["drive"], printed=True), "Traceback", 1, 1, ["Traceback", "fail driver: exit 1: Traceback"]
        ),
    ],
)
def test_run_step_counts_the_failed_cases(
    fake_docker: Path, capsys: pytest.CaptureFixture[str], case: StepCase
) -> None:
    write_answers(fake_docker, ("exec", case.output, case.status))

    assert linux_scenario.run_step("container", case.step) == case.failed

    assert capsys.readouterr().out.splitlines() == case.printed


@pytest.mark.usefixtures("token_folder")
def test_main_runs_every_step_and_removes_the_container(fake_docker: Path, capsys: pytest.CaptureFixture[str]) -> None:
    log = write_answers(fake_docker, ("platform_check.py before", "pass places: none found", 0))

    assert linux_scenario.main([]) == 0

    output = capsys.readouterr().out
    assert output.splitlines() == ["pass places: none found", "passed"]
    assert "secret" not in output
    calls = logged_calls(log)
    written = {call["stdin"] for call in calls if call["stdin"]}
    assert written == {f"{GITHUB_TOKEN}\n", f"{CLAUDE_TOKEN}\n"}
    container = calls[-1]["arguments"].removeprefix("rm --force ")
    assert container.startswith("yesmerge-scenario-")
    assert any(call["arguments"].endswith(f"{container}:{linux_scenario.BUNDLE}") for call in calls)


class FailureCase(NamedTuple):
    """The fake Docker's answer that fails, the start of the failure line that the script prints before
    `failed: 1`, and a text that no later call holds."""

    answer: tuple[str, str, int]
    failure: str
    not_called: str


@pytest.mark.usefixtures("token_folder")
@pytest.mark.parametrize(
    "case",
    [
        FailureCase(
            ("version", "Cannot connect to the Docker daemon", 1),
            "fail docker: exit 1: Cannot connect to the Docker daemon",
            "build",
        ),
        FailureCase(("build", "no space left", 1), "fail image: exit 1: no space left", "create"),
        FailureCase(("is-system-running", "starting", 124), "fail boot: exit 124: starting", "bundle"),
        FailureCase(("rm --force", "", 1), "fail remove yesmerge-scenario-", "after-restart"),
        FailureCase(
            ("platform_check.py hooks", "fail hook guard: exit 0", 1), "fail hook guard: exit 0", "scenario_driver.py"
        ),
        FailureCase(("apt-get", "E: no network", 100), "fail prerequisites: exit 100: E: no network", "git clone"),
    ],
)
def test_main_stops_at_the_first_failure(
    fake_docker: Path, capsys: pytest.CaptureFixture[str], case: FailureCase
) -> None:
    log = write_answers(fake_docker, case.answer)

    assert linux_scenario.main([]) == 1

    failure, summary = capsys.readouterr().out.splitlines()[-2:]
    assert failure.startswith(case.failure)
    assert summary == "failed: 1"
    calls = [call["arguments"] for call in logged_calls(log)]
    assert not any(case.not_called in call for call in calls)
    removal_attempted = calls[-1].startswith("rm --force yesmerge-scenario-")
    assert removal_attempted == (case.answer[0] not in ("version", "build"))


@pytest.mark.usefixtures("token_folder")
def test_main_fails_on_a_missing_docker_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(container_tools, "DOCKER", (str(tmp_path / "no-docker"),))

    assert linux_scenario.main([]) == 1

    failure, summary = capsys.readouterr().out.splitlines()
    assert failure.startswith("fail docker: ")
    assert summary == "failed: 1"


@pytest.mark.usefixtures("token_folder")
def test_main_fails_on_a_checkout_without_a_commit(
    fake_docker: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = fake_docker.parent / "empty"
    empty.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=empty, check=True)
    monkeypatch.setattr(linux_scenario, "REPOSITORY", empty)
    log = write_answers(fake_docker)

    assert linux_scenario.main([]) == 1

    assert capsys.readouterr().out.splitlines()[-2:] == ["fail bundle: git bundle exit 128", "failed: 1"]
    assert logged_calls(log)[-1]["arguments"].startswith("rm --force yesmerge-scenario-")


@pytest.mark.usefixtures("token_folder")
def test_main_adds_a_failed_removal_to_the_failed_cases_of_the_steps(
    fake_docker: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_answers(fake_docker, ("platform_check.py before", "fail a: no\nfail b: no", 1), ("rm --force", "gone", 1))

    assert linux_scenario.main([]) == 1

    failure, summary = capsys.readouterr().out.splitlines()[-2:]
    assert failure.startswith("fail remove yesmerge-scenario-")
    assert summary == "failed: 3"


@pytest.mark.usefixtures("token_folder")
def test_main_adds_a_removal_without_the_docker_program_to_the_failed_cases_of_the_steps(
    fake_docker: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_answers(fake_docker, ("platform_check.py before", "fail a: no\nfail b: no", 1))
    real_run_steps = linux_scenario.run_steps

    def steps_then_no_docker(container: str, files: dict[str, str], with_b: bool) -> int:
        """Run the real steps, then take the Docker program away before the removal of the container."""
        failed = real_run_steps(container, files, with_b)
        monkeypatch.setattr(container_tools, "DOCKER", (str(fake_docker.parent / "no-docker"),))
        return failed

    monkeypatch.setattr(linux_scenario, "run_steps", steps_then_no_docker)

    assert linux_scenario.main([]) == 1

    failure, summary = capsys.readouterr().out.splitlines()[-2:]
    assert failure.startswith("fail remove yesmerge-scenario-")
    assert summary == "failed: 3"


def test_a_removal_without_the_docker_program_counts_as_one_failed_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(container_tools, "DOCKER", (str(tmp_path / "no-docker"),))

    assert linux_scenario.removal_failures("c") == 1

    assert capsys.readouterr().out.startswith("fail remove c: ")
