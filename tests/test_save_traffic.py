"""The weekly copy of the GitHub traffic, in `scripts/save_traffic.py`."""

import json
from datetime import UTC, datetime, timedelta

import pytest
import save_traffic
from pydantic import JsonValue, SecretStr

from yesmerge.config.github_apps import RegisteredApp, app_folder, write_private
from yesmerge.models import YesMergeError
from yesmerge.origins import github_app
from yesmerge.origins.github_app import AppKey, InstallationToken, TokenScope
from yesmerge.origins.log_sources import CommandLine
from yesmerge.origins.webhooks import RetryLaterError
from yesmerge.store.logs import log_folder

NOW = datetime(2027, 1, 30, 5, 0, tzinfo=UTC)
TOKEN = SecretStr("a made-up token")
#: The arguments that the health monitor gives the script.
SINCE = ["--since", "2027-01-30T05:00:00+00:00"]


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """A registered App of yesmerge, and a GitHub that answers each read with its path. The list gets the
    scope of each token and the path of each read."""
    folder = app_folder("yesmerge")
    folder.path.mkdir(parents=True)
    app = RegisteredApp(app_id=5, installation_id=7, slug="yesmerge-yesmerge")
    write_private(folder.app_file, app.model_dump_json().encode())
    asked: list[object] = []

    def scoped_token(app: AppKey, scope: TokenScope, _timeout: float) -> InstallationToken:
        assert app == AppKey(app_id=5, key=folder.key(5))
        asked.append(scope)
        return InstallationToken(token=TOKEN, permissions=scope.permissions)

    def read(path: str, token: SecretStr, _timeout: float) -> JsonValue:
        assert token == TOKEN
        asked.append(path)
        return {"answer to": path}

    monkeypatch.setattr(github_app, "scoped_token", scoped_token)
    monkeypatch.setattr(github_app, "read", read)
    return asked


def copies() -> list[dict[str, JsonValue]]:
    files = sorted(log_folder().glob("repository-traffic-*.jsonl"))
    return [json.loads(line) for path in files for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_first_run_copies_the_traffic_and_prints_nothing(
    asked: list[object], capsys: pytest.CaptureFixture[str]
) -> None:
    assert save_traffic.main(SINCE) == 0
    traffic = "/repos/yesmerge/yesmerge/traffic"
    reads = [f"{traffic}/views", f"{traffic}/clones", f"{traffic}/popular/referrers", f"{traffic}/popular/paths"]
    scope = TokenScope(installation_id=7, permissions={"administration": "read"}, repositories=["yesmerge"])
    assert asked == [scope, *reads]
    [copy] = copies()
    assert copy["repo"] == "yesmerge/yesmerge"
    assert [copy[name] for name in ("views", "clones", "referrers", "paths")] == [{"answer to": path} for path in reads]
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("age", "expected_copies"),
    [(timedelta(minutes=5), 1), (timedelta(days=7, seconds=-1), 1), (timedelta(days=7, seconds=1), 2)],
    ids=["the-next-pass", "under-a-week", "over-a-week"],
)
@pytest.mark.usefixtures("asked")
def test_a_copy_of_the_last_week_holds_back_the_next_one(age: timedelta, expected_copies: int) -> None:
    save_traffic.save_traffic(NOW - age)
    save_traffic.save_traffic(NOW)
    assert len(copies()) == expected_copies


@pytest.mark.parametrize(
    ("failure", "level"),
    [
        (YesMergeError("GitHub refused it with 422: The permissions requested are not granted"), "ERROR"),
        (RetryLaterError("GitHub gave no answer"), "WARNING"),
    ],
    ids=["a-refusal", "no-answer"],
)
def test_a_failed_read_prints_its_level_and_saves_no_copy(  # noqa: PLR0913 -- the fixtures and the values of the cases
    asked: list[object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: YesMergeError,
    level: str,
) -> None:
    def refused(path: str, _token: SecretStr, _timeout: float) -> JsonValue:
        if path.endswith("paths"):
            raise failure
        return {}

    monkeypatch.setattr(github_app, "read", refused)
    assert save_traffic.main(SINCE) == 0
    line = CommandLine.model_validate_json(capsys.readouterr().out)
    assert (line.level, line.message) == (level, f"the copy of the GitHub traffic failed: {failure}")
    assert copies() == []


def test_a_machine_without_the_app_prints_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    save_traffic.main(SINCE)
    line = CommandLine.model_validate_json(capsys.readouterr().out)
    assert line.level == "ERROR"
    assert "registered no GitHub App of yesmerge" in line.message
