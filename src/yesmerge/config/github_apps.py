"""The GitHub Apps that this machine registered, one for each owner of repositories, such as
`msoikis`. The folder `github-apps/<owner>/` beside the machine config holds the files of one App,
each readable by the user alone. The folder's name is the owner's login in lower case, because GitHub
ignores the case of a login. The files are:

- `app.json`: the App ID, the id of the installation and the slug
- `<App ID>.pem`: the private key
- `gh/hosts.yml`: the host `github.com` with the current token, the user `x-access-token` and the
  protocol `https`
- `gh/config.yml`: the line `version: "1"`, so that gh runs no migration of the folder
- `lock`: the lock of the renewal and of the store of an App, which `origins.github_app_token` takes

A token lives `TOKEN_LIFE`, so the time of change of `gh/hosts.yml` gives the end of its token. Each
file is written beside its place and renamed onto it, so that a `gh` call never reads half a file.

The environment of the agents for an owner with an App names the App's `gh` folder by
`GH_FOLDER_VARIABLE`, and holds the git settings of `_AGENTS_GIT_SETTINGS`. gh reads the token from the
folder at each call, and git gets it from gh's credential helper, so a session of any age uses the
token of the last renewal. For an owner without an App, `without_app` takes both away again, and gh
and git sign in as the human."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import SecretStr, ValidationError

from yesmerge import config
from yesmerge.config.paths import GITHUB_APPS_FOLDER_NAME
from yesmerge.models import FrozenModel, YesMergeError

#: The life of a token of an installation, which GitHub sets.
TOKEN_LIFE = timedelta(hours=1)
_APP_FILE = "app.json"
#: The settings of gh's folder: the version of the current layout, so that gh runs no migration.
_GH_CONFIG_TEXT = 'version: "1"\n'
#: The line of `gh/hosts.yml` that holds a token of an App. A `gh auth logout` leaves the file without it.
_APP_TOKEN_LINE = re.compile(r"^\s+oauth_token: ghs_\S+$", re.MULTILINE)
PRIVATE_FOLDER_MODE = 0o700
PRIVATE_FILE_MODE = 0o600
#: The variable by which gh finds its settings folder, and so its sign-in.
GH_FOLDER_VARIABLE = "GH_CONFIG_DIR"
#: The variables of a token that gh reads before its settings folder. An environment of an App holds
#: neither, and the worker environment file's `GH_TOKEN`, the token of the earlier agents' account, has
#: no effect.
GH_TOKEN_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN")
#: The git settings, by the variables `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>` and
#: `GIT_CONFIG_VALUE_<n>`, that push to github.com over HTTPS with the token of gh's folder. The SSH
#: addresses of github.com become HTTPS addresses, because an SSH push signs in with the human's own
#: key. The empty helper clears every credential helper of the human's own git config, such as the
#: keychain's, and gh's helper then answers alone.
_AGENTS_GIT_SETTINGS = (
    ("url.https://github.com/.insteadOf", "git@github.com:"),
    ("url.https://github.com/.insteadOf", "ssh://git@github.com/"),
    ("credential.https://github.com.helper", ""),
    ("credential.https://github.com.helper", "!gh auth git-credential"),
)


class RegisteredApp(FrozenModel):
    """The App of one owner, as `app.json` holds it."""

    app_id: int
    installation_id: int
    slug: str

    @property
    def bot_login(self) -> str:
        """The login under which the App writes, such as `msoikis-yesmerge[bot]`."""
        return f"{self.slug}[bot]"


@dataclass(frozen=True)
class AppFolder:
    """The folder of the App of one owner, and its files."""

    path: Path

    @property
    def app_file(self) -> Path:
        return self.path / _APP_FILE

    @property
    def gh(self) -> Path:
        """gh's settings folder, which `GH_CONFIG_DIR` names."""
        return self.path / "gh"

    @property
    def hosts(self) -> Path:
        return self.gh / "hosts.yml"

    @property
    def lock(self) -> Path:
        return self.path / "lock"

    def key(self, app_id: int) -> Path:
        """The file of the private key of the App `app_id`."""
        return self.path / f"{app_id}.pem"

    def app(self) -> RegisteredApp | None:
        """The App of `app.json`, or None when the folder holds no `app.json`."""
        if not self.app_file.is_file():
            return None
        try:
            return RegisteredApp.model_validate_json(self.app_file.read_text(encoding="utf-8"))
        except ValidationError as error:
            raise YesMergeError(f"{self.app_file} holds no App: {error.error_count()} wrong fields") from None

    def token_end(self) -> datetime:
        """The end of the token of `gh/hosts.yml`: the file's time of change plus `TOKEN_LIFE`. A
        missing file, and one without a token of an App, give the start of the epoch."""
        if not self.hosts.is_file() or not _APP_TOKEN_LINE.search(self.hosts.read_text(encoding="utf-8")):
            return datetime.fromtimestamp(0, UTC)
        return datetime.fromtimestamp(self.hosts.stat().st_mtime, UTC) + TOKEN_LIFE

    def write_hosts(self, token: SecretStr) -> None:
        """Write gh's settings, with `token` as the sign-in of the host `github.com`."""
        self.gh.mkdir(mode=PRIVATE_FOLDER_MODE, exist_ok=True)
        if not (self.gh / "config.yml").is_file():
            write_private(self.gh / "config.yml", _GH_CONFIG_TEXT.encode())
        hosts = f"github.com:\n    oauth_token: {token.get_secret_value()}\n    user: x-access-token\n    git_protocol: https\n"
        write_private(self.hosts, hosts.encode())


def apps_folder() -> Path:
    """The folder of every App of this machine, beside the machine config."""
    return config.MACHINE_CONFIG_PATH.parent / GITHUB_APPS_FOLDER_NAME


def app_folder(owner: str) -> AppFolder:
    """The folder of the App of `owner`, in any spelling of the login."""
    return AppFolder(apps_folder() / owner.lower())


def registered_apps() -> dict[str, RegisteredApp]:
    """Each App of this machine, by its owner's login in lower case."""
    found = {path.parent.name: AppFolder(path.parent).app() for path in apps_folder().glob(f"*/{_APP_FILE}")}
    return {owner: app for owner, app in sorted(found.items()) if app is not None}


def app_variables(gh_folder: Path) -> dict[str, str]:
    """The variables that give a gh or git call the App whose `gh` settings folder is `gh_folder`: the
    folder, and the git settings of `_git_settings`."""
    return {GH_FOLDER_VARIABLE: str(gh_folder), **_git_settings()}


def app_environment(environment: Mapping[str, str], gh_folder: Path) -> dict[str, str]:
    """`environment` with the variables of `app_variables` over it, and without `GH_TOKEN_VARIABLES`,
    which gh would read before the folder."""
    kept = {name: value for name, value in environment.items() if name not in GH_TOKEN_VARIABLES}
    return kept | app_variables(gh_folder)


def without_app(environment: Mapping[str, str]) -> dict[str, str]:
    """`environment` without the variables of `app_variables`: its `GH_FOLDER_VARIABLE` when that names a
    folder below `apps_folder`, and each git variable whose value is the one of `_git_settings`. A
    session can hold the settings without `GIT_CONFIG_COUNT`, as a worker of 2026-12-19 did, so each
    variable goes on its own. gh then reads its default folder, and git uses the human's own
    credentials."""
    settings = _git_settings()
    kept = {name: value for name, value in environment.items() if settings.get(name) != value}
    folder = kept.get(GH_FOLDER_VARIABLE)
    if folder is not None and Path(folder).is_relative_to(apps_folder()):
        del kept[GH_FOLDER_VARIABLE]
    return kept


def _git_settings() -> dict[str, str]:
    """The variables of the git settings of `_AGENTS_GIT_SETTINGS`, numbered from 0."""
    settings = {"GIT_CONFIG_COUNT": str(len(_AGENTS_GIT_SETTINGS))}
    for index, (key, value) in enumerate(_AGENTS_GIT_SETTINGS):
        settings |= {f"GIT_CONFIG_KEY_{index}": key, f"GIT_CONFIG_VALUE_{index}": value}
    return settings


def write_private(path: Path, data: bytes) -> None:
    """Write `data` into a new file beside `path` that only the user can read, and rename it onto `path`."""
    draft = path.with_name(f"{path.name}.new")
    draft.unlink(missing_ok=True)
    with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE_MODE), "wb") as file:
        file.write(data)
    draft.replace(path)
