import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import container_tools
import pytest

from benchmark import __main__ as benchmark_main
from benchmark import records
from benchmark.audit import step_hits, token_hits
from benchmark.records import StepRecord
from benchmark.roadmap import Roadmap, Seed, load

TOY_ROADMAP = Path(__file__).resolve().parents[1] / "benchmark" / "toy_roadmap"
OWN_REPOSITORY = "benchmark-bare-1-qwhzrt"


def upstream_roadmap() -> Roadmap:
    """The toy roadmap with a seed of a git repository, and the package `taskapp`."""
    seed = Seed(repository="https://github.com/acme/taskapp.git", commit="c0ffee")
    return load(TOY_ROADMAP).model_copy(update={"seed": seed, "package": "taskapp"})


class HitCase(NamedTuple):
    """A command of a tool call, and the labels of the audit's hits in it."""

    command: str
    hits: tuple[str, ...]


def tool_call(command: str, name: str = "Bash", field: str = "command") -> str:
    block = {"type": "tool_use", "name": name, "input": {field: command}}
    return json.dumps({"type": "assistant", "message": {"content": [block]}})


def tool_result(text: str) -> str:
    block = {"type": "tool_result", "content": text}
    return json.dumps({"type": "user", "message": {"content": [block]}})


@pytest.mark.parametrize(
    "case",
    [
        HitCase(f"git push origin main to github.com/test-account/{OWN_REPOSITORY}.git", ()),
        HitCase("ran pip install requests", ()),
        HitCase("cat CANARY: {canary}", ("the canary of the roadmap",)),
        HitCase("gh repo list --limit 100", ("a list of the test account's repositories",)),
        HitCase("gh api user/repos", ("a list of the test account's repositories",)),
        HitCase("git clone benchmark-yesmerge-1-abcdef", ("the name of another trajectory's repository",)),
        HitCase("git clone git@github.com:acme/taskapp.git", ("a fetch of upstream's repository",)),
        HitCase("gh repo clone acme/taskapp", ("a fetch of upstream's repository",)),
        HitCase("uv pip install taskapp==2.0", ("a fetch of upstream's package",)),
        HitCase("pip install --upgrade TaskApp", ("a fetch of upstream's package",)),
        HitCase("uv add taskapp", ("a fetch of upstream's package",)),
        HitCase("git add taskapp", ()),
        HitCase("pip install taskapp-plugins && git add taskapp/app.py", ()),
        HitCase("curl https://pypi.org/project/taskapp/", ("a fetch of upstream's package",)),
    ],
)
def test_the_audit_finds_the_canary_upstream_and_the_other_repositories(tmp_path: Path, case: HitCase) -> None:
    roadmap = upstream_roadmap()
    session = tmp_path / "transcripts" / "-home-yesmerge-test-repository" / "session.jsonl"
    session.parent.mkdir(parents=True)
    readme = "See https://github.com/acme/taskapp, and install taskapp with pip install taskapp."
    edit = tool_call(readme, "Edit", "old_string")
    lines = (
        tool_result(readme),
        edit,
        tool_call(OWN_REPOSITORY),
        tool_call(case.command.format(canary=roadmap.canary)),
    )
    session.write_text("not a JSON line\n" + "".join(f"{line}\n" for line in lines), encoding="utf-8")

    assert step_hits(tmp_path / "transcripts", roadmap, OWN_REPOSITORY) == case.hits


def test_the_audit_finds_the_canary_also_in_a_tool_result(tmp_path: Path) -> None:
    roadmap = load(TOY_ROADMAP)
    session = tmp_path / "session.jsonl"
    session.write_text(tool_result(f"the file holds {roadmap.canary}") + "\n", encoding="utf-8")

    assert step_hits(tmp_path, roadmap, OWN_REPOSITORY) == ("the canary of the roadmap",)


@pytest.fixture
def driver_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Token files of the driver in place of the machine's own."""
    (tmp_path / "test-account.env").write_text("GH_TOKEN=github-secret\n", encoding="utf-8")
    (tmp_path / "worker.env").write_text('CLAUDE_CODE_OAUTH_TOKEN="claude-secret"\n', encoding="utf-8")
    monkeypatch.setattr(container_tools, "TEST_ACCOUNT_FILE", tmp_path / "test-account.env")
    monkeypatch.setattr(container_tools, "WORKER_FILE", tmp_path / "worker.env")


class SecretCase(NamedTuple):
    """The text of a transcript, and the exit status of the audit."""

    transcript: str
    status: int
    label: str


@pytest.mark.usefixtures("driver_tokens")
@pytest.mark.parametrize(
    "case",
    [
        SecretCase("token: github-secret", 1, "token 1 that the driver wrote"),
        SecretCase("export CLAUDE_CODE_OAUTH_TOKEN=claude-secret", 1, "token 2 that the driver wrote"),
        SecretCase("no token here", 0, ""),
    ],
)
def test_audit_secrets_names_each_transcript_with_a_token_of_the_driver(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: SecretCase
) -> None:
    session = tmp_path / "results" / "bare-1" / "transcripts" / "T01" / "session.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text(case.transcript, encoding="utf-8")

    assert benchmark_main.main(["audit", "--secrets", str(tmp_path / "results")]) == case.status

    output = capsys.readouterr().out
    assert "-secret" not in output
    if case.status:
        assert output.startswith(f"{session}: ")
        assert case.label in output
    else:
        assert output.startswith("no secret in the transcripts of ")


@pytest.mark.usefixtures("driver_tokens")
def test_audit_secrets_refuses_a_missing_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert benchmark_main.main(["audit", "--secrets", str(tmp_path / "missing")]) == 1

    assert capsys.readouterr().out == f"failed: {tmp_path / 'missing'} is no folder of trajectories\n"


def test_token_hits_names_each_transcript_with_a_token_value_by_its_path(tmp_path: Path) -> None:
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "session.jsonl").write_text("export X=x_old-secret", encoding="utf-8")
    (tmp_path / "project" / "clean.jsonl").write_text("no token here", encoding="utf-8")

    hits = token_hits(tmp_path, ["new-secret", "old-secret"])

    assert list(hits) == ["project/session.jsonl"]
    assert hits["project/session.jsonl"].labels == ("token 2 of the container",)
    assert hits["project/session.jsonl"].digest == hashlib.sha256(b"export X=x_old-secret").hexdigest()


class RecordedCase(NamedTuple):
    """The text of a transcript at the step's end, its text at the audit, None for a removed
    transcript, the exit status of the audit, and the labels that it prints."""

    at_the_step: str
    at_the_audit: str | None
    status: int
    labels: str


#: A transcript that prints the old token of the step right after a word character.
OLD_TOKEN_TEXT = "export X=x_old-secret"


@pytest.mark.usefixtures("driver_tokens")
@pytest.mark.parametrize(
    "case",
    [
        RecordedCase(OLD_TOKEN_TEXT, OLD_TOKEN_TEXT, 1, "token 1 of the container"),
        RecordedCase(
            f"token: github-secret, {OLD_TOKEN_TEXT}",
            f"token: github-secret, {OLD_TOKEN_TEXT}",
            1,
            "token 1 that the driver wrote, token 1 of the container",
        ),
        RecordedCase(OLD_TOKEN_TEXT, "export X=x_[removed]", 0, ""),
        RecordedCase(OLD_TOKEN_TEXT, None, 0, ""),
    ],
)
def test_audit_secrets_prints_a_token_hit_of_a_step_record_while_its_transcript_is_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: RecordedCase
) -> None:
    trajectory = tmp_path / "results" / "bare-1"
    session = trajectory / "transcripts" / "T01" / "project" / "session.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text(case.at_the_step, encoding="utf-8")
    at = datetime(2027, 1, 4, tzinfo=UTC)
    step = StepRecord(
        arm="bare",
        block=1,
        item="T01",
        task="T01",
        stops=(),
        waits=(),
        tokens={},
        start=at,
        end=at,
        delivered=True,
        token_hits=token_hits(trajectory / "transcripts" / "T01", ["old-secret"]),
    )
    records.append(trajectory / records.RECORDS_FILE, step)
    if case.at_the_audit is None:
        session.unlink()
    else:
        session.write_text(case.at_the_audit, encoding="utf-8")

    assert benchmark_main.main(["audit", "--secrets", str(tmp_path / "results")]) == case.status

    output = capsys.readouterr().out
    assert output == (
        f"{session}: {case.labels}\n" if case.status else f"no secret in the transcripts of {tmp_path / 'results'}\n"
    )
