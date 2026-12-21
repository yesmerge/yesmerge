"""The shared test helpers of `conftest.py` whose logic a test can get wrong without failing itself."""

import inspect
from datetime import datetime, timedelta

import pytest
from conftest import FAKED_GITHUB_FUNCTIONS, FakeGithub, local_zone, noon_zone

from yesmerge.origins import github


@pytest.mark.parametrize("name", FAKED_GITHUB_FUNCTIONS)
def test_each_faked_github_function_keeps_the_signature_of_origins_github(name: str) -> None:
    faked = inspect.signature(getattr(FakeGithub(), name), eval_str=True)
    assert faked == inspect.signature(getattr(github, name), eval_str=True)


def test_the_fake_add_comment_returns_the_url_of_the_new_comment() -> None:
    fake = FakeGithub()
    fake.add_comment("acme/widget", 7, "first", 1.0)
    assert fake.add_comment("acme/widget", 7, "second", 1.0) == "https://github.com/acme/widget/issues/7#issuecomment-2"


@pytest.mark.parametrize("utc_clock", ["11:59:45", "12:00:15", "00:00:00", "23:59:59"])
def test_the_noon_zone_reads_now_within_the_first_minute_after_noon(
    utc_clock: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.fromisoformat(f"2026-10-12T{utc_clock}+00:00")
    with local_zone(monkeypatch, noon_zone(now)):
        local = now.astimezone()
    noon = local.replace(hour=12, minute=0, second=0)
    assert noon <= local < noon + timedelta(minutes=1)
