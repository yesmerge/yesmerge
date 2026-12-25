"""The commands of the benchmark:

    uv run python -m benchmark run --arm bare --block <the block> --roadmap <the roadmap folder>

`run` runs one trajectory, prints the folder of its records, and exits 1 with the failure line when
the trajectory cannot go on."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from benchmark.container import ContainerError
from benchmark.roadmap import RoadmapError, load
from benchmark.run import ARMS, RunError, run_trajectory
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
    options = parser.parse_args(arguments)
    try:
        folder = run_trajectory(options.arm, options.block, load(options.roadmap))
    except (RoadmapError, RunError, ContainerError, YesMergeError) as error:
        print(f"failed: {error}", flush=True)
        return 1
    print(f"records: {folder}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
