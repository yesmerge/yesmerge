"""Scenario A on Linux, and scenario B when the setup changed, as sections 3.3 and 3.8 of
`docs/specs/2026-12-23-weekly-release-design.md` give them. The worker of a release runs it on the
maintainer's Mac, from a checkout of YesMerge:

    uv run python scripts/linux_scenario.py [--since v<the newest release>]

The script starts a new Ubuntu container with systemd from `scripts/linux_scenario/Dockerfile`, and
runs the checkout's `HEAD` in it as the new user `yesmerge-test`. That user installs the
prerequisites as the manual says, then runs steps 2 to 5 and 7 of **The order of a test day.** of
`docs/specs/2026-12-14-linux-and-windows-design.md`, without the phase `after-restart`, and without
scenario C. Step 5 runs scenario B only when `--since` names a tag, and a file of `SETUP_PATHS`
changed between the tag and `HEAD`. Scenario B then reads the guide at `HEAD` on GitHub, so push `HEAD`
first. The script prints whether B runs, each line of the phases and the drivers, then `passed` or
`failed: <the number of failed cases>`, and exits 1 on a failed case. It stops at the first failed step,
and always removes the container. The image stays, so that the next run builds it from Docker's cache.
After every earlier step passed, the last step deletes the run's repositories and each repository of
`REPOSITORY_PREFIXES` that is more than 24 hours old. A run that fails before that step keeps its
repositories for a look.

The script reads `~/.config/yesmerge/test-account.env` and the line `CLAUDE_CODE_OAUTH_TOKEN` of
`~/.config/yesmerge/worker.env`, and writes their values only into the container, through the input
of `docker exec`. It prints neither value."""

import argparse
import random
import string
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from platform_check import last_lines

from yesmerge.cli.watchdog import HEARTBEAT_FILE_NAME
from yesmerge.domain.runner import PASS_INTERVAL, PASS_LAUNCH_BUDGET, PASS_TAIL
from yesmerge.store.connection import STATE_FOLDER

#: The checkout of YesMerge's repository that holds this script, whose `HEAD` the scenario runs.
REPOSITORY = Path(__file__).resolve().parents[1]
#: The folder of the Dockerfile of the scenario's machine.
IMAGE_FOLDER = REPOSITORY / "scripts" / "linux_scenario"
#: The image that the Dockerfile builds. Docker keeps it between runs.
IMAGE = "yesmerge-linux-scenario"
#: The program of Docker. A test names another program.
DOCKER: tuple[str, ...] = ("docker",)
#: The token of the test account, as `GH_TOKEN=<the token>`.
TEST_ACCOUNT_FILE = Path.home() / ".config" / "yesmerge" / "test-account.env"
#: The Mac's own token file, whose Claude token line the container gets, and no other line.
WORKER_FILE = Path.home() / ".config" / "yesmerge" / "worker.env"
CLAUDE_TOKEN_KEY = "CLAUDE_CODE_OAUTH_TOKEN="
#: The new user of the container, whose home folder holds the clone and the sample.
USER = "yesmerge-test"
#: The folder in the container that holds the two token files and the bundle, readable only by `USER`.
INBOX = "~/linux-scenario"
#: The path of the bundle of `HEAD` in the container.
BUNDLE = "/tmp/head.bundle"
#: How many random letters end the name of a container and of a repository of a run.
RANDOM_LETTERS = 6
#: The start of the name of each sample repository of scenario A under the test account.
SAMPLE_PREFIX = "tasklist-go-linux-"
#: The start of the name of each project repository of scenario B under the test account.
PROJECT_PREFIX = "cart-linux-"
#: The starts of the names of the repositories that the deletion step removes.
REPOSITORY_PREFIXES = (SAMPLE_PREFIX, PROJECT_PREFIX)
#: The paths of the guide, of the code of its setup commands, such as `yesmerge init` and `yesmerge project
#: trial`, and of the checkup. The list leaves out a command that other flows run too, such as `yesmerge
#: backlog file`. Only scenario B runs the readiness trial and the checkup, on an existing project.
SETUP_PATHS = (
    "docs/setup.md",
    "plugin/skills/project-checkup",
    "src/yesmerge/cli/checkup_picks.py",
    "src/yesmerge/cli/doctor.py",
    "src/yesmerge/cli/init.py",
    "src/yesmerge/cli/plugin_check.py",
    "src/yesmerge/cli/project.py",
    "src/yesmerge/cli/project_instructions.py",
    "src/yesmerge/cli/readiness_trial.py",
    "src/yesmerge/cli/service.py",
    "src/yesmerge/cli/setup_steps.py",
    "src/yesmerge/cli/standards.py",
    "src/yesmerge/cli/worktrees_entry.py",
    "src/yesmerge/project",
    "src/yesmerge/prompts/init",
    "src/yesmerge/prompts/worker/checkup_issue.md",
)
#: The scenario file of scenario B in the clone.
SCENARIO_B = "~/yesmerge/tests/setup_scenarios/b-typescript.toml"
#: The age in hours after which a repository of a run belongs to a run that has ended. A Linux test day
#: uses the same prefixes and fits in one working day, which is longer than a release run.
ENDED_RUN_HOURS = 24
#: The most repositories of the test account that the deletion step reads.
REPOSITORY_LIST_LIMIT = 1000
#: How long the container's systemd may take to boot.
BOOT_SECONDS = 120
#: Waits until systemd opens its socket, which `systemctl` needs, and then until the boot ends. Right
#: after `docker run`, the socket can still be missing, and `systemctl` then fails at once.
BOOT_WAIT = "until [ -S /run/systemd/private ]; do sleep 1; done; systemctl is-system-running --wait"
#: The states of a booted systemd that let the scenario's units run.
BOOTED_STATES = ("running", "degraded")
#: The free memory in GB that a launch of a worker needs in the container.
MEMORY_FLOOR_GB = 1.0
#: The lines that each step's shell runs first: the user's systemd and the PATH of the installed programs.
PREAMBLE = (
    'export XDG_RUNTIME_DIR="/run/user/$(id -u)"',
    'export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"',
    'export PATH="$HOME/.local/bin:/usr/local/go/bin:$PATH"',
    "set -euo pipefail",
)
#: The prerequisites by the manual's route for a new user on Linux, plus Go and a git identity.
PREREQUISITES = (
    "sudo apt-get update -q",
    "sudo apt-get install -y -q git",
    "sudo mkdir -p -m 755 /etc/apt/keyrings /etc/apt/sources.list.d",
    "curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg"
    " | sudo tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null",
    'echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg]'
    ' https://cli.github.com/packages stable main" | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null',
    "sudo apt-get update -q",
    "sudo apt-get install -y -q gh",
    "curl -LsSf https://astral.sh/uv/install.sh | sh",
    "curl -fsSL https://claude.ai/install.sh | bash",
    'curl -fsSL "https://go.dev/dl/$(curl -fsSL "https://go.dev/VERSION?m=text" | head -n 1)'
    '.linux-$(dpkg --print-architecture).tar.gz" | sudo tar -C /usr/local -xz',
    f'git config --global user.name "{USER}"',
    f'git config --global user.email "{USER}@users.noreply.github.com"',
)
#: Node 22, which the TypeScript project of scenario B needs, as on a test day.
NODE = (
    "curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -",
    "sudo apt-get install -y -q nodejs",
)
#: The phases of `scripts/platform_check.py`, run from the clone.
CHECK = "cd ~/yesmerge && uv run --quiet python scripts/platform_check.py"
#: The longest wait for the first runner pass: `stale_after()` of the watchdog while no project's runner is on.
FIRST_PASS_SECONDS = int((PASS_INTERVAL + PASS_LAUNCH_BUDGET + PASS_TAIL).total_seconds())
#: The pause between two looks for the runner's heartbeat.
FIRST_PASS_POLL_SECONDS = 10
#: The runner's heartbeat file, which the phase `jobs` reads, in the home folder of `USER`.
HEARTBEAT = f"~/{(STATE_FOLDER / HEARTBEAT_FILE_NAME).relative_to(Path.home()).as_posix()}"
#: Waits until the first runner pass writes its heartbeat.
FIRST_PASS = (
    f"timeout {FIRST_PASS_SECONDS} bash -c 'until [ -e {HEARTBEAT} ]; do sleep {FIRST_PASS_POLL_SECONDS}; done'"
)


class Step(NamedTuple):
    """One step in the container: its name, its shell lines, and whether the script prints its output.
    A quiet step's output shows only in its failure line."""

    name: str
    lines: Sequence[str]
    printed: bool


class ScenarioError(Exception):
    """A failure before the steps, such as a missing token file. Its text is the failure line."""


def scenario_steps(sample: str, project: str | None) -> list[Step]:
    """The steps of scenario A on the sample repository `sample` of the test account, and of scenario B on
    the new repository `project` when `project` is not None. B runs on the machine that A set up, before
    the phase `uninstall`, as on a test day."""
    if project is None:
        return [*scenario_a_steps(sample, PREREQUISITES), *closing_steps([sample])]
    scenario_b = Step(
        "scenario B",
        [
            f'uv run --quiet ~/yesmerge/scripts/setup_scenario.py {SCENARIO_B} "$(gh api user --jq .login)/{project}"'
            ' --guide-ref "$(git -C ~/yesmerge rev-parse HEAD)"'
        ],
        printed=True,
    )
    return [*scenario_a_steps(sample, (*PREREQUISITES, *NODE)), scenario_b, *closing_steps([sample, project])]


def closing_steps(repositories: Sequence[str]) -> list[Step]:
    """The phase `uninstall`, then the deletion of the run's `repositories` and of the old ones."""
    return [
        Step("uninstall", [f"{CHECK} uninstall"], printed=True),
        Step("delete repositories", deletion_lines(repositories), printed=True),
    ]


def scenario_a_steps(sample: str, prerequisites: Sequence[str]) -> list[Step]:
    """The steps of scenario A up to its driver, on the sample repository `sample`, after the shell lines
    of `prerequisites`."""
    return [
        Step("prerequisites", prerequisites, printed=False),
        Step("clone", [f"git clone --quiet {BUNDLE} ~/yesmerge"], printed=False),
        Step("before", [f"{CHECK} before"], printed=True),
        Step(
            "sample",
            [
                f"mkdir -p -m 700 ~/.config/yesmerge && install -m 600 {INBOX}/worker.env ~/.config/yesmerge/",
                "cd ~/yesmerge && uv build --out-dir ~/wheel && uv tool install --python 3.14 ~/wheel/*.whl",
                # The Docker VM of the Mac has less free memory than the default floor of a launch, so
                # the container lowers the floor as the manual's section *The memory of a launch* says.
                f"yesmerge config set memory_floor_gb {MEMORY_FLOOR_GB}",
                f"sed -n 's/^GH_TOKEN=//p' {INBOX}/test-account.env | gh auth login --with-token",
                "gh auth setup-git",
                f"yesmerge sample create ~/{sample} --language go",
                f"cd ~/{sample} && gh repo create {sample} --private --source . --push",
            ],
            printed=False,
        ),
        Step("install", [f"{CHECK} install --project ~/{sample}"], printed=True),
        Step("hooks", [f"{CHECK} hooks --project ~/{sample}"], printed=True),
        Step("first runner pass", [FIRST_PASS], printed=False),
        Step("jobs", [f"{CHECK} jobs"], printed=True),
        Step("driver", [f"uv run --quiet ~/yesmerge/scripts/scenario_driver.py ~/{sample}"], printed=True),
    ]


def deletion_lines(repositories: Sequence[str]) -> list[str]:
    """The lines that delete, after a run in which every earlier step passed, the `repositories` of this
    run and each older repository of `REPOSITORY_PREFIXES` of an ended run, also of a failed run. A
    repository that the test account's token cannot delete prints a `warning` line, and the run still
    passes."""
    prefixes = " or ".join(f'startswith("{prefix}")' for prefix in REPOSITORY_PREFIXES)
    own = "".join(f' or .name == "{name}"' for name in repositories)
    # The shell fills in `$cutoff` between two single-quoted parts of the jq filter.
    older = f'.createdAt < "\'"$cutoff"\'"{own}'
    return [
        'owner="$(gh api user --jq .login)"',
        f'cutoff="$(date -u -d "-{ENDED_RUN_HOURS} hours" +%Y-%m-%dT%H:%M:%SZ)"',
        f'gh repo list "$owner" --limit {REPOSITORY_LIST_LIMIT} --json name,createdAt --jq \'.[] | select(.name | {prefixes})'
        f" | select({older}) | .name' > ~/old-repositories",
        "while read -r name; do",
        '  if gh repo delete "$owner/$name" --yes 2> ~/delete-error; then echo "deleted $name";'
        ' else echo "warning delete $name: $(tail -n 1 ~/delete-error)"; fi',
        "done < ~/old-repositories",
    ]


def token_files() -> dict[str, str]:
    """The two token files that the container gets, by their names: the test account's file whole, and
    the Claude token line of `WORKER_FILE`. A missing file or line raises `ScenarioError`."""
    for path in (TEST_ACCOUNT_FILE, WORKER_FILE):
        if not path.is_file():
            raise ScenarioError(f"fail credentials: {path} is missing")
    lines = WORKER_FILE.read_text(encoding="utf-8").splitlines()
    token_line = next((line for line in lines if line.startswith(CLAUDE_TOKEN_KEY)), None)
    if token_line is None:
        raise ScenarioError(f"fail credentials: {WORKER_FILE} holds no line {CLAUDE_TOKEN_KEY}")
    return {"test-account.env": TEST_ACCOUNT_FILE.read_text(encoding="utf-8"), "worker.env": f"{token_line}\n"}


def random_letters() -> str:
    return "".join(random.choices(string.ascii_lowercase, k=RANDOM_LETTERS))


def docker(*arguments: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run one Docker command, and keep its output."""
    return subprocess.run(
        [*DOCKER, *arguments], input=stdin, capture_output=True, text=True, errors="replace", check=False
    )


def checked_docker(name: str, *arguments: str, stdin: str | None = None) -> None:
    """Run one Docker command, and raise `ScenarioError` with the line of `name` when it fails."""
    try:
        done = docker(*arguments, stdin=stdin)
    except OSError as error:
        raise ScenarioError(f"fail {name}: {error}") from error
    if done.returncode != 0:
        raise ScenarioError(f"fail {name}: exit {done.returncode}: {last_lines(done.stderr + done.stdout)}")


def prepare(container: str, files: dict[str, str]) -> None:
    """Wait for the systemd of the started `container`, and copy in the bundle of `HEAD` with its tags and
    each token file."""
    # `--wait` prints `degraded` and exits 1 when a unit failed, which leaves the scenario's units able to run.
    boot = docker("exec", container, "timeout", str(BOOT_SECONDS), "bash", "-c", BOOT_WAIT)
    if boot.stdout.strip() not in BOOTED_STATES:
        raise ScenarioError(f"fail boot: exit {boot.returncode}: {last_lines(boot.stderr + boot.stdout)}")
    with tempfile.TemporaryDirectory() as folder:
        bundle = Path(folder) / "head.bundle"
        done = subprocess.run(["git", "bundle", "create", str(bundle), "HEAD", "--tags"], cwd=REPOSITORY, check=False)
        if done.returncode != 0:
            raise ScenarioError(f"fail bundle: git bundle exit {done.returncode}")
        checked_docker("bundle", "cp", str(bundle), f"{container}:{BUNDLE}")
    for name, content in files.items():
        write = f"umask 077 && mkdir -p {INBOX} && cat > {INBOX}/{name}"
        checked_docker(name, "exec", "--interactive", "--user", USER, container, "bash", "-c", write, stdin=content)


def run_step(container: str, step: Step) -> int:
    """Run `step` as `USER` in `container`, print its output when the step is printed, and return the
    number of failed cases: each printed line that starts with `fail `, or 1 for a step that failed
    without one."""
    script = "\n".join([*PREAMBLE, *step.lines])
    command = [*DOCKER, "exec", "--user", USER, "--workdir", f"/home/{USER}", container, "bash", "-c", script]
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace"
    ) as process:
        output: list[str] = []
        for line in process.stdout or ():
            output.append(line)
            if step.printed:
                print(line.rstrip(), flush=True)
    failed = sum(1 for line in output if step.printed and line.startswith("fail "))
    if process.returncode == 0 or failed:
        return failed
    print(
        f"fail {step.name}: exit {process.returncode}: {last_lines(''.join(output))}",
        flush=True,
    )
    return 1


def run_scenario(files: dict[str, str], with_b: bool) -> int:
    """Run the steps in a new container until a step fails, remove the container, and return the number
    of failed cases. A failed removal counts as one failed case, because the container holds the tokens."""
    checked_docker("docker", "version", "--format", "{{.Server.Version}}")
    container = f"yesmerge-scenario-{random_letters()}"
    checked_docker("image", "build", "--quiet", "--tag", IMAGE, str(IMAGE_FOLDER))
    # The removal below runs only for a container that this run created, never for another run's container.
    checked_docker("container", "create", "--privileged", "--cgroupns=host", "--name", container, IMAGE)
    try:
        checked_docker("container", "start", container)
        failed = run_steps(container, files, with_b)
    except ScenarioError as error:
        print(error, flush=True)
        failed = 1
    finally:
        removal = docker("rm", "--force", container)
    if removal.returncode == 0:
        return failed
    print(
        f"fail remove {container}: exit {removal.returncode}: {last_lines(removal.stderr)}",
        flush=True,
    )
    return failed + 1


def run_steps(container: str, files: dict[str, str], with_b: bool) -> int:
    """Prepare `container`, and run the steps in it until a step fails. Return the failed cases."""
    prepare(container, files)
    project = repository_name(PROJECT_PREFIX) if with_b else None
    for step in scenario_steps(repository_name(SAMPLE_PREFIX), project):
        if failed := run_step(container, step):
            return failed
    return 0


def repository_name(prefix: str) -> str:
    """A new name of a repository of this run, after `prefix`."""
    return f"{prefix}{datetime.now(UTC).date().isoformat()}-{random_letters()}"


def setup_changed(tag: str) -> bool:
    """Whether a file of `SETUP_PATHS` changed between `tag` and `HEAD`. A failed `git diff`, such as for a
    tag that the checkout lacks, raises `ScenarioError`."""
    done = subprocess.run(
        ["git", "diff", "--quiet", tag, "HEAD", "--", *SETUP_PATHS],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if done.returncode not in (0, 1):
        raise ScenarioError(f"fail since {tag}: git diff exit {done.returncode}: {last_lines(done.stderr)}")
    return done.returncode == 1


def with_scenario_b(tag: str | None) -> bool:
    """Whether scenario B runs: after a change of the setup since `tag`. Print the answer when `tag` is
    not None."""
    if tag is None:
        return False
    if setup_changed(tag):
        print(f"scenario B runs: the guide, the setup code or the checkup changed since {tag}", flush=True)
        return True
    print(f"scenario B skipped: the guide, the setup code and the checkup are as at {tag}", flush=True)
    return False


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run scenario A, and scenario B after a change of the setup.")
    parser.add_argument(
        "--since",
        metavar="TAG",
        help="also run scenario B when the guide, the setup code or the checkup changed since TAG",
    )
    options = parser.parse_args(arguments)
    try:
        failed = run_scenario(token_files(), with_scenario_b(options.since))
    except ScenarioError as error:
        print(error, flush=True)
        failed = 1
    print("passed" if failed == 0 else f"failed: {failed}", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
