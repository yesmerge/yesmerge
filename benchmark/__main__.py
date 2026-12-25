"""The commands of the benchmark:

    uv run python -m benchmark run --arm <the arm> --block <the block> --roadmap <the roadmap folder>
    uv run python -m benchmark sign-in

`run` runs one trajectory, prints the folder of its records, and exits 1 with the failure line when
the trajectory cannot go on. `sign-in` lets the human sign Codex and the Antigravity CLI in once,
for every trajectory of the arm `yesmerge`, and exits 1 with the failure line when a sign-in or its
check fails."""

import argparse
import random
import string
import sys
from collections.abc import Sequence
from pathlib import Path

from benchmark import sign_ins
from benchmark.arms import ARMS
from benchmark.container import ContainerError
from benchmark.roadmap import RoadmapError, load
from benchmark.run import RANDOM_LETTERS, build_images, run_trajectory
from benchmark.sign_ins import SignInError
from benchmark.trajectory import RunError
from yesmerge.models import YesMergeError


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="benchmark", description="The benchmark of YesMerge against bare Claude Code."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run one trajectory of one arm over a roadmap")
    run.add_argument("--arm", choices=ARMS, required=True)
    run.add_argument("--block", type=int, required=True, help="the number of the block")
    run.add_argument("--roadmap", type=Path, required=True, help="the roadmap folder")
    commands.add_parser("sign-in", help="sign Codex and the Antigravity CLI in for the arm yesmerge")
    options = parser.parse_args(arguments)
    try:
        if options.command == "sign-in":
            _sign_in()
            print(f"signed in: {sign_ins.SIGN_INS_FILE}", flush=True)
            return 0
        folder = run_trajectory(options.arm, options.block, load(options.roadmap))
    except (RoadmapError, RunError, SignInError, ContainerError, YesMergeError) as error:
        print(f"failed: {error}", flush=True)
        return 1
    print(f"records: {folder}", flush=True)
    return 0


def _sign_in() -> None:
    """Build the images, and take the sign-ins in a container of its own."""
    build_images()
    sign_ins.sign_in(f"benchmark-sign-in-{''.join(random.choices(string.ascii_lowercase, k=RANDOM_LETTERS))}")


if __name__ == "__main__":
    sys.exit(main())
