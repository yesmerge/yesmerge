"""The GitHub App of an owner: `yesmerge github-app add`, which checks and stores an App, and the
renewal of its token, against a fake of GitHub's REST API that checks each signed request with the
App's public key."""

import base64
import json
import os
import subprocess
import sys
import threading
import urllib.parse
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from pydantic import SecretBytes, SecretStr
from secret_leaks import SecretWatch

from yesmerge.cli import main
from yesmerge.config import github_apps
from yesmerge.config.github_apps import RegisteredApp, apps_folder
from yesmerge.domain.runner import PASS_INTERVAL
from yesmerge.models import YesMergeError
from yesmerge.origins import github_app
from yesmerge.origins.github_app_token import (
    RENEWAL_THRESHOLD,
    AppSecrets,
    renew_every_app,
    renewed_gh_folder,
    store_app,
)
from yesmerge.store.logs import log_folder

APP_ID = 123456
SLUG = "msoikis-yesmerge"
OWNER = "msoikis"
#: The permissions of an App that grants each permission of a token and no other.
FULL_PERMISSIONS = {**github_app.TOKEN_PERMISSIONS, **github_app.GITHUB_ADDED_PERMISSIONS}
TIMEOUT = 10.0
#: The token that the test stores as the current token of an App, before any renewal.
STORED_TOKEN = "ghs_storedTokenOfTheAppStoredTokenOfTheApp1"


class FakeAppGithub:
    """GitHub's REST API for one App, on 127.0.0.1. Each request as the App must carry a signature
    that the App's public key checks. `account` is the account of the App's one installation,
    `permissions` the permissions that the installation grants. With `refused_key`, GitHub refuses
    each signed request. Each new token is `ghs_` followed by its number."""

    def __init__(self, public_key: Path) -> None:
        self.public_key = public_key
        self.url = ""
        self.account = OWNER
        self.permissions = dict(FULL_PERMISSIONS)
        self.refused_key = False
        #: The headers of a 403, which refuses each request for a token with `refusal`, or None.
        self.rate_limit_headers: dict[str, str] | None = None
        self.refusal = "Forbidden"
        self.repositories = ["msoikis/devcycle", "msoikis/website"]
        self.issued: list[str] = []
        #: The body of each request for a token.
        self.asked: list[dict[str, object]] = []
        self.lock = threading.Lock()

    def answer(self, request: BaseHTTPRequestHandler, body: bytes) -> tuple[int, object]:
        """The status and the JSON body of GitHub's answer to `request`, whose body is `body`."""
        path, authorization = request.path, request.headers["Authorization"]
        if path.startswith("/installation/repositories"):
            if authorization.removeprefix("Bearer ") not in self.issued:
                return 401, {"message": "Bad credentials"}
            return 200, {"total_count": len(self.repositories), "repositories": self._repositories(path)}
        if self.refused_key or not self._signed(authorization):
            return 401, {"message": "A JSON web token could not be decoded"}
        if path == "/app":
            return 200, {"slug": SLUG}
        if path.startswith("/app/installations?"):
            return 200, [{"id": 7, "account": {"login": self.account}, "permissions": self.permissions}]
        if request.command == "POST" and path == "/app/installations/7/access_tokens":
            self.asked.append(json.loads(body))
            return self._token(json.loads(body)["permissions"])
        return 404, {"message": "Not Found"}

    def _repositories(self, path: str) -> list[dict[str, str]]:
        """The page of repositories that the query of `path` names by `per_page` and `page`."""
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        size, page = int(query["per_page"][0]), int(query["page"][0])
        return [{"full_name": name} for name in self.repositories[(page - 1) * size : page * size]]

    def _token(self, asked: dict[str, str]) -> tuple[int, object]:
        if self.rate_limit_headers is not None:
            return 403, {"message": self.refusal}
        if any(self.permissions.get(name) != level for name, level in asked.items()):
            return 422, {"message": "The permissions requested are not granted to this installation."}
        with self.lock:
            token = f"ghs_{len(self.issued) + 1:036d}"
            self.issued.append(token)
        return 201, {"token": token, "permissions": {**asked, **github_app.GITHUB_ADDED_PERMISSIONS}}

    def _signed(self, authorization: str) -> bool:
        """Whether `authorization` holds a signed request of the App that its public key checks."""
        header, claims, signature = authorization.removeprefix("Bearer ").split(".")
        if json.loads(_decoded(claims))["iss"] != APP_ID:
            return False
        signature_file = self.public_key.with_name(f"signature-{threading.get_ident()}")
        signature_file.write_bytes(_decoded(signature))
        checked = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", str(self.public_key), "-signature", str(signature_file)],
            input=f"{header}.{claims}".encode(),
            capture_output=True,
            check=False,
        )
        return checked.returncode == 0


def _decoded(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@pytest.fixture(scope="session")
def key_pair(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """A made-up private key of the App, and its public key."""
    folder = tmp_path_factory.mktemp("app-key")
    private_key, public_key = folder / "downloaded.pem", folder / "public.pem"
    subprocess.run(["openssl", "genrsa", "-out", str(private_key), "2048"], capture_output=True, check=True)
    subprocess.run(
        ["openssl", "rsa", "-in", str(private_key), "-pubout", "-out", str(public_key)], capture_output=True, check=True
    )
    return private_key, public_key


@pytest.fixture
def downloaded_key(key_pair: tuple[Path, Path], tmp_path: Path, secret_watch: SecretWatch) -> Path:
    """A copy of the private key, as the human downloaded it. The watch of the leak check watches the key."""
    key = tmp_path / "Downloads" / f"{SLUG}.pem"
    key.parent.mkdir()
    key.write_bytes(key_pair[0].read_bytes())
    secret_watch.add_secret("the App's private key", _key_body(key))
    return key


def _key_body(key: Path) -> str:
    """The lines of the key between its first and its last line, the part that no other file holds."""
    return "\n".join(key.read_text(encoding="utf-8").splitlines()[1:-1])


@pytest.fixture
def fake_app_github(
    key_pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, secret_watch: SecretWatch
) -> Generator[FakeAppGithub]:
    """The fake, running, with `API_ROOT` set to its address. The watch of the leak check watches each
    token that the fake gives and the stored token."""
    fake = FakeAppGithub(key_pair[1])
    secret_watch.add_secret("the stored token", STORED_TOKEN)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self._answer(b"")

        def do_POST(self) -> None:
            self._answer(self.rfile.read(int(self.headers["Content-Length"])))

        def _answer(self, body: bytes) -> None:
            status, answer = fake.answer(self, body)
            for token in fake.issued:
                secret_watch.add_secret("a token of the installation", token)
            data = json.dumps(answer).encode()
            self.send_response(status)
            for name, value in (fake.rate_limit_headers or {}).items() if status == 403 else ():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(github_app, "API_ROOT", fake.url)
    yield fake
    server.shutdown()
    server.server_close()


def _add(owner: str, key: Path) -> int:
    return main(["github-app", "add", "--owner", owner, "--app-id", str(APP_ID), "--key", str(key)])


def _stored(key: Path, token_age: timedelta) -> Path:
    """Store the App of `OWNER` with `STORED_TOKEN`, written `token_age` ago, and give its folder."""
    app = RegisteredApp(app_id=APP_ID, installation_id=7, slug=SLUG)
    store_app(OWNER, app, AppSecrets(key=SecretBytes(key.read_bytes()), token=SecretStr(STORED_TOKEN)))
    written = (datetime.now(UTC) - token_age).timestamp()
    os.utime(github_apps.app_folder(OWNER).hosts, (written, written))
    return github_apps.app_folder(OWNER).path


def _hosts(folder: Path) -> str:
    return (folder / "gh" / "hosts.yml").read_text(encoding="utf-8")


@pytest.mark.parametrize("owner", ["msoikis", "MSoikis"], ids=["github-s-spelling", "another-spelling"])
def test_add_stores_the_app_and_prints_its_bot_and_repositories(  # noqa: PLR0913 -- the fixtures and the value of the case
    fake_app_github: FakeAppGithub, downloaded_key: Path, owner: str, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_app_github.account = "MSOIKIS"
    assert _add(owner, downloaded_key) == 0
    folder = apps_folder() / "msoikis"
    assert json.loads((folder / "app.json").read_text(encoding="utf-8")) == {
        "app_id": APP_ID,
        "installation_id": 7,
        "slug": SLUG,
    }
    assert (folder / f"{APP_ID}.pem").read_bytes() == downloaded_key.read_bytes()
    assert f"oauth_token: {fake_app_github.issued[0]}\n" in _hosts(folder)
    assert (folder / "gh" / "config.yml").read_text(encoding="utf-8") == 'version: "1"\n'
    modes = {oct(path.stat().st_mode & 0o777) for path in folder.rglob("*") if path.is_file()}
    assert sys.platform == "win32" or modes == {oct(0o600)}
    assert capsys.readouterr().out.splitlines() == [
        f"{SLUG}[bot] can write to 2 repositories: msoikis/devcycle, msoikis/website",
        f"delete the downloaded key: {downloaded_key}",
    ]


def test_a_second_add_replaces_the_app_and_its_key(
    fake_app_github: FakeAppGithub, downloaded_key: Path, key_pair: tuple[Path, Path]
) -> None:
    folder = _stored(key_pair[0], timedelta(0))
    (folder / "99.pem").write_bytes(key_pair[0].read_bytes())
    assert _add(OWNER, downloaded_key) == 0
    assert sorted(path.name for path in folder.glob("*.pem")) == [f"{APP_ID}.pem"]
    assert f"oauth_token: {fake_app_github.issued[0]}\n" in _hosts(folder)


def test_add_reads_every_page_of_repositories(
    fake_app_github: FakeAppGithub, downloaded_key: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_app_github.repositories = [f"msoikis/repository-{number}" for number in range(101)]
    assert _add(OWNER, downloaded_key) == 0
    first_line = capsys.readouterr().out.splitlines()[0]
    assert first_line == f"{SLUG}[bot] can write to 101 repositories: {', '.join(fake_app_github.repositories)}"


def test_a_token_of_a_scope_asks_for_the_scope_alone_and_reads(
    fake_app_github: FakeAppGithub, downloaded_key: Path
) -> None:
    """A token of the agents never asks for the wider permission, also when the App grants it."""
    fake_app_github.permissions |= {"administration": "read"}
    credentials = github_app.AppKey(app_id=APP_ID, key=downloaded_key)
    scope = github_app.TokenScope(installation_id=7, permissions={"administration": "read"}, repositories=["devcycle"])
    token = github_app.scoped_token(credentials, scope, TIMEOUT).token
    github_app.new_token(credentials, 7, TIMEOUT)
    assert fake_app_github.asked == [
        {"permissions": {"administration": "read"}, "repositories": ["devcycle"]},
        {"permissions": github_app.TOKEN_PERMISSIONS},
    ]
    answer = github_app.read("/installation/repositories?per_page=1&page=1", token, TIMEOUT)
    assert answer == {"total_count": 2, "repositories": [{"full_name": "msoikis/devcycle"}]}


def test_an_openssl_output_without_hex_raises(
    fake_app_github: FakeAppGithub, downloaded_key: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("yesmerge.origins.command.run", lambda *_arguments, **_options: "SHA2-256(stdin)= not hex")  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    with pytest.raises(YesMergeError, match="openssl wrote no signature with the key"):
        github_app.app_slug(github_app.AppKey(app_id=APP_ID, key=downloaded_key), TIMEOUT)


def test_add_names_each_permission_of_the_app_that_no_token_gets(
    fake_app_github: FakeAppGithub, downloaded_key: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_app_github.permissions |= {"administration": "write"}
    fake_app_github.repositories = ["msoikis/devcycle"]
    assert _add(OWNER, downloaded_key) == 0
    assert capsys.readouterr().out.splitlines()[:2] == [
        f"{SLUG}[bot] can write to 1 repository: msoikis/devcycle",
        "no token of the agents gets these permissions of the App: administration",
    ]


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ("another-owner", "yesmerge: the App 123456 is installed on someone-else, not on msoikis; register an App"),
        ("no-workflows", "yesmerge: GitHub refused POST /app/installations/7/access_tokens with 422: The permissions"),
        ("refused-key", "yesmerge: GitHub refused GET /app with 401: A JSON web token could not be decoded"),
        (
            "no-openssl",
            "yesmerge: YesMerge signs with the openssl of Git for Windows; install Git for Windows"
            if sys.platform == "win32"
            else "yesmerge: YesMerge signs with the program openssl; install the package openssl",
        ),
    ],
)
def test_a_failed_check_of_add_stores_nothing(  # noqa: PLR0913 -- the fixtures and the values of the cases
    fake_app_github: FakeAppGithub,
    downloaded_key: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: str,
    error: str,
) -> None:
    if change == "another-owner":
        fake_app_github.account = "someone-else"
    if change == "no-workflows":
        del fake_app_github.permissions["workflows"]
    fake_app_github.refused_key = change == "refused-key"
    if change == "no-openssl":
        monkeypatch.setattr("yesmerge.platform.program_on_path", lambda _program: None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    assert _add(OWNER, downloaded_key) == 1
    assert capsys.readouterr().err.startswith(error)
    assert not list(apps_folder().glob("*/app.json"))


def test_a_token_with_more_than_the_threshold_left_stays(
    fake_app_github: FakeAppGithub, key_pair: tuple[Path, Path]
) -> None:
    folder = _stored(key_pair[0], timedelta(minutes=30))
    assert renewed_gh_folder("MSoikis", TIMEOUT) == folder / "gh"
    assert (fake_app_github.issued, STORED_TOKEN in _hosts(folder)) == ([], True)


@pytest.mark.parametrize("hosts_text", [None, "github.com:\n    user: msoikis\n"], ids=["renewal-due", "logged-out"])
def test_a_renewal_writes_a_new_token(
    fake_app_github: FakeAppGithub, key_pair: tuple[Path, Path], hosts_text: str | None
) -> None:
    folder = _stored(key_pair[0], timedelta(minutes=50) if hosts_text is None else timedelta(0))
    if hosts_text is not None:
        (folder / "gh" / "hosts.yml").write_text(hosts_text, encoding="utf-8")
    assert renewed_gh_folder(OWNER, TIMEOUT) == folder / "gh"
    assert _hosts(folder) == (
        f"github.com:\n    oauth_token: {fake_app_github.issued[0]}\n    user: x-access-token\n    git_protocol: https\n"
    )
    written = datetime.fromtimestamp((folder / "gh" / "hosts.yml").stat().st_mtime, UTC)
    assert datetime.now(UTC) - written < RENEWAL_THRESHOLD


def test_two_renewals_at_once_ask_github_once(fake_app_github: FakeAppGithub, key_pair: tuple[Path, Path]) -> None:
    _stored(key_pair[0], timedelta(hours=2))
    renewals = [threading.Thread(target=renewed_gh_folder, args=(OWNER, TIMEOUT)) for _ in range(2)]
    for renewal in renewals:
        renewal.start()
    for renewal in renewals:
        renewal.join()
    assert len(fake_app_github.issued) == 1


def test_a_github_without_an_answer_keeps_a_live_token_and_logs_a_warning(
    fake_app_github: FakeAppGithub, key_pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _stored(key_pair[0], timedelta(minutes=50))
    monkeypatch.setattr(github_app, "API_ROOT", "http://127.0.0.1:1")
    assert renewed_gh_folder(OWNER, TIMEOUT) == folder / "gh"
    assert STORED_TOKEN in _hosts(folder)
    lines = [
        json.loads(line) for path in log_folder().glob("github-apps-*.jsonl") for line in path.read_text().splitlines()
    ]
    assert [(line["level"], line["owner"], line["error"].split(":")[0]) for line in lines] == [
        ("WARNING", OWNER, "GitHub gave no answer to POST /app/installations/7/access_tokens")
    ]


@pytest.mark.parametrize(
    ("headers", "refusal"),
    [
        ({"x-ratelimit-remaining": "0"}, "Forbidden"),
        ({"retry-after": "60"}, "Forbidden"),
        ({}, "You have exceeded a secondary rate limit. Please wait a few minutes."),
    ],
    ids=["remaining-0", "retry-after", "message-only"],
)
def test_a_rate_limit_keeps_a_live_token(  # noqa: PLR0913 -- the fixtures and the values of the cases
    fake_app_github: FakeAppGithub, key_pair: tuple[Path, Path], headers: dict[str, str], refusal: str
) -> None:
    folder = _stored(key_pair[0], timedelta(minutes=50))
    fake_app_github.rate_limit_headers = headers
    fake_app_github.refusal = refusal
    assert renewed_gh_folder(OWNER, TIMEOUT) == folder / "gh"
    assert STORED_TOKEN in _hosts(folder)


def test_a_403_without_a_rate_limit_raises(fake_app_github: FakeAppGithub, key_pair: tuple[Path, Path]) -> None:
    _stored(key_pair[0], timedelta(minutes=50))
    fake_app_github.rate_limit_headers = {}
    fake_app_github.refusal = "Resource not accessible by integration"
    with pytest.raises(YesMergeError, match="got no token: GitHub refused POST .* with 403: Resource not accessible"):
        renewed_gh_folder(OWNER, TIMEOUT)


def test_a_github_without_an_answer_and_an_expired_token_raise(
    fake_app_github: FakeAppGithub, key_pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _stored(key_pair[0], timedelta(minutes=61))
    monkeypatch.setattr(github_app, "API_ROOT", "http://127.0.0.1:1")
    with pytest.raises(YesMergeError, match="the token of the GitHub App of msoikis has expired, and GitHub gave no"):
        renewed_gh_folder(OWNER, TIMEOUT)


def test_a_refused_key_raises_and_names_the_owner(fake_app_github: FakeAppGithub, key_pair: tuple[Path, Path]) -> None:
    folder = _stored(key_pair[0], timedelta(minutes=50))
    fake_app_github.refused_key = True
    with pytest.raises(YesMergeError, match="the GitHub App of msoikis got no token: GitHub refused POST") as raised:
        renewed_gh_folder(OWNER, TIMEOUT)
    assert (STORED_TOKEN in str(raised.value), STORED_TOKEN in _hosts(folder)) == (False, True)


def test_an_owner_without_an_app_has_no_gh_folder(fake_app_github: FakeAppGithub, key_pair: tuple[Path, Path]) -> None:
    _stored(key_pair[0], timedelta(0))
    assert (renewed_gh_folder("yesmerge", TIMEOUT), github_apps.registered_apps()) == (
        None,
        {OWNER: RegisteredApp(app_id=APP_ID, installation_id=7, slug=SLUG)},
    )


def test_the_pass_renews_every_app_and_names_each_failure_after_the_last(
    fake_app_github: FakeAppGithub, key_pair: tuple[Path, Path]
) -> None:
    """The App of `msoikis` renews although the App of `aaa`, the first in order, has lost its key."""
    _stored(key_pair[0], timedelta(hours=2))
    broken = RegisteredApp(app_id=9, installation_id=8, slug="aaa-yesmerge")
    store_app("aaa", broken, AppSecrets(key=SecretBytes(b"key"), token=SecretStr(STORED_TOKEN)))
    github_apps.app_folder("aaa").key(9).unlink()
    expired = (datetime.now(UTC) - timedelta(hours=2)).timestamp()
    os.utime(github_apps.app_folder("aaa").hosts, (expired, expired))
    with pytest.raises(YesMergeError, match=r"^the GitHub App of aaa got no token: .*9\.pem is no file") as raised:
        renew_every_app(TIMEOUT)
    assert len(fake_app_github.issued) == 1
    assert STORED_TOKEN not in str(raised.value)


def test_the_pass_prints_the_end_of_each_token(fake_app_github: FakeAppGithub, key_pair: tuple[Path, Path]) -> None:
    _stored(key_pair[0], timedelta(minutes=30))
    end = (datetime.now(UTC) + timedelta(minutes=30)).astimezone().strftime("%H:%M")
    assert renew_every_app(TIMEOUT) == f"{SLUG}[bot]: token until {end}"
    assert fake_app_github.issued == []


def test_the_renewal_threshold_is_three_runner_passes() -> None:
    assert RENEWAL_THRESHOLD == 3 * PASS_INTERVAL
