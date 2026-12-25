"""The container of a trajectory: an Ubuntu container with systemd, built from
`benchmark/image/Dockerfile`, in which the arm works as the new user `USER`. Each function runs one
Docker command. A failed Docker command raises `ContainerError` with the failed call."""

import subprocess
from pathlib import Path

#: The program of Docker. A test names another program.
DOCKER: tuple[str, ...] = ("docker",)
#: The image that `benchmark/image/Dockerfile` builds.
IMAGE = "yesmerge-benchmark"
#: The new user of the image of `scripts/linux_scenario/Dockerfile`, which the benchmark's image keeps.
USER = "yesmerge-test"
HOME = f"/home/{USER}"
#: The folder in the container that holds the token files, readable only by `USER`.
TOKENS = f"{HOME}/.benchmark"
#: How long the container's systemd may take to boot.
BOOT_SECONDS = 120
#: Waits until systemd opens its socket, and then until the boot ends, as `scripts/linux_scenario.py` does.
BOOT_WAIT = "until [ -S /run/systemd/private ]; do sleep 1; done; systemctl is-system-running --wait"
#: The states of a booted systemd.
BOOTED_STATES = ("running", "degraded")
#: The lines that each shell of `USER` runs first: the user's systemd, whose bus also carries the
#: keyring of the Antigravity CLI, and the PATH of the installed programs.
PREAMBLE = (
    'export XDG_RUNTIME_DIR="/run/user/$(id -u)"\n'
    'export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"\n'
    'export PATH="$HOME/.local/bin:$PATH"\nset -euo pipefail\n'
)
#: The most output lines that a failure quotes.
QUOTED_LINES = 3
#: Prints the head of the checkout from which the process on a port runs, the time of the head's last
#: move and the start of the process, both in seconds since 1970, or `unknown` without such a process.
_SERVED = """\
pid="$(ss -ltnpH "sport = :{port}" | grep -o 'pid=[0-9]*' | head -n 1 | cut -d= -f2 || true)"
top="$(git -C "$(readlink "/proc/$pid/cwd" || true)" rev-parse --show-toplevel 2> /dev/null || true)"
if [ -z "$pid" ] || [ -z "$top" ]; then echo unknown; exit 0; fi
moved="$(git -C "$top" reflog -1 --date=unix --format=%gd HEAD | tr -dc 0-9)"
echo "$(git -C "$top" rev-parse HEAD) $moved $(( $(date +%s) - $(ps -o etimes= -p "$pid") ))"
"""


class ContainerError(Exception):
    """A Docker command that failed. Its text names the call and quotes its output."""


def _docker(name: str, *arguments: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run one Docker command, and raise `ContainerError` with the line of `name` when Docker cannot
    start."""
    try:
        return subprocess.run(
            [*DOCKER, *arguments], input=stdin, capture_output=True, text=True, errors="replace", check=False
        )
    except OSError as error:
        raise ContainerError(f"fail {name}: {error}") from error


def _checked(name: str, *arguments: str, stdin: str | None = None) -> str:
    """Run one Docker command, and return its output. A failure raises `ContainerError`."""
    done = _docker(name, *arguments, stdin=stdin)
    if done.returncode != 0:
        raise ContainerError(f"fail {name}: exit {done.returncode}: {last_lines(done.stderr + done.stdout)}")
    return done.stdout


def last_lines(output: str) -> str:
    """The last `QUOTED_LINES` lines of `output` that hold a text, joined by ` | `."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return " | ".join(lines[-QUOTED_LINES:]) or "no output"


def build(image: str, folder: Path) -> None:
    """Build the image `image` from the Dockerfile of `folder`."""
    _checked(f"image {image}", "image", "build", "--quiet", "--tag", image, str(folder))


def start(container: str, port: int) -> int:
    """Start the container `container`, wait for its systemd, and return the port of the host to
    which Docker publishes the app's port `port`, on the host's loopback address only."""
    publish = f"127.0.0.1::{port}"
    _checked(
        "start", "run", "--detach", "--privileged", "--cgroupns=host", "--publish", publish, "--name", container, IMAGE
    )
    boot = _docker("boot", "exec", container, "timeout", str(BOOT_SECONDS), "bash", "-c", BOOT_WAIT)
    if boot.stdout.strip() not in BOOTED_STATES:
        raise ContainerError(f"fail boot: exit {boot.returncode}: {last_lines(boot.stderr + boot.stdout)}")
    published = _checked("port", "port", container, f"{port}/tcp")
    return int(published.splitlines()[0].rsplit(":", 1)[1])


def run(container: str, script: str, folder: str = HOME, stdin: str | None = None) -> subprocess.CompletedProcess[str]:  # noqa: PLR0913 -- a bundle of the folder and the input would serve no other call
    """Run the shell lines `script` as `USER` in `folder` of `container`, with `stdin` as their input."""
    interactive = [] if stdin is None else ["--interactive"]
    arguments = ["exec", *interactive, "--user", USER, "--workdir", folder, container, "bash", "-c", PREAMBLE + script]
    return _docker("exec", *arguments, stdin=stdin)


def checked_run(container: str, script: str, folder: str = HOME, stdin: str | None = None) -> str:  # noqa: PLR0913 -- a bundle of the folder and the input would serve only `run` and this function
    """`run`, which returns the output, and raises `ContainerError` with the last lines when the
    script fails."""
    done = run(container, script, folder, stdin)
    if done.returncode != 0:
        first = script.strip().splitlines()[0]
        raise ContainerError(f"fail {first}: exit {done.returncode}: {last_lines(done.stderr + done.stdout)}")
    return done.stdout


def interactive(container: str, script: str) -> int:
    """Run the shell lines `script` as `USER` in `container` on the terminal of this process, so that
    the human answers its questions, and return its exit status."""
    arguments = ["exec", "--interactive", "--tty", "--user", USER, "--workdir", HOME, container, "bash", "-c"]
    try:
        return subprocess.run([*DOCKER, *arguments, PREAMBLE + script], check=False).returncode
    except OSError as error:
        raise ContainerError(f"fail exec: {error}") from error


def write_tokens(container: str, files: dict[str, str]) -> None:
    """Write each token file of `files` into `TOKENS`, through the input of `docker exec`, so that no
    command line and no output holds a token."""
    for name, content in files.items():
        checked_run(container, f"umask 077 && mkdir -p {TOKENS} && cat > {TOKENS}/{name}", stdin=content)


def run_host_script(container: str, script: Path, folder: str) -> subprocess.CompletedProcess[str]:
    """Run the host's script `script` with bash in `folder` of `container`, through the input of
    `docker exec`, so that no file of the container replaces it."""
    return run(container, "bash -s", folder, stdin=script.read_text(encoding="utf-8"))


def served_commit(container: str, port: int) -> str | None:
    """The commit that the app on `port` serves: the head of the checkout from which its process
    runs. None when no process listens on `port`, and when the head moved after the process
    started, because the process then runs older code."""
    printed = checked_run(container, _SERVED.format(port=port)).split()
    if printed == ["unknown"]:
        return None
    head, moved_at, started_at = printed
    return head if int(moved_at) <= int(started_at) else None


def copy_out(container: str, source: str, target: Path) -> None:
    """Copy the folder `source` of `container` to the new folder `target` of the host."""
    _checked("copy", "cp", f"{container}:{source}", str(target))


def remove(container: str) -> None:
    """Remove `container` with its token files."""
    _checked(f"remove {container}", "rm", "--force", container)
