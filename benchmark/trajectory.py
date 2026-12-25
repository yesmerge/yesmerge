"""One trajectory, and the driver's reads in its container that every arm shares: the head of the
default branch, the driver's own `verify`, and the test of a delivery."""

from dataclasses import dataclass
from pathlib import Path

from container_tools import last_lines
from pydantic import ValidationError

from benchmark import container, records
from benchmark.container import HOME, TOKENS
from benchmark.records import RECORDS_FILE, AnyRecord, append
from benchmark.roadmap import Roadmap
from yesmerge.models import FrozenModel
from yesmerge.models.deliveries import Probe

#: The name of the file with the Claude token line in the folder `TOKENS` of the container, and the
#: line that gives a shell of the container the token.
CLAUDE_TOKEN_FILE = "claude.env"
CLAUDE_TOKEN_LINE = f"set -a && . {TOKENS}/{CLAUDE_TOKEN_FILE} && set +a"
#: The default branch of every trajectory's repository.
DEFAULT_BRANCH = "main"


class RunError(Exception):
    """A trajectory that cannot go on, such as a seed whose app does not answer."""


class _VerifyOutput(FrozenModel):
    """What the roadmap folder's `verify` prints."""

    probes: tuple[Probe, ...]


@dataclass(frozen=True)
class Trajectory:
    """One trajectory: its arm, its block, its roadmap, its container, which also names its
    repository, the host's port of the app, and its folder on the host. `tokens` holds the token
    values that the driver wrote into the container: at a new trajectory the values of the written
    files, and at a resume the values of the token files of the container and of the host.
    `claude_alone` marks a test run of the arm `yesmerge` with the Claude reviewer alone."""

    arm: str
    block: int
    roadmap: Roadmap
    container: str
    port: int
    folder: Path
    tokens: tuple[str, ...] = ()
    claude_alone: bool = False

    @property
    def signed_in(self) -> bool:
        """Whether the container holds the sign-ins of Codex and the Antigravity CLI."""
        return self.arm == "yesmerge" and not self.claude_alone

    @property
    def checkout(self) -> str:
        """The arm's checkout in the container, from which production runs."""
        return f"{HOME}/{self.container}"

    @property
    def app_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def write(self, record: AnyRecord) -> None:
        append(self.folder / RECORDS_FILE, record)

    def records(self) -> list[AnyRecord]:
        return records.read(self.folder / RECORDS_FILE)

    def run(self, script: str) -> str:
        """Run the shell lines `script` in the arm's checkout, and return their output. A failure
        raises `ContainerError`."""
        return container.checked_run(self.container, script, self.checkout)


def verified(trajectory: Trajectory) -> bool:
    """Whether the roadmap folder's own `verify`, run in the arm's checkout, shows no red probe."""
    done = container.run_host_script(trajectory.container, trajectory.roadmap.verify, trajectory.checkout)
    if done.returncode != 0:
        raise RunError(f"the roadmap's verify failed: exit {done.returncode}: {last_lines(done.stderr)}")
    try:
        probes = _VerifyOutput.model_validate_json(done.stdout).probes
    except ValidationError as error:
        raise RunError(f"the roadmap's verify printed no probes: {last_lines(done.stdout)}") from error
    return bool(probes) and all(probe.passed for probe in probes)


def default_head(trajectory: Trajectory) -> str:
    """The head of the default branch on GitHub."""
    return trajectory.run(f"git ls-remote origin refs/heads/{DEFAULT_BRANCH}").split()[0]


def delivered(trajectory: Trajectory, before: str | None, *, needs_commit: bool) -> bool:
    """Whether the arm delivered the item: the app serves the head of the default branch, and the
    roadmap folder's own `verify` shows no red probe. With `needs_commit`, the head must also differ
    from `before`, the head at the hand-over."""
    head = default_head(trajectory)
    served = container.served_commit(trajectory.container, trajectory.roadmap.port)
    return (head != before or not needs_commit) and served == head and verified(trajectory)
