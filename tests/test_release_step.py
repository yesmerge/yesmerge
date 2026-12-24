"""The release step of the runner pass: the weekly release issue of a project whose `yesmerge.toml`
holds a `[release]` section, and YesMerge's own opt-in. A fake stands in for GitHub."""

import sqlite3
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import CALL_TIMEOUT, FakeGithub

from yesmerge import config
from yesmerge.cli.gate import GateRun
from yesmerge.cli.release_step import RELEASE_LABEL, check_release
from yesmerge.config.files import load_toml_model
from yesmerge.models import Project
from yesmerge.project import ProjectConfig, ReleaseSection
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project

ROOT = Path(__file__).parent.parent
#: A Thursday, in the week whose release is due on Sunday 2026-09-27.
NOW = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
TITLE = "Weekly release of acme/widget, 2026-09-27"
#: The issue repository that a test maps acme/widget to.
REPORTS = "acme/reports"
RELEASE = ProjectConfig(release=ReleaseSection(steps=Path("docs/releasing.md")))


@pytest.fixture
def project(
    tmp_path: Path, fake_github: FakeGithub, jerusalem_time: None
) -> Generator[tuple[sqlite3.Connection, Project]]:
    with open_database() as connection:
        project, _ = add_project(connection, "acme/widget", tmp_path / "widget")
        yield connection, project


def gate_run(project: tuple[sqlite3.Connection, Project], config: ProjectConfig, now: datetime = NOW) -> GateRun:
    """The run of the pass of `project` with `config` at `now`."""
    connection, registered = project
    return GateRun(
        connection=connection,
        project=registered,
        config=config,
        timeout=CALL_TIMEOUT,
        now=now,
        cache=None,
        max_age=timedelta(minutes=5),
    )


def test_the_first_pass_of_the_week_files_the_release_issue_once(
    project: tuple[sqlite3.Connection, Project], fake_github: FakeGithub
) -> None:
    check_release(gate_run(project, RELEASE), dry_run=False)
    check_release(gate_run(project, RELEASE, NOW + timedelta(days=2)), dry_run=False)
    assert list(fake_github.issues) == [1]
    title, body = fake_github.issues[1]
    assert title == TITLE
    assert fake_github.labels[1] == ["backlog", RELEASE_LABEL]
    assert "work this issue by the steps of `docs/releasing.md` of the checkout of acme/widget" in body
    assert "lives in the private repository" not in body


def test_a_project_without_a_release_section_gets_no_issue(
    project: tuple[sqlite3.Connection, Project], fake_github: FakeGithub
) -> None:
    check_release(gate_run(project, ProjectConfig()), dry_run=False)
    assert fake_github.issues == {}


def test_a_dry_run_prints_the_release_it_would_file(
    project: tuple[sqlite3.Connection, Project], fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    check_release(gate_run(project, RELEASE), dry_run=True)
    assert capsys.readouterr().out.splitlines()[-1].endswith(f"release: would file in acme/widget: {TITLE}")
    assert fake_github.issues == {}


def test_a_project_mapped_to_another_issue_repository_files_its_release_issue_in_its_own_repository(
    project: tuple[sqlite3.Connection, Project], fake_github: FakeGithub
) -> None:
    config.MACHINE_CONFIG_PATH.write_text(f'[health.issue_repos]\n"acme/widget" = "{REPORTS}"\n')
    check_release(gate_run(project, RELEASE), dry_run=False)
    assert list(fake_github.issues) == [1]
    assert {repo for _name, repo in fake_github.repository_calls} == {"acme/widget"}
    assert "repository_is_private" not in fake_github.calls
    assert "lives in the private repository" not in fake_github.issues[1][1]


def test_yesmerge_s_own_release_section_names_a_file_that_exists() -> None:
    section = load_toml_model(ROOT / "yesmerge.toml", ProjectConfig).release
    assert section is not None
    assert (ROOT / section.steps).is_file()
