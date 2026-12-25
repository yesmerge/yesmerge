"""The commands of the benchmark:

    uv run python -m benchmark run --arm bare --block <the block> --roadmap <the roadmap folder>
    uv run python -m benchmark report <the results folder> --roadmap <the roadmap folder> [--blocks <block> ...] [--pilot]

`run` runs one trajectory, prints the folder of its records, and exits 1 with the failure line when
the trajectory cannot go on. `report` prints the measures and the analysis of the trajectories of the
results folder, writes the figure of the cost by task into that folder, and exits 1 with the failure
line when it refuses a trajectory."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from benchmark import report
from benchmark.container import ContainerError
from benchmark.measures import ReportError
from benchmark.roadmap import RoadmapError, load
from benchmark.run import ARMS, REPOSITORY, RunError, run_trajectory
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
    reported = commands.add_parser("report", help="report the measures and the analysis of the trajectories")
    reported.add_argument("results", type=Path, help="the folder that holds one folder per trajectory")
    reported.add_argument("--roadmap", type=Path, required=True, help="the roadmap folder of the trajectories")
    reported.add_argument(
        "--blocks", type=int, nargs="+", default=[], help="the blocks to read, every block by default"
    )
    reported.add_argument("--pilot", action="store_true", help="the report of the pilot, which states no claim")
    options = parser.parse_args(arguments)
    try:
        if options.command == "report":
            _report(options)
            return 0
        folder = run_trajectory(options.arm, options.block, load(options.roadmap))
    except (RoadmapError, RunError, ReportError, ContainerError, YesMergeError) as error:
        print(f"failed: {error}", flush=True)
        return 1
    print(f"records: {folder}", flush=True)
    return 0


def _report(options: argparse.Namespace) -> None:
    results, roadmap = options.results, load(options.roadmap)
    chosen = report.read_measures(results, roadmap, options.blocks)
    if not chosen:
        raise ReportError(f"{results} holds no trajectory of the blocks asked for")
    figure = results / report.FIGURE_FILE
    figure.write_text(report.figure(chosen), encoding="utf-8")
    print(report.report(chosen, roadmap, options.pilot), flush=True)
    print(report.protocol_changes(REPOSITORY), end="\n\n", flush=True)
    print(f"figure: {figure}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
