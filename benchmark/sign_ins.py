"""The sign-ins of Codex and the Antigravity CLI for the containers of the arm `yesmerge`, and the
readiness check of the two reviewers.

`benchmark sign-in` starts a container of the benchmark's image, in which the human signs both CLIs
in as each vendor documents for a machine without a browser: `codex login --device-auth` and
`agy login --no-browser`. The command keeps the files of both sign-ins in `SIGN_INS_FILE` on the
host, and checks them with one short turn of each CLI. `agy` keeps its token in the keyring of the
Secret Service, so the container runs gnome-keyring with a keyring that `KEYRING_PASSWORD` unlocks.

Each `yesmerge` trajectory writes the file into its container through the input of `docker exec`,
runs the same two turns, and writes the sign-ins back at its end, because a CLI can replace its
token while it works. The host's own sign-ins stay apart, so that no container uses a token that the
host's CLIs use too."""

import base64
from pathlib import Path

from container_tools import ContainerError

from benchmark import container

#: The archive of the files of both sign-ins, relative to the home folder of the container's user.
SIGN_INS_FILE = Path.home() / ".config" / "yesmerge" / "benchmark-sign-ins.tar"
SIGNED_IN_PATHS = (".codex/auth.json", ".local/share/keyrings")
#: The password of the container's keyring. The archive on the host keeps the keyring, so the
#: password guards the file no more than the mode of `SIGN_INS_FILE` does.
KEYRING_PASSWORD = "benchmark"
#: Starts the Secret Service of the user's bus with the keyring unlocked.
UNLOCK = (
    f"echo -n {KEYRING_PASSWORD} | gnome-keyring-daemon --replace --unlock --components=secrets --daemonize > /dev/null"
)
#: The sign-ins that the human takes in the container of `benchmark sign-in`.
SIGN_IN = "codex login --device-auth && agy login --no-browser"
#: One short turn of each reviewer CLI. A turn fails when the CLI exits non-zero.
READY_TURNS = (
    'codex exec --skip-git-repo-check "Reply with the one word ready."',
    'agy --print "Reply with the one word ready."',
)
#: The mode of `SIGN_INS_FILE`, which holds tokens: read and write for its owner only.
SIGN_INS_MODE = 0o600
#: The port of the app in the container of `benchmark sign-in`, which serves no app.
UNUSED_PORT = 8000


class SignInError(Exception):
    """A sign-in that is missing or that a CLI refuses. Its text names the next step."""


def sign_in(name: str) -> None:
    """Start the container `name`, let the human sign Codex and the Antigravity CLI in, check them,
    and keep the sign-ins in `SIGN_INS_FILE`, with each token that a turn of the check replaced.
    The container goes away at the end."""
    container.start(name, UNUSED_PORT)
    try:
        if container.interactive(name, f"{UNLOCK}\n{SIGN_IN}") != 0:
            raise SignInError("a sign-in failed: run `benchmark sign-in` again")
        check_ready(name, container.HOME)
        save(name)
    finally:
        container.remove(name)


def check_file() -> None:
    """Raise `SignInError` when `SIGN_INS_FILE` is missing."""
    if not SIGN_INS_FILE.is_file():
        raise SignInError(f"{SIGN_INS_FILE} is missing: run `uv run python -m benchmark sign-in` in a terminal")


def unlock(name: str) -> None:
    """Unlock the keyring of the container `name` again, such as after a restart of the container."""
    container.checked_run(name, UNLOCK)


def write(name: str) -> None:
    """Write the sign-ins of `SIGN_INS_FILE` into the container `name`, and unlock its keyring."""
    check_file()
    archive = base64.b64encode(SIGN_INS_FILE.read_bytes()).decode()
    container.checked_run(name, f"umask 077 && base64 -d | tar -x -C {container.HOME}\n{UNLOCK}", stdin=archive)


def save(name: str) -> None:
    """Keep the sign-ins of the container `name` in `SIGN_INS_FILE`."""
    printed = container.checked_run(name, f"tar -c -C {container.HOME} {' '.join(SIGNED_IN_PATHS)} | base64 -w 0")
    SIGN_INS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SIGN_INS_FILE.touch(mode=SIGN_INS_MODE)
    SIGN_INS_FILE.write_bytes(base64.b64decode(printed))


def check_ready(name: str, folder: str) -> None:
    """Run one short turn of each reviewer CLI in `folder` of the container `name`, and raise
    `SignInError` at a turn that fails."""
    for turn in READY_TURNS:
        try:
            container.checked_run(name, turn, folder)
        except ContainerError as error:
            raise SignInError(f"a reviewer is not ready: {error}; run `benchmark sign-in` again") from error
