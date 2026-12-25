# The benchmark of YesMerge against bare Claude Code

This folder holds the driver of the benchmark that
`docs/specs/2026-12-25-benchmark-against-bare-claude-code-design.md` describes. The driver runs one
arm over a roadmap of tasks, in a new container, and grades each task with hidden tests against the
deployed app. Today the driver runs the arm `bare` only.

## What a run needs

- Docker, with a daemon that runs a privileged container with systemd.
- `~/.config/yesmerge/test-account.env` with the line `GH_TOKEN=<the token of the test account>`.
  Each trajectory gets a new private repository under that account.
- `~/.config/yesmerge/worker.env` with the line `CLAUDE_CODE_OAUTH_TOKEN=<the token>`. The run's
  sessions spend the usage of that plan.

The driver writes both tokens into the container through the input of `docker exec`, and prints
neither.

## One trajectory

Run from a checkout of YesMerge:

```bash
uv run python -m benchmark run --arm bare --block 1 --roadmap benchmark/toy_roadmap
```

The command builds the image of `scripts/linux_scenario/Dockerfile` and the image of
`benchmark/image/Dockerfile`, then runs every task of the roadmap. It writes the records into
`~/benchmark-results/bare-<the block>/records.jsonl`, the transcripts of each step beside them, and
removes the container at the end. `example_records.jsonl` holds one record of each kind, and
`records.py` describes each field.

## The report

```bash
uv run python -m benchmark report ~/benchmark-results --roadmap benchmark/toy_roadmap
```

The command reads `records.jsonl` of each folder of `~/benchmark-results`, and prints the measures
of each arm and of each trajectory. It also prints, for each claim, the difference of each block
paired by block: its mean, a bootstrap interval over the blocks and the p value of the sign-flip
test. It lists each commit of the checkout that changed `docs/benchmark/protocol.md` after its
merge, and writes the figure of the cost by task into `~/benchmark-results/cost-by-task.svg`.

- `--blocks <block> ...` reads only the named blocks, such as the blocks of the full run without
  those of the pilot.
- `--pilot` gives every measure and states no claim.

The command refuses a trajectory whose records lack a record that a measure needs, and names the
trajectory and the record. It leaves out of the analysis each block whose audit found a hit, and
lists that block with its hits. `measures.py` defines each measure, and `analysis.py` the claims.

## A roadmap folder

`roadmap.py` describes the files of a roadmap folder. `toy_roadmap/` is a public example: a task
list app of about 100 lines and two tasks with one hidden test each. It serves the driver's own
tests and a first try. The roadmap of the benchmark stays private until the full run ends, so that
no arm reads its hidden tests.
