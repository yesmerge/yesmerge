"""The helpers that run a container of Docker: the calls of Docker, the wait for the container's
systemd, the token files that the container gets, and the quote of a failed output.

`scripts/linux_scenario.py` and the benchmark's driver, `benchmark/`, import every helper.
`scripts/platform_check.py` imports `last_lines` for its case lines too. Each program imports this
module by its name `container_tools`. The scripts find it beside themselves. The benchmark finds it
because the editable install of `uv run` puts `scripts/` on the path, as `dev-mode-dirs` of
`pyproject.toml` says."""

import subprocess
from pathlib import Path

#: The program of Docker. A test names another program.
DOCKER: tuple[str, ...] = ("docker",)
#: The token of the test account, as `GH_TOKEN=<the token>`.
TEST_ACCOUNT_FILE = Path.home() / ".config" / "yesmerge" / "test-account.env"
#: The Mac's own token file, whose Claude token line the container gets, and no other line.
WORKER_FILE = Path.home() / ".config" / "yesmerge" / "worker.env"
CLAUDE_TOKEN_KEY = "CLAUDE_CODE_OAUTH_TOKEN="
#: The name of the test account's token file in the container.
TEST_ACCOUNT_TOKEN_FILE = "test-account.env"
#: How long the container's systemd may take to boot.
BOOT_SECONDS = 120
#: Waits until systemd opens its socket, which `systemctl` needs, and then until the boot ends. Right
#: after `docker run`, the socket can still be missing, and `systemctl` then fails at once.
BOOT_WAIT = "until [ -S /run/systemd/private ]; do sleep 1; done; systemctl is-system-running --wait"
#: The states of a booted systemd that let the container's units run.
BOOTED_STATES = ("running", "degraded")
#: How many of the last lines of a failed command's output a failure line quotes.
QUOTED_LINES = 3


class ContainerError(Exception):
    """A failed Docker command, or a token file that the container cannot get. Its text is the failure
    line, `fail <the step>: <the reason>`."""


def last_lines(output: str) -> str:
    """The last `QUOTED_LINES` lines of `output` that hold a text, joined by ` | `."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return " | ".join(lines[-QUOTED_LINES:]) or "no output"


def token_files(claude_file: str) -> dict[str, str]:
    """The token files that the container gets, by their names: the test account's file whole, as
    `TEST_ACCOUNT_TOKEN_FILE`, and the Claude token line of `WORKER_FILE`, as `claude_file`. A missing
    file or line raises `ContainerError`."""
    for path in (TEST_ACCOUNT_FILE, WORKER_FILE):
        if not path.is_file():
            raise ContainerError(f"fail credentials: {path} is missing")
    lines = WORKER_FILE.read_text(encoding="utf-8").splitlines()
    token_line = next((line for line in lines if line.startswith(CLAUDE_TOKEN_KEY)), None)
    if token_line is None:
        raise ContainerError(f"fail credentials: {WORKER_FILE} holds no line {CLAUDE_TOKEN_KEY}")
    return {TEST_ACCOUNT_TOKEN_FILE: TEST_ACCOUNT_FILE.read_text(encoding="utf-8"), claude_file: f"{token_line}\n"}


def docker(name: str, *arguments: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run one Docker command, and keep its output. The input and the output are UTF-8, the encoding of
    the Linux container, on every host. Raise `ContainerError` with the line of `name` when Docker
    cannot start."""
    try:
        return subprocess.run(
            [*DOCKER, *arguments],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as error:
        raise ContainerError(f"fail {name}: {error}") from error


def checked_docker(name: str, *arguments: str, stdin: str | None = None) -> str:
    """Run one Docker command, and return its output. Raise `ContainerError` with the line of `name`
    when the command fails."""
    done = docker(name, *arguments, stdin=stdin)
    if done.returncode != 0:
        raise ContainerError(f"fail {name}: exit {done.returncode}: {last_lines(done.stderr + done.stdout)}")
    return done.stdout


def wait_for_boot(container: str) -> None:
    """Wait for the systemd of the started `container`. Raise `ContainerError` when the boot does not end
    in a state of `BOOTED_STATES` within `BOOT_SECONDS`."""
    # `--wait` prints `degraded` and exits 1 when a unit failed, which leaves the container's units able to run.
    boot = docker("boot", "exec", container, "timeout", str(BOOT_SECONDS), "bash", "-c", BOOT_WAIT)
    if boot.stdout.strip() not in BOOTED_STATES:
        raise ContainerError(f"fail boot: exit {boot.returncode}: {last_lines(boot.stderr + boot.stdout)}")
