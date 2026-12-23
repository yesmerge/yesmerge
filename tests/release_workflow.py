"""The parts of a test that runs a push step of `.github/workflows/release.yml` against a local remote
repository."""

from pathlib import Path

import yaml

RELEASE_WORKFLOW = Path(__file__).parents[1] / ".github" / "workflows" / "release.yml"
#: The longest time that one run of a push step takes in a test.
STEP_TIMEOUT_SECONDS = 60


def last_step_of(job: str) -> str:
    """The shell script of the last step of the workflow's job `job`."""
    workflow = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))
    return workflow["jobs"][job]["steps"][-1]["run"]


def run_before_the_first_push(checkout: Path, command: str) -> None:
    """Make the next push of `checkout` run `command` first, once."""
    hook = checkout / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    lines = ["#!/bin/bash", "set -e", 'rm "$0"', "unset $(git rev-parse --local-env-vars)", command]
    hook.write_text("\n".join(lines) + "\n", encoding="utf-8")
    hook.chmod(0o755)


def refuse_each_push(remote: Path) -> None:
    """Make the bare repository `remote` refuse each push."""
    refusal = remote / "hooks" / "pre-receive"
    refusal.parent.mkdir(exist_ok=True)
    refusal.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    refusal.chmod(0o755)
