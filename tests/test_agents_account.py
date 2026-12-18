"""The agents' own GitHub account: the environment of a write under the agents' token, and the git
settings by which git pushes to github.com with that token."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from programs import write_program

from yesmerge.config.agents_account import AGENTS_TOKEN_VARIABLE, agents_environment, with_agents_git

AGENTS_TOKEN = "ghp_the-agents-token"
#: The Python source of a fake gh whose `gh auth git-credential get` answers as gh's own helper does
#: while `GH_TOKEN` is set: with that token.
_GH_CREDENTIAL_HELPER = (
    "import os, sys\n"
    "assert sys.argv[1:] == ['auth', 'git-credential', 'get'], sys.argv\n"
    "sys.stdin.read()\n"
    "print('username=x-access-token')\n"
    "print('password=' + os.environ['GH_TOKEN'])\n"
)
#: A credential helper of the human's own git config, which answers with the human's token.
_HUMANS_HELPER = "!f() { echo username=human; echo password=the-humans-token; }; f"


@pytest.mark.parametrize("content", [None, "", "OTHER=1\n", f"{AGENTS_TOKEN_VARIABLE}=\n"])
def test_a_machine_without_the_agents_token_writes_in_this_process_environment(
    tmp_path: Path, content: str | None
) -> None:
    worker_file = tmp_path / "worker.env"
    if content is None:
        worker_file.unlink()
    else:
        worker_file.write_text(content, encoding="utf-8")
    assert agents_environment() is None


def test_the_agents_token_gives_a_write_the_token_and_the_git_settings_over_this_process_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(AGENTS_TOKEN_VARIABLE, "the-humans-own-token")
    (tmp_path / "worker.env").write_text(f"{AGENTS_TOKEN_VARIABLE}={AGENTS_TOKEN}\n", encoding="utf-8")
    environment = agents_environment()
    assert environment is not None
    assert environment[AGENTS_TOKEN_VARIABLE] == AGENTS_TOKEN
    assert environment["PATH"] == os.environ["PATH"]
    assert environment["GIT_CONFIG_COUNT"] == "4"


@pytest.mark.parametrize("token", [None, ""])
def test_an_environment_without_the_token_gets_no_git_settings(token: str | None) -> None:
    environment = {"PATH": "/bin"} | ({} if token is None else {AGENTS_TOKEN_VARIABLE: token})
    assert with_agents_git(environment) == environment


def test_the_git_settings_replace_the_git_settings_of_the_environment() -> None:
    environment = {AGENTS_TOKEN_VARIABLE: AGENTS_TOKEN, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.editor"}
    settings = with_agents_git(environment)
    assert settings["GIT_CONFIG_COUNT"] == "4"
    assert settings["GIT_CONFIG_KEY_0"] == "url.https://github.com/.insteadOf"
    assert settings[AGENTS_TOKEN_VARIABLE] == AGENTS_TOKEN


@pytest.mark.skipif(sys.platform == "win32", reason="the sh of Git for Windows finds no batch file `gh.cmd`")
def test_git_pushes_to_an_ssh_address_of_github_over_https_with_the_agents_token(tmp_path: Path) -> None:
    """Real git, with a fake gh first on the PATH and a credential helper in the human's own git config.
    The SSH address becomes an HTTPS address, and gh's helper answers in place of the human's."""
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
        AGENTS_TOKEN_VARIABLE: AGENTS_TOKEN,
    }
    environment = with_agents_git(base)

    def git(*arguments: str, stdin: str = "") -> str:
        done = subprocess.run(
            ["git", *arguments], input=stdin, env=environment, cwd=tmp_path, capture_output=True, text=True, check=True
        )
        return done.stdout

    for address in ("git@github.com:acme/widget.git", "ssh://git@github.com/acme/widget.git"):
        assert git("ls-remote", "--get-url", address).strip() == "https://github.com/acme/widget.git"
    answer = git("credential", "fill", stdin="protocol=https\nhost=github.com\npath=acme/widget.git\n\n")
    assert f"password={AGENTS_TOKEN}" in answer.splitlines()
