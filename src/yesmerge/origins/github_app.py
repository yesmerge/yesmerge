"""The requests of a GitHub App to GitHub's REST API: the read of the App and of its installations,
the request for a token of an installation, and each read that such a token allows, such as the
repositories that it reaches. A request as the App carries a signed request, a JSON Web Token that
`openssl` signs by RS256 with the App's private key. Each request goes by `urllib.request`, because
`gh api` takes a header only as an argument of its command line, where every program of the machine
can read it. No error and no output holds the key, a signed request or a token."""

import base64
import http.client
import json
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path

from pydantic import JsonValue, SecretStr, ValidationError

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.names import TOOL_NAME
from yesmerge.origins import command
from yesmerge.origins.webhooks import RetryLaterError
from yesmerge.platform import openssl_program

#: The root of GitHub's REST API.
API_ROOT = "https://api.github.com"
#: The version of the REST API that each request names.
_API_VERSION = "2022-11-28"
#: The permissions of each token of the agents, the limit of section 3.1 of the design of their GitHub App.
#: A request names exactly these, so that a wider grant of the App never reaches the agents.
TOKEN_PERMISSIONS = {
    "contents": "write",
    "issues": "write",
    "pull_requests": "write",
    "workflows": "write",
    "actions": "read",
    "checks": "read",
    "statuses": "read",
}
#: The permission that GitHub adds to each token by itself.
GITHUB_ADDED_PERMISSIONS = {"metadata": "read"}
#: The life of a signed request. GitHub refuses one that lives longer than ten minutes.
_SIGNED_REQUEST_LIFE = timedelta(minutes=9)
#: How far back a signed request dates its start, so that a clock of GitHub that runs behind accepts it.
_CLOCK_DRIFT = timedelta(minutes=1)
#: The largest page of a list of GitHub's REST API.
_PAGE_SIZE = 100
#: The HTTP status with which GitHub's rate limit refuses a request. GitHub also refuses with 403
#: and a header or a message that names the limit, as `_rate_limited` says.
_TOO_MANY_REQUESTS = 429
#: The words of GitHub's message of a 403 that its primary or its secondary rate limit gave.
_RATE_LIMIT_WORDS = "rate limit"
#: The lowest HTTP status of a failure on GitHub's side.
_FIRST_SERVER_ERROR = 500
#: The text that `openssl dgst -hex` of OpenSSL writes before the signature. LibreSSL writes none.
_HEX_PREFIX_END = "= "


class AppKey(FrozenModel):
    """The credentials of an App: its App ID and the path of its private key."""

    app_id: int
    key: Path


class _Account(FrozenModel):
    login: str


class Installation(FrozenModel):
    """An installation of an App: its id, the account that it belongs to, and the permissions that the
    account granted."""

    id: int
    account: _Account
    permissions: dict[str, str]


class TokenScope(FrozenModel):
    """What a new token may do: the installation that it acts for, its permissions, and the names of
    its repositories without their owner, or None for every repository of the installation."""

    installation_id: int
    permissions: dict[str, str]
    repositories: list[str] | None = None


class InstallationToken(FrozenModel):
    """A token of an installation, and the permissions that GitHub gave it."""

    token: SecretStr
    permissions: dict[str, str]


class _App(FrozenModel):
    slug: str


class _Repository(FrozenModel):
    full_name: str


class _RepositoryPage(FrozenModel):
    total_count: int
    repositories: list[_Repository]


def app_slug(app: AppKey, timeout: float) -> str:
    """The slug of the App, the name in its address, such as `msoikis-yesmerge`."""
    return _parsed(_App, _answer(_api_request("/app", _as_app(app, timeout)), timeout)).slug


def installations(app: AppKey, timeout: float) -> list[Installation]:
    """The installations of the App. A private App has at most one, on the account that owns it."""
    answer = _answer(_api_request(f"/app/installations?per_page={_PAGE_SIZE}", _as_app(app, timeout)), timeout)
    if not isinstance(answer, list):
        raise YesMergeError("GitHub's answer is no list of installations")
    return [_parsed(Installation, item) for item in answer]


def new_token(app: AppKey, installation_id: int, timeout: float) -> InstallationToken:
    """A new token of the agents for the installation, with exactly the permissions of
    `TOKEN_PERMISSIONS`."""
    return scoped_token(app, TokenScope(installation_id=installation_id, permissions=TOKEN_PERMISSIONS), timeout)


def scoped_token(app: AppKey, scope: TokenScope, timeout: float) -> InstallationToken:
    """A new token for exactly `scope`. GitHub refuses the request when the installation lacks one of the
    permissions or the repositories."""
    path = f"/app/installations/{scope.installation_id}/access_tokens"
    body = scope.model_dump(exclude={"installation_id"}, exclude_none=True)
    return _parsed(InstallationToken, _answer(_api_request(path, _as_app(app, timeout), body), timeout))


def read(path: str, token: SecretStr, timeout: float) -> JsonValue:
    """GitHub's JSON answer to a GET of `path` of the REST API with `token`."""
    return _answer(_api_request(path, f"Bearer {token.get_secret_value()}"), timeout)


def installation_repositories(token: SecretStr, timeout: float) -> list[str]:
    """The full names of the repositories that the token reaches, such as `msoikis/devcycle`."""
    names: list[str] = []
    page = 1
    while True:
        path = f"/installation/repositories?per_page={_PAGE_SIZE}&page={page}"
        answer = _parsed(_RepositoryPage, read(path, token, timeout))
        names += [repository.full_name for repository in answer.repositories]
        if len(names) >= answer.total_count or not answer.repositories:
            return names
        page += 1


def _as_app(app: AppKey, timeout: float) -> str:
    """The `Authorization` header of a request as the App: a signed request that lives
    `_SIGNED_REQUEST_LIFE`."""
    now = datetime.now(UTC)
    header = _base64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = {
        "iat": int((now - _CLOCK_DRIFT).timestamp()),
        "exp": int((now + _SIGNED_REQUEST_LIFE).timestamp()),
        "iss": app.app_id,
    }
    signed_text = f"{header}.{_base64url(json.dumps(claims).encode())}"
    return f"Bearer {signed_text}.{_base64url(_signature(app.key, signed_text, timeout))}"


def _signature(key: Path, text: str, timeout: float) -> bytes:
    """The RS256 signature of `text` by the private key in the file `key`. `openssl` reads `text` on
    its standard input, so that its command line holds only the path of the key."""
    if not key.is_file():
        raise YesMergeError(f"{key} is no file; give the path of the App's private key")
    written = command.run([openssl_program(), "dgst", "-sha256", "-hex", "-sign", str(key)], timeout, stdin=text)
    try:
        return bytes.fromhex(written.rpartition(_HEX_PREFIX_END)[2])
    except ValueError as error:
        raise YesMergeError(f"openssl wrote no signature with the key {key}") from error


def _base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _api_request(path: str, authorization: str, body: dict[str, JsonValue] | None = None) -> urllib.request.Request:
    """A GET of `path` of the REST API, or a POST of `body` when `body` is given."""
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": authorization,
        "User-Agent": TOOL_NAME,
        "X-GitHub-Api-Version": _API_VERSION,
    }
    data = None if body is None else json.dumps(body).encode()
    method = "GET" if body is None else "POST"
    return urllib.request.Request(f"{API_ROOT}{path}", data=data, headers=headers, method=method)


def _answer(request: urllib.request.Request, timeout: float) -> JsonValue:
    """GitHub's JSON answer to `request`. A refusal raises `YesMergeError` with GitHub's message. No
    answer, a failure on GitHub's side and the rate limit raise `RetryLaterError`. Neither error holds
    the `Authorization` header, and neither chains the error of `urllib`."""
    asked = f"{request.get_method()} {request.selector}"
    failure: YesMergeError
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        message = _github_message(error)
        retry_later = _rate_limited(error, message) or error.code >= _FIRST_SERVER_ERROR
        failure_type = RetryLaterError if retry_later else YesMergeError
        failure = failure_type(f"GitHub refused {asked} with {error.code}: {message}")
    except (OSError, http.client.HTTPException, json.JSONDecodeError) as error:
        failure = RetryLaterError(f"GitHub gave no answer to {asked}: {error}")
    raise failure


def _rate_limited(error: urllib.error.HTTPError, message: str) -> bool:
    """Whether GitHub's rate limit refused the request: a 429, or a 403 with `x-ratelimit-remaining: 0`,
    with `retry-after` or with a `message` that names a rate limit. Every other 403 refuses the
    credentials or the permissions."""
    if error.code == _TOO_MANY_REQUESTS:
        return True
    return error.code == HTTPStatus.FORBIDDEN and (
        error.headers.get("x-ratelimit-remaining") == "0"
        or "retry-after" in error.headers
        or _RATE_LIMIT_WORDS in message.lower()
    )


def _github_message(error: urllib.error.HTTPError) -> str:
    """The `message` of GitHub's JSON body of an HTTP error, or the error's reason without one."""
    try:
        message = json.loads(error.read()).get("message")
    except OSError, ValueError, AttributeError:
        message = None
    return message if isinstance(message, str) else str(error.reason)


def _parsed[Model: FrozenModel](model: type[Model], answer: JsonValue) -> Model:
    """`answer` as `model`. An answer of another shape raises `YesMergeError`, which names the model."""
    try:
        return model.model_validate(answer)
    except ValidationError as error:
        raise YesMergeError(f"GitHub's answer is no {model.__name__}: {error.error_count()} wrong fields") from None
