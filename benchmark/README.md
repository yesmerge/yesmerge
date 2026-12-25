# The benchmark of YesMerge against bare Claude Code

This folder holds the driver of the benchmark that
`docs/specs/2026-12-25-benchmark-against-bare-claude-code-design.md` describes. The driver runs one
arm over a roadmap of tasks, in a new container, and grades each task with hidden tests against the
deployed app. `arms.py` sets up and runs the four arms `bare`, `bare-review`, `skills` and
`yesmerge`, and `human.py` answers each stop of an arm at once.

## What a run needs

- Docker, with a daemon that runs a privileged container with systemd.
- `~/.config/yesmerge/test-account.env` with the line `GH_TOKEN=<the token of the test account>`.
  Each trajectory gets a new private repository under that account.
- `~/.config/yesmerge/worker.env` with the line `CLAUDE_CODE_OAUTH_TOKEN=<the token>`. The run's
  sessions spend the usage of that plan.

The driver writes both tokens into the container through the input of `docker exec`, and prints
neither.

The arm `skills` also needs `skill_set.toml`, which names the skill set, its commit, its install
command and its start line. Task T5 of the plan writes the file.

The arm `yesmerge` also needs the sign-ins of Codex and the Antigravity CLI, which its reviewers
run. Take them once, in a terminal of your own:

```bash
uv run python -m benchmark sign-in
```

The command starts a container, runs `codex login --device-auth` and `agy login --no-browser`, and
waits for you to sign in to each in your browser. The device code of Codex needs the device code
login turned on in the security settings of ChatGPT. The command keeps both sign-ins in
`~/.config/yesmerge/benchmark-sign-ins.tar`, apart from the sign-ins of your own machine, and checks
them with one short turn of each CLI. Each `yesmerge` trajectory checks them the same way before its
first task, and refuses to start when a turn fails.

## One trajectory

Run from a checkout of YesMerge:

```bash
uv run python -m benchmark run --arm bare --block 1 --roadmap benchmark/toy_roadmap
```

`--arm` takes `bare`, `bare-review`, `skills` or `yesmerge`.

The command builds the image of `scripts/linux_scenario/Dockerfile` and the image of
`benchmark/image/Dockerfile`, then runs every task of the roadmap. It writes the records into
`~/benchmark-results/<the arm>-<the block>/records.jsonl`, the transcripts of each step beside them, and
removes the container at the end. `example_records.jsonl` holds one record of each kind, and
`records.py` describes each field.

## A roadmap folder

`roadmap.py` describes the files of a roadmap folder. `toy_roadmap/` is a public example: a task
list app of about 100 lines and two tasks with one hidden test each. It serves the driver's own
tests and a first try. The roadmap of the benchmark stays private until the full run ends, so that
no arm reads its hidden tests.
