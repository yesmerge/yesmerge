"""`yesmerge backlog picks`: the log `checkup-picks`, the comment on the checkup issue, and the refusals
before any write. A fake stands in for GitHub."""

import json
from pathlib import Path
from typing import get_args

import pytest
import yaml
from conftest import FakeGithub, RegisteredCheckout

from yesmerge.cli import main
from yesmerge.cli.checkup_picks import CHECKUP_PICKS_LOG, Dimension, FindingKind
from yesmerge.domain.backlog import CHECKUP_TITLE
from yesmerge.store.logs import log_folder

#: The skill that the worker of a checkup issue follows, which copies each dimension and each kind.
CHECKUP_SKILL = Path(__file__).parents[1] / "plugin" / "skills" / "project-checkup" / "SKILL.md"
FINDINGS = (
    {"id": "F1", "title": "Run the flaky test of the queue in isolation", "dimension": "tests", "kind": "quick win"},
    {"id": "F2", "title": "Split the module of the payments", "dimension": "structure", "kind": "long run"},
    {"id": "F3", "title": "Pin the linter", "dimension": "toolchain", "kind": "quick win"},
)


@pytest.fixture
def checkup_issue(registered_checkout: RegisteredCheckout, fake_github: FakeGithub) -> FakeGithub:
    """The registered repository `acme/widget` as the current folder, with the open checkup issue 4."""
    (registered_checkout.folder / "yesmerge.toml").write_text("")
    fake_github.issues[4] = (CHECKUP_TITLE, "body")
    return fake_github


def findings_file(folder: Path, findings: object) -> Path:
    path = folder / "findings.yaml"
    path.write_text(yaml.safe_dump({"findings": findings}), encoding="utf-8")
    return path


def logged_lines() -> list[dict[str, object]]:
    paths = sorted(log_folder().glob(f"{CHECKUP_PICKS_LOG}-*.jsonl"))
    return [json.loads(line) for path in paths for line in path.read_text().splitlines()]


def logged_picks() -> list[tuple[object, ...]]:
    return [(line["level"], line["repo"], line["issue"], line["finding"], line["picked"]) for line in logged_lines()]


def test_picks_logs_each_finding_and_posts_the_picks(
    checkup_issue: FakeGithub, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = findings_file(tmp_path, FINDINGS)
    assert main(["backlog", "picks", "4", str(path), "--picked", "F3", "F1"]) == 0
    comment = "The picks of the checkup: F1, F3. Not picked: F2."
    assert capsys.readouterr().out == f"posted on acme/widget#4: {comment}\n"
    assert checkup_issue.comments == [(4, comment)]
    assert logged_picks() == [
        ("INFO", "acme/widget", 4, "F1", True),
        ("INFO", "acme/widget", 4, "F2", False),
        ("INFO", "acme/widget", 4, "F3", True),
    ]
    assert (logged_lines()[1]["title"], logged_lines()[1]["dimension"], logged_lines()[1]["kind"]) == (
        "Split the module of the payments",
        "structure",
        "long run",
    )


def test_picks_without_a_picked_id_logs_each_finding_as_not_picked(checkup_issue: FakeGithub, tmp_path: Path) -> None:
    assert main(["backlog", "picks", "4", str(findings_file(tmp_path, FINDINGS)), "--picked"]) == 0
    assert checkup_issue.comments == [(4, "The picks of the checkup: none. Not picked: F1, F2, F3.")]
    assert [picked for *_, picked in logged_picks()] == [False, False, False]


def _changed(index: int, **fields: object) -> list[dict[str, object]]:
    """`FINDINGS` with `fields` in finding `index`."""
    return [finding | fields if number == index else dict(finding) for number, finding in enumerate(FINDINGS)]


@pytest.mark.parametrize(
    ("findings", "picked", "issue", "refusal"),
    [
        (_changed(0, dimension="speed"), [], (CHECKUP_TITLE, None), "findings.0.dimension"),
        (_changed(1, kind="big"), [], (CHECKUP_TITLE, None), "findings.1.kind"),
        (_changed(2, owner="me"), [], (CHECKUP_TITLE, None), "findings.2.owner: Extra inputs are not permitted"),
        (_changed(2, id="F1"), [], (CHECKUP_TITLE, None), "the findings repeat the ids F1"),
        (_changed(0, id="1"), [], (CHECKUP_TITLE, None), "findings.0.id"),
        (FINDINGS, ["F9"], (CHECKUP_TITLE, None), "findings.yaml holds no finding F9"),
        (FINDINGS, [], (CHECKUP_TITLE, "completed"), f"acme/widget#4 is no open issue titled {CHECKUP_TITLE!r}"),
        (FINDINGS, [], ("Raise the gap", None), f"acme/widget#4 is no open issue titled {CHECKUP_TITLE!r}"),
    ],
    ids=[
        "unknown dimension",
        "unknown kind",
        "unknown field",
        "repeated id",
        "id without F",
        "picked id that the file lacks",
        "closed issue",
        "another title",
    ],
)
def test_picks_refuses_before_any_write(  # noqa: PLR0913 -- one NamedTuple of the four values of a case would add a class that only this test reads
    checkup_issue: FakeGithub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    findings: object,
    picked: list[str],
    issue: tuple[str, str | None],
    refusal: str,
) -> None:
    title, closing = issue
    checkup_issue.issues[4] = (title, "body")
    if closing is not None:
        checkup_issue.closed[4] = "completed"
    assert main(["backlog", "picks", "4", str(findings_file(tmp_path, findings)), "--picked", *picked]) == 1
    assert refusal in capsys.readouterr().err
    assert (checkup_issue.comments, logged_lines()) == ([], [])


@pytest.mark.parametrize(
    "text",
    [None, "findings: ["],
    ids=["missing file", "no YAML"],
)
def test_picks_refuses_a_findings_file_that_it_cannot_read(
    checkup_issue: FakeGithub, capsys: pytest.CaptureFixture[str], text: str | None
) -> None:
    path = Path.cwd() / "findings.yaml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    assert main(["backlog", "picks", "4", str(path), "--picked", "F1"]) == 1
    assert "cannot read the findings file" in capsys.readouterr().err
    assert (checkup_issue.comments, logged_lines()) == ([], [])


@pytest.mark.parametrize("value", [*get_args(Dimension), *get_args(FindingKind)])
def test_the_checkup_skill_names_each_dimension_and_each_kind_that_the_command_takes(value: str) -> None:
    assert f"`{value}`" in CHECKUP_SKILL.read_text(encoding="utf-8")
