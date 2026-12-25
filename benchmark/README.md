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
`benchmark/image/Dockerfile`, then runs every task of the roadmap. After each task, it hands out
one bug report for each task that fails, and grades again after the repairs. A step ends as not
delivered after 4 hours of active time. The command writes the records into
`~/benchmark-results/bare-<the block>/records.jsonl`, the transcripts of each step beside them, and
removes the container at the end. `example_records.jsonl` holds one record of each kind, and
`records.py` describes each field.

The command hands out no new item once the steps of every trajectory in `~/benchmark-results` cost
$2,850 of list price or more. It then prints a line that starts with `stopped:`.

When Docker, the network or a sign-in fails, the command prints the failed call, and keeps the
container. Continue the trajectory at its first unfinished action:

```bash
uv run python -m benchmark run --arm bare --block 1 --roadmap benchmark/toy_roadmap --resume
```

The file `steps/<the item>.json` of the folder keeps the stops and the waits of the step in work,
so that a resume keeps them. The time from the later of the last write of that file and the last
write of the session's transcript to the resume counts as a wait. Without either file, the wait
starts at the hand-over. A second run on the same trajectory exits with the process that holds it.

## Before the publication

Search every transcript for each token that the driver wrote into a container:

```bash
uv run python -m benchmark audit --secrets ~/benchmark-results
```

The command prints each transcript that holds a token, and exits 1 while one does. The command
knows only the tokens of the current token files, so run it before you replace a token in
`~/.config/yesmerge/test-account.env` or `~/.config/yesmerge/worker.env`.

## A roadmap folder

`roadmap.py` describes the files of a roadmap folder. `toy_roadmap/` is a public example: a task
list app of about 100 lines and two tasks with one hidden test each. It serves the driver's own
tests and a first try. The roadmap of the benchmark stays private until the full run ends, so that
no arm reads its hidden tests.
