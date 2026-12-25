"""The commands of the benchmark:

    uv run python -m benchmark run --arm bare --block <the block> --roadmap <the roadmap folder> [--resume]
    uv run python -m benchmark audit --secrets [<the results folder>]

`run` runs one trajectory, or with `--resume` continues the stopped one, prints the folder of its
records, and exits 1 with the failure line when the trajectory cannot go on. `audit --secrets`
prints each transcript that holds a secret, and exits 1 while one does."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from benchmark import run
from benchmark.audit import secret_hits
from benchmark.container import ContainerError
from benchmark.roadmap import RoadmapError, load
from yesmerge.models import YesMergeError


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="benchmark", description="The benchmark of YesMerge against bare Claude Code."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    trajectory = commands.add_parser("run", help="run one trajectory of one arm over a roadmap")
    trajectory.add_argument("--arm", choices=run.ARMS, required=True)
    trajectory.add_argument("--block", type=int, required=True, help="the number of the block")
    trajectory.add_argument("--roadmap", type=Path, required=True, help="the roadmap folder")
    trajectory.add_argument("--resume", action="store_true", help="continue the stopped trajectory")
    search = commands.add_parser("audit", help="search the transcripts before the publication")
    search.add_argument("--secrets", action="store_true", required=True, help="search for the tokens of the driver")
    search.add_argument("results", type=Path, nargs="?", default=run.RESULTS, help="the folder of the trajectories")
    options = parser.parse_args(arguments)
    try:
        if options.command == "audit":
            return _audit(options.results)
        folder = run.run_trajectory(options.arm, options.block, load(options.roadmap), resume=options.resume)
    except run.PilotLimitError as error:
        print(f"stopped: {error}", flush=True)
        return 1
    except (RoadmapError, run.RunError, ContainerError, YesMergeError) as error:
        print(f"failed: {error}", flush=True)
        return 1
    print(f"records: {folder}", flush=True)
    return 0


def _audit(results: Path) -> int:
    """Print each transcript of `results` that holds a secret, and return 1 while one does."""
    if not results.is_dir():
        raise run.RunError(f"{results} is no folder of trajectories")
    hits = secret_hits(results, run.written_tokens())
    for line in hits:
        print(line, flush=True)
    if not hits:
        print(f"no secret in the transcripts of {results}", flush=True)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
