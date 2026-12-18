import re
from pathlib import Path

import pytest

from yesmerge import config
from yesmerge.config import MachineConfig, issue_repository, load_machine_config
from yesmerge.models import Project, YesMergeError


def test_a_file_with_every_field_is_read(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        """
guard_mode = "advisory"
stop_hook_mode = "off"
worker_cap = 3
memory_floor_gb = 4.0
worker_peak_gb = 2.0
call_timeout_seconds = 20
board_max_age_minutes = 5
history_days = 14
lease_bind_timeout_minutes = 15
"""
    )
    config = load_machine_config(path)
    assert (config.guard_mode, config.stop_hook_mode, config.worker_cap, config.history_days) == (
        "advisory",
        "off",
        3,
        14,
    )


def test_a_missing_file_gives_the_defaults(tmp_path: Path) -> None:
    assert load_machine_config(tmp_path / "missing.toml") == MachineConfig()


@pytest.mark.parametrize(
    ("text", "refusal"),
    [
        ("worker_cap = 0\n", "worker_cap: Input should be greater than 0"),
        ('guard_mode = "strict"\n', "guard_mode: Input should be 'advisory' or 'blocking'"),
        ("memory_floor_gb = nan\n", "memory_floor_gb: Input should be a finite number"),
        ("history = 30\n", "history: Extra inputs are not permitted"),
        (
            "[prices.m]\ninput = 1\noutput = 1\ncache_write = 1\ncache_read = 1\n",
            "prices: Extra inputs are not permitted",
        ),
    ],
    ids=["zero-cap", "unknown-mode", "not-a-number", "unknown-key", "the-removed-price-table"],
)
def test_a_refusal_names_the_key(tmp_path: Path, text: str, refusal: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(text)
    with pytest.raises(YesMergeError, match=re.escape(f"{path} is refused: {refusal}")):
        load_machine_config(path)


def test_the_usage_table_is_read_and_a_missing_key_keeps_its_default(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[usage]\nreserve_share = 0.3\nlimits_turn_model = "claude-sonnet-5-5"\n')
    usage = load_machine_config(path).usage
    assert (usage.reserve_share, usage.limits_turn_model, usage.weeks_kept) == (0.3, "claude-sonnet-5-5", 5)


@pytest.mark.parametrize(
    ("text", "refusal"),
    [
        ("[usage]\nreserve_share = 1.5\n", "usage.reserve_share: Input should be less than or equal to 1"),
        ("[usage]\nweeks_kept = 0\n", "usage.weeks_kept: Input should be greater than 0"),
        ("[usage]\nreserve = 0.2\n", "usage.reserve: Extra inputs are not permitted"),
    ],
    ids=["share-above-one", "no-week-kept", "unknown-key"],
)
def test_a_refused_usage_setting_names_its_key(tmp_path: Path, text: str, refusal: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(text)
    with pytest.raises(YesMergeError, match=re.escape(refusal)):
        load_machine_config(path)


@pytest.mark.parametrize(
    ("project_repo", "expected"),
    [("acme/widget", "acme/reports"), ("Acme/Widget", "acme/reports"), ("acme/other", "acme/other")],
    ids=["mapped", "mapped-in-another-case", "left-out"],
)
def test_the_issue_repository_is_the_mapped_one_or_the_project_s_own(project_repo: str, expected: str) -> None:
    config.MACHINE_CONFIG_PATH.write_text('[health.issue_repos]\n"acme/widget" = "acme/reports"\n')
    project = Project(id=1, repo=project_repo, primary_checkout=Path("/checkout"))
    assert issue_repository(project) == expected


def test_an_issue_repository_that_is_no_owner_and_name_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[health.issue_repos]\n"acme/widget" = "reports"\n')
    with pytest.raises(YesMergeError, match=re.escape("health.issue_repos.acme/widget: String should match pattern")):
        load_machine_config(path)
