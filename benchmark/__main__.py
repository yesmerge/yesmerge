"""The commands of the benchmark:

    uv run python -m benchmark run --arm <the arm> --block <the block> --roadmap <the roadmap folder> [--resume] [--claude-alone]
    uv run python -m benchmark sign-in
    uv run python -m benchmark audit --secrets [<the results folder>]
    uv run python -m benchmark report <the results folder> --roadmap <the roadmap folder> [--blocks <block> ...] [--pilot]

`run` runs one trajectory, or with `--resume` continues the stopped one, prints the folder of its
records, and exits 1 with the failure line when the trajectory cannot go on. `--claude-alone`
starts a test run of the arm `yesmerge` without Codex and the Antigravity CLI, which the report
refuses. `sign-in` lets the
human sign Codex and the Antigravity CLI in once, for every trajectory of the arm `yesmerge`, and
exits 1 with the failure line when a sign-in or its check fails. `audit --secrets`
prints each transcript that holds a secret, and exits 1 while one does. `report` prints the
measures and the analysis of the trajectories of the results folder, writes the figure of the cost
by task into that folder, and exits 1 with the failure line when it refuses a trajectory."""

import argparse
import random
import string
import sys
from collections.abc import Sequence
from pathlib import Path

from container_tools import ContainerError

from benchmark import arms, report, run, sign_ins
from benchmark.audit import secret_hits
from benchmark.measures import ReportError
from benchmark.roadmap import RoadmapError, load
from benchmark.sign_ins import SignInError
from yesmerge.models import YesMergeError


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="benchmark", description="The benchmark of YesMerge against bare Claude Code."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    trajectory = commands.add_parser("run", help="run one trajectory of one arm over a roadmap")
    trajectory.add_argument("--arm", choices=arms.ARMS, required=True)
    trajectory.add_argument("--block", type=int, required=True, help="the number of the block")
    trajectory.add_argument("--roadmap", type=Path, required=True, help="the roadmap folder")
    trajectory.add_argument("--resume", action="store_true", help="continue the stopped trajectory")
    trajectory.add_argument(
        "--claude-alone", action="store_true", help="a test run of the arm yesmerge with the Claude reviewer alone"
    )
    commands.add_parser("sign-in", help="sign Codex and the Antigravity CLI in for the arm yesmerge")
    search = commands.add_parser("audit", help="search the transcripts before the publication")
    search.add_argument("--secrets", action="store_true", required=True, help="search for the tokens of the driver")
    search.add_argument("results", type=Path, nargs="?", default=run.RESULTS, help="the folder of the trajectories")
    reported = commands.add_parser("report", help="report the measures and the analysis of the trajectories")
    reported.add_argument("results", type=Path, help="the folder that holds one folder per trajectory")
    reported.add_argument("--roadmap", type=Path, required=True, help="the roadmap folder of the trajectories")
    reported.add_argument(
        "--blocks", type=int, nargs="+", default=[], help="the blocks to read, every block by default"
    )
    reported.add_argument("--pilot", action="store_true", help="the report of the pilot, which states no claim")
    options = parser.parse_args(arguments)
    try:
        if options.command == "sign-in":
            _sign_in()
            print(f"signed in: {sign_ins.SIGN_INS_FILE}", flush=True)
            return 0
        if options.command == "audit":
            return _audit(options.results)
        if options.command == "report":
            _report(options)
            return 0
        folder = run.run_trajectory(
            options.arm, options.block, load(options.roadmap), resume=options.resume, claude_alone=options.claude_alone
        )
    except run.PilotLimitError as error:
        print(f"stopped: {error}", flush=True)
        return 1
    except (RoadmapError, run.RunError, SignInError, ReportError, ContainerError, YesMergeError) as error:
        print(f"failed: {error}", flush=True)
        return 1
    print(f"records: {folder}", flush=True)
    return 0


def _sign_in() -> None:
    """Build the images, and take the sign-ins in a container of its own."""
    run.build_images()
    sign_ins.sign_in(f"benchmark-sign-in-{''.join(random.choices(string.ascii_lowercase, k=run.RANDOM_LETTERS))}")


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


def _report(options: argparse.Namespace) -> None:
    results, roadmap = options.results, load(options.roadmap)
    chosen = report.read_measures(results, roadmap, options.blocks)
    if not chosen:
        raise ReportError(f"{results} holds no trajectory of the blocks asked for")
    figure = results / report.FIGURE_FILE
    figure.write_text(report.figure(chosen), encoding="utf-8")
    print(report.report(chosen, roadmap, options.pilot), flush=True)
    print(report.protocol_changes(run.REPOSITORY), end="\n\n", flush=True)
    print(f"figure: {figure}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
