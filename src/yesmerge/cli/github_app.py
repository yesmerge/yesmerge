"""The command `yesmerge github-app add`, which checks a GitHub App of an owner of repositories on
GitHub, and stores it in the App's folder of `config.github_apps`. A failed check stores nothing."""

from pathlib import Path

from pydantic import SecretBytes, SecretStr

from yesmerge.config import load_machine_config
from yesmerge.config.github_apps import RegisteredApp, app_folder
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.origins import github_app
from yesmerge.origins.github_app import GITHUB_ADDED_PERMISSIONS, TOKEN_PERMISSIONS, AppKey, Installation
from yesmerge.origins.github_app_token import AppSecrets, store_app
from yesmerge.origins.webhooks import RetryLaterError


def add(owner: str, app_id: int, key: Path) -> int:
    """Check on GitHub that the App `app_id`, signed by the private key in the file `key`, is installed
    on the account `owner`, and that GitHub gives its installation a token for exactly
    `TOKEN_PERMISSIONS`. Then store the App, and print the bot's login, the repositories that the
    installation reaches, each permission of the App that no token gets, and the downloaded key to
    delete."""
    timeout = load_machine_config().call_timeout_seconds
    credentials = AppKey(app_id=app_id, key=key)
    slug = github_app.app_slug(credentials, timeout)
    installation = _installation_of(credentials, owner, timeout)
    reach = checked_reach(credentials, installation.id, timeout)
    app = RegisteredApp(app_id=app_id, installation_id=installation.id, slug=slug)
    store_app(owner, app, AppSecrets(key=SecretBytes(key.read_bytes()), token=reach.token))
    noun = "repository" if len(reach.repositories) == 1 else "repositories"
    print(f"{app.bot_login} can write to {len(reach.repositories)} {noun}: {', '.join(reach.repositories)}")
    unused = sorted(set(installation.permissions) - set(TOKEN_PERMISSIONS | GITHUB_ADDED_PERMISSIONS))
    if unused:
        print(f"no token of the agents gets these permissions of the App: {', '.join(unused)}")
    if not key.resolve().is_relative_to(app_folder(owner).path.resolve()):
        print(f"delete the downloaded key: {key}")
    return 0


class AppReach(FrozenModel):
    """A new token of an installation, and the full names of the repositories that it reaches."""

    token: SecretStr
    repositories: list[str]


def checked_reach(credentials: AppKey, installation_id: int, timeout: float) -> AppReach:
    """A new token of the installation, after a check that GitHub gave it exactly `TOKEN_PERMISSIONS`,
    and the repositories that it reaches. A missing permission raises `YesMergeError`, which names the
    permissions to give."""
    try:
        token = github_app.new_token(credentials, installation_id, timeout)
    except RetryLaterError:
        raise
    except YesMergeError as error:
        raise YesMergeError(f"{error}; give the App the permissions {_listed(TOKEN_PERMISSIONS)}") from None
    expected = TOKEN_PERMISSIONS | GITHUB_ADDED_PERMISSIONS
    if token.permissions != expected:
        raise YesMergeError(f"GitHub gave a token for {_listed(token.permissions)}, not for {_listed(expected)}")
    return AppReach(token=token.token, repositories=github_app.installation_repositories(token.token, timeout))


def _installation_of(credentials: AppKey, owner: str, timeout: float) -> Installation:
    """The installation of the App on the account `owner`, in any spelling of the login."""
    found = github_app.installations(credentials, timeout)
    match = next((each for each in found if each.account.login.lower() == owner.lower()), None)
    if match is None:
        accounts = ", ".join(each.account.login for each in found) or "no account"
        raise YesMergeError(
            f"the App {credentials.app_id} is installed on {accounts}, not on {owner}; "
            f"register an App of {owner}, and install it on {owner}"
        )
    return match


def _listed(permissions: dict[str, str]) -> str:
    return ", ".join(f"{name}: {level}" for name, level in sorted(permissions.items()))
