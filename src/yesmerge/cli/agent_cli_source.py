"""`yesmerge health agent-cli-upgrades --since <time>` and `yesmerge health agent-cli-sign-ins --since
<time>`, two `command` sources of the `[health]` section of YesMerge's own `yesmerge.toml`. The health
monitor runs each command on every pass, with the time of the source's last line. A day after that
line, the command runs its step on each agent CLI of `yesmerge.origins.agent_clis` side by side. The
upgrade step upgrades the CLI, and the sign-in step runs one headless prompt on the CLI, with the
environment of a worker, so that the prompt signs in as a worker does. The command prints one line
for each step that did not pass, and one INFO line that the check ran. The INFO line moves the
source's cursor, so each check runs once a day. A lost sign-in or a failed upgrade becomes
an issue that way, before a worker fails on it. An upgrade that failed on the network prints a
WARNING line, which files no issue, because the next day's check upgrades again. While the machine
has no internet, the command runs no step and prints nothing, so the check runs again at the next
pass."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import partial

from yesmerge.cli.worker_start import machine_worker_environment
from yesmerge.origins import agent_clis
from yesmerge.origins import connection as network
from yesmerge.origins.agent_clis import AGENT_CLIS, AgentCli, StepLine
from yesmerge.origins.log_sources import CommandLine

#: How long after the source's last line the command runs its check again.
_RUN_INTERVAL = timedelta(days=1)
#: The service of every line of each check, which the signature of a line starts with.
UPGRADES_SERVICE = "agent-cli-upgrades"
SIGN_INS_SERVICE = "agent-cli-sign-ins"


def upgrade_lines(since: datetime) -> int:
    """Print the lines of the upgrades when a day passed since `since`, else print nothing."""
    if _due(since):
        _print_the_check(UPGRADES_SERVICE, agent_clis.upgrade)
    return 0


def sign_in_lines(since: datetime) -> int:
    """Print the lines of the sign-in prompts when a day passed since `since`, else print nothing."""
    if _due(since):
        _print_the_check(SIGN_INS_SERVICE, partial(agent_clis.sign_in, environment=machine_worker_environment()))
    return 0


def _due(since: datetime) -> bool:
    """Whether a day passed since `since` and the machine has the internet."""
    return datetime.now(UTC) - since >= _RUN_INTERVAL and network.is_online()


def _print_the_check(service: str, step: Callable[[AgentCli], StepLine | None]) -> None:
    now = datetime.now(UTC)
    with ThreadPoolExecutor(max_workers=len(AGENT_CLIS)) as pool:
        found = [line for line in pool.map(step, AGENT_CLIS) if line is not None]
    lines = [
        CommandLine(
            at=now,
            level=line.level,
            message=line.message,
            service=service,
            text=f"{line.message}\n{line.output}".rstrip(),
        )
        for line in found
    ]
    names = ", ".join(cli.name for cli in AGENT_CLIS)
    ran = f"the check ran on {names}, and {len(found)} of its steps did not pass"
    lines.append(CommandLine(at=now, level="INFO", message=ran, service=service, text=ran))
    for line in lines:
        print(line.model_dump_json())
