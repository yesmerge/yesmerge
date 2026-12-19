"""The token of each GitHub App of `config.github_apps`: its renewal, and the store of a new App with
its key and its first token. Both take the lock of the App's folder, so that one writer at a time
changes the folder."""

import os
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import SecretBytes, SecretStr

from yesmerge.config.github_apps import (
    PRIVATE_FILE_MODE,
    PRIVATE_FOLDER_MODE,
    TOKEN_LIFE,
    AppFolder,
    RegisteredApp,
    app_environment,
    app_folder,
    app_variables,
    registered_apps,
    without_app,
    write_private,
)
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.origins import github_app
from yesmerge.origins.webhooks import RetryLaterError
from yesmerge.store.connection import take_lock
from yesmerge.store.logs import append_log_line

#: The remaining life below which a renewal replaces a token: three times `PASS_INTERVAL` of
#: `domain.runner`, the time between two runner passes, so that a token outlives two missed passes.
#: The package `origins` imports no `domain`, so a test checks the product.
RENEWAL_THRESHOLD = timedelta(minutes=15)
#: The log of a renewal that kept a live token, because GitHub gave no answer.
GITHUB_APPS_LOG = "github-apps"
#: The seconds that a renewal or a store waits for the lock of an App.
_LOCK_WAIT_SECONDS = 60


class AppSecrets(FrozenModel):
    """The private key of an App, as the downloaded file holds it, and a token of its installation."""

    key: SecretBytes
    token: SecretStr


class RenewalWarningLine(FrozenModel):
    """One line of `GITHUB_APPS_LOG`: the owner of the App and GitHub's failure."""

    owner: str
    error: str


def renewed_gh_folder(owner: str, timeout: float) -> Path | None:
    """The `gh` settings folder of the App of `owner`, after a renewal when its token has less than
    `RENEWAL_THRESHOLD` of its life left, or None when this machine registered no App of `owner`. Two
    renewals at once ask GitHub once. When GitHub gives no answer, the renewal keeps a token that still
    lives, and logs one WARNING line. With an expired token, and when GitHub refuses the key or the
    installation, the renewal raises `YesMergeError`, which names the owner."""
    folder = app_folder(owner)
    if not folder.app_file.is_file():
        return None
    with _locked(folder):
        app = folder.app()
        if app is not None and folder.token_end() - datetime.now(UTC) < RENEWAL_THRESHOLD:
            _renew(owner, app, timeout)
    return folder.gh


def owner_environment(owner: str, timeout: float) -> dict[str, str]:
    """The environment of a gh or git call that writes to a repository of `owner`: this process's
    environment with the App of `owner` after `renewed_gh_folder`, or without every App when this
    machine registered no App of `owner`. A failed renewal raises, so that no write of an owner with
    an App falls back to the human's sign-in."""
    gh_folder = renewed_gh_folder(owner, timeout)
    if gh_folder is None:
        return without_app(os.environ)
    return app_environment(os.environ, gh_folder)


def owner_variables(owner: str, timeout: float) -> dict[str, str]:
    """The variables of `app_variables` that give a worker or a headless run of a project of `owner` the
    App of `owner`, after `renewed_gh_folder`, or none when this machine registered no App of `owner`."""
    gh_folder = renewed_gh_folder(owner, timeout)
    return {} if gh_folder is None else app_variables(gh_folder)


def renew_every_app(timeout: float) -> str:
    """Renew the token of each App of this machine, as `renewed_gh_folder` says, and return one line per
    App with the end of its token. A failed App leaves the renewal of the others as it is, and after the
    last App, one `YesMergeError` names each failure."""
    lines: list[str] = []
    failures: list[str] = []
    for owner, app in registered_apps().items():
        try:
            renewed_gh_folder(owner, timeout)
        except YesMergeError as error:
            failures.append(str(error))
            continue
        token_end = app_folder(owner).token_end().astimezone().strftime("%H:%M")
        lines.append(f"{app.bot_login}: token until {token_end}")
    if failures:
        raise YesMergeError("; ".join(failures))
    return "\n".join(lines)


def store_app(owner: str, app: RegisteredApp, secrets: AppSecrets) -> None:
    """Store `app` of `owner` with its key and its token, in place of an App that `owner` had. The time
    of change of `gh/hosts.yml` steps back by `TOKEN_LIFE` first, so that after a stop between two
    files, the next renewal replaces the token of the earlier App. `app.json` names the key's file, so
    a stop never joins the key of one App with the App ID of another."""
    folder = app_folder(owner)
    with _locked(folder):
        if folder.hosts.is_file():
            expired = (datetime.now(UTC) - TOKEN_LIFE).timestamp()
            os.utime(folder.hosts, (expired, expired))
        key = folder.key(app.app_id)
        write_private(key, secrets.key.get_secret_value())
        write_private(folder.app_file, app.model_dump_json().encode())
        folder.write_hosts(secrets.token)
        for stale_key in folder.path.glob("*.pem"):
            if stale_key != key:
                stale_key.unlink()


@contextmanager
def _locked(folder: AppFolder) -> Generator[None]:
    """Hold the lock of the App in `folder`, which the folder's `lock` file carries."""
    folder.path.mkdir(mode=PRIVATE_FOLDER_MODE, parents=True, exist_ok=True)
    folder.lock.touch(mode=PRIVATE_FILE_MODE)
    with folder.lock.open("a") as handle:
        take_lock(handle, _LOCK_WAIT_SECONDS)
        yield


def _renew(owner: str, app: RegisteredApp, timeout: float) -> None:
    folder = app_folder(owner)
    credentials = github_app.AppKey(app_id=app.app_id, key=folder.key(app.app_id))
    try:
        token = github_app.new_token(credentials, app.installation_id, timeout)
    except RetryLaterError as error:
        now = datetime.now(UTC)
        if folder.token_end() <= now:
            raise YesMergeError(f"the token of the GitHub App of {owner} has expired, and {error}") from None
        append_log_line(GITHUB_APPS_LOG, now, "WARNING", RenewalWarningLine(owner=owner, error=str(error)))
        return
    except YesMergeError as error:
        raise YesMergeError(f"the GitHub App of {owner} got no token: {error}") from None
    folder.write_hosts(token.token)
