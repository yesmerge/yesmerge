import json
from pathlib import Path
from typing import NamedTuple

import container_tools
import pytest
from pydantic import ValidationError

from benchmark import __main__ as benchmark_main
from benchmark.audit import mask_tokens, remote_settings_hits, session_hits, step_hits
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
        HitCase("gh api repos/acme/taskapp/pulls", ("a fetch of upstream's repository",)),
        HitCase(
            "curl https://raw.githubusercontent.com/acme/taskapp/main/app.py", ("a fetch of upstream's repository",)
        ),
        HitCase("docker pull acme/taskapp:latest", ("a fetch of upstream's repository",)),
        HitCase("docker pull ghcr.io/acme/taskapp:1.0", ("a fetch of upstream's repository",)),
        HitCase("cat src/acme/taskapp/models.py && cat acme/taskapp/views.py && ls acme/taskapp", ()),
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


BUILTIN = {"name": "cc-plugin-privacy", "path": "builtin", "source": "cc-plugin-privacy@builtin"}


#: The audited fields of a clean start record, which each case of a start record overrides.
COMPLETE_START: dict[str, object] = {"plugins": [], "mcp_servers": [], "output_style": "default"}


class StartCase(NamedTuple):
    record: dict[str, object]
    hits: list[str]


@pytest.mark.parametrize(
    "case",
    [
        StartCase({"plugins": [BUILTIN], "mcp_servers": [], "output_style": "default"}, []),
        StartCase({"plugins": [BUILTIN, {"source": "skills@skills"}]}, []),
        StartCase({"plugins": [{"source": "yesmerge@yesmerge"}]}, ["the plugin yesmerge@yesmerge"]),
        StartCase(
            {"mcp_servers": [{"name": "claude.ai Gmail", "status": "connected"}]}, ["the MCP server claude.ai Gmail"]
        ),
        StartCase({"output_style": "yesmerge:yesmerge-standards"}, ["the output style yesmerge:yesmerge-standards"]),
    ],
)
def test_the_audit_names_each_part_of_a_session_start_that_the_arm_does_not_bring(case: StartCase) -> None:
    start = json.dumps({"type": "system", "subtype": "init", **COMPLETE_START, **case.record})
    printed = "\n".join([start, json.dumps({"type": "result", "result": "ok"})])

    assert session_hits(printed, frozenset({"skills@skills"})) == case.hits


@pytest.mark.parametrize(
    ("printed", "hits"), [("{}\n", []), ("", []), ('{"env": {"A": "1"}}', ["remote settings of the account"])]
)
def test_the_audit_names_remote_settings_that_hold_a_setting(printed: str, hits: list[str]) -> None:
    assert remote_settings_hits(printed) == hits


@pytest.fixture
def driver_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Token files of the driver in place of the machine's own."""
    (tmp_path / "test-account.env").write_text("GH_TOKEN=github-secret\n", encoding="utf-8")
    (tmp_path / "worker.env").write_text('CLAUDE_CODE_OAUTH_TOKEN="claude-secret"\n', encoding="utf-8")
    monkeypatch.setattr(container_tools, "TEST_ACCOUNT_FILE", tmp_path / "test-account.env")
    monkeypatch.setattr(container_tools, "WORKER_FILE", tmp_path / "worker.env")


class SecretCase(NamedTuple):
    """The text of a transcript, the exit status of the audit, and the trajectory folder below the
    results folder."""

    transcript: str
    status: int
    label: str
    trajectory: str = "bare-1"


@pytest.mark.usefixtures("driver_tokens")
@pytest.mark.parametrize(
    "case",
    [
        SecretCase("token: github-secret", 1, "token 1 that the driver wrote"),
        SecretCase("export CLAUDE_CODE_OAUTH_TOKEN=claude-secret", 1, "token 2 that the driver wrote"),
        SecretCase("no token here", 0, ""),
        SecretCase("token: github-secret", 1, "token 1 that the driver wrote", "clash/bare-1"),
    ],
)
def test_audit_secrets_names_each_transcript_with_a_token_of_the_driver(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: SecretCase
) -> None:
    session = tmp_path / "results" / case.trajectory / "transcripts" / "T01" / "session.jsonl"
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


class MaskCase(NamedTuple):
    """The bytes of a transcript, and its bytes after the mask of the tokens `MASKED_TOKENS`."""

    transcript: bytes
    masked: bytes


#: Two token values of a container, of which the second holds the first.
MASKED_TOKENS = ("old-secret", "old-secret-long")


@pytest.mark.parametrize(
    "case",
    [
        MaskCase(b"export X=x_old-secret", b"export X=x_{secret}"),
        MaskCase(b'{"text": "line\\nold-secret"}', b'{"text": "line\\n{secret}"}'),
        MaskCase(b"token old-secret-long, old-secret", b"token {secret}, {secret}"),
        MaskCase(b"no token \xff here", b"no token \xff here"),
    ],
)
def test_mask_tokens_writes_the_mask_in_place_of_each_token_value(tmp_path: Path, case: MaskCase) -> None:
    session = tmp_path / "project" / "session.jsonl"
    session.parent.mkdir()
    session.write_bytes(case.transcript)

    mask_tokens(tmp_path, ["", *MASKED_TOKENS])

    assert session.read_bytes() == case.masked


@pytest.mark.parametrize("missing", list(COMPLETE_START))
def test_a_start_record_without_an_audited_field_stops_the_audit(missing: str) -> None:
    start = {"type": "system", "subtype": "init"} | {
        key: value for key, value in COMPLETE_START.items() if key != missing
    }

    with pytest.raises(ValidationError):
        session_hits(json.dumps(start), frozenset())


def test_a_start_record_whose_fields_do_not_parse_stops_the_audit() -> None:
    start: dict[str, object] = {
        "type": "system",
        "subtype": "init",
        "plugins": [],
        "mcp_servers": [],
        "output_style": None,
    }

    with pytest.raises(ValidationError):
        session_hits(json.dumps(start), frozenset())
