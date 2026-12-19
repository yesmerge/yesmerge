"""The environment of the agents for an owner with a GitHub App: the App's `gh` folder and the git
settings by which git pushes to github.com with the App's token, and the environment without an App."""

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import APP_TOKEN, CALL_TIMEOUT
from programs import write_program

from yesmerge.config.github_apps import (
    GH_FOLDER_VARIABLE,
    app_environment,
    app_variables,
    apps_folder,
    without_app,
)
from yesmerge.origins.github_app_token import owner_environment, owner_variables

#: The Python source of a fake gh whose `gh auth git-credential get` answers as gh's own helper does:
#: with the token of `hosts.yml` in the folder that `GH_CONFIG_DIR` names.
_GH_CREDENTIAL_HELPER = (
    "import os, pathlib, re, sys\n"
    "assert sys.argv[1:] == ['auth', 'git-credential', 'get'], sys.argv\n"
    "sys.stdin.read()\n"
    "hosts = (pathlib.Path(os.environ['GH_CONFIG_DIR']) / 'hosts.yml').read_text()\n"
    "print('username=x-access-token')\n"
    "print('password=' + re.search(r'oauth_token: (\\S+)', hosts).group(1))\n"
)
#: A credential helper of the human's own git config, which answers with the human's token.
_HUMANS_HELPER = "!f() { echo username=human; echo password=the-humans-token; }; f"


def test_the_environment_of_an_app_names_its_folder_and_holds_no_token_variable(tmp_path: Path) -> None:
    """gh reads `GH_TOKEN` and `GITHUB_TOKEN` before its folder, so neither stays."""
    base = {"PATH": "/bin", "GH_TOKEN": "a", "GITHUB_TOKEN": "b", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "x"}
    environment = app_environment(base, tmp_path)
    assert environment == {"PATH": "/bin", **app_variables(tmp_path)}
    assert (environment[GH_FOLDER_VARIABLE], environment["GIT_CONFIG_COUNT"]) == (str(tmp_path), "4")
    assert environment["GIT_CONFIG_KEY_0"] == "url.https://github.com/.insteadOf"


@pytest.mark.parametrize("count", [True, False], ids=["with-the-count", "without-the-count"])
def test_without_an_app_the_environment_loses_only_what_an_app_set(count: bool) -> None:
    """The human's own `GH_CONFIG_DIR` and git settings stay."""
    app = app_variables(apps_folder() / "acme" / "gh")
    if not count:
        del app["GIT_CONFIG_COUNT"]
    assert without_app({"PATH": "/bin", **app}) == {"PATH": "/bin"}
    humans = {GH_FOLDER_VARIABLE: "/home/human/gh", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.editor"}
    assert without_app(humans) == humans


def test_an_owner_without_an_app_gets_this_process_environment_without_an_app(
    monkeypatch: pytest.MonkeyPatch, register_app: Callable[[str], Path]
) -> None:
    """A session that holds the App of `acme` writes to a repository of `other` as the human."""
    monkeypatch.setenv(GH_FOLDER_VARIABLE, str(register_app("acme")))
    environment = owner_environment("other", CALL_TIMEOUT)
    assert GH_FOLDER_VARIABLE not in environment
    assert environment["PATH"] == os.environ["PATH"]
    assert owner_variables("other", CALL_TIMEOUT) == {}


def test_an_owner_with_an_app_gets_the_app_in_any_spelling(register_app: Callable[[str], Path]) -> None:
    gh_folder = register_app("acme")
    assert owner_environment("Acme", CALL_TIMEOUT)[GH_FOLDER_VARIABLE] == str(gh_folder)
    assert owner_variables("ACME", CALL_TIMEOUT) == app_variables(gh_folder)


@pytest.mark.skipif(sys.platform == "win32", reason="the sh of Git for Windows finds no batch file `gh.cmd`")
def test_git_pushes_to_an_ssh_address_of_github_over_https_with_the_token_of_the_app(
    tmp_path: Path, register_app: Callable[[str], Path]
) -> None:
    """Real git, with a fake gh first on the PATH and a credential helper in the human's own git config.
    The SSH address becomes an HTTPS address, and gh's helper answers with the App's token in place of
    the human's."""
    programs = tmp_path / "programs"
    write_program(programs, "gh", _GH_CREDENTIAL_HELPER)
    humans_config = tmp_path / "gitconfig"
    humans_config.write_text(f'[credential]\n\thelper = "{_HUMANS_HELPER}"\n', encoding="utf-8")
    base = {
        **os.environ,
        "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
        "GIT_CONFIG_GLOBAL": str(humans_config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    environment = app_environment(base, register_app("acme"))

    def git(*arguments: str, stdin: str = "") -> str:
        done = subprocess.run(
            ["git", *arguments], input=stdin, env=environment, cwd=tmp_path, capture_output=True, text=True, check=True
        )
        return done.stdout

    for address in ("git@github.com:acme/widget.git", "ssh://git@github.com/acme/widget.git"):
        assert git("ls-remote", "--get-url", address).strip() == "https://github.com/acme/widget.git"
    answer = git("credential", "fill", stdin="protocol=https\nhost=github.com\npath=acme/widget.git\n\n")
    assert f"password={APP_TOKEN}" in answer.splitlines()
