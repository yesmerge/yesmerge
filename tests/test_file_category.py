"""The category of a file by its path, under a `yesmerge.toml` with protected paths, a coding
standards file and a plans folder, and the default specs folder and test patterns."""

import pytest

from yesmerge.domain.file_category import FileCategory, file_category
from yesmerge.project import ProjectConfig

CONFIG = ProjectConfig.model_validate(
    {
        "project": {"plans_dir": "docs/plans"},
        "guard": {"protected_paths": ["CLAUDE.md", "plugin/skills/"]},
        "review": {"coding_standards": "docs/../docs/coding-rules.md"},
    }
)


@pytest.mark.parametrize(
    ("path", "category"),
    [
        ("plugin/skills/escape-line/SKILL.md", "instruction document"),
        ("CLAUDE.md", "instruction document"),
        ("docs/coding-rules.md", "instruction document"),
        ("plugin/skills/README.md", "other prose"),
        ("plugin/skills/__init__.py", "code"),
        ("docs/specs/2026-11-14-reviews.md", "design document"),
        ("docs/plans/2026-11-14-reviews.md", "design document"),
        ("tests/test_health_numbers.py", "test code"),
        ("tests/conftest.py", "test code"),
        ("docs/history/investigations/2026-11-14-review-improvement.md", "other prose"),
        ("notes.txt", "other prose"),
        ("src/yesmerge/cli/health_process.py", "code"),
        ("yesmerge.toml", "code"),
    ],
)
def test_the_first_matching_test_names_the_category(path: str, category: FileCategory) -> None:
    assert file_category(path, CONFIG) == category


def test_a_project_without_a_plans_folder_reads_only_the_specs_folder_as_design_documents() -> None:
    assert file_category("docs/plans/2026-11-14-reviews.md", ProjectConfig()) == "other prose"
