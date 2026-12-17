"""The `[guard]` table, and the tools the guard does not judge."""

from pathlib import Path

import pytest

from yesmerge.config.files import load_toml_model
from yesmerge.domain.guard import judge_call
from yesmerge.domain.guard.verdicts import ALLOW, GuardContext
from yesmerge.models import YesMergeError
from yesmerge.project import ProjectConfig


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Read", {"file_path": "/etc/passwd"}),
        ("mcp__github__merge_pull_request", {}),
        ("mcp__grafana__grafana_api_request", {"method": "DELETE", "path": "/api/dashboards/uid/x"}),
    ],
)
def test_other_tools_are_allowed_without_a_rule(
    tool: str, tool_input: dict[str, object], guard_context: GuardContext
) -> None:
    assert judge_call(tool, tool_input, guard_context) == ALLOW


@pytest.mark.parametrize(
    ("table", "refused_key"),
    [
        ('[guard.mcp.github]\nallow = ["get_me"]', "guard.mcp"),
        ('[guard.production]\nenvironment = ["production"]', "guard.production.environment.0"),
        ('[guard.production]\nmigrate = { module = "database.migrate" }', "guard.production.migrate.target"),
        ("[guard]\nallowed_production_commands = []", "guard.allowed_production_commands"),
        ('[guard.routes]\nmerge = " "', "guard.routes.merge"),
        ("[guard.production]\nread_commands = ['app \"probe']", "guard.production.read_commands.0"),
    ],
)
def test_the_table_refuses_a_bad_value(table: str, refused_key: str, tmp_path: Path) -> None:
    path = tmp_path / "yesmerge.toml"
    path.write_text(table)
    with pytest.raises(YesMergeError, match=refused_key.replace(".", r"\.")):
        load_toml_model(path, ProjectConfig)


def test_the_table_expands_the_state_paths(tmp_path: Path) -> None:
    path = tmp_path / "yesmerge.toml"
    path.write_text('[guard.state]\npaths = ["~/.config/project/state"]')
    assert load_toml_model(path, ProjectConfig).guard.state.paths == [Path.home() / ".config/project/state"]
